"""Run only in the isolated Report database qualification container (#5788)."""

from __future__ import annotations

import json
import os
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import text

from app.artifact_storage.database_cutover import candidate_digest, latest_candidate, stage_candidate_target
from app.commands.report_credentials import report_credentials_store, verify_database_initial, verify_database_runtime
from app.extensions.db import db
from app.models.archive import ArchiveArtifact, ArchiveStorageCandidate
from app.models.audit import AuditEvent
from app.models.job import JobExecution, JobExecutionSubscriber
from app.models.lifecycle import DataLifecyclePolicy
from app.models.notification import Notification
from app.models.report import Report, ReportDomainPolicy, ReportStorageCandidate
from app.models.storage_runtime import StorageLocalProfile, StorageRuntimeAuthority
from app.models.user import User
from app.platform_operations.jobs.service import mark_job_canceled
from app.reports.storage.database_candidate import save_candidate
from app.reports.storage.service import (
    build_report_download_path,
    get_report_storage_backend_for_uri,
    save_report_file,
)

ROOT = Path('/tmp/kaori-report-fixture')
ENDPOINT = 'https://fixture-s3:9000'
BUCKET = 'fixture-reports'
PREFIX = 'reports'


def require(condition: bool) -> None:
    if not condition:
        raise ValueError('Fixture contract failed')


def mark(name: str) -> None:
    print(name + '=PASS', flush=True)


def make_app(inputs: dict[str, str], backend: str, revision: str = '', *, recovered: bool = False) -> Flask:
    app = Flask(__name__)
    source = 'database' if revision else 'env'
    # Synthetic process declarations only; no inherited deployment config.
    for key in (
        'AWS_CA_BUNDLE',
        'REPORT_S3_ACCESS_KEY_ID',
        'REPORT_S3_SECRET_ACCESS_KEY',
        'ARCHIVE_S3_ACCESS_KEY_ID',
        'ARCHIVE_S3_SECRET_ACCESS_KEY',
        'ARCHIVE_S3_DATABASE_REVISION',
        'ARCHIVE_S3_CREDENTIAL_SOURCE',
    ):
        os.environ.pop(key, None)
    os.environ['REPORT_S3_CREDENTIAL_SOURCE'] = source
    os.environ['REPORT_S3_DATABASE_REVISION'] = revision
    database_host = 'fixture-recovery-db' if recovered else 'fixture-db'
    password = inputs['recovery_password' if recovered else 'db_password']
    local_root = ROOT / 'recovered' / 'local' if recovered else ROOT / 'local'
    app.config.update(
        SQLALCHEMY_DATABASE_URI=('postgresql+psycopg2://fixture:' + password + '@' + database_host + ':5432/fixture'),
        INTEGRATION_CREDENTIAL_KEY_SOURCE='env',
        INTEGRATION_CREDENTIAL_KEY=inputs['encryption_key'],
        REPORT_STORAGE_BACKEND=backend,
        REPORT_S3_CREDENTIAL_SOURCE=source,
        REPORT_S3_DATABASE_REVISION=revision,
        REPORT_S3_ENDPOINT_URL=ENDPOINT,
        REPORT_S3_BUCKET=BUCKET,
        REPORT_S3_REGION='us-east-1',
        REPORT_S3_PREFIX=PREFIX,
        REPORT_S3_FORCE_PATH_STYLE=True,
        REPORT_S3_CA_BUNDLE=str(ROOT / 'ca.crt'),
        REPORT_LOCAL_STORAGE_DIR=str(local_root),
        REPORT_DOWNLOAD_CACHE_DIR=str(ROOT / ('recovered-cache' if recovered else 'cache')),
        ARCHIVE_STORAGE_BACKEND='local',
        ARCHIVE_S3_BUCKET='',
        REDIS_URL='redis://fixture-redis:6379/2',
        REPORT_STORAGE_HEALTH_STATE_TTL_SECONDS=1200,
    )
    db.init_app(app)
    app.cli.add_command(report_credentials_store)
    return app


