#!/usr/bin/env python3
"""Prepare and validate a signed APK release candidate without publishing it."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from apk_inputs import PACKAGE, verify


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def signer_digest(value):
    digest = value.replace(":", "").strip().lower()
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise SystemExit("RELEASE_SIGNER_SHA256 must be a SHA-256 certificate fingerprint")
    return digest


def apk_names(version_name):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", version_name):
        raise SystemExit("Invalid candidate Android version name")
    return {"device": f"egg-guest-v{version_name}-arm64-device.apk",
            "emulator": f"egg-guest-v{version_name}-arm64.apk"}


def prepare(args: argparse.Namespace) -> None:
    dist = Path(args.dist)
    out = dist / "candidate"
    expected = signer_digest(args.expected_signer)
    sources = {}
    files = {}
    for mode, name in apk_names(args.version_name).items():
        source = Path(getattr(args, f"{mode}_apk") or dist / name)
        verify(source, mode, args.version_name, int(args.version_code), expected)
        sources[name] = source
        files[name] = {"sha256": sha256(source), "size": source.stat().st_size, "signer_sha256": expected}
    if len({info["sha256"] for info in files.values()}) != len(files):
        raise SystemExit("Phone and emulator APKs have identical bytes")
    out.mkdir(parents=True, exist_ok=False)
    for name, source in sources.items():
        shutil.copy2(source, out / name)

    manifest = {
        "schema": 1,
        "package": PACKAGE,
        "upstream_version_name": args.upstream_name,
        "upstream_version_code": int(args.upstream_code),
        "version_name": args.version_name,
        "version_code": int(args.version_code),
        "source_sha": args.source_sha,
        "workflow_run_id": int(args.run_id),
        "workflow_run_attempt": int(args.run_attempt),
        "files": files,
    }
    (out / "candidate.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    lines = [f"{info['sha256']}  {name}" for name, info in sorted(files.items())]
    (out / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    (out / "candidate.sha256").write_text(sha256(out / "candidate.json") + "\n", encoding="ascii")


def verify_promotion(args: argparse.Namespace) -> None:
    root = Path(args.candidate_dir)
    manifest_path = root / "candidate.json"
    if not manifest_path.is_file():
        raise SystemExit("Candidate manifest is missing")
    digest = sha256(manifest_path)
    expected_digest = args.expected_digest.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_digest) or digest != expected_digest:
        raise SystemExit("Candidate manifest digest does not match explicit promotion input")
    if (root / "candidate.sha256").read_text(encoding="ascii").strip().lower() != digest:
        raise SystemExit("Candidate digest sidecar does not match its manifest")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if str(manifest.get("workflow_run_id")) != args.run_id:
        raise SystemExit("Candidate artifact does not belong to the requested run ID")
    if manifest.get("schema") != 1 or manifest.get("package") != PACKAGE:
        raise SystemExit("Candidate package identity is invalid")
    names = apk_names(manifest["version_name"])
    if set(manifest.get("files", {})) != set(names.values()):
        raise SystemExit("Candidate must contain exactly the phone and emulator APKs for its declared version")
    expected_sums = "".join(f"{info['sha256']}  {name}\n" for name, info in sorted(manifest["files"].items()))
    if (root / "SHA256SUMS.txt").read_text(encoding="ascii") != expected_sums:
        raise SystemExit("Candidate checksum list does not match its manifest")
    evidence = args.smoke_evidence.strip()
    fields = {}
    for part in evidence.split(";"):
        key, separator, value = part.partition("=")
        if separator and value.strip():
            fields[key.strip().lower()] = value.strip()
    if not {"device", "android", "install", "launch", "route"} <= fields.keys():
        raise SystemExit("Smoke evidence must include device=, android=, install=, launch=, and route= fields")
    if not re.fullmatch(r"[0-9]+", args.run_id):
        raise SystemExit("Invalid candidate run ID")
    run_info = json.loads(run("gh", "api", f"repos/{args.repository}/actions/runs/{args.run_id}"))
    if (run_info.get("name") != "Build Release Candidate" or
            run_info.get("path") != ".github/workflows/build-release.yml" or
            (run_info.get("head_repository") or {}).get("full_name", "").lower() != args.repository.lower() or
            run_info.get("event") not in ("schedule", "workflow_dispatch") or
            run_info.get("head_branch") != "main" or run_info.get("status") != "completed" or
            run_info.get("conclusion") != "success" or run_info.get("head_sha") != manifest.get("source_sha") or
            int(run_info.get("run_attempt", 0)) != int(manifest.get("workflow_run_attempt", -1))):
        raise SystemExit("Candidate run provenance is not a successful trusted main workflow run")
    # The exact build commit must still be reachable from the checked out main.
    run("git", "merge-base", "--is-ancestor", str(manifest["source_sha"]), "HEAD")
    expected_signer = signer_digest(args.expected_signer)
    for mode, name in names.items():
        info = manifest["files"][name]
        path = root / name
        if not path.is_file() or path.stat().st_size != info.get("size") or sha256(path) != info.get("sha256"):
            raise SystemExit(f"Candidate APK digest mismatch: {name}")
        if info.get("signer_sha256") != expected_signer:
            raise SystemExit(f"Candidate signer mismatch: {name}")
        verify(path, mode, manifest["version_name"], manifest["version_code"], expected_signer)
    # Require monotonically increasing code relative to the highest known release.
    release_pages = json.loads(run("gh", "api", "--paginate", "--slurp",
                                   f"repos/{args.repository}/releases?per_page=100"))
    releases = [release for page in release_pages for release in page]
    known_codes = [400001136]  # last verified legacy release before structured candidate metadata
    for release in releases:
        if release["draft"]:
            continue
        body = release.get("body") or ""
        codes = re.findall(r"\bversionCode\s*=\s*`?(\d+)\b", body, re.I)
        if codes:
            known_codes.extend(map(int, codes))
        elif release["tag_name"] not in {"v10.2.30", "v10.2.30-guest-v4"}:
            raise SystemExit(f"Cannot establish the Android versionCode of {release['tag_name']}")
        if release.get("tag_name") == f"v{manifest['version_name']}":
            raise SystemExit("Immutable release tag already exists")
    prior = max(known_codes)
    if int(manifest["version_code"]) <= prior:
        raise SystemExit(f"versionCode {manifest['version_code']} must exceed highest known promoted code {prior}")
    args.manifest = manifest


def publish(args: argparse.Namespace) -> None:
    verify_promotion(args)
    root = Path(args.candidate_dir)
    manifest = args.manifest
    tag = "v" + manifest["version_name"]
    # Recheck no tag/release has appeared since validation; never overwrite a published identity.
    if subprocess.run(["gh", "release", "view", tag, "--repo", args.repository], capture_output=True).returncode == 0:
        raise SystemExit(f"Release {tag} already exists; refusing replacement")
    remote = subprocess.run(["gh", "api", f"repos/{args.repository}/git/ref/tags/{tag}"],
                            capture_output=True, text=True)
    if remote.returncode == 0:
        raise SystemExit(f"Tag {tag} already exists; refusing replacement")
    if "Not Found" not in remote.stderr:
        raise SystemExit("Could not verify that the release tag is unused")
    notes = (
        f"Promoted runtime-smoked ARM64 candidate for com.egged.egg {manifest['version_name']} "
        f"(versionCode={manifest['version_code']}; upstream {manifest['upstream_version_name']} "
        f"versionCode={manifest['upstream_version_code']}).\n\n"
        f"Candidate source commit: {manifest['source_sha']}\n"
        f"Candidate workflow run: {manifest['workflow_run_id']} (attempt {manifest['workflow_run_attempt']})\n"
        f"Candidate manifest SHA-256: {sha256(root / 'candidate.json')}\n\n"
        f"### Physical-device smoke evidence\n{args.smoke_evidence.strip()}\n\n"
        f"### SHA-256\n```\n{(root / 'SHA256SUMS.txt').read_text(encoding='ascii').strip()}\n```\n"
    )
    paths = [str(root / name) for name in sorted(manifest["files"])]
    run("gh", "release", "create", tag, *paths, str(root / "SHA256SUMS.txt"),
        str(root / "candidate.json"), str(root / "candidate.sha256"),
        "--repo", args.repository, "--target", manifest["source_sha"], "--latest", "--title", tag, "--notes", notes)


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(required=True)
    prep = sub.add_parser("prepare")
    for option in ("dist", "run-id", "run-attempt", "source-sha", "upstream-name", "upstream-code", "version-name", "version-code", "expected-signer"):
        prep.add_argument("--" + option, required=True)
    prep.add_argument("--device-apk")
    prep.add_argument("--emulator-apk")
    prep.set_defaults(func=prepare)
    verify = sub.add_parser("verify-promotion")
    for option in ("candidate-dir", "run-id", "expected-digest", "repository", "expected-signer", "smoke-evidence"):
        verify.add_argument("--" + option, required=True)
    verify.set_defaults(func=verify_promotion)
    pub = sub.add_parser("publish")
    for option in ("candidate-dir", "run-id", "expected-digest", "repository", "expected-signer", "smoke-evidence"):
        pub.add_argument("--" + option, required=True)
    pub.set_defaults(func=publish)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
