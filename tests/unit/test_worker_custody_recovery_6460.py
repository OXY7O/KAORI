import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts import worker_custody_recovery as recovery
from scripts.devcontainer.provision_native_startup import plan_worker_custody_enrollment

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
CLUSTER = '11111111-1111-4111-8111-111111111111'
SOURCE = 'b' * 40
IMAGE = 'sha256:' + 'c' * 64
NOW = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)


@pytest.fixture(scope='module')
def packet():
    keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in range(2)]
    plan = plan_worker_custody_enrollment(
        project=PROJECT, cluster_id=CLUSTER, review_key=keys[0], measurement_key=keys[1]
    )
    pems = [
        k.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode('ascii')
        for k in keys
    ]
    return {
        'schema': 'kaori.worker_custody.local_provision.v1',
        'project': PROJECT,
        'cluster': CLUSTER,
        'source': SOURCE,
        'image': IMAGE,
        'issued_at': NOW.isoformat(),
        'expires_at': (NOW + timedelta(minutes=15)).isoformat(),
        'review_public_key': pems[0],
        'measurement_public_key': pems[1],
        'plan_fingerprint': plan.fingerprint,
    }


def canonical(packet):
    return json.dumps(packet, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def test_exact_public_intake_binds_deployment_and_custody_plan(packet):
    raw = canonical(packet)
    result = recovery.parse_intake(raw, project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, now=NOW)
    assert result.plan.fingerprint == packet['plan_fingerprint']
    assert result.intake_sha256 == sha256(raw).hexdigest()
    assert result.expires_at == NOW + timedelta(minutes=15)


@pytest.mark.parametrize(
    'field,value',
    [
        ('project', 'foreign'),
        ('cluster', '22222222-2222-4222-8222-222222222222'),
        ('source', 'a' * 40),
        ('image', 'sha256:' + 'e' * 64),
        ('expires_at', '2026-12-26T08:00:00+00:00'),
        ('plan_fingerprint', '0' * 64),
        ('schema', 'other'),
        ('extra', 'arbitrary'),
    ],
)
def test_intake_refuses_drift(packet, field, value):
    candidate = dict(packet, **{field: value})
    with pytest.raises((ValueError, RuntimeError)):
        recovery.parse_intake(
            canonical(candidate), project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, now=NOW
        )


def test_intake_refuses_reused_public_key_and_noncanonical_json(packet):
    with pytest.raises((ValueError, RuntimeError)):
        recovery.parse_intake(
            canonical(dict(packet, measurement_public_key=packet['review_public_key'])),
            project=PROJECT,
            cluster=CLUSTER,
            source=SOURCE,
            image=IMAGE,
            now=NOW,
        )
    with pytest.raises((ValueError, RuntimeError)):
        recovery.parse_intake(
            json.dumps(packet).encode(), project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, now=NOW
        )


def test_recovery_quorum_refuses_combined_operations_before_transport(monkeypatch):
    from unittest.mock import Mock

    from scripts import openbao_native_recovery as native

    worker = Mock(cluster=CLUSTER)
    transport = Mock()
    with pytest.raises(ValueError):
        native.prove_quorum(
            transport,
            CLUSTER,
            'dummy',
            Mock(),
            verify_identity=True,
            worker_custody=worker,
            inventory_enrollment=Mock(),
        )
    worker.validate.assert_not_called()
    transport._request.assert_not_called()


def test_recovery_command_exposes_only_public_plan_and_output():
    from scripts.devcontainer.portable_worker_custody_setup import recovery_command

    command = recovery_command(
        project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, checkout='/home/example/KAORI'
    )
    mounts = [command[i + 1] for i, x in enumerate(command) if x == '--mount']
    assert any('worker-custody-provision/intake.json' in x and x.endswith('readonly') for x in mounts)
    assert any('worker-custody-provision/output' in x and not x.endswith('readonly') for x in mounts)
    assert all('review.pem' not in x and 'measurement.pem' not in x for x in mounts)
    assert all('docker.sock' not in x for x in mounts)
    assert command[-5:] == ['scripts.worker_custody_recovery', PROJECT, CLUSTER, SOURCE, IMAGE]
    assert '--tty' in command and '--interactive' in command and '--read-only' in command
    assert '--log-driver' in command and command[command.index('--log-driver') + 1] == 'none'
    with pytest.raises(ValueError):
        recovery_command(
            project='different', cluster=CLUSTER, source=SOURCE, image=IMAGE, checkout='/home/example/KAORI'
        )


def test_operator_lifecycle_bound_existing_project_and_private_terminal():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    operator = (root / '.devcontainer/portable-operator.sh').read_text()
    for line in operator.splitlines():
        if 'worker-refresh' in line and 'binding_dir' in line and 'mkdir' in line:
            assert '"$action" != worker-custody-prepare' in line
        if 'worker-refresh' in line and '! -e "$binding"' in line:
            assert '"$action" != worker-custody-prepare' in line
    lifecycle = (
        (root / 'scripts/devcontainer/lifecycle.sh')
        .read_text()
        .split('  worker-custody-prepare)\n', 1)[1]
        .split(';;', 1)[0]
    )
    assert 'require_installed' in lifecycle and 'require_clean' in lifecycle
    assert '-t 0 && -t 1 && -t 2' in lifecycle
    assert 'portable_worker_custody_setup' in lifecycle
