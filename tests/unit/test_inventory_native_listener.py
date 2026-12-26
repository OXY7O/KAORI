"""A native publisher listener only accepts a separately admitted one-shot job."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
    PublisherScope,
)
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from scripts import inventory_native_publish as listener

NOW = datetime.now(UTC)
SCOPE = PublisherScope('c4aaae88-0a9c-49d8-95a3-a38b48f46762', 4, 12, 1001, 1002)
DISPATCH = PublicationDispatch(SCOPE, 3, 5)
INTENT = PublicationIntent('c4aaae88-0a9c-49d8-95a3-a38b48f46763', DISPATCH, 'a' * 64, NOW + timedelta(minutes=2))


def test_operation_comes_from_exact_db_approval(monkeypatch):
    monkeypatch.setattr(listener.handoff, 'publisher_scope', lambda: SCOPE)
    monkeypatch.setattr(listener, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    fields = ('a' * 64, '10.233.64.0/18', '10.233.0.0/18', NOW + timedelta(minutes=2))

    def query(connection, *, requester_id, expected_review_id, now):
        assert (connection, requester_id, expected_review_id) == (4, 3, 5)
        return fields

    monkeypatch.setattr(listener, 'dispatch_inventory_approval', query)
    approved, scope = listener.resolve_operation(DISPATCH)
    assert approved.dispatch == DISPATCH and approved.fingerprint == fields[0]
    assert scope.provider_id == 12 and scope.connection_id == 4
    monkeypatch.setattr(
        listener,
        'dispatch_inventory_approval',
        lambda *a, **kwa: (fields[0], '10.233.64.0/18', '10.233.64.0/18', fields[3]),
    )
    with pytest.raises(ValueError):
        listener.resolve_operation(DISPATCH)


def test_socket_does_not_retire_independently_owned_or_replaced_endpoints(tmp_path):
    socket_path = tmp_path / 'publisher.sock'
    socket_path.write_text('existing', encoding='utf-8')
    info = socket_path.lstat()
    listener.remove_bound_socket(socket_path, (info.st_dev, info.st_ino))
    assert socket_path.read_text(encoding='utf-8') == 'existing'


def test_start_denies_missing_scope_or_wrong_uid_before_any_listener(monkeypatch):
    for scope, uid in ((None, 1002), (SCOPE, 1001)):
        monkeypatch.setattr(listener.handoff, 'publisher_scope', lambda value=scope: value)
        monkeypatch.setattr(listener.os, 'geteuid', lambda value=uid: value)
        monkeypatch.setenv('APP_ENV', 'production')
        monkeypatch.setattr(listener, 'launch', lambda *_: pytest.fail('listener started without current authority'))
        with pytest.raises(SystemExit, match='Inventory publication not confirmed'):
            listener.main()


def test_failed_commit_retires_scoped_token_without_sending_success(monkeypatch):
    seen = []
    monkeypatch.setattr(
        listener, 'publish_inventory_for_admitted_peer', lambda *a, **k: (_ for _ in ()).throw(RuntimeError())
    )
    monkeypatch.setattr(listener, 'acquire', lambda *a: (object(), 'test-token'))
    monkeypatch.setattr(listener, 'retire', lambda *a: seen.append('retired'))
    scope = SimpleNamespace()
    with pytest.raises(RuntimeError):
        listener.publish_once(INTENT, scope, object())
    assert seen == ['retired']


def test_snapshot_login_uses_signed_claims_and_exact_mount(monkeypatch):
    import base64
    import json

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    monkeypatch.setattr(listener, '_protected_runtime_key', lambda *_: key)
    monkeypatch.setattr(listener.handoff, 'publisher_scope', lambda: SCOPE)
    monkeypatch.setattr(listener.operator.native, '_require_current_cluster', lambda *args, **kw: None)
    scope = LocalInventoryStoreIntent(4, 12, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18')

    def request(path, *, method, payload):
        assert (path, method) == ('/v1/auth/kaori-inv-4-jwt/login', 'POST')
        assert payload['role'] == 'publisher'
        header, body, signature = payload['jwt'].split('.')
        signature_bytes = base64.urlsafe_b64decode(signature + '=' * (-len(signature) % 4))
        key.public_key().verify(signature_bytes, f'{header}.{body}'.encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
        assert claims['kaori_cluster'] == INTENT.cluster
        assert claims['kaori_connection'] == str(INTENT.connection)
        assert 'kaori_inventory' not in claims
        assert claims['exp'] - claims['iat'] <= 30
        return 200, {
            'auth': {
                'client_token': 'test-publisher',
                'lease_duration': 30,
                'policies': ['kaori-inventory-publish-4'],
            }
        }

    transport = SimpleNamespace(endpoint=listener.operator.native.ENDPOINT, namespace='', _request=request)
    enrollment, token = listener.acquire(INTENT, scope, transport)
    assert token == 'test-publisher' and enrollment.reference.fingerprint == INTENT.fingerprint


def test_writer_app_accepts_only_bundled_protected_database_runtime(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
    monkeypatch.delenv('DATABASE_URL', raising=False)

    for location in ('other:5432/kaori', 'postgres:5433/kaori', 'postgres:5432/kaori_secret_store'):
        monkeypatch.setattr(
            listener,
            'runtime_database_url',
            lambda location=location: f'postgresql://kaori_runtime:fixture@{location}',
            raising=False,
        )
        with pytest.raises(ValueError):
            listener.create_publisher_app()

    monkeypatch.setattr(
        listener,
        'runtime_database_url',
        lambda: 'postgresql://kaori_runtime:fixture@postgres:5432/kaori',
        raising=False,
    )
    app = listener.create_publisher_app()
    assert not app.url_map._rules
    assert app.config['APP_ENV'] == 'production'
    assert app.config['SECRET_KEY'] is None
    monkeypatch.setenv('DATABASE_URL', 'postgresql://kaori_runtime:fixture@postgres/kaori')
    with pytest.raises(ValueError):
        listener.create_publisher_app()


def test_installer_overlay_keeps_private_mounts_out_of_web_and_all_workers():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    contents = (root / 'deploy/server/secret-store/compose.inventory-publisher.yml').read_text()
    overlay = yaml.safe_load(contents)['services']
    assert set(overlay) == {'web', 'native-inventory-publisher'}
    writer = overlay['native-inventory-publisher']
    assert writer['profiles'] == ['inventory-publication']
    assert 'env_file' not in writer and 'ports' not in writer and 'depends_on' not in writer
    assert writer['read_only'] is True and writer['cap_drop'] == ['ALL']
    assert writer['restart'] == 'no'
    assert writer['environment']['DATABASE_URL_SOURCE'] == 'protected-file'
    web_paths = {mount['target'] for mount in overlay['web']['volumes']}
    assert web_paths == {'/run/kaori/inventory-publication-authority', '/run/kaori/inventory-publication'}
    assert all(mount['read_only'] is True for mount in overlay['web']['volumes'])
    assert all(mount['bind']['create_host_path'] is False for mount in writer['volumes'])
    assert all(material not in contents for material in ('flask-signing', 'redis-clients', 'integration-keyring'))


def test_successful_login_with_wrong_policy_retires_token_before_denial(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    monkeypatch.setattr(listener, '_protected_runtime_key', lambda *_: key)
    monkeypatch.setattr(listener.handoff, 'publisher_scope', lambda: SCOPE)
    monkeypatch.setattr(listener.operator.native, '_require_current_cluster', lambda *a, **kw: None)
    retired = []
    monkeypatch.setattr(listener, 'retire', lambda _intent, _transport, token: retired.append(token))
    scope = LocalInventoryStoreIntent(4, 12, INTENT.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18')
    transport = SimpleNamespace(
        endpoint=listener.operator.native.ENDPOINT,
        namespace='',
        _request=lambda *a, **kw: (
            200,
            {'auth': {'client_token': 'synthetic-issued-token', 'policies': ['unexpected'], 'lease_duration': 30}},
        ),
    )
    with pytest.raises(ValueError, match='Publisher login policy unqualified'):
        listener.acquire(INTENT, scope, transport)
    assert retired == ['synthetic-issued-token']


def test_writer_transport_uses_only_its_qualified_tls_and_scope(monkeypatch):
    monkeypatch.setattr(listener.handoff, 'publisher_scope', lambda: SCOPE)
    monkeypatch.setattr(listener.os, 'geteuid', lambda: SCOPE.writer_uid)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', listener.operator.native.ENDPOINT)
    monkeypatch.setenv('INTEGRATION_OPENBAO_ALLOWED_ORIGINS', listener.operator.native.ENDPOINT)
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/run/kaori/inventory-provider-ca.crt')
    checks = []
    monkeypatch.setattr(listener.operator.native, '_require_current_cluster', lambda _t, **k: checks.append(k))
    monkeypatch.setattr(listener.operator.native, '_transport', lambda *a: pytest.fail('selected full-app bootstrap'))
    transport = listener.publisher_transport(SCOPE)
    assert transport.endpoint == listener.operator.native.ENDPOINT and not transport.namespace
    assert checks == [{'cluster_id': SCOPE.cluster}]
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/tmp/foreign-ca.crt')
    with pytest.raises(ValueError):
        listener.publisher_transport(SCOPE)
    assert len(checks) == 1


def test_uncertain_retirement_is_never_retried_by_listener(monkeypatch):
    attempts = []
    monkeypatch.setattr(listener, 'acquire', lambda *a: (object(), 'test-token'))

    def fail_retirement(*args):
        attempts.append(1)
        raise RuntimeError('retirement uncertain')

    def publish(*args, retire_credential, **kwargs):
        retire_credential()

    monkeypatch.setattr(listener, 'publish_inventory_for_admitted_peer', publish)
    monkeypatch.setattr(listener, 'retire', fail_retirement)
    with pytest.raises(RuntimeError, match='retirement uncertain'):
        listener.publish_once(INTENT, object(), object())
    assert attempts == [1]


def test_local_writer_uses_only_private_db_hostname_and_strict_pinned_tls(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', 'kaori-dev-fresh-vscode-0123456789abcdef')
    monkeypatch.setenv('DATABASE_MATERIAL_FILE', '/run/kaori/inventory-database/postgresql-runtime.json')
    for url in (
        'postgresql://kaori_runtime:fixture@postgres:5432/kaori',
        'postgresql://kaori_runtime:fixture@db:5432/kaori?sslmode=disable',
        'postgresql://kaori_runtime:fixture@db:5432/kaori?sslrootcert=/tmp/foreign-ca',
    ):
        monkeypatch.setattr(listener, 'runtime_database_url', lambda url=url: url)
        with pytest.raises(ValueError):
            listener.create_publisher_app()
    monkeypatch.setattr(listener, 'runtime_database_url', lambda: 'postgresql://kaori_runtime:fixture@db:5432/kaori')
    app = listener.create_publisher_app()
    assert app.config['SQLALCHEMY_DATABASE_URI'].host == 'db'
    assert dict(app.config['SQLALCHEMY_DATABASE_URI'].query) == {
        'sslmode': 'verify-full',
        'sslrootcert': '/run/kaori/postgres-ca.crt',
    }
    assert not app.url_map._rules
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', 'kaori-app-cloud')
    with pytest.raises(ValueError):
        listener.create_publisher_app()


def test_local_writer_overlay_only_gives_workspace_scope_and_socket():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    contents = (root / 'scripts/devcontainer/inventory-publisher.compose.yml').read_text()
    # PyYAML is not Compose: normalize this one explicit reset for the structural check.
    services = yaml.safe_load(contents.replace('build: !reset null', 'build: null'))['services']
    assert services['workspace']['build'] is None
    assert set(services) == {'workspace', 'native-inventory-publisher'}
    web = services['workspace']
    assert {x['target'] for x in web['volumes']} == {
        '/run/kaori/inventory-publication-authority',
        '/run/kaori/inventory-publication',
    }
    assert all(x['read_only'] for x in web['volumes'])
    writer = services['native-inventory-publisher']
    assert not {'env_file', 'ports', 'depends_on'} & writer.keys()
    assert writer['profiles'] == ['local-inventory-publication']
    assert writer['read_only'] and writer['cap_drop'] == ['ALL']
    assert 'KAORI_LOCAL_INVENTORY_WRITER_TARGET' in writer['environment']
    assert all(material not in contents for material in ('flask-signing', 'redis-clients', 'integration-keyring'))


@pytest.mark.parametrize('in_flight', [False, True])
def test_sigterm_drains_listener_and_same_socket_path_can_resume(tmp_path, in_flight):
    import os
    import socket
    import subprocess
    import sys
    from time import monotonic, sleep

    directory = tmp_path / 'publisher'
    directory.mkdir(mode=0o750)
    socket_path = directory / 'service.sock'
    code = r'''
from contextlib import nullcontext
import os
from pathlib import Path
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from scripts import inventory_native_publish as mod

path = Path(sys.argv[1])
scope = SimpleNamespace(writer_uid=os.geteuid())
mod.handoff.SOCKET_PATH = path
mod.handoff.publisher_scope = lambda: scope
mod.create_publisher_app = lambda: SimpleNamespace(app_context=nullcontext)
mod.db = SimpleNamespace(engine=SimpleNamespace(connect=lambda:
    nullcontext(SimpleNamespace(connection=SimpleNamespace(cursor=lambda: nullcontext(object()))))))
mod.runtime_guard = lambda _: None
mod.publisher_transport = lambda _: object()
def serve(channel, *_args, **_kwargs):
    mod._reserve(path.parent, "94f9bbce-95be-469f-8ac1-abc699ca41e6")
    (path.parent / "in-flight").touch()
    deadline = monotonic() + 8
    while not (path.parent / "complete").exists():
        if monotonic() >= deadline:
            raise RuntimeError("timed out waiting for test")
        sleep(.01)
    channel.sendall(b"done")
mod.handoff.serve_one = serve
sys.argv = [sys.argv[0]]
mod.main()
'''

    def wait_for(predicate):
        deadline = monotonic() + 8
        while not predicate() and monotonic() < deadline:
            sleep(0.03)
        assert predicate()

    for attempt in range(2):
        child = subprocess.Popen(
            [sys.executable, '-c', code, str(socket_path)],
            env=os.environ | {'APP_ENV': 'production', 'INTEGRATION_OPENBAO_CA_BUNDLE': '/qa/public-ca'},
        )
        try:
            wait_for(socket_path.is_socket)
            if in_flight and attempt == 0:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                    channel.settimeout(5)
                    channel.connect(str(socket_path))
                    wait_for((directory / 'in-flight').exists)
                    child.terminate()
                    assert child.poll() is None
                    (directory / 'complete').touch()
                    assert channel.recv(4) == b'done'
            else:
                child.terminate()
            assert child.wait(timeout=6) == 0
            assert not socket_path.exists()
            if in_flight:
                operation = '94f9bbce-95be-469f-8ac1-abc699ca41e6'
                assert (directory / f'{operation}.attempted').read_bytes() == b'attempted\n'
                with pytest.raises(FileExistsError):
                    listener._reserve(directory, operation)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
