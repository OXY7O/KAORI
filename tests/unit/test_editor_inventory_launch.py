import json
from dataclasses import replace

import pytest

from scripts.devcontainer import inventory_editor_launch as launch
from tests.unit.test_editor_inventory_publish_authority import INTENT

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16


@pytest.mark.parametrize('case', ['valid', 'scope', 'project', 'same_user', 'bool_id', 'missing', 'role_collision'])
def test_launcher_only_accepts_fixed_authority_matching_active_project(case, monkeypatch):
    scope = INTENT.dispatch.scope
    record = dict(schema='kaori.inventory.editor_runtime.v1', project=PROJECT, actor=INTENT.actor,
                  reviewer_id=11, review_event=INTENT.review_event, cluster=scope.cluster,
                  provider_id=scope.provider_id, connection=scope.connection, tls_sha256='b' * 64)
    patch = {
        'scope': dict(connection=9), 'project': dict(project=PROJECT.replace('a' * 16, 'b' * 16)),
        'same_user': dict(reviewer_id=INTENT.actor), 'bool_id': dict(reviewer_id=True),
    }
    record.update(patch.get(case, {}))
    if case == 'role_collision':
        scope = replace(scope, writer_uid=1202)
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', PROJECT)
    monkeypatch.setattr(launch, 'publisher_scope', lambda: scope)
    monkeypatch.setattr(launch, 'read_authority_file', lambda *_a, **_kw:
                        None if case == 'missing' else json.dumps(record).encode())
    if case == 'valid':
        binding, dispatch, pin = launch.read_review()
        assert binding.reviewer_id == 11 and dispatch == INTENT.dispatch and pin == 'b' * 64
    else:
        with pytest.raises(ValueError):
            launch.read_review()


@pytest.mark.parametrize('role,uid,gid', [('reviewer', 0, 0), ('receiver', 1202, 1202), ('reviewer', 1202, 1000)])
def test_wrong_service_identity_never_reads_configuration(role, uid, gid, monkeypatch):
    monkeypatch.setattr(launch.os, 'geteuid', lambda: uid)
    monkeypatch.setattr(launch.os, 'getegid', lambda: gid)
    monkeypatch.setattr(launch, 'read_review', lambda: pytest.fail('configuration must not be read'))
    with pytest.raises(ValueError, match='identity'):
        launch.run(role)


def test_reviewer_rejects_unpinned_tls_before_serving(monkeypatch):
    binding = launch.ReviewerBinding(PROJECT, INTENT.cluster, INTENT.connection, 11)
    monkeypatch.setattr(launch.os, 'geteuid', lambda: 1202)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 1202)
    monkeypatch.setattr(launch, 'read_review', lambda: (binding, INTENT.dispatch, 'a' * 64))
    monkeypatch.setattr(launch, 'create_publisher_app', object)
    monkeypatch.setattr(launch.shutil, 'which', lambda _: '/trusted/openssl')
    monkeypatch.setattr(launch, '_check', lambda *_: 'b' * 64)
    monkeypatch.setattr(launch, '_serve_reviewer', lambda *_: pytest.fail('reviewer must not start'))
    with pytest.raises(ValueError, match='TLS pin'):
        launch.run('reviewer')


