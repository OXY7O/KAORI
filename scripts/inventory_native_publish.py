"""Connection-scoped native publisher; no credential input from Flask, the CLI or the network peer."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import signal
import socket
import stat
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_OID, uuid4, uuid5

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from flask import Flask
from sqlalchemy.engine import make_url

from app.bootstrap import inventory_publisher_operator as operator
from app.bootstrap.inventory_publisher_operator import InventoryPublisherReadback, publish_inventory_for_admitted_peer
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_handoff as handoff
from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import editor_publication_deadline
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_audit import dispatch_inventory_approval
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublisherEnrollment
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import (
    PUBLISHER_MAX_TTL_SECONDS,
    plan_inventory_publisher_enrollment,
)
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    _protected_runtime_key,
)
from scripts.server_database_boundary import runtime_database_url, runtime_guard

PUBLISHER_KEY = '/run/kaori/inventory-publication-identity/publisher.pem'


def resolve_operation(
    dispatch: handoff.PublicationDispatch,
) -> tuple[handoff.PublicationIntent, LocalInventoryStoreIntent]:
    try:
        return resolve_operation_snapshot(dispatch, now=datetime.now(UTC))
    finally:
        db.session.rollback()


def resolve_operation_snapshot(
    dispatch: handoff.PublicationDispatch, *, now: datetime,
) -> tuple[handoff.PublicationIntent, LocalInventoryStoreIntent]:
    """Derive candidate inputs in the caller-owned transaction; not authorization."""
    if handoff.publisher_scope() != dispatch.scope:
        raise ValueError('Publisher scope unavailable')
    scoped = dispatch.scope
    fingerprint, pod, service, expiry = dispatch_inventory_approval(
        scoped.connection, requester_id=dispatch.actor, expected_review_id=dispatch.review_event, now=now
    )
    pods, services = ipaddress.IPv4Network(pod), ipaddress.IPv4Network(service)
    if (
        not pods.is_private
        or not services.is_private
        or pods.overlaps(services)
        or str(pods) != pod
        or str(services) != service
    ):
        raise ValueError('Approved network ranges not qualified')
    operation = uuid5(NAMESPACE_OID, f'kaori:inventory:{scoped.cluster}:{scoped.connection}:{dispatch.review_event}')
    intent = handoff.PublicationIntent(str(operation), dispatch, fingerprint, min(expiry, now + timedelta(minutes=5)))
    return intent, LocalInventoryStoreIntent(
        scoped.connection, scoped.provider_id, scoped.cluster, 'kaori-automation', pod, service
    )


def _jwt(claims: dict[str, object], key: rsa.RSAPrivateKey) -> str:
    def b64(data: bytes) -> bytes:
        return base64.urlsafe_b64encode(data).rstrip(b'=')

    payload = json.dumps(claims, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    signed = b64(b'{"alg":"RS256","typ":"JWT"}') + b'.' + b64(payload)
    return (signed + b'.' + b64(key.sign(signed, padding.PKCS1v15(), hashes.SHA256()))).decode('ascii')


def acquire(
    approved: handoff.PublicationIntent,
    scope: LocalInventoryStoreIntent,
    transport: KV2HTTPTransport,
) -> tuple[InventoryPublisherEnrollment, str]:
    if not approved.current() or transport.endpoint != operator.native.ENDPOINT or transport.namespace:
        raise ValueError('Publisher identity unavailable')
    key = _protected_runtime_key(PUBLISHER_KEY)
    reference = InventoryStoreReference(
        scope.provider_id, 'openbao', approved.cluster, scope.mount, approved.connection, approved.fingerprint
    )
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    plan = plan_inventory_publisher_enrollment(reference, public.decode('ascii'))
    now = int(datetime.now(UTC).timestamp())
    deadline = min(now + 30, int(approved.expires.timestamp()))
    if deadline <= now:
        raise ValueError('Publisher identity expired')
    issuer = plan['auth_config']['bound_issuer']
    assertion = _jwt(
        {
            'iss': issuer,
            'sub': issuer,
            'aud': plan['role_config']['bound_audiences'][0],
            'iat': now,
            'nbf': now,
            'exp': deadline,
            'jti': str(uuid4()),
            **plan['role_config']['bound_claims'],
        },
        key,
    )
    operator.native._require_current_cluster(transport, cluster_id=approved.cluster)
    status, response = transport._request(
        '/v1/auth/' + plan['auth_mount'] + '/login',
        method='POST',
        payload={'role': plan['role'], 'jwt': assertion},
    )
    auth = response.get('auth')
    if status != 200 or not isinstance(auth, dict):
        raise ValueError('Publisher login rejected')
    token = auth.get('client_token')
    if not isinstance(token, str) or not 1 <= len(token) <= 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError('Publisher returned invalid credential')
    if auth.get('policies') != [plan['policy_name']]:
        # A successful login may still issue a credential with unexpected
        # policy. Never use it for publication, and confirm self-retirement.
        retire(approved, transport, token)
        raise ValueError('Publisher login policy unqualified')
    duration = auth.get('lease_duration')
    if type(duration) is not int or not 0 < duration <= PUBLISHER_MAX_TTL_SECONDS:
        retire(approved, transport, token)
        raise ValueError('Publisher credential lifetime unqualified')
    return InventoryPublisherEnrollment(reference, plan['policy_name'], approved.expires), token


def retire(approved: handoff.PublicationIntent, transport: KV2HTTPTransport, token: str) -> None:
    operator.native._require_current_cluster(transport, cluster_id=approved.cluster)
    operator.native._write(transport, token, '/v1/auth/token/revoke-self', {})
    status, _ = transport._request('/v1/auth/token/lookup-self', token=token)
    if status != 403:
        raise ValueError('Publisher token retirement not confirmed')


def publish_once(
    approved: handoff.PublicationIntent, scope: LocalInventoryStoreIntent, transport: KV2HTTPTransport
) -> InventoryPublisherReadback:
    enrollment, token = acquire(approved, scope, transport)
    retirement_attempted = False

    def retire_credential() -> None:
        nonlocal retirement_attempted
        if retirement_attempted:
            raise ValueError('Publisher token retirement already attempted')
        retirement_attempted = True
        retire(approved, transport, token)

    try:
        return publish_inventory_for_admitted_peer(
            approved,
            intent=scope,
            enrollment=enrollment,
            token=token,
            transport=transport,
            retire_credential=retire_credential,
        )
    finally:
        # If provider publication failed early, the credential still needs
        # retirement. Never replay an attempted retirement with unclear outcome.
        if not retirement_attempted:
            retire_credential()


def remove_bound_socket(path: Path, identity: tuple[int, int]) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == identity:
        path.unlink()


def _reserve(directory: Path, operation: str) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        marker = os.open(
            operation + '.attempted', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
        with os.fdopen(marker, 'wb') as stream:
            stream.write(b'attempted\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)


def create_publisher_app() -> Flask:
    """Use only the protected native DB runtime material, not the web configuration."""
    if (
        os.getenv('APP_ENV') != 'production'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
        or 'DATABASE_URL' in os.environ
        or any(
            name in os.environ for name in ('KAORI_DB_MIGRATION_URL', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD')
        )
    ):
        raise ValueError('Publisher requires protected database runtime material')
    local_target = os.getenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET', '')
    if local_target and (
        re.fullmatch(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}', local_target) is None
        or os.getenv('KAORI_SERVER_NATIVE_TARGET')
        or os.getenv('DATABASE_MATERIAL_FILE') != '/run/kaori/inventory-database/postgresql-runtime.json'
    ):
        raise ValueError('Local publisher requires a qualified private database envelope')
    url = make_url(runtime_database_url())
    if (
        url.drivername not in ('postgresql', 'postgresql+psycopg2')
        or url.username != 'kaori_runtime'
        or url.host != ('db' if local_target else 'postgres')
        or url.port not in (None, 5432)
        or url.database != 'kaori'
    ):
        raise ValueError('Publisher database runtime identity not qualified')
    if local_target:
        settings = {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
        if any(settings.get(name) != value for name, value in url.query.items()):
            raise ValueError('Local publisher requires the pinned PostgreSQL TLS configuration')
        url = url.set(query=settings)
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='production',
        SQLALCHEMY_DATABASE_URI=url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={'pool_pre_ping': True, 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    return app


def publisher_transport(scope: handoff.PublisherScope) -> KV2HTTPTransport:
    """Use the writer's trust boundary, not the web startup material."""
    endpoint = operator.native.ENDPOINT
    origin_env = 'INTEGRATION_OPENBAO_ALLOWED_ORIGINS'
    ca_env = 'INTEGRATION_OPENBAO_CA_BUNDLE'
    if (
        os.getenv('APP_ENV') != 'production'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != endpoint
        or os.getenv(origin_env) != endpoint
        or os.getenv(ca_env) != '/run/kaori/inventory-provider-ca.crt'
        or os.geteuid() != scope.writer_uid
        or handoff.publisher_scope() != scope
    ):
        raise ValueError('Publisher TLS or deployment scope is not qualified')
    transport = KV2HTTPTransport(
        endpoint=endpoint,
        policy=KV2TransportPolicy(provider_label='OpenBao', allowed_origins_env=origin_env, ca_bundle_env=ca_env),
    )
    operator.native._require_current_cluster(transport, cluster_id=scope.cluster)
    return transport