def create_fixture_schema() -> None:
    """Create only required mapped tables and their FK dependencies in the fresh DB."""
    tables = set()
    pending = [
        ReportStorageCandidate.__table__,
        JobExecution.__table__,
        Report.__table__,
        AuditEvent.__table__,
        JobExecutionSubscriber.__table__,
        Notification.__table__,
        ArchiveArtifact.__table__,
        ArchiveStorageCandidate.__table__,
        DataLifecyclePolicy.__table__,
        ReportDomainPolicy.__table__,
        StorageRuntimeAuthority.__table__,
        StorageLocalProfile.__table__,
    ]
    while pending:
        table = pending.pop()
        if table in tables:
            continue
        tables.add(table)
        pending.extend(foreign_key.column.table for foreign_key in table.foreign_keys)
    db.metadata.create_all(bind=db.engine, tables=list(tables))
    for domain in ('report', 'archive'):
        db.session.add(
            StorageRuntimeAuthority(
                domain=domain, active_source='legacy', phase='idle', epoch=0, updated_at=datetime.now(UTC)
            )
        )
    db.session.commit()


def queued_candidate_job(revision: str) -> JobExecution:
    """Synthetic dispatch record; the actual task owns lifecycle and proof."""
    task_id = uuid4().hex
    job = JobExecution(
        job_type='report_storage',
        operation='verify_backend',
        queue_name='maintenance',
        status='queued',
        scope_type='report_storage_backend',
        scope_key='s3-candidate',
        resource_group='report-storage:s3-candidate',
        deduplication_key=task_id,
        active_deduplication_key=task_id,
        parameter_fingerprint=revision,
        celery_task_id=task_id,
        payload_json={
            'backend': 's3-candidate',
            'config_fingerprint': revision,
            'verification_mode': 'write_confirm_delete',
            'trigger_type': 'manual',
        },
    )
    db.session.add(job)
    db.session.commit()
    return job


def require_initial_denial(revision: str, reason: str) -> None:
    try:
        verify_database_initial(revision)
    except ValueError as exc:
        require(str(exc) == reason)
    else:
        raise ValueError('Initial activation unexpectedly qualified')


def clear_ambient_provider_environment() -> None:
    for key in tuple(os.environ):
        if key.startswith('AWS_') or key.lower() in {
            'http_proxy',
            'https_proxy',
            'all_proxy',
            'no_proxy',
            'boto_config',
        }:
            os.environ.pop(key, None)