@pytest.mark.parametrize('bad', [None, 'missing', 'request', 'wrong_review', 'wrong_cluster', 'duplicate'])
def test_receiver_requires_protected_original_request_binding(monkeypatch, bad):
    import signal

    binding = launch.ReviewerBinding(PROJECT, INTENT.cluster, INTENT.connection, 11)
    dispatch = INTENT.dispatch
    record = dict(schema='kaori.inventory.editor_receiver_request.v1', project=PROJECT,
                  cluster=INTENT.cluster, connection=INTENT.connection, actor=INTENT.actor,
                  provider_id=dispatch.scope.provider_id, reviewer_id=11,
                  review_event=dispatch.review_event, request_event=1)
    record.update({
        'request': {'request_event': True}, 'wrong_review': {'review_event': dispatch.review_event + 1},
        'wrong_cluster': {'cluster': 'wrong'},
    }.get(bad, {}))
    raw = json.dumps(record)
    if bad == 'duplicate':
        raw = raw[:-1] + ', "request_event": 1}'
    monkeypatch.setattr(launch, 'read_review', lambda: (binding, dispatch, 'b' * 64))
    monkeypatch.setattr(launch, 'read_authority_file', lambda *_a, **_kw: None if bad == 'missing' else raw.encode())
    monkeypatch.setattr(launch.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 0)
    monkeypatch.setattr(signal, 'signal', lambda *_: None)
    monkeypatch.setattr(launch, 'create_publisher_app', lambda: pytest.fail('shared writer database requested'))
    calls = []
    app = object()
    monkeypatch.setattr(launch, 'create_receiver_app', lambda: app, raising=False)

    def serve(**kwargs):
        calls.append(kwargs)
        assert kwargs['expected_request_event_id'] == 1 and kwargs['database_app'] is app
        return True

    monkeypatch.setattr(launch, 'receiver_for_review', serve)
    if bad:
        with pytest.raises(ValueError):
            launch.run('receiver')
        assert calls == []
    else:
        assert launch.run('receiver') == 0 and len(calls) == 1


@pytest.mark.parametrize('principal', ['kaori_inventory_receiver', 'kaori_runtime', 'kaori_migrator'])
def test_receiver_material_requires_dedicated_principal(principal):
    from sqlalchemy.engine import URL

    payload = {
        'schema': 'kaori.inventory.editor_receiver_database.v1',
        'DATABASE_URL': URL.create(
            'postgresql', username=principal, password='fixture-only', host='db', database='kaori',
            query={'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'},
        ).render_as_string(hide_password=False),
    }
    if principal == 'kaori_inventory_receiver':
        assert launch.qualify_receiver_database_material(payload).username == principal
    else:
        with pytest.raises(ValueError):
            launch.qualify_receiver_database_material(payload)


@pytest.mark.parametrize('deviation', ['none', 'runtime-role', 'reader-role', 'host', 'database', 'ssl', 'ca', 'extra'])
def test_reviewer_database_envelope_is_dedicated_and_tls_bound(deviation):
    from sqlalchemy.engine import URL

    from app.security.inventory_reviewer_locks import qualify_reviewer_database_material

    url = URL.create(
        'postgresql', username='kaori_inventory_reviewer', password='synthetic-only',
        host='db', port=5432, database='kaori',
        query={'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'},
    )
    payload = {'schema': 'kaori.inventory.editor_reviewer_database.v1'}
    if deviation == 'runtime-role':
        url = url.set(username='kaori_runtime')
    elif deviation == 'reader-role':
        url = url.set(username='kaori_inventory_receiver')
    elif deviation == 'host':
        url = url.set(host='other')
    elif deviation == 'database':
        url = url.set(database='other')
    elif deviation == 'ssl':
        url = url.update_query_dict({'sslmode': 'prefer'})
    elif deviation == 'ca':
        url = url.update_query_dict({'sslrootcert': '/tmp/fixture.pem'})
    elif deviation == 'extra':
        payload['actor'] = 1
    payload['DATABASE_URL'] = url.render_as_string(hide_password=False)
    if deviation != 'none':
        with pytest.raises(ValueError, match='Reviewer database material is unqualified'):
            qualify_reviewer_database_material(payload)
    else:
        assert qualify_reviewer_database_material(payload) == url