def dispatch_ready(
    dispatch: handoff.PublicationDispatch, directory: Path, *, require_editor_grant: bool,
) -> bool:
    """Read the current decision, authority and attempt marker without reserving."""
    try:
        approved, _ = resolve_operation(dispatch)
        if require_editor_grant and editor_publication_deadline(approved, now=datetime.now(UTC)) is None:
            return False
        if re.fullmatch(r'[0-9a-f-]{36}', approved.operation) is None:
            return False
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.stat(approved.operation + '.attempted', dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return True
        finally:
            os.close(fd)
        return False
    except (OSError, ValueError):
        return False


def process_dispatch(
    dispatch: handoff.PublicationDispatch,
    directory: Path,
    transport: KV2HTTPTransport,
    *,
    require_editor_grant: bool,
) -> InventoryPublisherReadback:
    approved, intent = resolve_operation(dispatch)
    if require_editor_grant:
        deadline = editor_publication_deadline(approved, now=datetime.now(UTC))
        if deadline is None:
            raise ValueError('Independent inventory publication grant required')
        approved = replace(approved, expires=deadline)
    _reserve(directory, approved.operation)
    return publish_once(approved, intent, transport)


def launch(
    scope: handoff.PublisherScope,
    *,
    shutdown_requested: Callable[[], bool],
    require_editor_grant: bool = False,
) -> None:
    path = handoff.SOCKET_PATH
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != scope.writer_uid
        or stat.S_IMODE(parent.st_mode) != 0o750
        or handoff.publisher_scope() != scope
        or not os.getenv('INTEGRATION_OPENBAO_CA_BUNDLE', '').strip()
    ):
        raise ValueError('Publisher socket directory or trust not qualified')
    app = create_publisher_app()
    with app.app_context(), db.engine.connect() as connection, connection.connection.cursor() as cursor:
        runtime_guard(cursor)
    transport = publisher_transport(scope)

    def handle(dispatch: handoff.PublicationDispatch) -> InventoryPublisherReadback:
        with app.app_context():
            return process_dispatch(dispatch, path.parent, transport, require_editor_grant=require_editor_grant)

    def status(dispatch: handoff.PublicationDispatch) -> bool:
        with app.app_context():
            return dispatch_ready(dispatch, path.parent, require_editor_grant=require_editor_grant)

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        old_mask = os.umask(0o117)
        try:
            server.bind(str(path))
        finally:
            os.umask(old_mask)
        info = path.lstat()
        identity = (info.st_dev, info.st_ino)
        try:
            if (
                not stat.S_ISSOCK(info.st_mode)
                or info.st_uid != scope.writer_uid
                or stat.S_IMODE(info.st_mode) != 0o660
            ):
                raise ValueError('Publisher socket not qualified')
            server.listen(4)
            server.settimeout(2)
            while not shutdown_requested() and handoff.publisher_scope() == scope:
                try:
                    channel, _ = server.accept()
                except TimeoutError:
                    continue
                with channel:
                    if shutdown_requested():
                        break
                    try:
                        handoff.serve_one(channel, scope, publish=handle, status=status)
                    except Exception:
                        print('Inventory publication not confirmed; review native audit before retry.', file=sys.stderr)
        finally:
            remove_bound_socket(path, identity)


def main() -> None:
    try:
        scope = handoff.publisher_scope()
        if (
            sys.argv[1:] not in ([], ['--editor-bridge'])
            or os.getenv('APP_ENV') != 'production'
            or scope is None
            or os.geteuid() != scope.writer_uid
        ):
            raise ValueError('Publisher authority unavailable')
        stopping = False

        def request_shutdown(_signum, _frame) -> None:
            # Let an admitted in-flight transaction retire its scoped credential.
            # Do not accept another job after the process has been asked to stop.
            nonlocal stopping
            stopping = True

        previous = signal.signal(signal.SIGTERM, request_shutdown)
        try:
            launch(scope, shutdown_requested=lambda: stopping, require_editor_grant=sys.argv[1:] == ['--editor-bridge'])
        finally:
            signal.signal(signal.SIGTERM, previous)
    except Exception:
        raise SystemExit('Inventory publication not confirmed; preserve the attempt and review native audit.') from None


if __name__ == '__main__':
    main()