def main() -> None:
    stage = 'FIXTURE_INPUT'
    try:
        inputs = json.load(sys.stdin)
        require(set(inputs) == {'db_password', 'recovery_password', 'access_key', 'secret_key'})
        require(inputs['db_password'] != inputs['recovery_password'])
        os.umask(0o077)
        require(all(isinstance(v, str) and v.isalnum() and 16 <= len(v) <= 64 for v in inputs.values()))
        inputs['encryption_key'] = Fernet.generate_key().decode('ascii')
        clear_ambient_provider_environment()
        require((ROOT / 'ca.crt').is_file())
        stage = 'REAL_PROVIDER_SETUP'
        client = boto3.client(
            's3',
            endpoint_url=ENDPOINT,
            region_name='us-east-1',
            aws_access_key_id=inputs['access_key'],
            aws_secret_access_key=inputs['secret_key'],
            verify=str(ROOT / 'ca.crt'),
            config=Config(
                s3={'addressing_style': 'path'}, connect_timeout=2, read_timeout=3, retries={'total_max_attempts': 1}
            ),
        )
        client.create_bucket(Bucket=BUCKET)
        app = make_app(inputs, 'local')
        local_payload = b'KAORI Local before ' + uuid4().hex.encode()
        s3_payload = b'KAORI S3 active ' + uuid4().hex.encode()
        rollback_payload = b'KAORI Local after ' + uuid4().hex.encode()
        source = ROOT / 'source.txt'
        source.write_bytes(local_payload)
        stage = 'ENCRYPTED_POSTGRESQL'
        with app.app_context():
            # Only required tables in the fresh isolated database, never a live migration.
            create_fixture_schema()
            revision = save_candidate(
                {
                    'revision': '',
                    'endpoint_url': ENDPOINT,
                    'bucket': BUCKET,
                    'region': 'us-east-1',
                    'prefix': PREFIX,
                    'force_path_style': 'true',
                    'access_key_id': inputs['access_key'],
                    'secret_access_key': inputs['secret_key'],
                }
            )
            db.session.flush()
            stage_candidate_target('report', revision)
            db.session.commit()
            raw = db.session.execute(
                text('SELECT access_key_id, secret_access_key FROM report_storage_candidates')
            ).one()
            require(all(isinstance(v, str) and v.startswith('enc:v1:') for v in raw))
            require(inputs['access_key'] not in raw[0] and inputs['secret_key'] not in raw[1])
            mark(stage)
            stage = 'LOCAL_ARTIFACT'
            local_uri = save_report_file(source, 'local-first.txt', content_type='text/plain').uri
            require(local_uri.startswith('local:'))
            require(build_report_download_path(local_uri).read_bytes() == local_payload)
            mark(stage)
            report = Report(
                name='Synthetic Local report',
                report_type='fixture',
                output_format='txt',
                status='ready',
                file_path=local_uri,
                file_size_bytes=len(local_payload),
            )
            db.session.add(report)
            db.session.commit()
            report_id = report.id
            stage = 'CANONICAL_CANDIDATE_TASK'
            from scripts.devcontainer.report_database_fixture_worker import configure_celery, workers

            celery = configure_celery(app)
            from app.reports.storage.jobs import enqueue_report_storage_candidate_verification

            user_id = db.session.execute(
                User.__table__.insert()
                .values(
                    username='fixture-operator',
                    email='fixture@example.invalid',
                )
                .returning(User.id)
            ).scalar_one()
            db.session.commit()
            row = latest_candidate(ReportStorageCandidate)
            require(row is not None and row.verified_target_digest is None)
            with workers(celery, inputs, 'local', '', ('maintenance',)):
                dispatched = enqueue_report_storage_candidate_verification(
                    revision=revision,
                    requested_by_user_id=user_id,
                )
                require(dispatched.created and dispatched.job is not None)
                job_id, task_id = dispatched.job.id, dispatched.job.celery_task_id
                require(task_id is not None)
                result = celery.AsyncResult(task_id).get(timeout=90)
                require(result.get('readback_verified') is True)
            db.session.remove()
            mark(stage)
            mark('ACTUAL_BROKER_DISPATCH')
            stage = 'CANONICAL_COMMITTED_PROOF'
            proof = candidate_digest('report', revision)
            row = latest_candidate(ReportStorageCandidate)
            job = db.session.get(JobExecution, job_id)
            require(row is not None and row.revision == revision and row.verified_target_digest == proof)
            require(
                job is not None
                and job.status == 'succeeded'
                and job.completed_at is not None
                and job.active_deduplication_key is None
                and job.celery_task_id == task_id
                and job.result_type == 'report_storage_verification'
                and job.result_reference == revision
            )
            evidence = {
                'verified': True,
                'candidate_revision': revision,
                'backend': 's3-candidate',
                'readback_verified': True,
            }
            require(
                job.result_summary_json == evidence
                and (job.payload_json or {}).get('verification_evidence') == evidence
            )
            require(not client.list_objects_v2(Bucket=BUCKET).get('Contents'))
            mark(stage)
            mark('REAL_S3_CANDIDATE_READBACK')
            stage = 'INITIAL_ACTIVATION_PREFLIGHT'
            require(verify_database_initial(revision) == proof)
            mark(stage)
            stage = 'ACTIVE_JOB_PREFLIGHT_DENIED'
            blocker = queued_candidate_job(revision)
            require_initial_denial(revision, 'Operation estate is not quiescent.')
            canceled = mark_job_canceled(blocker.celery_task_id, message='Fixture preflight negative control')
            require(canceled is not None and canceled.status == 'canceled')
            require(verify_database_initial(revision) == proof)
            mark(stage)
        stage = 'S3_WRITE_AND_LOCAL_READ'
        with make_app(inputs, 's3', revision).app_context():
            require(verify_database_runtime(revision) == proof)
            source.write_bytes(s3_payload)
            s3_uri = save_report_file(source, 's3-first.txt', content_type='text/plain').uri
            require(s3_uri.startswith('s3:'))
            require(build_report_download_path(local_uri).read_bytes() == local_payload)
            require(build_report_download_path(s3_uri).read_bytes() == s3_payload)
            historical = Report(
                name='Synthetic S3 report',
                report_type='fixture',
                output_format='txt',
                status='ready',
                file_path=s3_uri,
                file_size_bytes=len(s3_payload),
            )
            db.session.add(historical)
            db.session.commit()
            mark(stage)
        stage = 'S3_CONSUMER_CONVERGENCE'
        from scripts.devcontainer.report_database_fixture_worker import verify_consumers

        with make_app(inputs, 's3', revision).app_context() as ctx:
            verify_consumers(ctx.app, inputs, 's3', revision, proof, [local_uri, s3_uri], [local_payload, s3_payload])
            mark(stage)
        stage = 'S3_STRICT_READINESS'
        from scripts.devcontainer.report_database_fixture_worker import verify_transition_readiness

        with make_app(inputs, 's3', revision).app_context() as ctx:
            forward_readiness = verify_transition_readiness(ctx.app, inputs, 's3', revision, proof)
            mark(stage)
        stage = 'HISTORICAL_S3_PREFLIGHT_DENIED'
        with make_app(inputs, 'local').app_context():
            require_initial_denial(revision, 'Historical storage estate requires review.')
            require(db.session.get(Report, report_id).file_path == local_uri)
            mark(stage)
        stage = 'LOCAL_WRITE_RETAINED_S3_READ'
        with make_app(inputs, 'local', revision).app_context():
            require(verify_database_runtime(revision, retained_reader=True) == proof)
            source.write_bytes(rollback_payload)
            rollback_uri = save_report_file(source, 'local-after.txt', content_type='text/plain').uri
            require(rollback_uri.startswith('local:'))
            for uri, expected in ((local_uri, local_payload), (s3_uri, s3_payload), (rollback_uri, rollback_payload)):
                require(build_report_download_path(uri).read_bytes() == expected)
            db.session.add(
                Report(
                    name='Synthetic rollback report',
                    report_type='fixture',
                    output_format='txt',
                    status='ready',
                    file_path=rollback_uri,
                    file_size_bytes=len(rollback_payload),
                )
            )
            db.session.commit()
            mark(stage)
        stage = 'RETAINED_READER_CONSUMER_CONVERGENCE'
        with make_app(inputs, 'local', revision).app_context() as ctx:
            verify_consumers(
                ctx.app,
                inputs,
                'local',
                revision,
                proof,
                [local_uri, s3_uri, rollback_uri],
                [local_payload, s3_payload, rollback_payload],
            )
            mark(stage)
        stage = 'RETAINED_READER_STRICT_READINESS'
        with make_app(inputs, 'local', revision).app_context() as ctx:
            verify_transition_readiness(ctx.app, inputs, 'local', revision, proof)
            mark(stage)
        stage = 'S3_RECURRENT_PROFILE_READINESS'
        with make_app(inputs, 's3', revision).app_context() as ctx:
            verify_transition_readiness(ctx.app, inputs, 's3', revision, proof, previous=forward_readiness)
            mark(stage)
        stage = 'WRONG_REVISION_DENIED'
        wrong = uuid4().hex
        with make_app(inputs, 'local', wrong).app_context():
            try:
                get_report_storage_backend_for_uri(s3_uri)
            except RuntimeError as exc:
                require(str(exc) == 'Database storage credential source is unavailable or unqualified.')
            else:
                raise ValueError('Wrong revision unexpectedly resolved')
            mark(stage)
        stage = 'WRONG_KEYRING_DENIED'
        wrong_inputs = {**inputs, 'encryption_key': Fernet.generate_key().decode('ascii')}
        with make_app(wrong_inputs, 'local', revision).app_context():
            try:
                get_report_storage_backend_for_uri(s3_uri)
            except RuntimeError as exc:
                require(str(exc) == 'Database storage credential source is unavailable or unqualified.')
            else:
                raise ValueError('Wrong keyring unexpectedly resolved')
            require(build_report_download_path(local_uri).read_bytes() == local_payload)
            mark(stage)
        stage = 'RECOVERY_LOCAL_CHECKPOINT'
        # Only synthetic fixture state. No source database password or raw
        # material is printed; both files live inside the disposable tmpfs.
        from scripts.devcontainer.report_database_fixture_worker import require_empty_broker

        require_empty_broker()
        with tarfile.open(ROOT / 'local-checkpoint.tar.gz', 'x:gz') as archive:
            archive.add(ROOT / 'local', arcname='local')
        with (ROOT / 'recovery-handoff.json').open('x', encoding='utf-8') as handoff:
            json.dump(
                {
                    'inputs': inputs,
                    'revision': revision,
                    'proof': proof,
                    'artifacts': [
                        [uri, payload.hex()]
                        for uri, payload in (
                            (local_uri, local_payload),
                            (s3_uri, s3_payload),
                            (rollback_uri, rollback_payload),
                        )
                    ],
                },
                handoff,
            )
        mark(stage)
    except Exception:
        print('REPORT_DATABASE_ADAPTER_QUALIFICATION=FAIL stage=' + stage, flush=True)
        raise SystemExit(1) from None