@pytest.mark.parametrize('invalid', ['runtime', 'receiver', 'owner', 'tls', 'override', 'no-envelope', None])
def test_pending_reviewer_database_requires_own_envelope(monkeypatch, invalid):
    path = '/run/kaori/inventory-database/postgresql-runtime.json'
    env = {
        'APP_ENV': 'development', 'KAORI_CONFIG_ENV_MODE': 'process',
        'DATABASE_URL_SOURCE': 'protected-file', 'DATABASE_MATERIAL_FILE': path,
        'DATABASE_OPENBAO_VERSION': '1',
    }
    for name in ('DATABASE_URL', 'KAORI_DB_MIGRATION_URL', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD'):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    role = {'runtime': 'kaori_runtime', 'receiver': 'kaori_inventory_receiver', 'owner': 'postgres'}.get(
        invalid, 'kaori_inventory_reviewer',
    )
    query = 'sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt'
    if invalid == 'tls':
        query = 'sslmode=require'
    if invalid == 'override':
        monkeypatch.setenv('DATABASE_URL', 'should-not-be-read')

    def material(actual, *, version):
        assert (actual, version) == (path, 1)
        assert invalid != 'override'
        if invalid == 'no-envelope':
            raise ValueError('Protected envelope unavailable')
        return {'schema': 'kaori.inventory.editor_reviewer_database.v1',
                'DATABASE_URL': f'postgresql://{role}:placeholder@db/kaori?{query}'}

    monkeypatch.setattr(launch, 'read_protected_material', material)
    if invalid is not None:
        with pytest.raises(ValueError):
            launch.create_pending_reviewer_database_app()
        return
    from app.extensions.db import db
    from app.infrastructure_automation.provider_operations import AUTOMATION_PROVIDER_OPERATIONS_EXTENSION

    app = launch.create_pending_reviewer_database_app()
    with app.app_context():
        assert db.engine.url.username == 'kaori_inventory_reviewer'
        assert dict(db.engine.url.query)['sslmode'] == 'verify-full'
    operations = app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION]
    assert operations.resolve_inventory_provider.keywords == {'metadata_only': True}


@pytest.mark.parametrize('variant', ['valid', 'mutable', 'scope', 'same-actor', 'network'])
def test_installed_pending_decision_role_has_only_protected_receiver(monkeypatch, variant):
    import signal

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope

    cluster = '12345678-1234-4234-8234-123456789abc'
    scope = PublisherScope(cluster=cluster, connection=2, provider_id=1, web_uid=1000, writer_uid=1201)
    record = dict(schema='kaori.inventory.pending_reviewer.v1', project=PROJECT, cluster=cluster, connection=2,
                  provider_id=1, maker_id=8, checker_id=11, request_event_id=19, request_fingerprint='b' * 64,
                  pod_cidr='10.233.64.0/18', service_cidr='10.233.0.0/18')
    record.update({
        'scope': dict(provider_id=2), 'same-actor': dict(checker_id=8), 'network': dict(service_cidr='10.233.64.0/18'),
    }.get(variant, {}))
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', PROJECT)
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_KV_MOUNT', 'kaori-automation')
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID', '1')
    monkeypatch.setattr(launch, 'publisher_scope', lambda: scope)
    monkeypatch.setattr(launch, 'read_authority_file', lambda _directory, name, **_kwargs:
                        json.dumps(record).encode() if name == 'pending.json' and variant != 'mutable' else None)
    monkeypatch.setattr(launch.os, 'geteuid', lambda: 1202)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 1202)
    monkeypatch.setattr(signal, 'signal', lambda *_: None)
    monkeypatch.setattr(launch, 'read_review', lambda: pytest.fail('pending review must not require committed approval'))
    monkeypatch.setattr(launch, 'create_publisher_app', lambda: pytest.fail('pending reviewer must not use writer DB'))
    database = object()
    monkeypatch.setattr(launch, 'create_pending_reviewer_database_app', lambda: database)
    calls = []

    def serve(**kwargs):
        assert kwargs['database_app'] is database
        assert kwargs['pending'].request_event_id == 19 and kwargs['pending'].checker_id == 11
        assert kwargs['pending'].intent.connection_id == 2 and kwargs['pending'].intent.mount == 'kaori-automation'
        assert kwargs['authentication_uid'] == 1203 and kwargs['reviewer_uid'] == 1202
        calls.append(kwargs)
        return True

    monkeypatch.setattr(launch, 'serve_pending_decision', serve, raising=False)
    if variant == 'valid':
        assert launch.run('pending-decision') == 0 and len(calls) == 1
    else:
        with pytest.raises(ValueError):
            launch.run('pending-decision')
        assert not calls


