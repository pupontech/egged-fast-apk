"""Build and verify both guest APK variants from a signed upstream APK/XAPK."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from apk_inputs import (
    BUNDLE, DEX, HBC_MAGIC, HBC_TOOL_VERSION, NATIVE, ZIP_STORED, archive, hbc_version,
    prepare, tool, verify,
)
from patch_manifest import patch_manifest

SCRIPTS = Path(__file__).resolve().parent


def required(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"Set {name} before building")
    return value


def release_version(source):
    upstream_name = source["version_name"]
    upstream_code = source["version_code"]
    name = os.environ.get("RELEASE_VERSION_NAME") or upstream_name
    code_text = os.environ.get("RELEASE_VERSION_CODE") or str(upstream_code)
    if name != upstream_name and not re.fullmatch(re.escape(upstream_name) + r"\.[1-9][0-9]*", name):
        raise ValueError("RELEASE_VERSION_NAME must be upstream versionName or append a positive numeric revision")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", code_text):
        raise ValueError("RELEASE_VERSION_CODE must be a positive integer")
    code = int(code_text)
    if not upstream_code <= code <= 2_147_483_647:
        raise ValueError("RELEASE_VERSION_CODE must be at least the upstream version code")
    if (name == upstream_name) != (code == upstream_code):
        raise ValueError("A repack revision needs both a new versionName and a higher versionCode")
    return name, code


def extract(z, name, destination):
    with z.open(name) as src, destination.open("wb") as dst:
        shutil.copyfileobj(src, dst)


def compile_bundle(base, work, runtime_version):
    bundle = work / "index.android.bundle"
    with archive(base) as z:
        extract(z, BUNDLE, bundle)
    with bundle.open("rb") as stream:
        header = stream.read(12)
    if not header.startswith(HBC_MAGIC):
        if runtime_version != HBC_TOOL_VERSION:
            raise ValueError(f"The shipped Hermes runtime uses HBC v{runtime_version}; update the pinned compiler")
        compiled = work / "index.android.bundle.hbc"
        subprocess.run([required("HERMESC_BIN"), "-emit-binary", "-O", "-w", "-out", compiled, bundle],
                       check=True)
        bundle = compiled
        with bundle.open("rb") as stream:
            header = stream.read(12)
    if hbc_version(header) != runtime_version:
        raise ValueError("Hermes bundle version does not match the packaged native runtime")
    return bundle


def smali_state(root):
    return {p.relative_to(root): (p.stat().st_size, p.stat().st_mtime_ns)
            for folder in root.glob("smali*") if folder.is_dir() for p in folder.rglob("*.smali")}


def build_dex(base, work):
    root = work / "dex"
    apktool = required("APKTOOL_JAR")
    tool("java", "-Xmx2g", "-jar", apktool, "d", "-r", "-f", "-o", root, base)
    before = smali_state(root)
    subprocess.run([sys.executable, SCRIPTS / "patch_guest.py", root], check=True)
    after = smali_state(root)
    changed = {p.parts[0] for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    if not changed:
        raise ValueError("DEX patch did not change any classes")
    rebuilt = work / "rebuilt-dex.apk"
    tool("java", "-Xmx2g", "-jar", apktool, "b", "-o", rebuilt, root)
    replacements = []
    with archive(base) as source, archive(rebuilt) as result:
        for name in source.namelist():
            if not DEX.fullmatch(name):
                continue
            folder = "smali" if name == "classes.dex" else f"smali_{Path(name).stem}"
            output = work / name
            extract(result if folder in changed else source, name, output)
            replacements.append(f"{name}={output}:STORED")
        expected = {"smali" if name == "classes.dex" else f"smali_{Path(name).stem}"
                    for name in source.namelist() if DEX.fullmatch(name)}
        if changed - expected:
            raise ValueError("Changed classes are outside the base APK DEX files")
    return replacements


def build_variant(merged, xml_dir, work, replacements, native, output, variant, name, code, expected_signer):
    is_device = variant == "device"
    manifest_path = xml_dir / "AndroidManifest.xml"
    patch_manifest(manifest_path, extract_native_libs=not is_device,
                   version_name=name, version_code=code, configure_only=True)
    xml_output = work / f"xml-{variant}.apk"
    tool("java", "-Xmx2g", "-jar", required("APKEDITOR_JAR"), "b", "-f", "-i", xml_dir, "-o", xml_output)
    manifest_binary = work / f"manifest-{variant}.xml"
    with archive(xml_output) as z:
        extract(z, "AndroidManifest.xml", manifest_binary)
    unsigned = work / f"unsigned-{variant}.apk"
    lib_method = "STORED" if is_device else "DEFLATED"
    native_args = [f"{entry}={p}:{lib_method}" for entry, p in native]
    tool("java", SCRIPTS / "RepackApk.java", merged, unsigned,
         f"AndroidManifest.xml={manifest_binary}:DEFLATED", *replacements, *native_args)
    aligned = work / f"aligned-{variant}.apk"
    tool("zipalign", "-f", "-P", "16" if is_device else "4", "4", unsigned, aligned)
    tool("apksigner", "sign", "--ks", required("KEYSTORE_PATH"),
         "--ks-pass", "env:KEYSTORE_PASS", "--key-pass", "env:KEY_PASS",
         "--ks-key-alias", required("KEY_ALIAS"), "--v4-signing-enabled", "false", "--out", output,
         aligned)
    verify(output, variant, name, code, expected_signer)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(input_file, dist, work):
    source = prepare(input_file, work / "source")
    name, code = release_version(source)
    expected_signer = required("EXPECTED_RELEASE_SIGNER_SHA256")
    for name_in_env in ("KEYSTORE_PATH", "KEYSTORE_PASS", "KEY_PASS", "KEY_ALIAS", "APKTOOL_JAR", "APKEDITOR_JAR"):
        required(name_in_env)
    device_name = f"egg-guest-v{name}-arm64-device.apk"
    emulator_name = f"egg-guest-v{name}-arm64.apk"
    outputs = [dist / filename for filename in (device_name, emulator_name, "SHA256SUMS.txt")]
    if any(path.exists() for path in outputs):
        raise ValueError(f"Build output already exists in {dist}; choose a new empty DIST_DIR")

    print(f"Building {name} ({code}) from approved upstream {source['version_name']} ({source['version_code']})",
          flush=True)
    base = Path(source["base_apk"])
    bundle = compile_bundle(base, work, source["hermes_version"])
    replacements = [f"{BUNDLE}={bundle}:STORED", *build_dex(base, work)]
    merged = base
    if source["mode"] == "splits":
        merged = work / "merged.apk"
        tool("java", "-Xmx2g", "-jar", required("APKEDITOR_JAR"), "m", "-i", source["splits_dir"],
             "-o", merged, "-extractNativeLibs", "false", "-clean-meta", "-f")

    native = []
    with archive(merged) as z:
        for entry in z.namelist():
            if NATIVE.fullmatch(entry):
                file = work / f"lib-{len(native)}.so"
                extract(z, entry, file)
                native.append((entry, file))
    xml_dir = work / "xml"
    tool("java", "-Xmx2g", "-jar", required("APKEDITOR_JAR"), "d", "-t", "xml", "-dex",
         "-keep-res-path", "-f", "-i", merged, "-o", xml_dir)
    patch_manifest(xml_dir / "AndroidManifest.xml")
    device, emulator = work / device_name, work / emulator_name
    build_variant(merged, xml_dir, work, replacements, native, device, "device", name, code, expected_signer)
    build_variant(merged, xml_dir, work, replacements, native, emulator, "emulator", name, code, expected_signer)
    checksums = f"{sha256(device)}  {device.name}\n{sha256(emulator)}  {emulator.name}\n"
    if sha256(device) == sha256(emulator):
        raise ValueError("Phone and emulator APKs unexpectedly have identical bytes")
    dist.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(device, outputs[0])
    shutil.copyfile(emulator, outputs[1])
    outputs[2].write_text(checksums, encoding="ascii", newline="\n")
    print(checksums, end="")
    if github_output := os.environ.get("GITHUB_OUTPUT"):
        with Path(github_output).open("a", encoding="utf-8", newline="\n") as stream:
            print(f"version_name={name}\nversion_code={code}\n"
                  f"upstream_version_name={source['version_name']}\n"
                  f"upstream_version_code={source['version_code']}\n"
                  f"device_apk={outputs[0]}\nemulator_apk={outputs[1]}", file=stream)


def main():
    input_file = Path(required("INPUT_FILE")).resolve(strict=True)
    dist = Path(os.environ.get("DIST_DIR") or "dist").resolve()
    work_parent = Path(os.environ["WORK_DIR"]).resolve() if os.environ.get("WORK_DIR") else None
    if work_parent:
        work_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="egg-build-", dir=work_parent) as work:
        build(input_file, dist, Path(work))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Build failed: {error}")
