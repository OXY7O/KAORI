"""Credential repin preserves exact destination and proves every retained byte."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import credential_repin as repin


def _generation(revision, **changes):
    fields = {
        'revision': revision,
        'endpoint_url': 'https://storage.example.test',
        'bucket': 'reports',
        'region': 'us-east-1',
        'prefix': 'reports',
        'force_path_style': True,
        'approved_ca_bundle': b'trust',
        'approved_target_digest': revision[0] * 64,
    }
    return SimpleNamespace(**{**fields, **changes})


@pytest.mark.parametrize(
    'change',
    [
        {'endpoint_url': 'https://other.example.test'},
        {'bucket': 'different'},
        {'prefix': 'different'},
        {'region': 'eu-west-1'},
        {'force_path_style': False},
        {'approved_ca_bundle': b'other-trust'},
    ],
)
def test_rotation_cannot_change_destination_or_trust(change):
    assert not repin._same_destination('report', _generation('a' * 32), _generation('b' * 32, **change))


@pytest.fixture
def estate(monkeypatch):
    old_revision, new_revision = 'a' * 32, 'b' * 32
    key = 'reports/report.pdf'
    generations = {old_revision: _generation(old_revision), new_revision: _generation(new_revision)}
    row = SimpleNamespace(
        id=1,
        storage_binding={
            'backend': 's3',
            'revision': old_revision,
            'target_digest': 'a' * 64,
            'object_keys': [key],
        },
    )
    session = Mock()
    monkeypatch.setattr(repin, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(
        repin,
        '_locked_authority',
        Mock(
            return_value=SimpleNamespace(
                active_source='committed',
                requested_backend='s3',
                requested_revision=new_revision,
            )
        ),
    )
    monkeypatch.setattr(repin, 'require_custodied_generation', lambda domain, revision: generations[revision])
    monkeypatch.setattr(repin, '_registry_rows', Mock(return_value=[row]))
    monkeypatch.setattr(repin, '_require_no_pending_cleanup', Mock())
    monkeypatch.setattr(repin, 'bound_estate_fingerprint', Mock(side_effect=['before', 'before', 'after']))
    monkeypatch.setattr(repin.retained, '_report_inventory', Mock(return_value=[{'key': key, 'size': 6}]))
    monkeypatch.setattr(
        repin,
        'build_artifact_binding',
        lambda domain, backend, *, revision, object_keys: {
            'backend': backend,
            'revision': revision,
            'target_digest': revision[0] * 64,
            'object_keys': object_keys,
        },
    )

    @contextmanager
    def reader(domain, revision, **kwargs):
        yield revision

    monkeypatch.setattr(repin, 'open_committed_s3', reader)
    monkeypatch.setattr(repin, 'stage_operational_activity', Mock())
    return row, old_revision, new_revision


def _stage(old, new):
    return repin.stage_historical_credential_repin(
        'report',
        transition_id='token',
        expected_epoch=2,
        from_revision=old,
        to_revision=new,
        expected_estate='before',
        actor_id=1,
    )


def test_repin_only_after_full_old_new_readback(estate, monkeypatch):
    row, old, new = estate
    read = Mock(return_value='same-content')
    monkeypatch.setattr(repin.retained, '_read_digest', read)
    receipt = _stage(old, new)
    assert row.storage_binding['revision'] == new
    assert [call.args[0] for call in read.call_args_list] == [old, new]
    assert receipt['verified_objects'] == 1
    assert receipt['estate_fingerprint'] == 'after'
    repin.db.session.commit.assert_not_called()


def test_different_content_keeps_old_binding(estate, monkeypatch):
    row, old, new = estate
    monkeypatch.setattr(repin.retained, '_read_digest', Mock(side_effect=['old', 'different']))
    with pytest.raises(ValueError, match='readback differs'):
        _stage(old, new)
    assert row.storage_binding['revision'] == old
    repin.db.session.flush.assert_not_called()


def test_pending_deletion_denies_repin_before_provider_read(estate, monkeypatch):
    row, old, new = estate
    monkeypatch.setattr(repin, '_require_no_pending_cleanup', Mock(side_effect=ValueError('pending')))
    reader = Mock()
    monkeypatch.setattr(repin, 'open_committed_s3', reader)
    with pytest.raises(ValueError, match='pending'):
        _stage(old, new)
    assert row.storage_binding['revision'] == old
    reader.assert_not_called()
