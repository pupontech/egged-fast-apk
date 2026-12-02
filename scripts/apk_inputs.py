"""Validate source packages and standalone Egg APKs."""

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_STORED, BadZipFile, ZipFile

PACKAGE = "com.egged.egg"
LAUNCHER = "co.hopon.busnearby_sdk.MainActivity"
UPSTREAM_SIGNER = "7b3e2b1ef624d1dcde74fa7b27f0b68b752a5cab00d36c0b25b533247ee0b155"
HBC_MAGIC = bytes.fromhex("c61fbc03c103191f")
HBC_TOOL_VERSION = 98
BUNDLE = "assets/index.android.bundle"
DEX = re.compile(r"classes(?:[2-9]|[1-9][0-9]+)?\.dex\Z")
NATIVE = re.compile(r"lib/([^/]+)/([^/]+\.so)\Z")
REQUIRED = {"libhermesvm.so", "libreactnative.so", "libappmodules.so", "libfbjni.so", "libc++_shared.so"}
MAX_APK_BYTES = 512 * 1024 * 1024


def tool(name, *args, capture=False):
    executable = os.environ.get(name.upper()) or shutil.which(name)
    if not executable:
        raise ValueError(f"{name} is required on PATH or set via {name.upper()}")
    result = subprocess.run([executable, *map(str, args)], check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def badging(apk):
    output = tool("aapt2", "dump", "badging", apk, capture=True)
    package_line = next((line for line in output.splitlines() if line.startswith("package: ")), "")
    attrs = dict(re.findall(r"([a-zA-Z]+)='([^']*)'", package_line))
    if attrs.get("name") != PACKAGE:
        raise ValueError(f"{apk.name} is not package {PACKAGE}")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", attrs.get("versionCode", "")) or int(attrs["versionCode"]) > 2_147_483_647:
        raise ValueError(f"{apk.name} has an invalid versionCode")
    if not attrs.get("split") and not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", attrs.get("versionName", "")):
        raise ValueError(f"{apk.name} has an unsupported versionName")
    return attrs, output


def signer(apk, expected):
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
        raise ValueError("Expected signer must be a SHA-256 certificate fingerprint")
    output = tool("apksigner", "verify", "--print-certs", apk, capture=True)
    digests = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([a-fA-F0-9]{64})\s*$",
                         output, re.MULTILINE)
    if [digest.lower() for digest in digests] != [expected.lower()]:
        raise ValueError(f"{apk.name} does not have the expected signing certificate")


def archive(apk):
    z = ZipFile(apk)
    names = z.namelist()
    if len(set(names)) != len(names):
        z.close()
        raise ValueError(f"{apk.name} contains duplicate ZIP entries")
    return z


