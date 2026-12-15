"""Only the exact committed Apply attempt can match measured runtime evidence."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from importlib import import_module
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.provision_launch_authority import VerifiedProvisionGrant
from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    ProvisionLaunchGrant,
)
from app.infrastructure_automation.kubernetes.provision_launch_claim import StagedProvisionLaunchClaim

NOW = datetime(2026, 12, 15, 3, tzinfo=UTC)
_MODULE = 'app.infrastructure_automation.kubernetes.provision_runtime_authority'


@pytest.fixture
def signed_runtime():
    binding = ProvisionLaunchBinding(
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
    grant = VerifiedProvisionGrant(
        ProvisionLaunchGrant(
            binding, 42, NOW - timedelta(minutes=10), NOW - timedelta(minutes=5), NOW + timedelta(minutes=4)
        ),
        '1' * 64,
    )
    claim = StagedProvisionLaunchClaim(binding.run_public_id, '2' * 64)
    attestor = Ed25519PrivateKey.generate()
    payload = {
        'schema': 'kaori.kubespray.provision_runtime_measurement.v1',
        'binding': asdict(binding),
        'grant_fingerprint': grant.fingerprint,
        'claim_fingerprint': claim.fingerprint,
        'profile': 'isolated_kubespray_apply_v1',
        'measured_at': (NOW - timedelta(minutes=1)).isoformat(),
        'expires_at': (NOW + timedelta(minutes=2)).isoformat(),
    }
    return claim, grant, attestor, payload


def _read(monkeypatch, signed_runtime, *, overrides=None, foreign_key=False, noncanonical=False):
    claim, grant, key, payload = signed_runtime
    payload = {**payload, **(overrides or {})}
    signing_key = Ed25519PrivateKey.generate() if foreign_key else key
    raw = canonical_statement({'payload': payload, 'signature': signing_key.sign(canonical_statement(payload)).hex()})
    files = {
        'provision-runtime-root.pub': key.public_key().public_bytes_raw().hex().encode('ascii'),
        f'provision-runtime-{claim.run_public_id}.json': b'{ ' + raw[1:] if noncanonical else raw,
    }
    service = import_module(_MODULE)
    monkeypatch.setattr(service, 'read_authority_file', lambda directory, name: files.get(name))
    return service.read_provision_runtime_measurement(claim=claim, grant=grant, now=NOW)


def test_current_apply_measurement_preserves_denied_execution_and_credentials(monkeypatch, signed_runtime):
    result = _read(monkeypatch, signed_runtime)
    assert result is not None
    assert len(result.fingerprint) == 64
    assert result.expires_at == NOW + timedelta(minutes=2)
    assert result.execution_authorized is False
    assert result.credentials_authorized is False


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('schema', 'kaori.automation.remote_runtime_measurement.v1'),
        ('profile', 'read_only_facts_v1'),
        ('claim_fingerprint', '3' * 64),
        ('grant_fingerprint', '4' * 64),
        ('measured_at', (NOW - timedelta(minutes=9)).isoformat()),
        ('expires_at', (NOW + timedelta(minutes=5)).isoformat()),
        ('expires_at', NOW.isoformat()),
        ('extra', True),
    ],
)
def test_signed_measurement_cannot_rebind_or_extend_the_apply_window(monkeypatch, signed_runtime, field, value):
    assert _read(monkeypatch, signed_runtime, overrides={field: value}) is None


@pytest.mark.parametrize('field', ['targets_fingerprint', 'worker_fingerprint', 'apply_source_fingerprint'])
def test_exact_worker_source_and_locked_targets_are_required(monkeypatch, signed_runtime, field):
    binding = dict(signed_runtime[3]['binding'])
    binding[field] = '5' * 64
    assert _read(monkeypatch, signed_runtime, overrides={'binding': binding}) is None


def test_bad_pin_and_noncanonical_envelope_are_denied(monkeypatch, signed_runtime):
    assert _read(monkeypatch, signed_runtime, foreign_key=True) is None
    assert _read(monkeypatch, signed_runtime, noncanonical=True) is None
