"""Fetch and validate the newest Egg package, trying every same-version variant.

APKPure's version API is protobuf. Extract its download URLs (as apkeep does),
but use the package/version identity in each URL rather than trusting ordering
or the requested architecture. Never fall back to an older upstream version.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile

from apk_inputs import MAX_APK_BYTES, PACKAGE, prepare

METADATA_URL = "https://api.pureapk.com/m/v3/cms/app_version?hl=en-US&package_name=" + PACKAGE
DOWNLOAD_URL = re.compile(rb"https://download\.pureapk\.com/b/(?:XAPK|APK)/[A-Za-z0-9_/?=&%.+\-]+")


def latest_variants(metadata):
    candidates = []
    for raw in DOWNLOAD_URL.findall(metadata):
        url = raw.decode("ascii")
        token = urlsplit(url).path.rsplit("/", 1)[-1]
        try:
            identity = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("ascii")
        except (ValueError, UnicodeError):
            continue
        match = re.fullmatch(re.escape(PACKAGE) + r"_([1-9][0-9]*)_[a-fA-F0-9]+", identity)
        if match and 0 < int(match[1]) <= 2147483647:
            candidate = (int(match[1]), url)
            if candidate not in candidates:
                candidates.append(candidate)
    if not candidates:
        raise ValueError("APKPure metadata contains no recognized Egg package downloads")
    newest = max(code for code, _ in candidates)
    urls = [url for code, url in candidates if code == newest]
    if len(urls) > 8:
        raise ValueError("Too many same-version APKPure variants; inspect metadata before building")
    return newest, urls


def download(url, destination, *, metadata=False):
    if urlsplit(url).scheme != "https":
        raise ValueError("Upstream downloads must use HTTPS")
    command = ["curl", "--fail", "--silent", "--show-error", "--location",
               "--proto", "=https", "--proto-redir", "=https", "--retry", "2",
               "--connect-timeout", "30", "--max-time", "300",
               "--max-filesize", str(4 * 1024 * 1024 if metadata else MAX_APK_BYTES),
               "--output", str(destination)]
    if metadata:
        for header in ("x-cv: 3172501", "x-sv: 29", "x-abis: arm64-v8a", "x-gp: 1"):
            command.extend(["--header", header])
    subprocess.run([*command, "--", url], check=True)


def fetch_source(directory, apk_url="", *, downloader=download):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "verified-input"
    if destination.exists():
        raise ValueError("Use a fresh upstream directory; verified-input already exists")
    with tempfile.TemporaryDirectory(prefix="source-probe-", dir=directory) as temp:
        probe = Path(temp)
        expected_code = None
        if apk_url:
            urls = [apk_url]
        else:
            metadata = probe / "versions.bin"
            downloader(METADATA_URL, metadata, metadata=True)
            expected_code, urls = latest_variants(metadata.read_bytes())
        for index, url in enumerate(urls):
            candidate = probe / f"candidate-{index}"
            print(f"Checking upstream variant {index + 1}/{len(urls)}"
                  + (f" for versionCode {expected_code}" if expected_code else ""), file=sys.stderr)
            try:
                downloader(url, candidate)
                source = prepare(candidate, probe / f"staged-{index}")
                if source["package_name"] != PACKAGE:
                    raise ValueError("Unexpected upstream package name")
                if expected_code is not None and source["version_code"] != expected_code:
                    raise ValueError("Downloaded package versionCode differs from metadata")
            except (ValueError, OSError, BadZipFile, subprocess.CalledProcessError) as error:
                # Do not print download URLs or subprocess arguments in CI logs.
                print(f"Rejected variant {index + 1}: "
                      + (str(error) if isinstance(error, ValueError) else type(error).__name__), file=sys.stderr)
                continue
            candidate.replace(destination)
            size = destination.stat().st_size
            with destination.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            print(f"Verified complete ARM64 source: {size} bytes, SHA-256 {digest}", file=sys.stderr)
            return {"input_file": str(destination), "version_name": source["version_name"],
                    "version_code": source["version_code"], "sha256": digest, "size_bytes": size}
    raise ValueError("No complete, publisher-signed ARM64 package found for the latest upstream version. "
                     "Supply a complete ARM64 APK/XAPK using apk_url; older versions were not substituted.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        result = fetch_source(args.directory, os.environ.get("APK_URL", ""))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print("Upstream fetch failed: " + (str(error) if isinstance(error, ValueError)
                                          else type(error).__name__), file=sys.stderr)
        return 1
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            for key in ("input_file", "version_name", "version_code"):
                print(f"{key}={result[key]}", file=output)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
