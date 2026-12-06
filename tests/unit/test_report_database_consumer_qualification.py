"""Operator CLI qualification of Report database storage; no provider I/O."""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import database_cutover as cutover
from app.commands import report_credentials as command
from app.reports.storage import database_candidate, health

REVISION = 'a' * 32
PROOF = 'b' * 64


@pytest.fixture
def app(monkeypatch):
    app = Flask(__name__)
    app.cli.add_command(command.report_credentials_store)
    app.config.update(REPORT_STORAGE_BACKEND='local', REPORT_S3_DATABASE_REVISION='')
    for domain in ('REPORT', 'ARCHIVE'):
        for mode in ('ACTIVE', 'CANDIDATE'):
            monkeypatch.delenv(f'KAORI_{domain}_NATIVE_{mode}', raising=False)
    return app


@pytest.fixture
def initial(monkeypatch):
    row = SimpleNamespace(revision=REVISION, verified_target_digest=PROOF)
    monkeypatch.setattr(command, 'credential_source', lambda: 'env')
    monkeypatch.setattr(database_candidate, 'require_candidate_target', Mock())
    monkeypatch.setattr(cutover, 'latest_candidate', Mock(return_value=row))
    monkeypatch.setattr(cutover, 'generation_verified', Mock(return_value=True))
    monkeypatch.setattr(cutover, 'qualification_digest', Mock(return_value=PROOF))
    monkeypatch.setattr(
        health,
        'build_storage_artifact_summary',
        Mock(
            return_value={
                'reports_with_files': 2,
                'local_reports': 2,
                's3_reports': 0,
            }
        ),
    )
    scalar = Mock(side_effect=[None, None])
    monkeypatch.setattr(
        import_module('app.extensions.db'),
        'db',
        SimpleNamespace(
            session=SimpleNamespace(scalar=scalar),
        ),
    )
    return scalar


def test_initial_preflight_returns_exact_proof(app, initial):
    with app.app_context():
        assert command.verify_database_initial(REVISION) == PROOF
    assert initial.call_count == 2


@pytest.mark.parametrize(
    'failure',
    [
        'backend',
        'source',
        'native',
        'revision',
        'proof',
        'inventory',
        'job',
        'generating',
        'changed',
    ],
)
def test_initial_preflight_fails_closed(app, initial, monkeypatch, failure):
    if failure == 'backend':
        app.config['REPORT_STORAGE_BACKEND'] = 's3'
    elif failure == 'source':
        monkeypatch.setattr(command, 'credential_source', lambda: 'unsupported')
    elif failure == 'native':
        monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_ACTIVE', 'true')
    elif failure == 'revision':
        cutover.latest_candidate.return_value.revision = 'c' * 32
    elif failure == 'proof':
        cutover.generation_verified.return_value = False
    elif failure == 'inventory':
        health.build_storage_artifact_summary.return_value = {
            'reports_with_files': 2,
            'local_reports': 1,
            's3_reports': 1,
        }
    elif failure == 'job':
        initial.side_effect = [1]
    elif failure == 'generating':
        initial.side_effect = [None, 1]
    elif failure == 'changed':
        cutover.qualification_digest.side_effect = [PROOF, 'c' * 64]
    with app.app_context(), pytest.raises(ValueError):
        command.verify_database_initial(REVISION)


@pytest.mark.parametrize('failure', [None, 'source', 'revision', 'changed', 'unverified', 'decrypt'])
def test_runtime_qualification(app, monkeypatch, failure):
    app.config.update(REPORT_STORAGE_BACKEND='s3', REPORT_S3_DATABASE_REVISION=REVISION)
    monkeypatch.setattr(command, 'credential_source', lambda: 'unsupported' if failure == 'source' else 'database')
    digest = Mock(side_effect=[PROOF, 'c' * 64 if failure == 'changed' else PROOF])
    resolve = Mock(return_value=('synthetic-access', 'synthetic-secret'))
    if failure == 'decrypt':
        resolve.side_effect = RuntimeError('unqualified')
    monkeypatch.setattr(cutover, 'candidate_digest', digest)
    monkeypatch.setattr(cutover, 'resolve_database_pair', resolve)
    monkeypatch.setattr(cutover, 'database_configuration_ready', lambda _: failure != 'unverified')
    if failure == 'revision':
        app.config['REPORT_S3_DATABASE_REVISION'] = 'c' * 32
    with app.app_context():
        if failure is None:
            assert command.verify_database_runtime(REVISION) == PROOF
            resolve.assert_called_once_with('report')
        else:
            with pytest.raises((ValueError, RuntimeError)):
                command.verify_database_runtime(REVISION)
            if failure in {'source', 'revision'}:
                resolve.assert_not_called()


