"""Synthetic regression for private read-only transition checkpoint evidence."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from native_transition_evidence import MANIFEST, TransitionRefused, checkpoint_evidence


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        fixture = TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name).resolve()
        self.path = self.root / "checkpoint.fixture"
        self.path.mkdir(mode=0o700)
        self.binding = {
            "source-project": "kaori-dev-fresh-qa",
            "source-sha": "a" * 40,
            "cluster-id": "00000000-0000-4000-8000-000000000000",
            "web-port": "5564",
            "provider-image": "fixture@sha256:" + "b" * 64,
        }
        for name in MANIFEST:
            self.put(name, self.binding.get(name, "native-v1" if name == "checkpoint-format" else "fixture"))
        self.seal()

    def put(self, name, value):
        target = self.path / name
        target.write_text(value + "\n", encoding="ascii")
        target.chmod(0o600)

    def seal(self):
        manifest = "".join(f"{hashlib.sha256((self.path / name).read_bytes()).hexdigest()}  {name}\n" for name in MANIFEST)
        self.put("SHA256SUMS", manifest.rstrip("\n"))
        self.pin = hashlib.sha256(manifest.encode("ascii")).hexdigest()

    def check(self):
        return checkpoint_evidence(self.path, self.binding, self.pin)

    def test_exact_evidence_passes_without_changes(self):
        before = {p.name: p.stat().st_mtime_ns for p in self.path.iterdir()}
        self.check()
        self.assertEqual(before, {p.name: p.stat().st_mtime_ns for p in self.path.iterdir()})

    def test_capture_sync_includes_every_private_file_and_directory(self):
        with patch("native_transition_evidence.os.fsync") as sync:
            checkpoint_evidence(self.path, self.binding, self.pin, sync=True)
        self.assertEqual(sync.call_count, 12)

    def test_capture_sync_failure_refuses_publication(self):
        with patch("native_transition_evidence.os.fsync", side_effect=OSError("fixture disk error")):
            with self.assertRaises(TransitionRefused):
                checkpoint_evidence(self.path, self.binding, self.pin, sync=True)

    def test_changed_archive_fails(self):
        self.put("openbao.dump", "different")
        with self.assertRaises(TransitionRefused):
            self.check()

    def test_new_manifest_does_not_override_pinned_identity(self):
        expected = self.pin
        self.put("web-port", "5565")
        self.seal()
        self.pin = expected
        with self.assertRaises(TransitionRefused):
            self.check()

    def test_wrong_target_fails_even_with_consistent_manifest(self):
        self.binding["source-project"] = "kaori-dev-fresh-other"
        with self.assertRaises(TransitionRefused):
            self.check()

    def test_symbolic_link_fails(self):
        member = self.path / "kaori.dump"
        elsewhere = self.root / "elsewhere"
        member.rename(elsewhere)
        member.symlink_to(elsewhere)
        with self.assertRaises(TransitionRefused):
            self.check()

    def test_non_private_file_fails(self):
        (self.path / "kaori.dump").chmod(0o644)
        with self.assertRaises(TransitionRefused):
            self.check()


if __name__ == "__main__":
    unittest.main()