@pytest.mark.parametrize('case', ['valid', 'wrong-uid', 'wrong-gid', 'pending-invalid', 'delivery-unavailable'])
@pytest.mark.parametrize('canonical_browser', [False, True])
def test_pending_authentication_launcher_requires_separate_process_and_ipc(monkeypatch, case, canonical_browser):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from flask import Flask

    from scripts.devcontainer import inventory_editor_reviewer_session as protected_session

    identity = (1202 if case == 'wrong-uid' else 1203, 1202 if case == 'wrong-gid' else 1203)
    monkeypatch.setattr(launch.os, 'geteuid', lambda: identity[0])
    monkeypatch.setattr(launch.os, 'getegid', lambda: identity[1])
    auth_database = Flask('protected-auth-fixture')
    pending = SimpleNamespace(checker_id=11, request_event_id=19, request_fingerprint='b' * 64)
    read = Mock(side_effect=ValueError('unavailable') if case == 'pending-invalid' else None, return_value=pending)
    monkeypatch.setattr(launch, 'read_pending_decision', read)
    monkeypatch.setattr(launch, 'create_pending_reviewer_database_app', Mock(side_effect=AssertionError('wrong DB')))
    deliver = Mock(side_effect=OSError('unavailable') if case == 'delivery-unavailable' else None)
    monkeypatch.setattr(launch, 'deliver_inventory_decision', deliver, raising=False)
    observe = Mock()
    monkeypatch.setattr(launch, 'observe_pending_inventory_binding', observe)
    observe_snapshot = Mock()
    monkeypatch.setattr(launch, 'observe_pending_inventory_snapshot', observe_snapshot)
    app = Flask('isolated-surface')
    factory = Mock(return_value=app)
    monkeypatch.setattr(protected_session, 'create_login_enabled_pending_reviewer_app', factory)
    if case in ('wrong-uid', 'wrong-gid', 'pending-invalid'):
        with pytest.raises(ValueError):
            launch.create_pending_authentication_surface(
                database_app=auth_database, session_key=b't' * 32, canonical_browser=canonical_browser,
            )
        factory.assert_not_called()
        deliver.assert_not_called()
        return
    assert launch.create_pending_authentication_surface(
        database_app=auth_database, session_key=b't' * 32, canonical_browser=canonical_browser,
    ) is app
    supplied = factory.call_args.kwargs
    assert supplied['database_app'] is auth_database and supplied['pending'] is pending
    assert supplied['session_key'] == b't' * 32
    assert supplied['canonical_browser'] is canonical_browser
    binding = dict(checker_id=11, session_generation=7, request_event_id=19, expected_request='b' * 64)
    supplied['observe_snapshot'](**binding)
    observe_snapshot.assert_called_once_with(
        launch.DECISION_CHANNEL, reviewer_uid=1202, authentication_uid=1203, **binding,
    )
    observe.assert_not_called()
    supplied['confirm_identity'].keywords['observe_binding'](**binding)
    observe.assert_called_once_with(launch.DECISION_CHANNEL, reviewer_uid=1202, authentication_uid=1203, **binding)
    proof = dict(checker_id=11, session_generation=7, request_event_id=19,
                 expected_request='b' * 64, proof_handle='q' * 43)
    if case == 'delivery-unavailable':
        with pytest.raises(OSError):
            supplied['handoff_decision'](**proof)
    else:
        supplied['handoff_decision'](**proof)
    deliver.assert_called_once_with(launch.DECISION_CHANNEL, reviewer_uid=1202, authentication_uid=1203, **proof)