def test_cli_requires_revision_and_sanitizes_failure(app, monkeypatch):
    verify = Mock(side_effect=ValueError('synthetic-private-value'))
    monkeypatch.setattr(command, 'verify_database_initial', verify)
    runner = app.test_cli_runner()
    result = runner.invoke(args=['report-credentials-store', '--action', 'verify-database-initial'])
    assert result.exit_code != 0
    verify.assert_not_called()
    result = runner.invoke(
        args=['report-credentials-store', '--action', 'verify-database-initial', '--revision', REVISION]
    )
    assert result.exit_code != 0
    assert 'synthetic-private-value' not in result.output
    assert 'PASS' not in result.output


def test_cli_outputs_metadata_only_and_preserves_native_runtime(app, monkeypatch):
    monkeypatch.setattr(command, 'verify_database_runtime', Mock(return_value=PROOF))
    monkeypatch.setattr(command, 'selector', Mock(return_value=(1, 2)))
    native = Mock()
    monkeypatch.setattr(command, 'resolve_runtime_credentials', native)
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=['report-credentials-store', '--action', 'verify-database-runtime', '--revision', REVISION]
    )
    assert result.exit_code == 0
    assert result.output.strip() == f'REPORT_DATABASE_RUNTIME=PASS revision={REVISION} proof={PROOF}'
    native.assert_not_called()
    result = runner.invoke(args=['report-credentials-store'])
    assert result.exit_code == 0
    native.assert_called_once_with()


@pytest.mark.parametrize(
    'backend,revision,valid',
    [
        ('local', REVISION, True),
        ('s3', REVISION, False),
        ('local', 'c' * 32, False),
    ],
)
def test_retained_reader_requires_local_and_exact_database_revision(app, monkeypatch, backend, revision, valid):
    app.config.update(REPORT_STORAGE_BACKEND=backend, REPORT_S3_DATABASE_REVISION=revision)
    monkeypatch.setattr(command, 'credential_source', lambda: 'database')
    monkeypatch.setattr(cutover, 'candidate_digest', Mock(return_value=PROOF))
    resolve = Mock(return_value=('synthetic-access', 'synthetic-secret'))
    monkeypatch.setattr(cutover, 'resolve_database_pair', resolve)
    monkeypatch.setattr(cutover, 'database_configuration_ready', lambda _: True)
    with app.app_context():
        if valid:
            assert command.verify_database_runtime(REVISION, retained_reader=True) == PROOF
            resolve.assert_called_once_with('report')
        else:
            with pytest.raises(ValueError):
                command.verify_database_runtime(REVISION, retained_reader=True)
            resolve.assert_not_called()


def test_cli_retained_reader_marker(app, monkeypatch):
    verify = Mock(return_value=PROOF)
    monkeypatch.setattr(command, 'verify_database_runtime', verify)
    result = app.test_cli_runner().invoke(
        args=[
            'report-credentials-store',
            '--action',
            'verify-database-retained-reader',
            '--revision',
            REVISION,
        ]
    )
    assert result.exit_code == 0
    assert result.output.strip() == f'REPORT_DATABASE_RETAINED_READER=PASS revision={REVISION} proof={PROOF}'
    verify.assert_called_once_with(REVISION, retained_reader=True)


