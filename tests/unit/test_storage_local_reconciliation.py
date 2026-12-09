"""Non-destructive paired Local reconciliation and atomic selection contracts."""

import hashlib
from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import local_profile, transition_coordinator
from app.artifact_storage import local_reconciliation as reconciliation


@pytest.fixture
def roots(tmp_path):
    source = tmp_path / 'legacy'
    destination = tmp_path / 'artifact-storage' / 'report'
    source.mkdir()
    destination.mkdir(parents=True)
    return local_profile.CommittedLocalStorage(source), local_profile.CommittedLocalStorage(destination)


def test_copy_is_idempotent_and_preserves_original(roots):
    source, target = roots
    path = source.root_dir / 'report.pdf'
    path.write_bytes(b'report')
    digest = hashlib.sha256(b'report').hexdigest()
    for _ in range(2):
        assert reconciliation._copy_verified_object(source, target, 'report.pdf', 6, digest) == digest
    copied = target.root_dir / 'report.pdf'
    assert copied.read_bytes() == path.read_bytes()
    assert not copied.samefile(path)


def test_conflicting_destination_is_not_overwritten(roots):
    source, target = roots
    (source.root_dir / 'report.pdf').write_bytes(b'report')
    (target.root_dir / 'report.pdf').write_bytes(b'other!')
    with pytest.raises(ValueError, match='differs'):
        reconciliation._copy_verified_object(source, target, 'report.pdf', 6, None)
    assert (source.root_dir / 'report.pdf').read_bytes() == b'report'
    assert (target.root_dir / 'report.pdf').read_bytes() == b'other!'


def test_wrong_archive_checksum_does_not_publish(roots):
    source, target = roots
    (source.root_dir / 'archive.gz').write_bytes(b'archive')
    with pytest.raises(ValueError, match='checksum differs'):
        reconciliation._copy_verified_object(source, target, 'archive.gz', 7, '0' * 64)
    assert not (target.root_dir / 'archive.gz').exists()


def test_hardlink_alias_is_denied(roots):
    source, target = roots
    original = source.root_dir / 'report.pdf'
    original.write_bytes(b'report')
    (target.root_dir / 'report.pdf').hardlink_to(original)
    with pytest.raises(ValueError, match='aliases'):
        reconciliation._copy_verified_object(source, target, 'report.pdf', 6, None)
    assert original.read_bytes() == b'report'


