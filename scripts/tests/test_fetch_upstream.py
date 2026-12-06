"""Exercise variant selection with real synthetic APK payloads, without network."""

import base64
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fetch_upstream import fetch_source, latest_variants
from test_apk_build import fake_apk


def url(code, variant):
    token = base64.urlsafe_b64encode(f"com.egged.egg_{code}_{variant}".encode()).decode().rstrip("=")
    return f"https://download.pureapk.com/b/XAPK/{token}?test=1"


def metadata(*urls):
    return b"\x00".join(item.encode() for item in urls)


def xapk(*apks):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for index, apk in enumerate(apks):
            archive.writestr(f"{index}.apk", apk[0])
    return data.getvalue()


class FetchTests(unittest.TestCase):
    def test_latest_identity_is_selected_and_deduplicated(self):
        old, first, second = url(100, "a"), url(200, "b"), url(200, "c")
        self.assertEqual(latest_variants(metadata(old, first, first, second)), (200, [first, second]))

    def test_rejects_unrecognized_metadata(self):
        with self.assertRaisesRegex(ValueError, "no recognized"):
            latest_variants(b"https://example.com/file.xapk")

    def test_bad_first_variant_then_valid_arm64_uses_real_validator(self):
        code = 400001136
        first, second = url(code, "a"), url(code, "b")
        base = fake_apk(code)
        arm32 = fake_apk(code, "config.armeabi_v7a", "armeabi-v7a")
        arm64 = fake_apk(code, "config.arm64_v8a", "arm64-v8a")
        downloads = {first: xapk(base, arm32), second: xapk(base, arm64)}

        def downloader(address, destination, **kwargs):
            destination.write_bytes(metadata(first, second) if kwargs.get("metadata") else downloads[address])

        records = iter([base, arm32, base, arm64])
        with tempfile.TemporaryDirectory() as root, patch("apk_inputs.signer") as signer, patch(
            "apk_inputs.badging", side_effect=lambda _: (next(records)[1], "")
        ):
            result = fetch_source(root, downloader=downloader)
            self.assertEqual(Path(result["input_file"]).read_bytes(), downloads[second])
            self.assertEqual(result["version_code"], code)
            self.assertEqual(result["size_bytes"], len(downloads[second]))
            self.assertEqual(signer.call_count, 4)
            self.assertEqual(len(list(Path(root).iterdir())), 1)

    def test_no_older_fallback_and_no_output_for_rejected_source(self):
        old, newest = url(100, "a"), url(200, "b")
        attempts = []

        def downloader(address, destination, **kwargs):
            if kwargs.get("metadata"):
                destination.write_bytes(metadata(old, newest))
            else:
                attempts.append(address)
                destination.write_bytes(b"not an APK")

        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError, "No complete"):
                fetch_source(root, downloader=downloader)
            self.assertEqual(attempts, [newest])
            self.assertFalse((Path(root) / "verified-input").exists())

    def test_manual_input_keeps_signature_check(self):
        def downloader(address, destination, **kwargs):
            destination.write_bytes(fake_apk(400001136, abi="arm64-v8a")[0])

        with tempfile.TemporaryDirectory() as root, patch(
            "apk_inputs.signer", side_effect=ValueError("wrong signing certificate")
        ) as signer:
            with self.assertRaisesRegex(ValueError, "No complete"):
                fetch_source(root, "https://example.com/input", downloader=downloader)
            signer.assert_called_once()

    def test_downloaded_version_must_match_metadata(self):
        def downloader(address, destination, **kwargs):
            destination.write_bytes(metadata(url(200, "a")) if kwargs.get("metadata") else b"fixture")

        with tempfile.TemporaryDirectory() as root, patch("fetch_upstream.prepare", return_value={
            "package_name": "com.egged.egg", "version_code": 100, "version_name": "10.2.30"
        }):
            with self.assertRaisesRegex(ValueError, "No complete"):
                fetch_source(root, downloader=downloader)


if __name__ == "__main__":
    unittest.main()
