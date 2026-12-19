"""Exercise dual authorization with ephemeral test keys only."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.native_transition_approval import (
    Binding, CUSTODIAN, REVIEWER, ApprovalRefused, verify_approval,
)


class ApprovalTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 19, 22, 30, tzinfo=UTC)
        self.binding = Binding(
            project="kaori-dev-fresh-trial",
            cluster="00000000-0000-4000-8000-000000000001",
            operation="00000000-0000-4000-8000-000000000002",
            installed_source="a" * 40,
            candidate_source="b" * 40,
            installed_image="sha256:" + "1" * 64,
            candidate_image="sha256:" + "2" * 64,
            worker_image="sha256:" + "3" * 64,
            provider_image="sha256:" + "4" * 64,
            reviewed_checkpoint_sha256="5" * 64,
        )
        self.owner = Ed25519PrivateKey.generate()
        self.reviewer = Ed25519PrivateKey.generate()
        self.payload = canonical_statement({
            **vars(self.binding), "schema": "kaori-native-transition-v1",
            "issued_at": self.now.isoformat(),
            "expires_at": (self.now + timedelta(minutes=5)).isoformat(),
        })
        self.owner_signature = self.owner.sign(CUSTODIAN + self.payload)
        self.reviewer_signature = self.reviewer.sign(REVIEWER + self.payload + self.owner_signature)

    def check(self, **changes):
        args = {
            "payload": self.payload, "expected": self.binding, "now": self.now,
            "custodian_key": self.owner.public_key(), "reviewer_key": self.reviewer.public_key(),
            "custodian_signature": self.owner_signature, "reviewer_signature": self.reviewer_signature,
        }
        args.update(changes)
        return verify_approval(**args)

    def test_accept_exact_approval(self):
        self.assertEqual(self.check(), self.binding)

    def test_expiry(self):
        with self.assertRaises(ApprovalRefused):
            self.check(now=self.now + timedelta(minutes=5))

    def test_wrong_checkpoint_rejected(self):
        with self.assertRaises(ApprovalRefused):
            self.check(expected=replace(self.binding, reviewed_checkpoint_sha256="0" * 64))

    def test_wrong_candidate_rejected(self):
        with self.assertRaises(ApprovalRefused):
            self.check(expected=replace(self.binding, candidate_image="sha256:" + "0" * 64))

    def test_one_key_cannot_fill_both_roles(self):
        with self.assertRaises(ApprovalRefused):
            self.check(
                reviewer_key=self.owner.public_key(),
                reviewer_signature=self.owner.sign(REVIEWER + self.payload + self.owner_signature),
            )

    def test_wrong_signature_scope(self):
        with self.assertRaises(ApprovalRefused):
            self.check(custodian_signature=self.owner.sign(self.payload))

    def test_noncanonical_statement(self):
        modified = self.payload + b"\n"
        owner_signature = self.owner.sign(CUSTODIAN + modified)
        with self.assertRaises(ApprovalRefused):
            self.check(
                payload=modified, custodian_signature=owner_signature,
                reviewer_signature=self.reviewer.sign(REVIEWER + modified + owner_signature),
            )


if __name__ == "__main__":
    unittest.main()
