"""Small synthetic fixtures for APK build decisions. No vendor APKs or keys."""

import io
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apk_inputs import HBC_MAGIC, PACKAGE, REQUIRED, prepare
from build_apks import release_version


def elf():
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", header, 18, 183)
    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<HH", header, 54, 56, 1)
    segment = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 128, 128, 16384)
    return header + segment + HBC_MAGIC + struct.pack("<I", 98)


def fake_apk(version, split=None, abi=None):
    contents = {"AndroidManifest.xml": b"fixture"}
    info = {"name": PACKAGE, "versionName": "10.2.30" if not split else "", "versionCode": str(version)}
    if split:
        info["split"] = split
    if abi:
        contents.update({f"lib/{abi}/{lib}": elf() for lib in REQUIRED})
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        for path, data in contents.items():
            z.writestr(path, data)
    return stream.getvalue(), info


class ApkInputTests(unittest.TestCase):
    def test_layout_with_only_32_bit_arm_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "provider.xapk"
            base = fake_apk(400001136)
            split = fake_apk(400001136, "config.armeabi_v7a", "armeabi-v7a")
            density = fake_apk(400001136, "config.hdpi")
            with ZipFile(source, "w") as z:
                z.writestr("config.hdpi.apk", density[0])
                z.writestr("com.egged.egg.apk", base[0])
                z.writestr("config.armeabi_v7a.apk", split[0])
            with patch("apk_inputs.signer"), patch("apk_inputs.badging",
                                                   side_effect=[(record[1], "") for record in (density, base, split)]):
                with self.assertRaisesRegex(ValueError, "Missing required ARM64 libraries"):
                    prepare(source, root / "prepared")

    def test_finds_arm_by_payload_and_retains_resource_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "provider.xapk"
            base = fake_apk(400001136)
            split = fake_apk(400001136, "config.arm64_v8a", "arm64-v8a")
            density = fake_apk(400001136, "config.xxhdpi")
            with ZipFile(source, "w") as z:
                for name, entry in zip(("nested/app.apk", "nested/o.apk", "nested/res.apk"), (base, split, density)):
                    z.writestr(name, entry[0])
            with patch("apk_inputs.signer"), patch("apk_inputs.badging",
                                                   side_effect=[(record[1], "") for record in (base, split, density)]):
                data = prepare(source, root / "prepared")
            self.assertEqual(data["hermes_version"], 98)
            self.assertEqual(data["mode"], "splits")
            self.assertEqual(len(list(Path(data["splits_dir"]).glob("*.apk"))), 3)

    def test_version_revision_must_increase_code_and_name(self):
        source = {"version_name": "10.2.30", "version_code": 400001136}
        with patch.dict(os.environ, {"RELEASE_VERSION_NAME": "10.2.30.1", "RELEASE_VERSION_CODE": "400001136"}):
            with self.assertRaisesRegex(ValueError, "higher versionCode"):
                release_version(source)
        with patch.dict(os.environ, {"RELEASE_VERSION_NAME": "10.2.30.1", "RELEASE_VERSION_CODE": "400001137"}):
            self.assertEqual(release_version(source), ("10.2.30.1", 400001137))


if __name__ == "__main__":
    unittest.main()