@pytest.mark.parametrize('failure', [None, 'stale', 'reused', 'readback', 'terminal', 'fingerprint', 'redis', 'proof'])
def test_transition_write_requires_fresh_canonical_and_shared_evidence(app, monkeypatch, failure):
    from datetime import UTC, datetime

    from app.reports.storage import jobs, state

    app.config['REPORT_STORAGE_BACKEND'] = 's3'
    fingerprint = 'c' * 16
    verify = Mock(side_effect=[PROOF, 'd' * 64 if failure == 'proof' else PROOF])
    monkeypatch.setattr(command, 'verify_database_runtime', verify)
    monkeypatch.setattr(command, 'require_database_transition_quiescence', Mock())
    task_id = 'synthetic-task'
    job = SimpleNamespace(
        id=1,
        status='failed' if failure == 'terminal' else 'succeeded',
        celery_task_id=task_id,
        job_type='report_storage',
        operation='verify_backend',
        scope_type='report_storage_backend',
        scope_key='s3',
        active_deduplication_key=None,
        completed_at=datetime.now(UTC),
        payload_json={'config_fingerprint': 'wrong' if failure == 'fingerprint' else fingerprint},
        result_summary_json={'readback_verified': True},
    )
    enqueue = Mock(return_value=SimpleNamespace(created=failure != 'reused', job=job))
    monkeypatch.setattr(jobs, 'enqueue_report_storage_verification', enqueue)
    monkeypatch.setattr(
        import_module('app.extensions.db'),
        'db',
        SimpleNamespace(
            session=SimpleNamespace(remove=Mock(), get=Mock(return_value=job)),
        ),
    )
    app.extensions['celery'] = SimpleNamespace(
        AsyncResult=Mock(
            return_value=SimpleNamespace(
                get=Mock(return_value={'verified': True, 'readback_verified': failure != 'readback'}),
            )
        )
    )
    monkeypatch.setattr(state, 'get_storage_config_fingerprint', lambda _: fingerprint)
    snapshots = iter([{'checked_at': '2020-01-01T00:00:00+00:00'} if failure == 'stale' else None, None])

    def shared(name, *, allow_stale=False):
        if allow_stale:
            return next(snapshots)
        return None if failure == 'redis' else {'checked_at': datetime.now(UTC).isoformat()}

    monkeypatch.setattr(state, 'get_shared_report_storage_status', shared)
    monkeypatch.setattr(state, 'require_published_report_storage_status', Mock())
    with app.app_context():
        if failure is None:
            assert command.verify_database_transition_write(REVISION) == PROOF
        else:
            with pytest.raises(ValueError):
                command.verify_database_transition_write(REVISION)
    if failure == 'stale':
        enqueue.assert_not_called()


@pytest.mark.parametrize('failure', [None, 'missing-s3', 'bad-reference', 'size', 'limit'])
def test_retained_estate_requires_actual_bounded_s3_and_local_reads(app, monkeypatch, tmp_path, failure):
    from app.reports.storage import service

    app.config['REPORT_STORAGE_BACKEND'] = 'local'
    monkeypatch.setattr(command, 'verify_database_runtime', Mock(return_value=PROOF))
    monkeypatch.setattr(command, 'require_database_transition_quiescence', Mock())
    artifact = tmp_path / 'artifact'
    artifact.write_bytes(b'fixture')
    rows = [('local:reports/local.txt', 7)]
    if failure != 'missing-s3':
        rows.append(('s3:reports/s3.txt', 8 if failure == 'size' else 7))
    if failure == 'bad-reference':
        rows.append(('local:/reports/bad.txt', 7))
    if failure == 'limit':
        rows *= 251
    monkeypatch.setattr(
        import_module('app.extensions.db'),
        'db',
        SimpleNamespace(
            session=SimpleNamespace(execute=Mock(return_value=SimpleNamespace(all=Mock(return_value=rows)))),
        ),
    )
    reader = Mock(return_value=artifact)
    monkeypatch.setattr(service, 'build_report_download_path', reader)
    with app.app_context():
        if failure is None:
            assert command.verify_database_retained_estate(REVISION) == PROOF
            assert reader.call_count == 2
        else:
            with pytest.raises(ValueError):
                command.verify_database_retained_estate(REVISION)
