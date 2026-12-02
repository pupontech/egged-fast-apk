import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release_candidate import apk_names, prepare, sha256, verify_promotion

SIGNER = "a" * 64
COMMIT = "b" * 40
REPO = "owner/repo"


class PromotionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dist = Path(directory.name)
        for mode, name in apk_names("10.2.30.1").items():
            (self.dist / name).write_text(mode + " APK bytes", encoding="utf-8")
        with patch("release_candidate.verify"):
            prepare(argparse.Namespace(dist=self.dist, expected_signer=SIGNER,
                                        upstream_name="10.2.30", upstream_code=400001136,
                                        version_name="10.2.30.1", version_code=400001137,
                                        source_sha=COMMIT, run_id=42, run_attempt=1,
                                        device_apk=None, emulator_apk=None))
        self.candidate = self.dist / "candidate"
        self.args = argparse.Namespace(
            candidate_dir=self.candidate, expected_digest=sha256(self.candidate / "candidate.json"),
            expected_signer=SIGNER, run_id="42", repository=REPO,
            smoke_evidence="device=ARM phone; android=16; install=pass; launch=planner; route=bus itinerary",
        )

    def github(self, *, path=".github/workflows/build-release.yml", release_code=400001136):
        return [
            json.dumps(dict(name="Build Release Candidate", path=path, event="schedule",
                            head_repository={"full_name": REPO}, head_branch="main", head_sha=COMMIT,
                            status="completed", conclusion="success", run_attempt=1)),
            "",
            json.dumps([[dict(draft=False, tag_name="v10.2.30", body=f"versionCode={release_code}")]]),
        ]

    def test_accepts_verified_new_release(self):
        with patch("release_candidate.run", side_effect=self.github()), patch("release_candidate.verify") as verify:
            verify_promotion(self.args)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(self.args.manifest["version_code"], 400001137)

    def test_rejects_changed_apk(self):
        name = apk_names("10.2.30.1")["device"]
        (self.candidate / name).write_bytes(b"changed")
        with patch("release_candidate.run", side_effect=self.github()), patch("release_candidate.verify"):
            with self.assertRaisesRegex(SystemExit, "APK digest mismatch"):
                verify_promotion(self.args)

    def test_rejects_other_workflow(self):
        with patch("release_candidate.run", side_effect=self.github(path=".github/workflows/other.yml")):
            with self.assertRaisesRegex(SystemExit, "run provenance"):
                verify_promotion(self.args)

    def test_rejects_reused_version_code(self):
        with patch("release_candidate.run", side_effect=self.github(release_code=400001137)), patch("release_candidate.verify"):
            with self.assertRaisesRegex(SystemExit, "must exceed"):
                verify_promotion(self.args)


if __name__ == "__main__":
    unittest.main()
