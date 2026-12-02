"""Initial estate binding is drain-fenced, exact and non-destructive."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import binding_migration as migration
from app.artifact_storage.local_profile import CommittedLocalStorage


def test_local_readback_preserves_file(tmp_path):
    path = tmp_path / 'report.pdf'
    path.write_bytes(b'content')
    backend = CommittedLocalStorage(tmp_path)
    assert len(migration._read_local_digest(backend, 'report.pdf', 7)) == 64
    assert path.read_bytes() == b'content'
    with pytest.raises(ValueError):
        migration._read_local_digest(backend, 'report.pdf', 8)
    assert path.exists()


@pytest.fixture
def estate(monkeypatch, tmp_path):
    app = Flask(__name__)
    app.config['REPORT_LOCAL_STORAGE_DIR'] = str(tmp_path)
    rows = [SimpleNamespace(id=1, file_path='local:one.pdf', file_size_bytes=3,
                            status='ready', updated_at='old', storage_binding=None),
            SimpleNamespace(id=2, file_path='local:two.pdf', file_size_bytes=3,
                            status='ready', updated_at='old', storage_binding=None)]
    for name in ('one.pdf', 'two.pdf'):
        (tmp_path / name).write_bytes(b'abc')
    target = SimpleNamespace(root_dir=str(tmp_path), revision='a' * 32, verified_digest='b' * 64)
    monkeypatch.setattr(migration, '_locked_authority', Mock(return_value=SimpleNamespace(
        active_source='legacy', requested_backend='local', requested_revision=None,
    )))
    monkeypatch.setattr(migration, '_registry_rows', Mock(return_value=rows))
    monkeypatch.setattr(migration, 'require_local_profile', Mock(return_value=target))
    monkeypatch.setattr(migration, 'build_artifact_binding', lambda domain, backend, *, revision, object_keys: {
        'domain': domain, 'backend': backend, 'revision': revision, 'target_digest': target.verified_digest,
        'object_keys': object_keys,
    })
    audit = Mock(return_value={'status': 'info'})
    monkeypatch.setattr(migration, 'stage_operational_activity', audit)
    return app, rows, audit


def _stage():
    return migration.stage_initial_artifact_bindings(
        'report', transition_id='c' * 32, expected_epoch=1, retained_s3_revision=None, actor_id=1,
    )


def test_stage_all_bindings_only_after_content_readback(estate):
    app, rows, audit = estate
    with app.app_context():
        receipt, feedback = _stage()
    assert receipt['reference_count'] == 2 and receipt['verified_objects'] == {'local': 2}
    assert rows[0].storage_binding['object_keys'] == ['one.pdf']
    assert rows[1].storage_binding['object_keys'] == ['two.pdf']
    assert feedback == {'status': 'info'}
    audit.assert_called_once()


def test_failed_readback_leaves_all_bindings_unmodified(estate):
    app, rows, audit = estate
    rows[1].file_size_bytes = 4
    with app.app_context(), pytest.raises(ValueError):
        _stage()
    assert all(row.storage_binding is None for row in rows)
    audit.assert_not_called()


def test_existing_binding_cannot_be_replaced(estate):
    app, rows, audit = estate
    rows[1].storage_binding = {'revision': 'different'}
    with app.app_context(), pytest.raises(ValueError, match='different binding'):
        _stage()
    assert rows[0].storage_binding is None
    assert rows[1].storage_binding == {'revision': 'different'}
    audit.assert_not_called()


def test_changed_estate_denied(estate):
    app, rows, audit = estate
    migration._registry_rows.side_effect = [rows, rows[:1]]
    with app.app_context(), pytest.raises(ValueError, match='changed'):
        _stage()
    assert all(row.storage_binding is None for row in rows)
    audit.assert_not_called()


def test_s3_reference_cannot_infer_latest_revision(estate):
    app, rows, audit = estate
    rows[0].file_path = 's3:one.pdf'
    with app.app_context(), pytest.raises(ValueError, match='exact retained S3'):
        _stage()
    audit.assert_not_called()


def test_local_target_change_denied_before_mutation(estate):
    app, rows, audit = estate
    target = migration.require_local_profile.return_value
    changed = SimpleNamespace(root_dir=target.root_dir, revision=target.revision, verified_digest='c' * 64)
    migration.require_local_profile.side_effect = [target, changed]
    with app.app_context(), pytest.raises(ValueError, match='identity changed'):
        _stage()
    assert all(row.storage_binding is None for row in rows)
    audit.assert_not_called()


def test_archive_local_checks_all_objects_and_never_deletes(monkeypatch, tmp_path):
    import hashlib

    app = Flask(__name__)
    app.config['ARCHIVE_LOCAL_STORAGE_DIR'] = str(tmp_path)
    keys = ['archives/data.gz', 'archives/manifest.json', 'archives/supplement.pdf']
    objects = []
    for key in keys:
        path = tmp_path / key
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(key.encode())
        objects.append((key, len(key), hashlib.sha256(key.encode()).hexdigest()))
    target = SimpleNamespace(root_dir=str(tmp_path))
    with app.app_context():
        assert migration._verify_local_inventory('archive', target, [{'objects': objects}]) == 3
        objects[-1] = (*objects[-1][:2], '0' * 64)
        with pytest.raises(ValueError, match='checksum differs'):
            migration._verify_local_inventory('archive', target, [{'objects': objects}])
    assert all((tmp_path / key).is_file() for key in keys)

def test_recovery_checksums_require_exact_historical_scope():
    from app.reports.storage.recovery import validate_recovery_checksums

    references = [{'id': 1}, {'id': 2}]
    validate_recovery_checksums(references, {'1': 'a' * 64, '2': 'b' * 64})
    for invalid in ({'1': 'a' * 64}, {'1': 'a' * 64, '2': 'invalid'},
                    {'1': 'a' * 64, '2': 'b' * 64, '3': 'c' * 64}):
        with pytest.raises(ValueError):
            validate_recovery_checksums(references, invalid)

@pytest.mark.parametrize('matches', [True, False])
def test_independent_report_recovery_does_not_open_legacy_reader(monkeypatch, matches):
    from contextlib import nullcontext

    from app.artifact_storage import retained_readers as retained

    target = SimpleNamespace(approved_target_digest='b' * 64)
    monkeypatch.setattr('app.artifact_storage.runtime_lock.require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(retained, 'qualification_digest', Mock(return_value='b' * 64))
    monkeypatch.setattr(retained, '_candidate_reader', Mock(return_value=nullcontext(Mock())))
    legacy = Mock(side_effect=AssertionError('legacy credential source must not be resolved'))
    monkeypatch.setattr(retained, '_legacy_report_reader', legacy)
    monkeypatch.setattr(retained, '_read_digest', Mock(return_value=('a' if matches else 'c') * 64))
    inventory = [{'id': 1, 'key': 'reports/one.pdf', 'size': 10}]
    kwargs = {'report_recovery_checksums': {'1': 'a' * 64}}
    if matches:
        assert retained._verify_s3_inventory('report', 'd' * 32, target, inventory, **kwargs) == 1
    else:
        with pytest.raises(ValueError):
            retained._verify_s3_inventory('report', 'd' * 32, target, inventory, **kwargs)
    legacy.assert_not_called()