def elf_alignments(z, name):
    with z.open(name) as f:
        header = f.read(64)
        if len(header) != 64 or header[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", header, 18)[0] != 183:
            raise ValueError(f"{name} is not an AArch64 ELF")
        phoff = struct.unpack_from("<Q", header, 32)[0]
        size, count = struct.unpack_from("<HH", header, 54)
        if size != 56 or not 0 < count <= 1024 or phoff + size * count > z.getinfo(name).file_size:
            raise ValueError(f"{name} has an invalid ELF program header table")
        f.seek(phoff)
        loads = []
        for _ in range(count):
            kind, _, offset, address, _, _, _, alignment = struct.unpack("<IIQQQQQQ", f.read(size))
            if kind == 1:
                if alignment == 0 or address % alignment != offset % alignment:
                    raise ValueError(f"{name} has an invalid ELF LOAD segment")
                loads.append(alignment)
        if not loads:
            raise ValueError(f"{name} has no ELF LOAD segments")
        return loads


def inspect_native(apks, *, output=False, device=False):
    """Read actual native payloads. Package and split names cannot establish ABI."""
    arm64 = set()
    runtime_version = None
    for apk in apks:
        with archive(apk) as z:
            for entry in z.infolist():
                match = NATIVE.fullmatch(entry.filename)
                if not match:
                    continue
                abi, lib = match.groups()
                if abi != "arm64-v8a":
                    if output:
                        raise ValueError("The final guest APK must contain only the ARM64 ABI")
                    continue
                if lib in arm64:
                    raise ValueError(f"Duplicate ARM64 library across input splits: {lib}")
                arm64.add(lib)
                alignments = elf_alignments(z, entry.filename)
                if device and (entry.compress_type != ZIP_STORED or any(a < 16_384 for a in alignments)):
                    raise ValueError(f"{lib} must be stored and have 16 KB ELF LOAD alignment")
                if lib == "libhermesvm.so":
                    binary = z.read(entry)
                    versions = {struct.unpack_from("<I", binary, m.end())[0]
                                for m in re.finditer(re.escape(HBC_MAGIC), binary)
                                if len(binary) >= m.end() + 4}
                    if len(versions) != 1 or not 0 < next(iter(versions)) < 1000:
                        raise ValueError("Could not establish Hermes bytecode version from the native runtime")
                    runtime_version = versions.pop()
    missing = REQUIRED - arm64
    if missing:
        raise ValueError("Missing required ARM64 libraries: " + ", ".join(sorted(missing))
                         + ". Supply a complete ARM64 XAPK or standalone APK.")
    return runtime_version


def prepare(source, work):
    """Stage an upstream source APK or a complete compatible set of signed splits."""
    work.mkdir(parents=True, exist_ok=False)
    with archive(source) as container:
        if "AndroidManifest.xml" in container.namelist():
            paths = [source]
            mode = "single"
        else:
            members = [item for item in container.infolist()
                       if not item.is_dir() and item.filename.lower().endswith(".apk")]
            if not members or len(members) > 128 or sum(item.file_size for item in members) > MAX_APK_BYTES:
                raise ValueError("Invalid or oversized APK split archive")
            paths = []
            for index, item in enumerate(members):
                path = work / f"input-{index}.apk"
                with path.open("wb") as dst, container.open(item) as src:
                    shutil.copyfileobj(src, dst)
                paths.append(path)
            mode = "splits"

    entries = []
    for path in paths:
        signer(path, UPSTREAM_SIGNER)
        info, _ = badging(path)
        entries.append((path, info))
    bases = [(path, info) for path, info in entries if not info.get("split")]
    if len(bases) != 1:
        raise ValueError("Expected exactly one base APK")
    base, info = bases[0]
    code = int(info["versionCode"])
    selected = [base]
    for path, split_info in entries:
        split = split_info.get("split")
        if not split:
            continue
        if int(split_info["versionCode"]) != code:
            raise ValueError(f"Version mismatch in input split: {split}")
        if not split.startswith("config."):
            raise ValueError(f"Unsupported feature split: {split}")
        with archive(path) as z:
            names = z.namelist()
        libraries = [NATIVE.fullmatch(name) for name in names if NATIVE.fullmatch(name)]
        if libraries and not any(entry[1] == "arm64-v8a" for entry in libraries):
            continue
        if any(DEX.fullmatch(name) for name in names):
            raise ValueError(f"Unexpected executable DEX in config split: {split}")
        selected.append(path)
    runtime_version = inspect_native(selected)
    if mode == "single":
        with archive(base) as z:
            foreign = any(match and match[1] != "arm64-v8a"
                          for match in map(NATIVE.fullmatch, z.namelist()))
        if foreign:
            raise ValueError("Standalone input has extra ABIs. Use the upstream ARM64 split set.")
    splits_dir = work / "splits"
    splits_dir.mkdir()
    shutil.copyfile(base, splits_dir / "base.apk")
    for index, path in enumerate(selected[1:]):
        shutil.copyfile(path, splits_dir / f"config-{index}.apk")
    return {
        "package_name": PACKAGE, "version_name": info["versionName"], "version_code": code,
        "mode": mode, "base_apk": str(splits_dir / "base.apk"), "splits_dir": str(splits_dir),
        "hermes_version": runtime_version,
    }


def hbc_version(header):
    if len(header) >= 12 and header.startswith(HBC_MAGIC):
        return struct.unpack_from("<I", header, 8)[0]
    return None


def verify(apk, mode, version_name, version_code, expected_signer):
    signer(apk, expected_signer)
    attrs, badge = badging(apk)
    if attrs.get("split") or attrs["versionName"] != version_name or int(attrs["versionCode"]) != version_code:
        raise ValueError(f"{apk.name} has unexpected package metadata")
    if not re.search(rf"^launchable-activity: name='{re.escape(LAUNCHER)}'", badge, re.MULTILINE):
        raise ValueError(f"{apk.name} has the wrong launcher")
    xml = tool("aapt2", "dump", "xmltree", apk, "--file", "AndroidManifest.xml", capture=True)
    extract_value = "false" if mode == "device" else "true"
    expected_flag = rf"android:extractNativeLibs(?:\(0x[0-9a-f]+\))?={extract_value}\s*$"
    if not re.search(expected_flag, xml, re.MULTILINE):
        raise ValueError(f"{apk.name} does not have extractNativeLibs={extract_value}")
    if re.search(r"android:isSplitRequired(?:\(0x[0-9a-f]+\))?=true\s*$", xml, re.MULTILINE):
        raise ValueError(f"{apk.name} requires additional splits")
    runtime = inspect_native([apk], output=True, device=mode == "device")
    with archive(apk) as z:
        if "resources.arsc" not in z.namelist():
            raise ValueError(f"{apk.name} lacks resources.arsc")
        for name in [BUNDLE, "classes.dex", *(n for n in z.namelist() if DEX.fullmatch(n) and n != "classes.dex")]:
            if z.getinfo(name).compress_type != ZIP_STORED:
                raise ValueError(f"{name} is not stored uncompressed in {apk.name}")
        with z.open(BUNDLE) as bundle:
            if hbc_version(bundle.read(12)) != runtime:
                raise ValueError(f"{apk.name} bundle format does not match the packaged Hermes runtime")
    tool("zipalign", "-c", "-P", "16" if mode == "device" else "4", "4", apk)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("prepare")
    staging.add_argument("input", type=Path)
    staging.add_argument("output", type=Path)
    verification = commands.add_parser("verify")
    verification.add_argument("apk", type=Path)
    verification.add_argument("--mode", choices=["device", "emulator"], required=True)
    verification.add_argument("--version-name", required=True)
    verification.add_argument("--version-code", type=int, required=True)
    verification.add_argument("--signer", required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            print(json.dumps(prepare(args.input, args.output)))
        else:
            verify(args.apk, args.mode, args.version_name, args.version_code, args.signer)
            print(f"Verified {args.apk.name}")
    except (OSError, ValueError, BadZipFile, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"APK validation failed: {error}\n")


if __name__ == "__main__":
    cli()
