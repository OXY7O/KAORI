"""Cycle routing regressions using only synthetic receipts and mocked actions."""

from datetime import timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_lifecycle_cycle as cycle

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64


@pytest.fixture
def registration(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setattr(cycle, 'read_active_registration', Mock(return_value={
        'delivery_ref': REF, 'accessor': 'synthetic-accessor',
    }))
    rotate = Mock(return_value=None)
    finalize = Mock(return_value='residual_wait')
    monkeypatch.setattr(cycle, 'rotate_workload_registration', rotate)
    monkeypatch.setattr(cycle, 'finalize_registration_rotation', finalize)
    args = {'root': tmp_path, 'cluster_id': CLUSTER, 'provider_id': 12, 'execution_budget': timedelta(hours=1)}
    return args, rotate, finalize


def test_registration_not_due_is_nonmutating(registration):
    args, rotate, finalize = registration
    assert cycle.registration_cycle(**args).state == 'not_due'
    assert rotate.call_args.kwargs['prior_ref'] == REF
    finalize.assert_not_called()


def test_registration_pending_precedes_new_issuance(registration):
    args, rotate, finalize = registration
    (args['root'] / 'registration.pending').mkdir(mode=0o700)
    assert cycle.registration_cycle(**args).state == 'residual_wait'
    finalize.assert_called_once()
    rotate.assert_not_called()


def test_registration_ambiguous_pending_does_not_issue(registration):
    args, rotate, finalize = registration
    (args['root'] / 'registration.pending').mkdir(mode=0o700)
    finalize.side_effect = ValueError('private response')
    with pytest.raises(ValueError, match='cycle blocked') as exc:
        cycle.registration_cycle(**args)
    assert 'private response' not in str(exc.value)
    rotate.assert_not_called()


@pytest.fixture
def files(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    pending = tmp_path / 'ldap-1.pending'
    pending.mkdir(mode=0o700)
    consumer = 'ldap-workspace'
    monkeypatch.setattr(cycle, 'read_active_files', Mock(return_value={'consumers': {
        consumer: {'delivery_ref': REF, 'accessor': 'synthetic-accessor'},
    }}))
    publish = Mock()
    monkeypatch.setattr(cycle, 'publish_directory_successors', publish)
    monkeypatch.setattr(cycle, 'verify_directory_topology', Mock())
    args = {
        'root': tmp_path, 'project': 'kaori-dev-fresh-fixture', 'scope': 'ldap-1', 'cluster_id': CLUSTER,
        'deployment': {consumer: cycle.DirectoryDelivery(
            consumer, tmp_path / 'synthetic-delivery', '/synthetic', 'b' * 64, 'fixture',
        )},
        'execution_budget': timedelta(hours=1), 'observe': Mock(), 'verify_consumer': Mock(),
        'stage': Mock(), 'finalize': Mock(return_value='completed'),
    }
    return args, pending, publish


def test_file_partial_cutover_never_replays(files):
    args, pending, publish = files
    (pending / 'staged.json').touch()
    (pending / 'cutover-intent.json').touch()
    with pytest.raises(ValueError, match='cycle blocked'):
        cycle.file_cycle(**args)
    publish.assert_not_called()
    args['stage'].assert_not_called()
    args['finalize'].assert_not_called()


def test_file_staged_routes_to_cutover(files):
    args, pending, publish = files
    (pending / 'staged.json').touch()
    assert cycle.file_cycle(**args).state == 'cutover_complete'
    assert publish.call_args.kwargs['current']['ldap-workspace'].delivery_ref == REF
    args['stage'].assert_not_called()


def test_file_completed_cutover_routes_to_finalizer(files):
    args, pending, publish = files
    (pending / 'cutover-complete.json').touch()
    assert cycle.file_cycle(**args).state == 'completed'
    publish.assert_not_called()
    args['stage'].assert_not_called()
    args['finalize'].assert_called_once()


def test_file_cycle_primary_refused_before_callbacks(files):
    args, pending, publish = files
    args['project'] = 'kaori-dev'
    (pending / 'staged.json').touch()
    with pytest.raises(ValueError, match='cycle blocked'):
        cycle.file_cycle(**args)
    publish.assert_not_called()
    args['stage'].assert_not_called()
    args['finalize'].assert_not_called()
