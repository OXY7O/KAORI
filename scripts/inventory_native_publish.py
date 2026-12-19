"""Single-operation native publisher; no credential input from Flask, the CLI or the network peer."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import socket
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from flask import Flask
from sqlalchemy.engine import make_url

from app.bootstrap import inventory_publisher_operator as operator
from app.bootstrap.inventory_publisher_operator import InventoryPublisherReadback, publish_inventory_for_admitted_peer
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_handoff as handoff
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublisherEnrollment
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import (
    PUBLISHER_MAX_TTL_SECONDS,
    plan_inventory_publisher_enrollment,
)
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    _protected_runtime_key,
)
from app.security.authority_files import read_authority_file
from scripts.server_database_boundary import runtime_database_url, runtime_guard

PUBLISHER_KEY = '/run/kaori/inventory-publication-identity/publisher.pem'


def parse_scope(approved: handoff.PublicationIntent, data: object) -> LocalInventoryStoreIntent:
    if (
        not isinstance(data, dict)
        or set(data) != {'operation', 'provider_id', 'pod_cidr', 'service_cidr'}
        or data['operation'] != approved.operation
        or type(data['provider_id']) is not int
        or not 0 < data['provider_id'] < 2**31
        or any(not isinstance(data[key], str) or not 1 <= len(data[key]) <= 18 for key in ('pod_cidr', 'service_cidr'))
    ):
        raise ValueError('Publisher scope not qualified')
    pods = ipaddress.IPv4Network(data['pod_cidr'])
    services = ipaddress.IPv4Network(data['service_cidr'])
    if (
        not pods.is_private
        or not services.is_private
        or pods.overlaps(services)
        or str(pods) != data['pod_cidr']
        or str(services) != data['service_cidr']
    ):
        raise ValueError('Publisher network ranges not qualified')
    return LocalInventoryStoreIntent(
        approved.connection, data['provider_id'], approved.cluster, 'kaori-automation', str(pods), str(services)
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
    if handoff.intent() != approved or transport.endpoint != operator.native.ENDPOINT or transport.namespace:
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
    if status != 200 or not isinstance(auth, dict) or auth.get('policies') != [plan['policy_name']]:
        raise ValueError('Publisher login rejected')
    token = auth.get('client_token')
    if not isinstance(token, str) or not 1 <= len(token) <= 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError('Publisher returned invalid credential')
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
    try:
        return publish_inventory_for_admitted_peer(
            approved, intent=scope, enrollment=enrollment, token=token, transport=transport
        )
    finally:
        retire(approved, transport, token)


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
    url = make_url(runtime_database_url())
    if (
        url.drivername not in ('postgresql', 'postgresql+psycopg2')
        or url.username != 'kaori_runtime'
        or url.host != 'postgres'
        or url.port not in (None, 5432)
        or url.database != 'kaori'
    ):
        raise ValueError('Publisher database runtime identity not qualified')
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='production',
        SQLALCHEMY_DATABASE_URI=url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={'pool_pre_ping': True, 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    return app


def launch(approved: handoff.PublicationIntent) -> None:
    raw = read_authority_file(handoff.AUTHORITY, 'publisher-scope.json', max_bytes=1024)
    if raw is None:
        raise ValueError('Publisher scope unavailable')
    scope = parse_scope(approved, json.loads(raw, object_pairs_hook=handoff._unique_pairs))
    path = handoff.SOCKET_PATH
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != approved.writer_uid
        or stat.S_IMODE(parent.st_mode) != 0o750
        or handoff.intent() != approved
        or not os.getenv('INTEGRATION_OPENBAO_CA_BUNDLE', '').strip()
    ):
        raise ValueError('Publisher socket directory or trust not qualified')
    app = create_publisher_app()
    with app.app_context(), db.engine.connect() as connection, connection.connection.cursor() as cursor:
        runtime_guard(cursor)
    transport = operator.native._transport(approved.cluster)
    with app.app_context(), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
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
                or info.st_uid != approved.writer_uid
                or stat.S_IMODE(info.st_mode) != 0o660
            ):
                raise ValueError('Publisher socket not qualified')
            _reserve(path.parent, approved.operation)
            server.listen(1)
            server.settimeout(max(1, min(120, (approved.expires - datetime.now(UTC)).total_seconds())))
            channel, _ = server.accept()
            remove_bound_socket(path, identity)
            with channel:
                handoff.serve_one(channel, approved, publish=lambda admitted: publish_once(admitted, scope, transport))
        finally:
            remove_bound_socket(path, identity)


def main() -> None:
    try:
        approved = handoff.intent()
        if (
            sys.argv[1:]
            or os.getenv('APP_ENV') != 'production'
            or approved is None
            or not approved.current()
            or os.geteuid() != approved.writer_uid
        ):
            raise ValueError('Publisher authority unavailable')
        launch(approved)
        print('INVENTORY_PUBLISH_READBACK=PASS; writer retired; no execution authorized')
    except Exception:
        raise SystemExit('Inventory publication not confirmed; preserve the attempt and review native audit.') from None


if __name__ == '__main__':
    main()