@pytest.mark.parametrize('option', ['writable', 'qualified'])
def test_pending_publication_role_requires_readonly_signer_custody(monkeypatch, option):
    import signal
    from types import SimpleNamespace
    from unittest.mock import Mock

    db_view, pending, scope = object(), object(), object()
    monkeypatch.setattr(launch.os, 'geteuid', lambda: 1202)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 1202)
    monkeypatch.setattr(launch.os, 'statvfs', lambda _: SimpleNamespace(
        f_flag=launch.os.ST_RDONLY if option == 'qualified' else 0,
    ))
    monkeypatch.setattr(launch, 'publisher_scope', lambda: scope)
    monkeypatch.setattr(launch, 'read_pending_decision', lambda: pending)
    monkeypatch.setattr(launch, 'create_pending_reviewer_database_app', lambda: db_view)
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', PROJECT)
    monkeypatch.setattr(signal, 'signal', lambda *_: None)
    wired = Mock()
    factory = Mock(return_value=wired)
    serve = Mock(return_value=True)
    monkeypatch.setattr(launch, 'pending_publication_handoff', factory)
    monkeypatch.setattr(launch, 'serve_pending_decision', serve)
    if option == 'writable':
        with pytest.raises(ValueError, match='read-only signer custody'):
            launch.run('pending-decision-publication')
        factory.assert_not_called()
        serve.assert_not_called()
        return
    assert launch.run('pending-decision-publication') == 0
    factory.assert_called_once_with(pending=pending, scope=scope, project=PROJECT,
                                    signer_custody=launch.PENDING_SIGNER_CUSTODY,
                                    installer_socket=launch.PENDING_GRANT_SOCKET)
    assert serve.call_args.kwargs['database_app'] is db_view
    assert serve.call_args.kwargs['after_commit'] is wired


@pytest.mark.parametrize('suffix', [
    '?sslmode=require&sslrootcert=/run/kaori/postgres-ca.crt',
    '?sslmode=verify-full&sslrootcert=/tmp/other.crt',
    '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt&options=other',
    '?sslmode=verify-full&sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
])
def test_pending_authentication_database_rejects_noncanonical_tls(suffix):
    from scripts.devcontainer.inventory_editor_launch import qualify_pending_authentication_database_material

    payload = {'schema': 'kaori.inventory.editor_authentication_database.v1',
               'DATABASE_URL': 'postgresql://kaori_inventory_authentication:fake@db:5432/kaori' + suffix}
    with pytest.raises(ValueError, match='material is unqualified'):
        qualify_pending_authentication_database_material(payload)


def test_pending_authentication_database_exact_material():
    from scripts.devcontainer.inventory_editor_launch import qualify_pending_authentication_database_material

    payload = {
        'schema': 'kaori.inventory.editor_authentication_database.v1',
        'DATABASE_URL': 'postgresql://kaori_inventory_authentication:fake@db:5432/kaori'
                        '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
    }
    assert qualify_pending_authentication_database_material(payload).username == 'kaori_inventory_authentication'
    for other_role in ('kaori_inventory_reviewer', 'kaori_inventory_receiver', 'kaori_runtime'):
        with pytest.raises(ValueError, match='material is unqualified'):
            qualify_pending_authentication_database_material({
                **payload, 'DATABASE_URL': payload['DATABASE_URL'].replace('kaori_inventory_authentication', other_role),
            })
    with pytest.raises(ValueError, match='material is unqualified'):
        qualify_pending_authentication_database_material({**payload, 'unexpected': True})


@pytest.mark.parametrize('eligible', [True, False])
def test_pending_authentication_database_app_requires_live_qualification(monkeypatch, eligible):
    from unittest.mock import Mock

    from sqlalchemy.engine import make_url

    material = make_url(
        'postgresql://kaori_inventory_authentication:fixture@db:5432/kaori'
        '?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt'
    )
    monkeypatch.setattr(launch, 'read_pending_authentication_database_url', lambda: material)
    context = Mock()
    engine = Mock()
    engine.connect.return_value = context
    context.__enter__ = Mock(return_value=context)
    context.__exit__ = Mock(return_value=False)
    context.scalar.return_value = eligible
    fake_db = Mock(engine=engine)
    monkeypatch.setattr(launch, 'db', fake_db)
    if eligible:
        app = launch.create_pending_authentication_database_app()
        assert app.config['SQLALCHEMY_DATABASE_URI'] == material
        assert app.static_folder is None
    else:
        with pytest.raises(ValueError, match='database privileges'):
            launch.create_pending_authentication_database_app()
    sql = str(context.scalar.call_args.args[0])
    assert 'pg_stat_ssl' in sql and 'pg_auth_members' in sql
    assert "c.relname = 'audit_events'" in sql and 'kaori_pending_inventory_auth' in sql
    context.__exit__.assert_called_once()



@pytest.mark.parametrize('case', ['valid', 'short', 'stale', 'future', 'wrong-project', 'missing-acl',
                                  'wrong-budget', 'cookie-reuse', 'shared-redis', 'wrong-scope'])
