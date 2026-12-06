"""Cycle routing regressions using only synthetic receipts and mocked actions."""

from datetime import timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_file_retirement as file_lifecycle

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64


@pytest.fixture
def files(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    pending = tmp_path / 'ldap-1.pending'
    pending.mkdir(mode=0o700)
    consumer = 'ldap-workspace'
    monkeypatch.setattr(
        file_lifecycle,
        'read_active_files',
        Mock(
            return_value={
                'consumers': {
                    consumer: {'delivery_ref': REF, 'accessor': 'synthetic-accessor'},
                }
            }
        ),
    )
    publish = Mock()
    monkeypatch.setattr(file_lifecycle, 'publish_directory_successors', publish)
    monkeypatch.setattr(file_lifecycle, 'verify_directory_topology', Mock())
    args = {
        'root': tmp_path,
        'project': 'kaori-dev-fresh-fixture',
        'scope': 'ldap-1',
        'cluster_id': CLUSTER,
        'deployment': {
            consumer: file_lifecycle.DirectoryDelivery(
                consumer,
                tmp_path / 'synthetic-delivery',
                '/synthetic',
                'b' * 64,
                'fixture',
            )
        },
        'execution_budget': timedelta(hours=1),
        'adapters': file_lifecycle.FileCycleAdapters(
            observe=Mock(),
            verify_consumer=Mock(),
            stage=Mock(),
            finalize=Mock(return_value='completed'),
        ),
    }
    return args, pending, publish


def test_file_partial_cutover_never_replays(files):
    args, pending, publish = files
    (pending / 'staged.json').touch()
    (pending / 'cutover-intent.json').touch()
    with pytest.raises(ValueError, match='cycle blocked'):
        file_lifecycle.file_cycle(**args)
    publish.assert_not_called()
    args['adapters'].stage.assert_not_called()
    args['adapters'].finalize.assert_not_called()


def test_file_staged_routes_to_cutover(files):
    args, pending, publish = files
    (pending / 'staged.json').touch()
    assert file_lifecycle.file_cycle(**args).state == 'cutover_complete'
    assert publish.call_args.kwargs['current']['ldap-workspace'].delivery_ref == REF
    args['adapters'].stage.assert_not_called()


def test_file_completed_cutover_routes_to_finalizer(files):
    args, pending, publish = files
    (pending / 'cutover-complete.json').touch()
    assert file_lifecycle.file_cycle(**args).state == 'completed'
    publish.assert_not_called()
    args['adapters'].stage.assert_not_called()
    args['adapters'].finalize.assert_called_once()


def test_file_cycle_primary_refused_before_callbacks(files):
    args, pending, publish = files
    args['project'] = 'kaori-dev'
    (pending / 'staged.json').touch()
    with pytest.raises(ValueError, match='cycle blocked'):
        file_lifecycle.file_cycle(**args)
    publish.assert_not_called()
    args['adapters'].stage.assert_not_called()
    args['adapters'].finalize.assert_not_called()
