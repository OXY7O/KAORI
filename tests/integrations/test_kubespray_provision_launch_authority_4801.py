"""Independent signed provision grants are distinct from review and other receipt types."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes import provision_launch_authority as service
from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    ProvisionLaunchGrant,
)

NOW = datetime(2026, 12, 14, 4, tzinfo=UTC)


def _binding() -> ProvisionLaunchBinding:
    return ProvisionLaunchBinding(
        connection_id=21,
        run_public_id=str(UUID(int=1)),
        plan_public_id=str(UUID(int=2)),
        reservation_id=str(UUID(int=3)),
        requested_by=41,
        plan_fingerprint='a' * 64,
        targets_fingerprint='b' * 64,
        source_sha='c' * 40,
        environment_digest='sha256:' + 'd' * 64,
        worker_fingerprint='e' * 64,
        apply_source_fingerprint='f' * 64,
    )


def _grant(binding: ProvisionLaunchBinding) -> ProvisionLaunchGrant:
    return ProvisionLaunchGrant(
        binding=binding,
        approved_by=42,
        approved_at=NOW - timedelta(minutes=15),
        opens_at=NOW - timedelta(minutes=5),
        expires_at=NOW + timedelta(minutes=10),
    )


@pytest.fixture
def authority(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, object], Any]:
    binding = _binding()
    grant = _grant(binding)
    key = Ed25519PrivateKey.generate()
    files: dict[str, bytes] = {'provision-root.pub': key.public_key().public_bytes_raw().hex().encode('ascii')}

    def put(payload: dict[str, object], *, signed_by: Ed25519PrivateKey = key, canonical: bool = True) -> None:
        envelope: dict[str, object] = {
            'payload': payload,
            'signature': signed_by.sign(canonical_statement(payload)).hex(),
        }
        raw = canonical_statement(envelope)
        files[f'provision-{binding.run_public_id}.json'] = raw if canonical else b'{ ' + raw[1:]

    monkeypatch.setattr(service, 'read_authority_file', lambda directory, name: files.get(name))
    return {
        'schema': 'kaori.kubespray.provision_launch_grant.v2',
        'binding': asdict(binding),
        'approved_by': grant.approved_by,
        'approved_at': grant.approved_at.isoformat(),
        'opens_at': grant.opens_at.isoformat(),
        'expires_at': grant.expires_at.isoformat(),
    }, put


def test_independently_signed_exact_permit_is_verified(authority: tuple[dict[str, object], Any]) -> None:
    payload, put = authority
    put(payload)
    verified = service.read_verified_provision_grant(current=_binding(), now=NOW)
    assert verified is not None
    assert verified.grant == _grant(_binding())
    assert len(verified.fingerprint) == 64


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('schema', 'kaori.kubespray.run_cessation_claim.v1'),
        ('schema', 'kaori.kubespray.provision_launch_grant.v1'),
        ('approved_by', 41),
        ('approved_at', '2026-12-14T03:45:00Z'),
        ('expires_at', NOW.isoformat()),
        ('extra', True),
    ],
)
def test_valid_signature_does_not_allow_wrong_domain_or_grant(
    authority: tuple[dict[str, object], Any], field: str, value: object
) -> None:
    payload, put = authority
    put({**payload, field: value})
    assert service.read_verified_provision_grant(current=_binding(), now=NOW) is None


def test_valid_signature_with_different_target_is_denied(authority: tuple[dict[str, object], Any]) -> None:
    payload, put = authority
    put({**payload, 'binding': {**asdict(_binding()), 'targets_fingerprint': '1' * 64}})
    assert service.read_verified_provision_grant(current=_binding(), now=NOW) is None


def test_signed_by_unpinned_key_is_denied(authority: tuple[dict[str, object], Any]) -> None:
    payload, put = authority
    put(payload, signed_by=Ed25519PrivateKey.generate())
    assert service.read_verified_provision_grant(current=_binding(), now=NOW) is None


def test_noncanonical_evidence_is_denied(authority: tuple[dict[str, object], Any]) -> None:
    payload, put = authority
    put(payload, canonical=False)
    assert service.read_verified_provision_grant(current=_binding(), now=NOW) is None


def test_no_signed_file_is_denied(authority: tuple[dict[str, object], Any]) -> None:
    assert service.read_verified_provision_grant(current=_binding(), now=NOW) is None


def test_same_plan_source_does_not_allow_another_apply_bundle(authority):
    payload, put = authority
    put({**payload, 'binding': {**asdict(_binding()), 'apply_source_fingerprint': '7' * 64}})
    assert service.read_verified_provision_grant(current=_binding(), now=NOW) is None