def recover() -> None:
    """Fresh process, independent restored PostgreSQL and Local root."""
    stage = 'RECOVERY_RETAINED_READER'
    try:
        os.umask(0o077)
        clear_ambient_provider_environment()
        handoff = json.loads((ROOT / 'recovery-handoff.json').read_text(encoding='utf-8'))
        inputs, revision, proof = handoff['inputs'], handoff['revision'], handoff['proof']
        artifacts = [(uri, bytes.fromhex(payload)) for uri, payload in handoff['artifacts']]
        target = ROOT / 'recovered'
        target.mkdir(exist_ok=False)
        with tarfile.open(ROOT / 'local-checkpoint.tar.gz', 'r:gz') as archive:
            archive.extractall(target, filter='data')
        source = target / 'new-report.txt'
        payload = b'KAORI recovered Local write ' + uuid4().hex.encode()
        source.write_bytes(payload)
        with make_app(inputs, 'local', revision, recovered=True).app_context():
            require(verify_database_runtime(revision, retained_reader=True) == proof)
            row = latest_candidate(ReportStorageCandidate)
            require(row is not None and row.revision == revision and row.verified_target_digest == proof)
            references = {report.file_path for report in db.session.query(Report).all()}
            require(references == {uri for uri, _ in artifacts})
            for uri, expected in artifacts:
                require(build_report_download_path(uri).read_bytes() == expected)
            new_uri = save_report_file(source, 'recovered-new.txt', content_type='text/plain').uri
            require(new_uri.startswith('local:'))
            require(build_report_download_path(new_uri).read_bytes() == payload)
            mark(stage)
        stage = 'RECOVERY_WRONG_KEYRING_DENIED'
        wrong_inputs = {**inputs, 'encryption_key': Fernet.generate_key().decode('ascii')}
        s3_uri = next(uri for uri, _ in artifacts if uri.startswith('s3:'))
        with make_app(wrong_inputs, 'local', revision, recovered=True).app_context():
            try:
                get_report_storage_backend_for_uri(s3_uri)
            except RuntimeError as exc:
                require(str(exc) == 'Database storage credential source is unavailable or unqualified.')
            else:
                raise ValueError('Recovered credential accepted wrong keyring')
            for uri, expected in artifacts:
                if uri.startswith('local:'):
                    require(build_report_download_path(uri).read_bytes() == expected)
            mark(stage)
        stage = 'ARTIFACT_CLEANUP'
        client = boto3.client(
            's3',
            endpoint_url=ENDPOINT,
            region_name='us-east-1',
            aws_access_key_id=inputs['access_key'],
            aws_secret_access_key=inputs['secret_key'],
            verify=str(ROOT / 'ca.crt'),
            config=Config(
                s3={'addressing_style': 'path'}, connect_timeout=2, read_timeout=3, retries={'total_max_attempts': 1}
            ),
        )
        with make_app(inputs, 'local', revision, recovered=True).app_context():
            from app.reports.storage.service import parse_report_storage_uri

            for uri in [*(uri for uri, _ in artifacts), new_uri]:
                _, key = parse_report_storage_uri(uri)
                backend = get_report_storage_backend_for_uri(uri)
                backend.delete(key)
                require(not backend.exists(key))
            require(not client.list_objects_v2(Bucket=BUCKET).get('Contents'))
            client.delete_bucket(Bucket=BUCKET)
            mark(stage)
        mark('REPORT_DATABASE_ADAPTER_QUALIFICATION')
    except Exception:
        print('REPORT_DATABASE_ADAPTER_QUALIFICATION=FAIL stage=' + stage, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    if sys.argv[1:] == ['--recover']:
        recover()
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit('Unsupported fixture phase')
