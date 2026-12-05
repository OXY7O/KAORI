"""Isolated committed Report/Archive lifecycle fixture, never live deployment.

Executed by the existing disposable provider runner with --committed.
The fixture calls internal transition primitives only after draining its
synthetic workers. This is not an operator activation endpoint.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import text

from app.artifact_storage.database_cutover import candidate_digest, stage_candidate_target
from app.artifact_storage.local_reconciliation import commit_reconciled_local_pair, prepare_reconciled_local_pair
from app.artifact_storage.runtime_lock import (
    StorageJobDispatchDeferred,
    StorageRuntimeBusy,
    runtime_status_selection,
    storage_runtime_lock,
)
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.artifact_storage.transition_coordinator import (
    commit_prepared_selection,
    prepare_committed_rollback,
    prepare_committed_transition,
    recover_failed_committed_transition,
    recover_interrupted_committed_transition,
    renew_prepared_transition,
)
from app.artifact_storage.transition_intent import stage_transition_failure
from app.extensions.db import db
from app.models.archive import ArchiveArtifact
from app.models.cluster import Cluster
from app.models.inventory import ClusterInventory, NodeInventory
from app.models.job import JobExecution
from app.models.lifecycle import DataLifecyclePolicy
from app.models.report import Report
from app.models.storage_runtime import StorageRuntimeAuthority
from app.models.user import User
from app.platform_operations.data_lifecycle.retention.service import (
    get_archive_download_path,
    verify_archive_artifact,
)
from app.platform_operations.data_lifecycle.retention.tasks import run_domain_retention_task
from app.platform_operations.data_lifecycle.storage_candidate import save_candidate as save_archive_candidate
from app.platform_operations.jobs.dispatcher import JobDispatchOptions, enqueue_canonical_job
from app.reports.catalog import get_report_type_spec
from app.reports.domain_policy import get_report_domain_policy, stage_report_domain_policy
from app.reports.export.service import get_download_file_path
from app.reports.jobs.service import enqueue_report_generation
from app.reports.jobs.tasks import generate_report_job
from app.reports.storage.database_candidate import save_candidate as save_report_candidate
from app.reports.storage.jobs import enqueue_report_storage_candidate_verification, enqueue_report_storage_verification
from app.reports.storage.state import (
    get_shared_report_storage_status,
    get_storage_config_fingerprint,
    require_published_report_storage_status,
)
from scripts.devcontainer.report_database_fixture import (
    ROOT,
    clear_ambient_provider_environment,
    create_fixture_schema,
    mark,
    queued_candidate_job,
    require,
)
from scripts.devcontainer.report_database_fixture_worker import configure_celery, require_empty_broker, workers

_DOMAINS = ('report', 'archive')
_ENDPOINTS = {'report': 'https://fixture-s3:9000', 'archive': 'https://fixture-archive-s3:9000'}
_BUCKETS = {'report': 'fixture-reports', 'archive': 'fixture-archives'}
_PREFIXES = {'report': 'reports', 'archive': 'archives'}


def _credentials(inputs, domain):
    return (
        (inputs['access_key'], inputs['secret_key'])
        if domain == 'report'
        else (inputs['archive_access_key'], inputs['archive_secret_key'])
    )


def make_committed_app(inputs, *, legacy):
    for key in tuple(os.environ):
        if key.startswith(('REPORT_', 'ARCHIVE_', 'GENERATED_REPORT_')):
            os.environ.pop(key, None)
    app = Flask(__name__, instance_path=str(ROOT / 'committed-instance'))
    Path(app.instance_path).mkdir(exist_ok=True)
    app.config.update(
        SQLALCHEMY_DATABASE_URI='postgresql+psycopg2://fixture:' + inputs['db_password'] + '@fixture-db:5432/fixture',
        INTEGRATION_CREDENTIAL_KEY_SOURCE='env',
        INTEGRATION_CREDENTIAL_KEY=inputs['encryption_key'],
        REDIS_URL='redis://fixture-redis:6379/2',
    )
    if legacy:
        root = ROOT / 'committed-legacy'
        root.mkdir(exist_ok=True)
        for domain in _DOMAINS:
            key = domain.upper()
            values = {
                'STORAGE_BACKEND': 'local',
                'LOCAL_STORAGE_DIR': str(root),
                'S3_ENDPOINT_URL': _ENDPOINTS[domain],
                'S3_BUCKET': _BUCKETS[domain],
                'S3_REGION': 'us-east-1',
                'S3_PREFIX': _PREFIXES[domain],
                'S3_FORCE_PATH_STYLE': True,
                'S3_CA_BUNDLE': str(ROOT / 'ca.crt'),
            }
            for suffix, value in values.items():
                name = key + '_' + suffix
                app.config[name] = value
                os.environ[name] = 'true' if value is True else str(value)
    else:
        require(not any(key.startswith(('REPORT_', 'ARCHIVE_', 'GENERATED_REPORT_')) for key in app.config))
        require(not any(key.startswith(('REPORT_', 'ARCHIVE_', 'GENERATED_REPORT_')) for key in os.environ))
    db.init_app(app)
    return app


def _active(domain):
    selection = runtime_status_selection(domain)
    require(selection is not None and selection.source == 'committed')
    return selection


def _switch(domain, backend, revision, actor, *, repin_from_revision=None):
    before = _active(domain)
    prepared = prepare_committed_transition(
        domain,
        backend=backend,
        revision=revision,
        expected_epoch=before.epoch,
        actor_id=actor,
    )
    require(runtime_status_selection(domain).source == 'fenced')
    receipt = commit_prepared_selection(
        domain,
        transition_id=prepared['transition_id'],
        expected_epoch=prepared['epoch'],
        actor_id=actor,
        repin_from_revision=repin_from_revision,
    )
    after = _active(domain)
    require(after.backend == backend and after.revision == revision and after.epoch == receipt['epoch'])
    return receipt


def _rollback(domain, actor, *, backend='local', revision=None):
    before = _active(domain)
    prepared = prepare_committed_rollback(domain, expected_epoch=before.epoch, actor_id=actor)
    require(runtime_status_selection(domain).source == 'fenced')
    commit_prepared_selection(
        domain,
        transition_id=prepared['transition_id'],
        expected_epoch=prepared['epoch'],
        actor_id=actor,
    )
    after = _active(domain)
    require(after.backend == backend and after.revision == revision)


def _seed_inventory():
    """Persist bounded source evidence; no live Kubernetes provider access."""
    for table in (ClusterInventory.__table__, NodeInventory.__table__):
        table.create(db.engine, checkfirst=True)
    selected = Cluster(name='fixture-selected-cluster', environment='development')
    other = Cluster(name='fixture-other-cluster', environment='development')
    db.session.add_all([selected, other])
    db.session.flush()
    now = datetime.now(UTC)
    db.session.add_all(
        [
            ClusterInventory(cluster_id=selected.id, collected_at=now),
            ClusterInventory(cluster_id=other.id, collected_at=now),
            NodeInventory(
                cluster_id=selected.id,
                node_name='fixture-selected-node',
                status='Ready',
                role='Worker',
                cpu=4,
                memory='8Gi',
                collected_at=now,
            ),
            NodeInventory(
                cluster_id=selected.id,
                node_name='fixture-stale-node',
                status='Ready',
                collected_at=now - timedelta(days=1),
            ),
            NodeInventory(cluster_id=other.id, node_name='fixture-other-node', status='Ready', collected_at=now),
        ]
    )
    identity = selected.id
    db.session.commit()
    return identity


def _download_report(identity):
    ready, _, path = get_download_file_path(identity)
    require(ready and path is not None)
    return path.read_bytes()


def _publish_report(celery, backend, actor, cluster_id):
    """Dispatch the actual inventory CSV renderer through canonical Jobs."""
    spec = get_report_type_spec('node_inventory')
    report = Report(
        name='Committed fixture node inventory ' + uuid4().hex,
        report_type=spec.value,
        report_domain=spec.domain,
        source_kind=spec.source_kind,
        cluster_id=cluster_id,
        scope_asset_type=spec.scope_asset_type,
        scope_asset_id=cluster_id,
        scope_asset_label_snapshot='fixture-selected-cluster',
        period='snapshot',
        output_format='csv',
        status='requested',
        sections=list(spec.default_sections),
        generated_by_id=actor,
        generated_by_username_snapshot='fixture-operator',
    )
    db.session.add(report)
    db.session.commit()
    identity = report.id
    dispatch = enqueue_report_generation(report, requested_by_user_id=actor, trigger_type='manual')
    require(dispatch.created and dispatch.job is not None)
    job_id = dispatch.job.id
    result = celery.AsyncResult(dispatch.job.celery_task_id).get(timeout=90)
    require(result.get('status') == 'ready' and result.get('report_id') == identity)
    db.session.remove()
    report = db.session.get(Report, identity)
    job = db.session.get(JobExecution, job_id)
    require(job is not None and job.status == 'succeeded')
    require(report is not None and report.status == 'ready' and report.job_execution_id == job_id)
    require(report.file_path == result.get('file_path') and report.file_path.startswith(backend + ':'))
    require(report.storage_binding['backend'] == backend)
    payload = _download_report(identity)
    require(len(payload) == report.file_size_bytes)
    rows = list(csv.DictReader(payload.decode('utf-8-sig').splitlines()))
    require(len(rows) == 1 and rows[0]['record_type'] == 'inventory_asset')
    require(rows[0]['selected_cluster'] == 'fixture-selected-cluster')
    require('fixture-selected-node' in rows[0].values())
    require('fixture-stale-node' not in rows[0].values() and 'fixture-other-node' not in rows[0].values())
    # Deliberately backdate only this disposable generated record.
    db.session.execute(
        text('UPDATE reports SET updated_at = :age WHERE id = :identity'),
        {'age': datetime.now(UTC) - timedelta(days=10), 'identity': identity},
    )
    db.session.commit()
    return identity, hashlib.sha256(payload).hexdigest()


def _archive(celery, backend, actor):
    """Use the canonical maintenance worker and persisted JobExecution."""
    parameters = {
        'domain': 'generated_report',
        'mode': 'archive_only',
        'retention_days': 1,
        'archive_retention_days': 30,
    }
    job, created = enqueue_canonical_job(
        task=run_domain_retention_task,
        task_kwargs={
            'domain_name': 'generated_report',
            'cleanup': False,
            'trigger_type': 'manual',
            'requested_by_user_id': actor,
        },
        job_type='data_lifecycle',
        operation='archive_only',
        queue_name='maintenance',
        workload_class='maintenance',
        requested_by_user_id=actor,
        resource_group='data-lifecycle:generated_report',
        scope_type='data_domain',
        scope_key='generated_report',
        parameters=parameters,
        payload={'trigger_type': 'manual'},
        max_attempts=2,
        dispatch_options=JobDispatchOptions(require_registered_worker=True),
    )
    require(created and job.celery_task_id is not None)
    job_id = job.id
    result = celery.AsyncResult(job.celery_task_id).get(timeout=90)
    db.session.remove()
    job = db.session.get(JobExecution, job_id)
    require(job is not None and job.status == 'succeeded')
    require(result['status'] == 'ready' and result['storage_backend'] == backend)
    identity = result['archive_id']
    row = db.session.get(ArchiveArtifact, identity)
    require(row.storage_binding['backend'] == backend and row.metadata_json.get('supplemental_artifacts'))
    require(verify_archive_artifact(identity)['status'] == 'verified')
    _, path = get_archive_download_path(identity, kind='manifest')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    require(digest == row.manifest_checksum_sha256)
    return identity, digest


def consumer_probe(report_ids, archive_ids):
    selections = {domain: _active(domain) for domain in _DOMAINS}
    # Exercise the canonical Archive verification consumer, including data and
    # supplemental objects, instead of treating a manifest download as proof.
    verified_archives = [verify_archive_artifact(identity)['status'] == 'verified' for identity in archive_ids]
    return {
        'pid': os.getpid(),
        'selections': {
            domain: {'backend': selection.backend, 'revision': selection.revision, 'epoch': selection.epoch}
            for domain, selection in selections.items()
        },
        'verified_archives': verified_archives,
        'reports': [hashlib.sha256(_download_report(i)).hexdigest() for i in report_ids],
        'archives': [
            hashlib.sha256(get_archive_download_path(i, kind='manifest')[1].read_bytes()).hexdigest()
            for i in archive_ids
        ],
        'domain_env_absent': not any(k.startswith(('REPORT_', 'ARCHIVE_', 'GENERATED_REPORT_')) for k in os.environ),
    }


def _publish_and_verify_worker_convergence(app, inputs, actor, cluster_id, reports, archives, backend, *, publish=True):
    selections = {}
    for domain in _DOMAINS:
        selection = _active(domain)
        require(selection.backend == backend)
        selections[domain] = {'backend': backend, 'revision': selection.revision, 'epoch': selection.epoch}
    fingerprint = get_storage_config_fingerprint(backend)
    celery = configure_celery(app)
    with workers(celery, inputs, 'fixture-committed', '', ('maintenance', 'reports')) as processes:
        result = enqueue_report_storage_verification(requested_by_user_id=actor)
        require(result.created and result.job is not None)
        proof = celery.AsyncResult(result.job.celery_task_id).get(timeout=90)
        require(proof.get('verified') is True and proof.get('readback_verified') is True)
        require(proof.get('backend') == backend)
        readiness = get_shared_report_storage_status(backend)
        require(
            readiness is not None
            and readiness.get('readback_verified') is True
            and readiness.get('cleanup_confirmed') is True
        )
        require_published_report_storage_status(readiness, expected_fingerprint=fingerprint)
        if publish:
            reports.append(_publish_report(celery, backend, actor, cluster_id))
            archives.append(_archive(celery, backend, actor))
        db.session.remove()
        pids = set()
        for queue in ('maintenance', 'reports'):
            evidence = celery.send_task(
                'kaori.disposable.committed_storage_probe',
                args=[[i for i, _ in reports], [i for i, _ in archives]],
                queue=queue,
            ).get(timeout=90)
            require(evidence['domain_env_absent'] is True)
            require(evidence['selections'] == selections)
            require(evidence['reports'] == [digest for _, digest in reports])
            require(evidence['archives'] == [digest for _, digest in archives])
            require(evidence['verified_archives'] == [True] * len(archives))
            require(evidence['pid'] == processes[queue].pid and evidence['pid'] != os.getpid())
            pids.add(evidence['pid'])
        require(len(pids) == 2)
    db.session.remove()
    for domain in _DOMAINS:
        selection = _active(domain)
        require(
            {'backend': selection.backend, 'revision': selection.revision, 'epoch': selection.epoch}
            == selections[domain]
        )


def lock_probe(domain, exclusive):
    """Fixture-only cross-process lock attempt; never mutates storage authority."""
    try:
        with storage_runtime_lock(domain, exclusive=exclusive):
            outcome = 'admitted'
    except StorageRuntimeBusy:
        outcome = 'busy'
    except StorageRuntimeFenced:
        outcome = 'fenced'
    return {'pid': os.getpid(), 'outcome': outcome}


def _require_denied(action, reason='Storage transition requires the exact draining authority.'):
    try:
        action()
    except ValueError as exc:
        require(str(exc) == reason)
        return
    raise ValueError('Unexpected transition admission.')


def _qualify_fence_recovery(app, inputs, actor, revisions, reports, archives):
    """Prove real PostgreSQL contention and durable fences in the disposable estate."""
    before = {domain: _active(domain) for domain in _DOMAINS}
    celery = configure_celery(app)
    with workers(celery, inputs, 'fixture-committed', '', ('maintenance',)) as processes:
        for domain in _DOMAINS:
            with storage_runtime_lock(domain):
                result = celery.send_task(
                    'kaori.disposable.storage_lock_probe',
                    args=[domain, True],
                    queue='maintenance',
                ).get(timeout=30)
                require(result == {'pid': processes['maintenance'].pid, 'outcome': 'busy'})
                # A concurrent shared operation is permitted until the drain.
                result = celery.send_task(
                    'kaori.disposable.storage_lock_probe',
                    args=[domain, False],
                    queue='maintenance',
                ).get(timeout=30)
                require(result == {'pid': processes['maintenance'].pid, 'outcome': 'admitted'})
    db.session.remove()
    require(all(_active(domain) == before[domain] for domain in _DOMAINS))
    mark('CROSS_PROCESS_STORAGE_LOCK_CONTENTION')

    # A persisted queued job without a live worker is still an active estate.
    queued = queued_candidate_job(revisions['report'])
    for domain in _DOMAINS:
        _require_denied(
            lambda: prepare_committed_transition(
                domain,
                backend='s3',
                revision=revisions[domain],
                expected_epoch=before[domain].epoch,
                actor_id=actor,
            ),
            'Operation estate is not quiescent.',
        )
        require(_active(domain) == before[domain])
    db.session.delete(queued)
    db.session.commit()

    prepared = {}
    for domain in _DOMAINS:
        prepared[domain] = prepare_committed_transition(
            domain,
            backend='s3',
            revision=revisions[domain],
            expected_epoch=before[domain].epoch,
            actor_id=actor,
        )
        token, epoch = prepared[domain]['transition_id'], prepared[domain]['epoch']
        _require_denied(
            lambda: commit_prepared_selection(
                domain,
                transition_id=uuid4().hex,
                expected_epoch=epoch,
                actor_id=actor,
            )
        )
        _require_denied(
            lambda: commit_prepared_selection(
                domain,
                transition_id=token,
                expected_epoch=epoch - 1,
                actor_id=actor,
            )
        )
        require(runtime_status_selection(domain).source == 'fenced')
        # Fixture-only timestamp injection: expire the persisted proof without
        # changing its qualified target, estate or durable transition identity.
        with storage_runtime_lock(domain, exclusive=True):
            row = db.session.get(StorageRuntimeAuthority, domain, with_for_update=True, populate_existing=True)
            receipt = dict(row.target_readiness)
            row.target_readiness = {
                **receipt,
                'verified_at': (datetime.now(UTC) - timedelta(minutes=6)).isoformat(),
            }
            db.session.commit()
        _require_denied(
            lambda: commit_prepared_selection(
                domain,
                transition_id=token,
                expected_epoch=epoch,
                actor_id=actor,
            ),
            'Requested storage target proof is stale.',
        )
        renewed = renew_prepared_transition(domain, transition_id=token, expected_epoch=epoch, actor_id=actor)
        require(
            renewed['fingerprint'] == receipt['fingerprint']
            and renewed['estate_fingerprint'] == receipt['estate_fingerprint']
        )
        queued = queued_candidate_job(revisions['report'])
        _require_denied(
            lambda: commit_prepared_selection(
                domain,
                transition_id=token,
                expected_epoch=epoch,
                actor_id=actor,
            ),
            'Operation estate is not quiescent.',
        )
        require(runtime_status_selection(domain).source == 'fenced')
        db.session.delete(queued)
        db.session.commit()
    mark('STALE_STORAGE_PROOF_AND_ACTIVE_ESTATE_DENIED')
    # Inject an acknowledged failure into one disposable transition; the other
    # remains interrupted/draining. Neither path may select the requested S3.
    archive = prepared['archive']
    with storage_runtime_lock('archive', exclusive=True):
        stage_transition_failure(
            'archive',
            transition_id=archive['transition_id'],
            expected_epoch=archive['epoch'],
            actor_id=actor,
        )
        db.session.commit()
    db.session.remove()
    with workers(celery, inputs, 'fixture-committed', '', ('maintenance',)) as processes:
        for domain in _DOMAINS:
            result = celery.send_task(
                'kaori.disposable.storage_lock_probe',
                args=[domain, False],
                queue='maintenance',
            ).get(timeout=30)
            require(result == {'pid': processes['maintenance'].pid, 'outcome': 'fenced'})
    db.session.remove()
    mark('DURABLE_STORAGE_FENCE_DENIAL')
    # Canonical producers must deny before inspecting a worker, creating a
    # JobExecution, or publishing to the broker while both domains are fenced.
    count = db.session.scalar(text('SELECT count(*) FROM job_executions'))
    for job_type, task, operation, scope_key, queue in (
        ('report_generation', generate_report_job, 'generate_report_artifact', 'fixture', 'reports'),
        ('data_lifecycle', run_domain_retention_task, 'archive_only', 'generated_report', 'maintenance'),
        ('data_lifecycle', run_domain_retention_task, 'archive_only', 'operational_activity', 'maintenance'),
    ):
        try:
            enqueue_canonical_job(
                task=task,
                task_kwargs={},
                job_type=job_type,
                operation=operation,
                queue_name=queue,
                workload_class='standard',
                requested_by_user_id=actor,
                resource_group='fixture-fenced-producer',
                scope_type='fixture',
                scope_key=scope_key,
                parameters={'fixture': True},
                dispatch_options=JobDispatchOptions(require_registered_worker=True),
            )
        except StorageJobDispatchDeferred:
            db.session.rollback()
        else:
            raise ValueError('Fenced canonical producer unexpectedly dispatched.')
        require(db.session.scalar(text('SELECT count(*) FROM job_executions')) == count)
    require_empty_broker()
    db.session.remove()
    mark('FENCED_CANONICAL_PRODUCERS_DENIED')

    report = prepared['report']
    recover_interrupted_committed_transition(
        'report',
        transition_id=report['transition_id'],
        expected_epoch=report['epoch'],
        actor_id=actor,
    )
    recover_failed_committed_transition(
        'archive',
        transition_id=archive['transition_id'],
        expected_epoch=archive['epoch'] + 1,
        actor_id=actor,
    )
    for domain in _DOMAINS:
        after = _active(domain)
        require(
            after.backend == before[domain].backend
            and after.revision == before[domain].revision
            and after.target_digest == before[domain].target_digest
            and after.epoch > before[domain].epoch
        )
        _require_denied(
            lambda: commit_prepared_selection(
                domain,
                transition_id=prepared[domain]['transition_id'],
                expected_epoch=prepared[domain]['epoch'],
                actor_id=actor,
            )
        )
    evidence = consumer_probe([i for i, _ in reports], [i for i, _ in archives])
    require(evidence['reports'] == [digest for _, digest in reports])
    require(evidence['archives'] == [digest for _, digest in archives])
    require(evidence['verified_archives'] == [True] * len(archives))
    # The pre-fence Report readiness must not authorize the recovered epoch.
    require(get_shared_report_storage_status('local') is None)
    mark('COMMITTED_FENCE_RECOVERY')


def _stage_and_verify_candidates(app, inputs, actor, *, previous):
    revisions = {}
    from app.platform_operations.data_lifecycle.retention.tasks import verify_archive_storage_candidate_task

    for domain in _DOMAINS:
        access, secret = (
            _credentials(inputs, domain)
            if previous is None
            else (inputs[domain + '_rotated_access_key'], inputs[domain + '_rotated_secret_key'])
        )
        save = save_report_candidate if domain == 'report' else save_archive_candidate
        revisions[domain] = save(
            {
                'revision': '' if previous is None else previous[domain],
                'endpoint_url': _ENDPOINTS[domain],
                'bucket': _BUCKETS[domain],
                'region': 'us-east-1',
                'prefix': _PREFIXES[domain],
                'force_path_style': 'true',
                'access_key_id': access,
                'secret_access_key': secret,
            }
        )
        db.session.flush()
        stage_candidate_target(domain, revisions[domain])
        db.session.commit()
    celery = configure_celery(app)
    mode = 'fixture-legacy' if previous is None else 'fixture-committed'
    with workers(celery, inputs, mode, '', ('maintenance',)):
        report_job = enqueue_report_storage_candidate_verification(
            revision=revisions['report'],
            requested_by_user_id=actor,
        )
        require(report_job.created and report_job.job is not None)
        report_result = celery.AsyncResult(report_job.job.celery_task_id).get(timeout=90)
        require(report_result.get('readback_verified') is True)
        parameters = {'revision': revisions['archive']}
        archive_job, created = enqueue_canonical_job(
            task=verify_archive_storage_candidate_task,
            task_kwargs=parameters,
            job_type='data_lifecycle',
            operation='verify_storage_candidate',
            queue_name='maintenance',
            workload_class='maintenance',
            requested_by_user_id=actor,
            resource_group='archive-storage:s3-candidate',
            scope_type='archive_storage_candidate',
            scope_key='s3',
            parameters=parameters,
            payload=parameters,
            max_attempts=1,
            dispatch_options=JobDispatchOptions(require_registered_worker=True),
        )
        require(
            created and celery.AsyncResult(archive_job.celery_task_id).get(timeout=90).get('synthetic_only') is True
        )
    db.session.remove()
    return revisions


def _qualify_rotation(app, inputs, actor, cluster_id, revisions, reports, archives):
    for domain in _DOMAINS:
        _switch(domain, 's3', revisions[domain], actor)
    rotated = _stage_and_verify_candidates(app, inputs, actor, previous=revisions)
    require(all(rotated[d] != revisions[d] for d in _DOMAINS))
    for domain in _DOMAINS:
        peer = 'archive' if domain == 'report' else 'report'
        peer_before = _active(peer)
        _switch(domain, 's3', rotated[domain], actor, repin_from_revision=revisions[domain])
        require(_active(peer) == peer_before)
        model = Report if domain == 'report' else ArchiveArtifact
        identities = reports if domain == 'report' else archives
        for identity, _ in identities:
            row = db.session.get(model, identity, populate_existing=True)
            if row.storage_binding['backend'] == 's3':
                require(row.storage_binding['revision'] == rotated[domain])
    _publish_and_verify_worker_convergence(app, inputs, actor, cluster_id, reports, archives, 's3')
    mark('INDEPENDENT_CREDENTIAL_ROTATION_AND_REPIN')
    for domain in _DOMAINS:
        _rollback(domain, actor, backend='s3', revision=revisions[domain])
    _publish_and_verify_worker_convergence(
        app,
        inputs,
        actor,
        cluster_id,
        reports,
        archives,
        's3',
        publish=False,
    )
    # Rollback reselects the previous writer without silently repinning retained readers.
    for domain, model, identities in (('report', Report, reports), ('archive', ArchiveArtifact, archives)):
        for identity, _ in identities:
            row = db.session.get(model, identity, populate_existing=True)
            if row.storage_binding['backend'] == 's3':
                require(row.storage_binding['revision'] == rotated[domain])
        _switch(domain, 'local', None, actor)
    _publish_and_verify_worker_convergence(
        app,
        inputs,
        actor,
        cluster_id,
        reports,
        archives,
        'local',
        publish=False,
    )
    mark('ROTATED_CREDENTIAL_ROLLBACK')


def main():
    stage = 'FIXTURE_INPUT'
    try:
        inputs = json.load(sys.stdin)
        require(
            set(inputs)
            == {
                'db_password',
                'recovery_password',
                'access_key',
                'secret_key',
                'archive_access_key',
                'archive_secret_key',
                'report_rotated_access_key',
                'report_rotated_secret_key',
                'archive_rotated_access_key',
                'archive_rotated_secret_key',
            }
        )
        require(all(isinstance(v, str) and v.isalnum() and 16 <= len(v) <= 64 for v in inputs.values()))
        require(len(set(inputs.values())) == len(inputs))
        os.umask(0o077)
        clear_ambient_provider_environment()
        inputs['encryption_key'] = Fernet.generate_key().decode('ascii')
        stage = 'INDEPENDENT_CANDIDATE_PROOF'
        for domain in _DOMAINS:
            access, secret = _credentials(inputs, domain)
            client = boto3.client(
                's3',
                endpoint_url=_ENDPOINTS[domain],
                region_name='us-east-1',
                aws_access_key_id=access,
                aws_secret_access_key=secret,
                verify=str(ROOT / 'ca.crt'),
                config=Config(
                    s3={'addressing_style': 'path'},
                    connect_timeout=2,
                    read_timeout=3,
                    retries={'total_max_attempts': 1},
                ),
            )
            try:
                client.create_bucket(Bucket=_BUCKETS[domain])
            finally:
                client.close()
        with make_committed_app(inputs, legacy=True).app_context() as ctx:
            create_fixture_schema()
            actor = db.session.execute(
                User.__table__.insert()
                .values(
                    username='fixture-operator',
                    email='fixture@example.invalid',
                )
                .returning(User.id)
            ).scalar_one()
            db.session.commit()
            cluster_id = _seed_inventory()
            revisions = _stage_and_verify_candidates(ctx.app, inputs, actor, previous=None)
            db.session.remove()
            require(
                candidate_digest('report', revisions['report']) != candidate_digest('archive', revisions['archive'])
            )
            mark(stage)
            stage = 'PAIRED_LOCAL_AUTHORITY'
            prepared = prepare_reconciled_local_pair(
                expected_epochs={'report': 0, 'archive': 0},
                retained_revisions={'report': None, 'archive': None},
                actor_id=actor,
            )
            commit_reconciled_local_pair(tokens=prepared['transition_ids'], epochs=prepared['epochs'], actor_id=actor)
            require(all(_active(domain).backend == 'local' for domain in _DOMAINS))
            db.session.add(
                DataLifecyclePolicy(
                    domain='generated_report',
                    enabled=True,
                    hot_retention_days=1,
                    archive_retention_days=30,
                    batch_size=100,
                    operation_mode='archive_only',
                    schedule_enabled=False,
                )
            )
            stage_report_domain_policy(
                expected_revision=0, schedule_timezone='Asia/Jakarta', pdf_classification='Internal'
            )
            db.session.commit()
            mark(stage)
        reports, archives = [], []
        with make_committed_app(inputs, legacy=False).app_context() as ctx:
            stage = 'LOCAL_REPORT_ARCHIVE_READBACK'
            _publish_and_verify_worker_convergence(ctx.app, inputs, actor, cluster_id, reports, archives, 'local')
            mark(stage)
            mark('ENV_FREE_LOCAL_WORKER_CONVERGENCE')
            stage = 'STORAGE_FENCE_RECOVERY_MATRIX'
            _qualify_fence_recovery(ctx.app, inputs, actor, revisions, reports, archives)
            stage = 'COMMITTED_S3_REPORT_ARCHIVE_READBACK'
            for domain in _DOMAINS:
                _switch(domain, 's3', revisions[domain], actor)
            _publish_and_verify_worker_convergence(ctx.app, inputs, actor, cluster_id, reports, archives, 's3')
            mark(stage)
            mark('ENV_FREE_S3_WORKER_CONVERGENCE')
            stage = 'RETAINED_LOCAL_READBACK'
            expected_reports = [digest for _, digest in reports]
            expected_archives = [digest for _, digest in archives]
            evidence = consumer_probe([i for i, _ in reports], [i for i, _ in archives])
            require(evidence['reports'] == expected_reports and evidence['archives'] == expected_archives)
            mark(stage)
            stage = 'COMMITTED_ROLLBACK'
            for domain in _DOMAINS:
                _rollback(domain, actor)
            _publish_and_verify_worker_convergence(ctx.app, inputs, actor, cluster_id, reports, archives, 'local')
            mark(stage)
            mark('ENV_FREE_WORKER_CONVERGENCE')
            mark('CANONICAL_REPORT_GENERATION_DOWNLOAD')
            stage = 'CREDENTIAL_ROTATION_AND_ROLLBACK'
            _qualify_rotation(ctx.app, inputs, actor, cluster_id, revisions, reports, archives)
            stage = 'COMMITTED_DOMAIN_POLICY'
            policy = get_report_domain_policy()
            require(
                policy['source'] == 'committed'
                and policy['schedule_timezone'] == 'Asia/Jakarta'
                and policy['pdf_classification'] == 'Internal'
            )
            mark(stage)
        mark('COMMITTED_STORAGE_FIXTURE')
    except Exception:
        print('COMMITTED_STORAGE_FIXTURE=FAIL stage=' + stage, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
