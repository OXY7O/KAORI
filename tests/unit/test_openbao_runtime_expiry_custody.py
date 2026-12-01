"""Operator custody and readiness regressions; no actual Docker/provider mutation."""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_expiry_custody as custody
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import lifetime_readiness

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    path = tmp_path / 'secret-id'
    path.write_text('synthetic-secret\n')
    path.chmod(0o600)
    data = {
        'Id': 'b' * 64,
        'Name': '/kaori-dev-workspace-1',
        'State': {'Running': True},
        'Config': {
            'Labels': {
                'com.docker.compose.project': 'kaori-dev',
                'com.docker.compose.service': 'workspace',
                'com.docker.compose.container-number': '1',
            },
        },
        'Mounts': [{
            'Destination': '/run/kaori/report-openbao/secret-id',
            'Source': '/daemon/exact/source',
            'RW': False,
            'Type': 'bind',
        }],
    }

    def docker(*args):
        if args[0] == 'inspect':
            return json.dumps([data]).encode()
        return b'synthetic-secret\n'

    monkeypatch.setattr(custody, '_docker', docker)
    return custody.ProtectedDelivery(
        'report-workspace', path, '/daemon/exact/source', REF, 'synthetic-accessor', os.geteuid()
    ), data


def read(delivery):
    return custody.read_file_delivery(
        project='kaori-dev', expected_ref=REF, expected_path=delivery.path,
        expected_docker_source='/daemon/exact/source', delivery=delivery,
    )


def test_exact_private_mount(delivery):
    receipt, _ = delivery
    result = read(receipt)
    assert result.delivery_ref == REF
    assert 'synthetic' not in repr(result)


@pytest.mark.parametrize('field,value', [('RW', True), ('Source', '/other/exact/source'), ('Type', 'volume')])
def test_mount_mismatch_denied(delivery, field, value):
    receipt, data = delivery
    data['Mounts'][0][field] = value
    with pytest.raises(ValueError, match='custody is unqualified'):
        read(receipt)


def test_old_mounted_inode_denied(delivery, monkeypatch):
    receipt, data = delivery
    monkeypatch.setattr(
        custody, '_docker',
        lambda *args: json.dumps([data]).encode() if args[0] == 'inspect' else b'old-secret\n',
    )
    with pytest.raises(ValueError, match='custody is unqualified'):
        read(receipt)


def test_insecure_file_denied(delivery):
    receipt, _ = delivery
    receipt.path.chmod(0o644)
    with pytest.raises(ValueError, match='custody is unqualified'):
        read(receipt)


@pytest.mark.parametrize('seconds,state', [(0, 'expired'), (21600, 'rotation_due'), (21601, 'healthy')])
def test_registration_lifetime_readiness(seconds, state):
    now = datetime.now(UTC)
    row = ConsumerExpiry(
        'registration', 'registration', CLUSTER, REF,
        RuntimeExpiryObservation('registration', CLUSTER, REF, now, now + timedelta(seconds=seconds)),
    )
    expected = {'registration': ('registration', REF)}
    assert lifetime_readiness([row], cluster_id=CLUSTER, expected=expected, now=now).state == state
    assert lifetime_readiness([], cluster_id=CLUSTER, expected=expected, now=now).state == 'unknown'
    assert lifetime_readiness([row, row], cluster_id=CLUSTER, expected=expected, now=now).state == 'unknown'
    expected['registration'] = ('registration', 'c' * 64)
    assert lifetime_readiness([row], cluster_id=CLUSTER, expected=expected, now=now).state == 'unknown'
