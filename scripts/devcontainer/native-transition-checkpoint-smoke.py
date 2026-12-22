"""Synthetic regression for private read-only transition checkpoint evidence."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from native_transition_evidence import MANIFEST, TransitionRefused, checkpoint_evidence


class CheckpointFixture(unittest.TestCase):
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


class CheckpointTest(CheckpointFixture):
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


class TransitionFenceTest(CheckpointFixture):
    operation = "c5adf794-23c1-4239-9519-3fd00d667ffb"
    candidate = "c" * 40
    approval_digest = "d" * 64

    def setUp(self):
        super().setUp()
        self.state = self.root / self.binding["source-project"]
        self.state.mkdir(mode=0o700)
        (self.state / "backups").mkdir(mode=0o700)
        target = self.state / "backups" / self.path.name
        self.path.rename(target)
        self.path = target
        self.prior = str(target.with_name("checkpoint.previous"))
        self.write_receipt("latest-checkpoint", str(target))
        self.write_receipt(f"native-transition-{self.operation}.spent", f"native-transition-v1 {self.approval_digest}")

    def write_receipt(self, name, value):
        receipt = self.state / name
        receipt.write_text(value + "\n", encoding="ascii")
        receipt.chmod(0o600)

    def fence(self):
        import native_transition_evidence as evidence
        publish = getattr(evidence, "publish_transition_fence", None)
        self.assertIsNotNone(publish, "fresh checkpoint is not bound to a durable installer fence")
        return publish(self.state, self.path, self.binding, self.pin, self.prior,
                       self.operation, self.approval_digest, self.candidate)

    def test_fence_binds_fresh_checkpoint_and_is_not_legacy_recovery_receipt(self):
        self.fence()
        marker = self.state / "upgrade-pending"
        receipt = json.loads(marker.read_bytes())
        self.assertEqual(receipt["checkpoint"], self.path.name)
        self.assertEqual(receipt["checkpoint_manifest_sha256"], self.pin)
        self.assertEqual(receipt["candidate_sha"], self.candidate)
        self.assertEqual(receipt["approval_sha256"], self.approval_digest)
        self.assertEqual(receipt["operation"], self.operation)
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.state / "upgrade-source-before").exists())
        before = marker.read_bytes()
        with self.assertRaises(TransitionRefused):
            self.fence()
        self.assertEqual(marker.read_bytes(), before)

    def check_fence(self, candidate=None):
        import native_transition_evidence as evidence

        readback = getattr(evidence, "verify_transition_fence", None)
        self.assertIsNotNone(readback, "migration must read back the exact paired fence")
        return readback(self.state, self.path, self.binding, self.pin, self.operation,
                        self.approval_digest, candidate or self.candidate)

    def test_migration_fence_readback_checks_exact_checkpoint_without_mutation(self):
        self.fence()
        marker = self.state / "upgrade-pending"
        before = marker.read_bytes()
        self.check_fence()
        self.assertEqual(marker.read_bytes(), before)

    def test_migration_fence_readback_refuses_drift(self):
        self.fence()
        with self.assertRaises(TransitionRefused):
            self.check_fence(candidate="f" * 40)
        self.put("instance.tar", "drifted archive")
        with self.assertRaises(TransitionRefused):
            self.check_fence()

    def test_installer_cli_reads_back_exact_fence_then_rejects_replaced_pointer(self):
        self.fence()
        script = Path(__file__).with_name("native_transition_evidence.py")
        cmd = [sys.executable, "-I", "-B", str(script), "--verify-transition-state", str(self.state),
               "--checkpoint", str(self.path), "--manifest-sha256", self.pin,
               "--operation", self.operation, "--approval-sha256", self.approval_digest,
               "--candidate-sha", self.candidate]
        for field, value in self.binding.items():
            cmd.extend((f"--{field}", value))
        ok = subprocess.run(cmd, capture_output=True, text=True, check=False)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("NATIVE_TRANSITION_FENCE_READBACK=PASS", ok.stdout)
        self.write_receipt("latest-checkpoint", self.prior)
        rejected = subprocess.run(cmd, capture_output=True, text=True, check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertNotIn("NATIVE_TRANSITION_FENCE_READBACK=PASS", rejected.stdout)

    def test_migration_fence_readback_refuses_other_consumed_packet(self):
        self.fence()
        self.write_receipt(f"native-transition-{self.operation}.spent", "native-transition-v1 " + "b" * 64)
        with self.assertRaises(TransitionRefused):
            self.check_fence()

    def test_unchanged_checkpoint_cannot_fence(self):
        self.prior = str(self.path)
        with self.assertRaises(TransitionRefused):
            self.fence()
        self.assertFalse((self.state / "upgrade-pending").exists())

    def test_unconsumed_or_mismatched_approval_cannot_fence(self):
        self.write_receipt(f"native-transition-{self.operation}.spent", "native-transition-v1 " + "e" * 64)
        with self.assertRaises(TransitionRefused):
            self.fence()
        self.assertFalse((self.state / "upgrade-pending").exists())

    def test_changed_payload_cannot_fence(self):
        self.put("kaori.dump", "wrong")
        with self.assertRaises(TransitionRefused):
            self.fence()
        self.assertFalse((self.state / "upgrade-pending").exists())

    def test_pointer_must_match_verified_checkpoint(self):
        self.write_receipt("latest-checkpoint", self.prior)
        with self.assertRaises(TransitionRefused):
            self.fence()
        self.assertFalse((self.state / "upgrade-pending").exists())

    def test_other_pending_transaction_even_as_dangling_symlink_is_refused(self):
        (self.state / "config-pending").symlink_to(self.state / "missing")
        with self.assertRaises(TransitionRefused):
            self.fence()
        self.assertFalse((self.state / "upgrade-pending").exists())

    def test_sync_failure_holds_instead_of_clearing_existing_marker(self):
        with patch("native_transition_evidence.os.fsync", side_effect=OSError("fixture disk error")):
            with self.assertRaises(TransitionRefused):
                self.fence()
        self.assertTrue((self.state / "upgrade-pending").is_file())


if __name__ == "__main__":
    unittest.main()
