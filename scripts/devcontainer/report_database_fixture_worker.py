"""Fixture-only real broker and isolated consumer process helpers (#5795)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager

from redis import Redis

from app.artifact_storage.runtime_lock import storage_job_dispatch_guard
from app.bootstrap.storage_operations import register_storage_operations
from app.commands.report_credentials import verify_database_runtime
from app.extensions.celery import init_celery
from app.platform_operations.jobs.constants import STORAGE_DISPATCH_GUARD_EXTENSION
from app.reports.storage.service import build_report_download_path, get_configured_storage_backend_name

BROKER = 'redis://fixture-redis:6379/1'
RESULTS = 'redis://fixture-redis:6379/3'
PROBE = 'kaori.disposable.report_consumer_probe'


def configure_celery(app):
    # These fixtures build minimal Flask apps without the production bootstrap.
    app.extensions[STORAGE_DISPATCH_GUARD_EXTENSION] = storage_job_dispatch_guard
    register_storage_operations(app)
    app.config['CELERY'] = {
        'broker_url': BROKER,
        'result_backend': RESULTS,
        'task_always_eager': False,
        'task_serializer': 'json',
        'result_serializer': 'json',
        'accept_content': ['json'],
        'worker_prefetch_multiplier': 1,
        'imports': (
            'app.reports.storage.tasks',
            'app.reports.jobs.tasks',
            'app.platform_operations.data_lifecycle.retention.tasks',
        ),
    }
    celery = init_celery(app)
    celery.set_current()
    return celery


def probe(revision, uris):
    """Read-only fixture task; not registered by the deployed application."""
    backend = get_configured_storage_backend_name()
    return {
        'pid': os.getpid(),
        'backend': backend,
        'proof': verify_database_runtime(revision, retained_reader=backend == 'local'),
        'hashes': [hashlib.sha256(build_report_download_path(uri).read_bytes()).hexdigest() for uri in uris],
    }


def main():
    from scripts.devcontainer.report_database_fixture import make_app

    spec = json.load(sys.stdin)
    if spec['backend'] in {'fixture-legacy', 'fixture-committed'}:
        from scripts.devcontainer.committed_storage_fixture import make_committed_app

        app = make_committed_app(spec['inputs'], legacy=spec['backend'] == 'fixture-legacy')
    else:
        app = make_app(spec['inputs'], spec['backend'], spec['revision'])
    celery = configure_celery(app)
    celery.task(name=PROBE)(probe)
    if spec['backend'] == 'fixture-committed':
        from scripts.devcontainer.committed_storage_fixture import consumer_probe, lock_probe

        celery.task(name='kaori.disposable.committed_storage_probe')(consumer_probe)
        celery.task(name='kaori.disposable.storage_lock_probe')(lock_probe)
    celery.loader.import_default_modules()
    celery.worker_main(
        [
            'worker',
            '--pool=solo',
            '--concurrency=1',
            '--loglevel=WARNING',
            '--without-gossip',
            '--without-mingle',
            '--without-heartbeat',
            '--queues=' + spec['queue'],
            '--hostname=fixture-' + spec['queue'] + '@localhost',
        ]
    )


def require_empty_broker():
    from scripts.devcontainer.report_database_fixture import require

    # Only this disposable fixture's dedicated broker database; never purge.
    client = Redis.from_url(BROKER, socket_connect_timeout=2, socket_timeout=2)
    try:
        for key in client.scan_iter():
            kind = client.type(key)
            if kind == b'list':
                require(client.llen(key) == 0)
            elif kind == b'hash' and key.endswith(b'unacked'):
                require(client.hlen(key) == 0)
            elif kind == b'zset' and key.endswith(b'unacked_index'):
                require(client.zcard(key) == 0)
    finally:
        client.close()


@contextmanager
def workers(celery, inputs, backend, revision, queues):
    """Start distinct fixture workers and require exact registered consumers."""
    from scripts.devcontainer.report_database_fixture import require

    processes = {}
    try:
        for queue in queues:
            process = subprocess.Popen(
                [sys.executable, '-m', 'scripts.devcontainer.report_database_fixture_worker'],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            processes[queue] = process
            assert process.stdin is not None
            process.stdin.write(
                json.dumps(
                    {
                        'inputs': inputs,
                        'backend': backend,
                        'revision': revision,
                        'queue': queue,
                    }
                ).encode()
            )
            process.stdin.close()
        names = {'fixture-' + queue + '@localhost' for queue in queues}
        deadline = time.monotonic() + 45
        while True:
            require(all(process.poll() is None for process in processes.values()))
            inspector = celery.control.inspect(destination=sorted(names), timeout=2)
            registered = inspector.registered() or {}
            active_queues = inspector.active_queues() or {}
            if (
                set(registered) == names
                and set(active_queues) == names
                and all(
                    PROBE in registered[name]
                    and 'app.reports.storage.tasks.verify_report_storage_task' in registered[name]
                    and (
                        backend != 'fixture-committed'
                        or {
                            'app.reports.jobs.tasks.generate_report_job',
                            'app.platform_operations.data_lifecycle.retention.tasks.run_domain_retention',
                            'kaori.disposable.storage_lock_probe',
                        }
                        <= set(registered[name])
                    )
                    and {q['name'] for q in active_queues[name]} == {queue}
                    for queue in queues
                    for name in ['fixture-' + queue + '@localhost']
                )
            ):
                break
            require(time.monotonic() < deadline)
            time.sleep(1)
        yield processes
        # No pending execution in any fixture worker before graceful shutdown.
        inspector = celery.control.inspect(destination=sorted(names), timeout=2)
        for method in (inspector.active, inspector.reserved, inspector.scheduled):
            state = method() or {}
            require(set(state) == names and all(not value for value in state.values()))
        require_empty_broker()
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
        forced = False
        for process in processes.values():
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                forced = True
        require(not forced and all(process.returncode == 0 for process in processes.values()))
        require_empty_broker()


def verify_transition_readiness(app, inputs, backend, revision, proof, *, previous=None):
    """Run canonical active verification through Redis, then read shared evidence."""
    from app.extensions.db import db
    from app.models.job import JobExecution
    from app.reports.storage.jobs import enqueue_report_storage_verification
    from app.reports.storage.state import (
        get_shared_report_storage_status,
        get_storage_config_fingerprint,
        publish_shared_report_storage_status,
        require_published_report_storage_status,
    )
    from scripts.devcontainer.report_database_fixture import require

    celery = configure_celery(app)
    fingerprints = {name: get_storage_config_fingerprint(name) for name in ('local', 's3')}
    # Simulate stale readiness from a previously used identical profile.
    stale = {}
    for name in fingerprints:
        observed = get_shared_report_storage_status(name, allow_stale=True)
        if previous is not None and name == backend:
            require(
                observed is not None
                and observed['checked_at'] == previous['checked_at']
                and observed['config_fingerprint'] == previous['config_fingerprint']
            )
        stale[name] = (
            observed
            if observed is not None
            else publish_shared_report_storage_status(
                {
                    'backend': name,
                    'state': 'ready',
                    'available': True,
                    'read_available': True,
                    'write_available': True,
                },
                source='manual_verification',
            )
        )
    require(all(get_shared_report_storage_status(name, allow_stale=True) is not None for name in fingerprints))
    client = Redis.from_url(app.config['REDIS_URL'], socket_connect_timeout=2, socket_timeout=2)
    unrelated = 'kaori:reports:storage-readiness:unrelated-fixture'
    try:
        client.set(unrelated, 'preserve')
        result = app.test_cli_runner().invoke(
            args=[
                'report-credentials-store',
                '--action',
                'invalidate-database-readiness',
                '--revision',
                revision,
            ]
        )
        require(
            result.exit_code == 0
            and result.output.strip() == f'REPORT_DATABASE_READINESS_INVALIDATED=PASS revision={revision} proof={proof}'
        )
        require(all(get_shared_report_storage_status(name, allow_stale=True) is None for name in fingerprints))
        require(client.get(unrelated) == b'preserve')
        with workers(celery, inputs, backend, revision, ('maintenance',)):
            dispatched = enqueue_report_storage_verification(requested_by_user_id=None)
            require(dispatched.created and dispatched.job is not None)
            job_id, task_id = dispatched.job.id, dispatched.job.celery_task_id
            require(task_id is not None)
            evidence = celery.AsyncResult(task_id).get(timeout=90)
            require(evidence.get('verified') is True and evidence.get('readback_verified') is True)
        db.session.remove()
        job = db.session.get(JobExecution, job_id)
        require(
            job is not None
            and job.status == 'succeeded'
            and (job.result_summary_json or {}).get('readback_verified') is True
            and (job.payload_json or {}).get('config_fingerprint') == fingerprints[backend]
        )
        status = get_shared_report_storage_status(backend)
        require(status is not None and status['checked_at'] != stale[backend]['checked_at'])
        require_published_report_storage_status(status, expected_fingerprint=fingerprints[backend])
        require(get_shared_report_storage_status('local' if backend == 's3' else 's3') is None)
        require(client.get(unrelated) == b'preserve')
        return status
    finally:
        client.delete(unrelated)
        client.close()


def verify_consumers(app, inputs, backend, revision, proof, uris, payloads):
    from scripts.devcontainer.report_database_fixture import require

    celery = configure_celery(app)
    expected = {
        'backend': backend,
        'proof': proof,
        'hashes': [hashlib.sha256(payload).hexdigest() for payload in payloads],
    }
    controller = probe(revision, uris)
    require(all(controller[key] == value for key, value in expected.items()))
    with workers(celery, inputs, backend, revision, ('reports', 'maintenance')) as processes:
        pids = {os.getpid()}
        for queue, process in processes.items():
            result = celery.send_task(PROBE, args=[revision, uris], queue=queue).get(timeout=30)
            require(all(result[key] == value for key, value in expected.items()))
            require(result['pid'] == process.pid and result['pid'] not in pids)
            pids.add(result['pid'])


if __name__ == '__main__':
    main()
