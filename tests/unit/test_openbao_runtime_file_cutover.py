"""Directory cutover and alternate Compose overlay source regressions."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_file_cutover as cutover
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation

CLUSTER = '12345678-1234-4234-9234-123456789abc'
OLD = 'a' * 64
NEW = 'b' * 64
GEN = 'c' * 64
CONSUMER = 'ldap-workspace'


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / 'operator'
    root.mkdir(mode=0o700)
    pending = root / 'ldap-1.pending'
    pending.mkdir(mode=0o700)
    directory = tmp_path / 'consumer'
    directory.mkdir(mode=0o700)

    def write(path, value):
        path.write_text(json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n')
        path.chmod(0o600)

    for path, value in ((directory / 'secret-id', 'old-private'), (pending / (CONSUMER + '.secret-id'), 'new-private')):
        path.write_text(value + '\n')
        path.chmod(0o600)
    receipt = {
        'consumer': CONSUMER,
        'delivery_ref': NEW,
        'accessor': 'new-accessor',
        'observed_at': 'synthetic',
        'expires_at': 'synthetic',
    }
    write(
        pending / 'intent.json',
        {
            'scope': 'ldap-1',
            'cluster_id': CLUSTER,
            'generation_ref': GEN,
            'prior_refs': {CONSUMER: OLD},
            'successor_refs': {CONSUMER: NEW},
            'consumers': [CONSUMER],
        },
    )
    write(
        pending / 'staged.json',
        {
            'scope': 'ldap-1',
            'cluster_id': CLUSTER,
            'generation_ref': GEN,
            'consumers': [receipt],
        },
    )
    write(pending / (CONSUMER + '.verified.json'), receipt)
    target = '/run/kaori/identity-openbao/1'
    data = {
        'Id': 'd' * 64,
        'Name': '/kaori-dev-fresh-fixture-workspace-1',
        'State': {'Running': True},
        'Config': {
            'Labels': {
                'com.docker.compose.project': 'kaori-dev-fresh-fixture',
                'com.docker.compose.service': 'workspace',
                'com.docker.compose.container-number': '1',
            }
        },
        'Mounts': [{'Destination': target, 'Source': '/daemon/exact/consumer', 'RW': False, 'Type': 'bind'}],
    }

    def docker(*args):
        if args[0] == 'ps':
            return (data['Id'] + '\n').encode()
        if args[0] == 'inspect':
            return json.dumps([data]).encode()
        assert args[-1] == target + '/secret-id'
        return (directory / 'secret-id').read_bytes()

    monkeypatch.setattr(cutover, '_docker', docker)

    def observe(consumer, delivery):
        assert consumer == CONSUMER
        now = datetime.now(UTC)
        return RuntimeExpiryObservation('ldap-1', CLUSTER, delivery.delivery_ref, now, now + timedelta(hours=7))

    def verify(consumer, ref):
        assert consumer == CONSUMER and ref == NEW
        assert (directory / 'secret-id').read_text() == 'new-private\n'
        return True

    args = {
        'root': root,
        'project': 'kaori-dev-fresh-fixture',
        'scope': 'ldap-1',
        'cluster_id': CLUSTER,
        'current': {
            CONSUMER: cutover.DirectoryDelivery(CONSUMER, directory, '/daemon/exact/consumer', OLD, 'old-accessor')
        },
        'observe': observe,
        'verify_consumer': Mock(side_effect=verify),
    }
    return args, directory, pending, data


def test_new_inode_same_container_and_private_backup(candidate):
    args, directory, pending, _ = candidate
    old_inode = (directory / 'secret-id').stat().st_ino
    assert cutover.publish_directory_successors(**args) == GEN
    assert (directory / 'secret-id').stat().st_ino != old_inode
    assert (directory / 'secret-id').stat().st_mode & 0o777 == 0o600
    assert (pending / (CONSUMER + '.previous-secret-id')).read_text() == 'old-private\n'
    assert (pending / 'cutover-complete.json').exists()
    with pytest.raises(ValueError, match='reconcile actual delivery'):
        cutover.publish_directory_successors(**args)
    args['verify_consumer'].assert_called_once()


def test_nested_file_mount_is_denied_before_change(candidate):
    args, directory, pending, data = candidate
    data['Mounts'].append(
        {'Destination': '/run/kaori/identity-openbao/1/secret-id', 'Source': '/old/file', 'RW': False, 'Type': 'bind'}
    )
    with pytest.raises(ValueError, match='reconcile actual delivery'):
        cutover.publish_directory_successors(**args)
    assert (directory / 'secret-id').read_text() == 'old-private\n'
    assert not (pending / 'cutover-intent.json').exists()


def test_failed_actual_consumer_keeps_partial_receipt(candidate):
    args, directory, pending, _ = candidate
    args['verify_consumer'].side_effect = None
    args['verify_consumer'].return_value = False
    with pytest.raises(ValueError, match='reconcile actual delivery'):
        cutover.publish_directory_successors(**args)
    assert (directory / 'secret-id').read_text() == 'new-private\n'
    assert (pending / (CONSUMER + '.cutover-requested.json')).exists()
    assert not (pending / 'cutover-complete.json').exists()


def test_alternate_overlay_keeps_existing_resolver_and_independence():
    root = Path(__file__).resolve().parents[2]
    source = (root / '.devcontainer/compose.openbao.directory.yml').read_text()
    original = (root / '.devcontainer/compose.openbao.yml').read_text()
    assert 'never append both' in source
    assert source.count('_SECRET_ID_DIR:?') == 6
    assert original.count('_SECRET_ID_FILE:?') == 6
    assert 'target: /run/kaori/report-openbao/ca.crt' in source
    assert 'KAORI_IDP_1_OPENBAO_SECRET_ID_FILE: /run/kaori/identity-openbao/1/secret-id' in source
    report_worker = source.split('  reports-worker:', 1)[1].split('  forecasting-worker:', 1)[0]
    assert 'ARCHIVE_OPENBAO' not in report_worker
    assert 'create_host_path: true' not in source


def test_file_retirement_reuses_cutover_and_cleans_only_private_staging(candidate, monkeypatch):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_file_retirement as retire

    args, directory, pending, _ = candidate
    assert cutover.publish_directory_successors(**args) == GEN
    active = args['root'] / 'ldap-1.active.json'
    active.write_text(
        json.dumps(
            retire._receipt(
                'ldap-1',
                CLUSTER,
                {
                    CONSUMER: {'delivery_ref': OLD, 'accessor': 'old-accessor'},
                },
            ),
            sort_keys=True,
            separators=(',', ':'),
        )
        + '\n'
    )
    active.chmod(0o600)
    monkeypatch.setattr(retire, 'acquire_operator_token', Mock(return_value='synthetic-token'))
    monkeypatch.setattr(retire, '_native_role', Mock())
    keys = {'old-accessor', 'new-accessor'}
    transport = Mock()

    def request(path, **kwargs):
        if path.endswith('/lookup'):
            return 200, {
                'data': {
                    'secret_id_accessor': 'new-accessor',
                    'metadata': {'kaori_consumer': CONSUMER, 'kaori_delivery_ref': NEW},
                }
            }
        if kwargs.get('method') == 'LIST':
            return 200, {'data': {'keys': sorted(keys)}}
        assert path.endswith('/destroy')
        assert kwargs['payload'] == {'secret_id_accessor': 'old-accessor'}
        assert json.loads(active.read_text())['consumers'][CONSUMER]['delivery_ref'] == NEW
        keys.remove('old-accessor')
        return 204, {}

    transport._request.side_effect = request
    monkeypatch.setattr(retire, 'KV2HTTPTransport', Mock(return_value=transport))
    assert retire.finalize_file_rotation(**args) == 'residual_wait'
    confirmed_path = pending / 'retirement-confirmed.json'
    confirmed = json.loads(confirmed_path.read_text())
    confirmed['confirmed_at'] = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    confirmed_path.write_text(json.dumps(confirmed, sort_keys=True, separators=(',', ':')) + '\n')
    assert retire.finalize_file_rotation(**args) == 'completed'
    archive = args['root'] / ('ldap-1.completed-' + GEN)
    assert archive.is_dir()
    assert not list(archive.glob('*secret-id'))
    assert (directory / 'secret-id').read_text() == 'new-private\n'
    assert sum(call.args[0].endswith('/destroy') for call in transport._request.call_args_list) == 1


def test_file_retirement_denies_partial_cutover(candidate):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_file_retirement as retire

    args, directory, pending, _ = candidate
    with pytest.raises(ValueError, match='preserve private generation'):
        retire.finalize_file_rotation(**args)
    assert (directory / 'secret-id').read_text() == 'old-private\n'
    assert not (pending / 'retirement-confirmed.json').exists()


def test_primary_target_is_rejected_without_change(candidate):
    args, directory, pending, _ = candidate
    args['project'] = 'kaori-dev'
    with pytest.raises(ValueError, match='reconcile actual delivery'):
        cutover.publish_directory_successors(**args)
    assert (directory / 'secret-id').read_text() == 'old-private\n'
    assert not (pending / 'cutover-intent.json').exists()


def test_stopped_unrelated_container_cannot_mount_parent(candidate, monkeypatch):
    args, directory, pending, data = candidate
    original = cutover._docker
    other = {
        'Id': 'e' * 64,
        'State': {'Running': False},
        'Mounts': [{'Type': 'bind', 'Source': '/daemon/exact', 'Destination': '/exposed', 'RW': False}],
    }

    def docker(*argv):
        if argv[0] == 'ps':
            return (data['Id'] + '\n' + other['Id'] + '\n').encode()
        if argv[0] == 'inspect' and argv[-1] == other['Id']:
            return json.dumps([other]).encode()
        return original(*argv)

    monkeypatch.setattr(cutover, '_docker', docker)
    with pytest.raises(ValueError, match='reconcile actual delivery'):
        cutover.publish_directory_successors(**args)
    assert (directory / 'secret-id').read_text() == 'old-private\n'
    assert not (pending / 'cutover-intent.json').exists()
