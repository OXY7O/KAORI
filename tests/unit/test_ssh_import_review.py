from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def test_ssh_import_review_accepts_public_key_only():
    from app.infrastructure_automation.ssh_import_review import ImportReviewDenied, public_fingerprint

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode()
    result = public_fingerprint(public + " user-provided-comment")
    assert result.startswith("SHA256:") and len(result) == 50
    with pytest.raises(ImportReviewDenied):
        public_fingerprint("-----BEGIN OPENSSH PRIVATE KEY-----")


def test_ssh_import_review_requires_current_independent_approval():
    from app.infrastructure_automation.ssh_import_review import ImportReviewDenied, require_reviewable

    now = datetime.now(UTC)
    data = {
        "requester": 7, "reviewer": 1, "cluster": "cluster-a", "source": "c" * 40,
        "expires": (now + timedelta(minutes=10)).isoformat(),
    }
    require_reviewable(data, actor=1, cluster="cluster-a", source="c" * 40, now=now)
    for actor, cluster, source, when in [
        (7, "cluster-a", "c" * 40, now),
        (8, "cluster-a", "c" * 40, now),
        (1, "cluster-b", "c" * 40, now),
        (1, "cluster-a", "d" * 40, now),
        (1, "cluster-a", "c" * 40, now + timedelta(minutes=10)),
    ]:
        with pytest.raises(ImportReviewDenied):
            require_reviewable(data, actor=actor, cluster=cluster, source=source, now=when)