def test_pending_authentication_startup_requires_exact_independent_evidence(case):
    from hashlib import sha256

    from scripts.devcontainer.inventory_editor_launch import _pending_authentication_startup

    material = {
        'schema': 'kaori.inventory.editor_authentication_startup.v1',
        'session_key': 'aa' * 32, 'budget_key': 'bb' * 32,
        'redis_uri': 'redis://kaori_inventory_authentication_budget:fixture@redis:6379/2',
    }
    now = 100
    proof = {
        'schema': 'kaori.inventory.editor_authentication_overlap_observation.v1',
        'project': PROJECT, 'request_fingerprint': 'c' * 64,
        'budget_sha256': sha256(bytes.fromhex(material['budget_key'])).hexdigest(),
        'redis_uri_sha256': sha256(material['redis_uri'].encode()).hexdigest(),
        'started_at': 30, 'finished_at': 90, 'web_overlap_verified': True,
        'restricted_acl_verified': True, 'tls_sha256': 'd' * 64, 'origin_budget': True,
    }
    mutations = {
        'short': {'started_at': 31}, 'stale': {'started_at': -21, 'finished_at': 39},
        'future': {'finished_at': 101}, 'wrong-project': {'project': 'other'},
        'missing-acl': {'restricted_acl_verified': False}, 'wrong-budget': {'budget_sha256': 'e' * 64},
        'wrong-scope': {'request_fingerprint': '0' * 64},
    }
    if case == 'cookie-reuse':
        material['session_key'] = material['budget_key']
    if case == 'shared-redis':
        material['redis_uri'] = 'redis://:fixture@redis:6379/2'
        proof['redis_uri_sha256'] = sha256(material['redis_uri'].encode()).hexdigest()
    proof.update(mutations.get(case, {}))
    if case == 'valid':
        assert _pending_authentication_startup(
            material=material, observation=proof, project=PROJECT, request_fingerprint='c' * 64, now=now,
        )[1] == bytes.fromhex('bb' * 32)
    else:
        with pytest.raises(ValueError, match='not qualified'):
            _pending_authentication_startup(
                material=material, observation=proof, project=PROJECT, request_fingerprint='c' * 64, now=now,
            )


def test_pending_authentication_role_cannot_start_without_external_evidence(monkeypatch):
    monkeypatch.setattr(launch.os, 'geteuid', lambda: 1203)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 1203)
    monkeypatch.setattr(launch, 'read_pending_decision', lambda: object())
    monkeypatch.setattr(launch, 'read_authority_file', lambda *_a, **_kw: None)
    with pytest.raises(ValueError, match='No independently measured'):
        launch.run('pending-authentication')


@pytest.mark.parametrize('case', ['valid', 'wrong-mode', 'overlap-claim', 'expired', 'wrong-image',
                                  'missing-workspace', 'short-window', 'wrong-scope'])
def test_exclusive_authentication_evidence_cannot_be_used_as_immutable_overlap(case):
    from hashlib import sha256

    from scripts.devcontainer.inventory_editor_launch import _pending_authentication_startup

    material = {
        'schema': 'kaori.inventory.editor_authentication_startup.v1',
        'session_key': 'aa' * 32, 'budget_key': 'bb' * 32,
        'redis_uri': 'redis://kaori_inventory_authentication_budget:fixture@redis:6379/2',
    }
    proof = {
        'schema': 'kaori.inventory.editor_authentication_exclusive_observation.v1',
        'project': PROJECT, 'request_fingerprint': 'c' * 64,
        'budget_sha256': sha256(bytes.fromhex(material['budget_key'])).hexdigest(),
        'redis_uri_sha256': sha256(material['redis_uri'].encode()).hexdigest(),
        'started_at': 30, 'finished_at': 90, 'web_exclusion_verified': True,
        'restricted_acl_verified': True, 'tls_sha256': 'd' * 64, 'origin_budget': True,
        'workspace_id': 'e' * 64, 'workspace_image': 'sha256:' + 'f' * 64,
        'workspace_started_at': '2026-12-22T10:00:00Z',
    }
    kwargs = dict(material=material, observation=proof, project=PROJECT,
                  request_fingerprint='c' * 64, now=100, exclusive=True,
                  workspace_image='sha256:' + 'f' * 64)
    if case == 'wrong-mode':
        kwargs['exclusive'] = False
    elif case == 'overlap-claim':
        proof['web_overlap_verified'] = True
    elif case == 'expired':
        kwargs['now'] = 151
    elif case == 'wrong-image':
        kwargs['workspace_image'] = 'sha256:' + '1' * 64
    elif case == 'missing-workspace':
        proof.pop('workspace_id')
    elif case == 'short-window':
        proof['started_at'] = 31
    elif case == 'wrong-scope':
        proof['request_fingerprint'] = '0' * 64
    if case == 'valid':
        assert _pending_authentication_startup(**kwargs)[1] == bytes.fromhex('bb' * 32)
    else:
        with pytest.raises(ValueError, match='not qualified'):
            _pending_authentication_startup(**kwargs)