def test_pair_intent_commits_before_copy_and_failure_keeps_drain(monkeypatch):
    session = Mock(new=[], dirty=[], deleted=[])
    monkeypatch.setattr(reconciliation, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(reconciliation, 'storage_runtime_pair_lock', nullcontext)
    monkeypatch.setattr(reconciliation, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(reconciliation, 'stage_transition_intent', Mock(side_effect=[('a', {}), ('r', {})]))

    def interrupted(*args, **kwargs):
        session.commit.assert_called_once()
        raise OSError('copy interrupted')

    monkeypatch.setattr(reconciliation, '_stage_pair', interrupted)
    with pytest.raises(OSError, match='interrupted'):
        reconciliation.prepare_reconciled_local_pair(
            expected_epochs={'archive': 0, 'report': 0},
            retained_revisions={'archive': None, 'report': None},
            actor_id=1,
        )
    session.commit.assert_called_once()
    session.rollback.assert_called_once()


def test_pair_selection_rolls_back_both_on_second_failure(monkeypatch, tmp_path):
    session = Mock(new=[], dirty=[], deleted=[])
    monkeypatch.setattr(reconciliation, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(reconciliation, 'storage_runtime_pair_lock', nullcontext)
    monkeypatch.setattr(reconciliation, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(
        reconciliation,
        '_locked_authority',
        Mock(
            return_value=SimpleNamespace(active_source='legacy', requested_backend='local'),
        ),
    )
    monkeypatch.setattr(
        local_profile,
        'require_local_profile',
        lambda domain: SimpleNamespace(
            root_dir=str(tmp_path / domain),
        ),
    )
    staged = Mock(side_effect=[{'domain': 'archive'}, ValueError('second target changed')])
    monkeypatch.setattr(transition_coordinator, '_stage_prepared_selection', staged)
    with pytest.raises(ValueError, match='second target changed'):
        reconciliation.commit_reconciled_local_pair(
            tokens={'archive': 'a', 'report': 'r'},
            epochs={'archive': 1, 'report': 1},
            actor_id=1,
        )
    assert staged.call_count == 2
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


@pytest.mark.parametrize('operation', ['prepare', 'resume', 'commit'])
def test_interrupted_pair_rolls_back_before_releasing_both_fences(monkeypatch, tmp_path, operation):
    events = []
    cancellation = CancelledError('paired storage work interrupted')

    @contextmanager
    def pair_lock():
        events.append('lock')
        try:
            yield
        finally:
            events.append('unlock')

    def interrupt(*args, **kwargs):
        events.append('interrupt')
        raise cancellation

    session = Mock(new=[], dirty=[], deleted=[])
    session.commit.side_effect = lambda: events.append('commit')
    session.rollback.side_effect = lambda: events.append('rollback')
    monkeypatch.setattr(reconciliation, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(reconciliation, 'storage_runtime_pair_lock', pair_lock)
    monkeypatch.setattr(reconciliation, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(reconciliation, 'stage_transition_intent', Mock(side_effect=[('a', {}), ('r', {})]))
    monkeypatch.setattr(reconciliation, '_stage_pair', interrupt)
    monkeypatch.setattr(
        reconciliation,
        '_locked_authority',
        Mock(return_value=SimpleNamespace(active_source='legacy', requested_backend='local')),
    )
    monkeypatch.setattr(
        local_profile, 'require_local_profile', lambda domain: SimpleNamespace(root_dir=str(tmp_path / domain))
    )
    monkeypatch.setattr(transition_coordinator, '_stage_prepared_selection', Mock(side_effect=[{}, cancellation]))

    tokens = {'archive': 'a', 'report': 'r'}
    epochs = {'archive': 1, 'report': 1}
    retained_revisions = {'archive': None, 'report': None}
    with pytest.raises(CancelledError) as raised:
        if operation == 'prepare':
            reconciliation.prepare_reconciled_local_pair(
                expected_epochs={'archive': 0, 'report': 0}, retained_revisions=retained_revisions, actor_id=1
            )
        elif operation == 'resume':
            reconciliation.resume_reconciled_local_pair(
                tokens=tokens, epochs=epochs, retained_revisions=retained_revisions, actor_id=1
            )
        else:
            reconciliation.commit_reconciled_local_pair(tokens=tokens, epochs=epochs, actor_id=1)

    assert raised.value is cancellation
    expected_work = {'prepare': ['commit', 'interrupt'], 'resume': ['interrupt'], 'commit': []}[operation]
    assert events == ['lock', *expected_work, 'rollback', 'unlock']


@pytest.mark.parametrize(
    'free, existing, accepted',
    [
        (5, False, False),
        (6, False, True),
        (0, True, True),
    ],
)
def test_report_relocation_preflight_accounts_for_reusable_copies(roots, monkeypatch, free, existing, accepted):
    from app.reports.storage import local_configuration as configuration

    source, target = roots
    (source.root_dir / 'report.pdf').write_bytes(b'report')
    if existing:
        (target.root_dir / 'report.pdf').write_bytes(b'report')
    monkeypatch.setattr(configuration, 'disk_usage', lambda _: SimpleNamespace(free=free))
    inventory = [{'key': 'report.pdf', 'size': 6}]
    if accepted:
        assert configuration._preflight_local_relocation(source, target, inventory) == {
            'report.pdf': hashlib.sha256(b'report').hexdigest(),
        }
    else:
        with pytest.raises(configuration.ReportLocalRelocationError, match='capacity'):
            configuration._preflight_local_relocation(source, target, inventory)
    assert (target.root_dir / 'report.pdf').exists() is existing
    assert (source.root_dir / 'report.pdf').read_bytes() == b'report'


@pytest.mark.parametrize('condition', ['missing', 'size', 'conflict', 'alias'])
def test_report_relocation_preflight_rejects_unqualified_estate_before_copy(roots, condition):
    from app.reports.storage import local_configuration as configuration

    source, target = roots
    (source.root_dir / 'first.pdf').write_bytes(b'first')
    if condition != 'missing':
        (source.root_dir / 'second.pdf').write_bytes(b'second' if condition != 'size' else b'bad')
    if condition == 'conflict':
        (target.root_dir / 'second.pdf').write_bytes(b'other!')
    elif condition == 'alias':
        (target.root_dir / 'second.pdf').hardlink_to(source.root_dir / 'second.pdf')
    inventory = [{'key': 'first.pdf', 'size': 5}, {'key': 'second.pdf', 'size': 6}]
    with pytest.raises(configuration.ReportLocalRelocationError):
        configuration._preflight_local_relocation(source, target, inventory)
    assert not (target.root_dir / 'first.pdf').exists()
    assert (source.root_dir / 'first.pdf').read_bytes() == b'first'


@pytest.mark.parametrize('missing', [False, True])
def test_report_same_root_qualifies_retained_source_before_save(roots, monkeypatch, missing):
    from app.reports.storage import local_configuration as configuration

    source, _ = roots
    if not missing:
        (source.root_dir / 'report.pdf').write_bytes(b'report')
    profile = SimpleNamespace(revision='a' * 32, root_dir=str(source.root_dir))
    store = Mock()
    store.get.return_value = profile
    monkeypatch.setattr(configuration, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(configuration, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(configuration, 'development_report_storage', lambda: True)
    monkeypatch.setattr(configuration, 'prepare_local_directory', lambda _: source.root_dir)
    monkeypatch.setattr(configuration, 'report_local_root', lambda: source.root_dir)
    monkeypatch.setattr(configuration, '_verify_local', Mock())
    monkeypatch.setattr(configuration, '_registry_rows', lambda _: [])
    monkeypatch.setattr(
        configuration,
        '_report_inventory',
        lambda *args, **kwargs: [
            {'id': 1, 'key': 'report.pdf', 'size': 6},
        ],
    )
    monkeypatch.setattr(configuration, 'stage_operational_activity', Mock())
    if missing:
        with pytest.raises(configuration.ReportLocalRelocationError, match='source'):
            configuration.stage_development_local_path(str(source.root_dir), actor_id=1, committed=False)
        store.flush.assert_not_called()
    else:
        result = configuration.stage_development_local_path(str(source.root_dir), actor_id=1, committed=False)
        assert result.revision == 'a' * 32
        store.flush.assert_called_once()


def test_report_relocation_rejects_invalid_old_binding_before_copy(roots, monkeypatch):
    from app.reports.storage import local_configuration as configuration

    source, target = roots
    (source.root_dir / 'report.pdf').write_bytes(b'report')
    profile = SimpleNamespace(revision='a' * 32, root_dir=str(source.root_dir))
    store = Mock()
    store.get.return_value = profile
    monkeypatch.setattr(configuration, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(configuration, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(configuration, 'development_report_storage', lambda: True)
    monkeypatch.setattr(configuration, 'prepare_local_directory', lambda _: target.root_dir)
    monkeypatch.setattr(configuration, 'report_local_root', lambda: source.root_dir)
    monkeypatch.setattr(configuration, '_verify_local', Mock())
    monkeypatch.setattr(configuration, '_registry_rows', lambda _: [SimpleNamespace(id=1, storage_binding={})])
    monkeypatch.setattr(
        configuration,
        '_report_inventory',
        lambda *args, **kwargs: [
            {'id': 1, 'key': 'report.pdf', 'size': 6},
        ],
    )
    monkeypatch.setattr(configuration, 'require_exact_binding', Mock(side_effect=ValueError('binding differs')))
    with pytest.raises(ValueError, match='binding differs'):
        configuration.stage_development_local_path(str(target.root_dir), actor_id=1, committed=True)
    store.flush.assert_not_called()
    assert not (target.root_dir / 'report.pdf').exists()


@pytest.mark.parametrize('relative', ['artifact-storage/report', 'artifact-storage/reports-uat'])
def test_report_default_storage_creates_managed_directory(tmp_path, monkeypatch, relative):
    from flask import Flask

    from app.reports.storage import local_configuration as configuration

    instance = tmp_path / 'instance'
    instance.mkdir()
    app = Flask(__name__, instance_path=str(instance))
    store = Mock()
    store.get.return_value = None
    monkeypatch.setattr(configuration, 'db', SimpleNamespace(session=store))
    with app.app_context():
        target = instance / relative
        assert not target.exists()
        assert configuration.prepare_local_directory(str(target)) == target
        assert target.is_dir()


@pytest.mark.parametrize(
    'relative',
    [
        'outside/reports',
        'instance',
        'instance/artifact-storage',
        'instance/report-render-staging',
        'instance/artifact-storage/archive/new',
        'instance/artifact-storage/archives/new',
    ],
)
def test_report_default_storage_rejects_unmanaged_paths_before_mkdir(tmp_path, relative):
    from flask import Flask

    from app.reports.storage import local_configuration as configuration

    instance = tmp_path / 'instance'
    instance.mkdir()
    app = Flask(__name__, instance_path=str(instance))
    with app.app_context():
        target = tmp_path / relative
        existed = target.exists()
        with pytest.raises(configuration.ReportLocalRelocationError, match='unmanaged'):
            configuration.prepare_local_directory(str(target))
        assert target.exists() is existed


def test_report_default_storage_rejects_symlink_escape(tmp_path):
    from flask import Flask

    from app.reports.storage import local_configuration as configuration

    instance = tmp_path / 'instance'
    managed = instance / 'artifact-storage'
    managed.mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (managed / 'link').symlink_to(outside, target_is_directory=True)
    app = Flask(__name__, instance_path=str(instance))
    with app.app_context(), pytest.raises(configuration.ReportLocalRelocationError, match='unmanaged'):
        configuration.prepare_local_directory(str(managed / 'link' / 'new'))
    assert not (outside / 'new').exists()


def test_report_local_boundary_validation_does_not_create_directory(tmp_path):
    from flask import Flask

    from app.reports.storage import local_configuration as configuration

    instance = tmp_path / 'instance'
    instance.mkdir()
    app = Flask(__name__, instance_path=str(instance))
    with app.app_context():
        target = instance / 'artifact-storage' / 'report'
        assert configuration.validate_local_directory_boundary(str(target)) == target
        assert not target.exists()
        outside = tmp_path / 'outside'
        with pytest.raises(configuration.ReportLocalRelocationError, match='unmanaged'):
            configuration.validate_local_directory_boundary(str(outside))
        assert not outside.exists()