def test_protected_https_serves_request_while_first_tls_connection_is_idle(tmp_path):
    """Browser pre-connects must not monopolize the one protected server process."""
    import os
    import signal
    import socket
    import ssl
    import subprocess
    import sys
    from time import monotonic, sleep

    from scripts.devcontainer.inventory_editor_reviewer_tls import prepare_reviewer_tls

    prepare_reviewer_tls(tmp_path, host='localhost')
    certificate = tmp_path / 'reviewer-tls/tls.crt'
    key = tmp_path / 'reviewer-tls/tls.key'
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    # Override only the bind in this disposable child; exercise the actual
    # application server configuration and strict hostname/certificate checks.
    code = """
import sys
from pathlib import Path
from flask import Flask
from gunicorn.config import Config
from scripts.devcontainer.inventory_editor_launch import _serve_reviewer
original = Config.set
def test_bind(self, name, value):
    return original(self, name, '127.0.0.1:' + sys.argv[1] if name == 'bind' else value)
Config.set = test_bind
app = Flask(__name__)
app.add_url_rule('/health', 'health', lambda: 'ok')
_serve_reviewer(app, Path(sys.argv[2]), Path(sys.argv[3]))
"""
    context = ssl.create_default_context(cafile=str(certificate))
    with subprocess.Popen(
        [sys.executable, '-c', code, str(port), str(certificate), str(key)],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as server:
        try:
            deadline = monotonic() + 5
            while True:
                try:
                    raw = socket.create_connection(('127.0.0.1', port), timeout=2)
                    break
                except ConnectionRefusedError:
                    if server.poll() is not None or monotonic() >= deadline:
                        raise
                    sleep(0.05)
            with context.wrap_socket(raw, server_hostname='localhost') as first:
                first.settimeout(2)
                with socket.create_connection(('127.0.0.1', port), timeout=2) as second:
                    with context.wrap_socket(second, server_hostname='localhost') as connection:
                        connection.sendall(b'GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
                        assert b'HTTP/1.1 200' in connection.recv(4096)
        finally:
            if server.poll() is None:
                os.killpg(server.pid, signal.SIGTERM)
                server.wait(timeout=6)


@pytest.mark.parametrize('case', ['valid', 'wrong-user', 'mutable-root', 'wrong-request', 'wrong-key', 'missing-file'])
def test_canonical_inventory_application_reuses_existing_pending_session_and_ipc(monkeypatch, case):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import app as canonical
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    pending = PendingReviewerRequest(
        LocalInventoryStoreIntent(2, 1, 'fixture-cluster', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16'),
        8, 11, 19, 'b' * 64,
    )
    monkeypatch.setattr(launch.os, 'geteuid', lambda: 1203 if case == 'wrong-user' else 1000)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 1000)
    monkeypatch.setattr(launch.os, 'statvfs', lambda _: SimpleNamespace(
        f_flag=0 if case == 'mutable-root' else launch.os.ST_RDONLY,
    ))
    monkeypatch.setenv('KAORI_LOCAL_REVIEW_IMMUTABLE', '1')
    monkeypatch.setenv('DATABASE_OPENBAO_VERSION', '1')
    monkeypatch.setattr(launch, 'publisher_scope', lambda: SimpleNamespace(web_uid=1000, writer_uid=1201))
    monkeypatch.setattr(launch, 'read_pending_decision', lambda: pending)
    payload = {
        'schema': 'kaori.inventory.canonical_review_session.v1', 'connection': 2,
        'checker_id': 11, 'request_event_id': 20 if case == 'wrong-request' else 19,
        'request_fingerprint': 'b' * 64, 'session_key': ('p' if case == 'wrong-key' else 'a') * 64,
    }
    db_material = {'schema': 'kaori.inventory.editor_authentication_database.v1',
                   'DATABASE_URL': 'postgresql://kaori_inventory_authentication:fixture@db:5432/kaori?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt'}
    protected = Mock(side_effect=ValueError('missing') if case == 'missing-file' else [payload, db_material])
    monkeypatch.setattr(launch, 'read_protected_material', protected)
    from flask import Flask
    canonical_app = Flask('fixture-canonical')
    canonical_app.extensions['kaori_integration_keyring'] = object()
    proof_app = Flask('fixture-restricted-proof')
    monkeypatch.setattr(launch, '_create_qualified_authentication_database_app', Mock(return_value=proof_app))
    create = Mock(return_value=canonical_app)
    monkeypatch.setattr(canonical, 'create_app', create)
    observe, deliver = Mock(), Mock()
    monkeypatch.setattr(launch, 'observe_pending_inventory_snapshot', observe)
    monkeypatch.setattr(launch, 'deliver_inventory_decision', deliver)
    if case != 'valid':
        with pytest.raises(ValueError):
            launch.create_canonical_inventory_review_app()
        create.assert_not_called()
        return
    assert launch.create_canonical_inventory_review_app() is create.return_value
    kwargs = create.call_args.kwargs
    session_context = kwargs['_protected_inventory_session']
    authority = kwargs['_protected_inventory_authority']
    assert session_context.session_key == bytes.fromhex('a' * 64)
    assert session_context.request_event_id == authority.request_event_id == 19
    assert authority.intent == pending.intent
    assert authority.observe_snapshot.keywords['authentication_uid'] == 1000
    assert authority.deliver_decision.keywords['reviewer_uid'] == 1202
    assert authority.confirm_identity.args[0] is proof_app
    assert proof_app.extensions['kaori_integration_keyring'] is canonical_app.extensions['kaori_integration_keyring']
    observe.assert_not_called()
    deliver.assert_not_called()


def test_canonical_reviewer_launch_uses_only_immutable_web_peer(monkeypatch):
    import signal
    from types import SimpleNamespace
    from unittest.mock import Mock

    monkeypatch.setattr(launch.os, 'geteuid', lambda: 1202)
    monkeypatch.setattr(launch.os, 'getegid', lambda: 1202)
    monkeypatch.setattr(launch.os, 'statvfs', lambda _: SimpleNamespace(f_flag=launch.os.ST_RDONLY))
    monkeypatch.setattr(launch, 'publisher_scope', lambda: SimpleNamespace(web_uid=1000, writer_uid=1201))
    monkeypatch.setattr(launch, 'read_pending_decision', lambda: object())
    monkeypatch.setattr(launch, 'create_pending_reviewer_database_app', lambda: object())
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', PROJECT)
    monkeypatch.setattr(signal, 'signal', lambda *_: None)
    monkeypatch.setattr(launch, 'pending_publication_handoff', Mock(return_value=Mock()))
    serve = Mock(return_value=True)
    monkeypatch.setattr(launch, 'serve_pending_decision', serve)
    assert launch.run('pending-decision-canonical-publication') == 0
    assert serve.call_args.kwargs['authentication_uid'] == 1000
    assert serve.call_args.kwargs['authentication_gid'] == 1000
    assert serve.call_args.kwargs['reviewer_uid'] == 1202
    assert launch.run('pending-decision-publication') == 0
    assert serve.call_args.kwargs['authentication_uid'] == 1203
    monkeypatch.setattr(launch, 'publisher_scope', lambda: SimpleNamespace(web_uid=1201, writer_uid=1201))
    with pytest.raises(ValueError):
        launch.run('pending-decision-canonical-publication')
