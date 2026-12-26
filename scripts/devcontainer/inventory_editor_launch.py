"""Entrypoints for the installed editor-mode receiver and independent reviewer."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sys
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import time
from urllib.parse import urlsplit

from flask import Flask
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.exc import SQLAlchemyError

from app.bootstrap.automation_operations import register_automation_provider_operations
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import DIRECTORY as INBOX
from app.infrastructure_automation.kubernetes.inventory_document import pilot_networks
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublicationDispatch, publisher_scope
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.infrastructure_automation.provider_operations import AUTOMATION_PROVIDER_OPERATIONS_EXTENSION
from app.integrations.secrets_management.secrets_pki.providers.automation_inventory_store import (
    resolve_inventory_provider,
)
from app.security.authority_files import read_authority_file
from app.security.inventory_reviewer_locks import qualify_reviewer_database_material
from app.security.protected_startup_material import parse_version, read_protected_material
from scripts.devcontainer.inventory_editor_decision_ipc import (
    deliver_inventory_decision,
    observe_pending_inventory_binding,
    observe_pending_inventory_snapshot,
    serve_pending_decision,
)
from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding
from scripts.devcontainer.inventory_editor_reviewer_tls import CANONICAL_REVIEWER_HOST, REVIEWER_HOST, _check
from scripts.devcontainer.inventory_editor_runtime import (
    await_canonical_maker_readiness,
    observe_canonical_maker_activity,
    pending_publication_handoff,
    receiver_for_pending_review,
    receiver_for_review,
    reviewer_for_review,
)
from scripts.inventory_native_publish import create_publisher_app

CONFIG = Path('/run/kaori/editor-inventory-review')
CHANNEL = Path('/run/kaori/editor-inventory-channel')
CUSTODY = Path('/run/kaori/editor-inventory-custody')
REVIEWER_UID = 1202
REVIEWER_GID = 1202
AUTHENTICATION_UID = 1203
AUTHENTICATION_STARTUP = Path('/run/kaori/inventory-authentication/startup')
AUTHENTICATION_DATABASE_MATERIAL = '/run/kaori/inventory-authentication/postgresql-runtime.json'
CANONICAL_AUTHENTICATION_SESSION = '/run/kaori/inventory-authentication/canonical-session.json'
CANONICAL_PROOF_DATABASE_MATERIAL = '/run/kaori/inventory-authentication/canonical-proof-db.json'
DECISION_CHANNEL = Path('/run/kaori/editor-inventory-decision')
PENDING_SIGNER_CUSTODY = Path('/run/kaori/editor-pending-signer')
PENDING_GRANT_SOCKET = Path('/run/kaori/editor-pending-grant/grant.sock')


def read_review() -> tuple[ReviewerBinding, PublicationDispatch, str]:
    raw = read_authority_file(CONFIG, 'review.json', max_bytes=1024)
    scope = publisher_scope()
    if raw is None or scope is None:
        raise ValueError('No isolated inventory review configuration.')
    record = json.loads(raw, object_pairs_hook=_unique_pairs)
    ids = ('actor', 'review_event', 'reviewer_id', 'connection', 'provider_id')
    if (
        type(record) is not dict
        or set(record) != {*ids, 'schema', 'project', 'cluster', 'tls_sha256'}
        or record['schema'] != 'kaori.inventory.editor_runtime.v1'
        or any(type(record[key]) is not int or not 0 < record[key] < 2**63 for key in ids)
        or record['actor'] == record['reviewer_id']
        or (record['connection'], record['provider_id'], record['cluster'])
        != (scope.connection, scope.provider_id, scope.cluster)
        or REVIEWER_UID in (scope.web_uid, scope.writer_uid)
        or not isinstance(record['project'], str)
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', record['project'])
        or record['project'] != os.getenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET')
        or not isinstance(record['tls_sha256'], str)
        or not re.fullmatch(r'[a-f0-9]{64}', record['tls_sha256'])
    ):
        raise ValueError('Protected inventory review configuration does not match the active target.')
    binding = ReviewerBinding(record['project'], scope.cluster, scope.connection, record['reviewer_id'])
    return binding, PublicationDispatch(scope, record['actor'], record['review_event']), record['tls_sha256']


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError('Duplicate protected receiver field.')
        values[key] = value
    return values


def receiver_request_scope(binding: ReviewerBinding, dispatch: PublicationDispatch) -> dict[str, int | str]:
    """Canonical fields shared by the protected producer and launcher."""
    return {
        'schema': 'kaori.inventory.editor_receiver_request.v1',
        'project': binding.project, 'cluster': dispatch.scope.cluster, 'connection': dispatch.scope.connection,
        'provider_id': dispatch.scope.provider_id, 'actor': dispatch.actor, 'reviewer_id': binding.reviewer_id,
        'review_event': dispatch.review_event,
    }


def read_receiver_request(binding: ReviewerBinding, dispatch: PublicationDispatch) -> int:
    raw = read_authority_file(CONFIG, 'receiver.json', max_bytes=1024)
    if raw is None:
        raise ValueError('Installer has not bound the exact receiver request.')
    record = json.loads(raw, object_pairs_hook=_unique_pairs)
    expected = receiver_request_scope(binding, dispatch)
    if not isinstance(record, dict) or set(record) != {*expected, 'request_event'} or any(
        type(record[key]) is not type(value) or record[key] != value for key, value in expected.items()
    ):
        raise ValueError('Installer receiver request does not match the protected review.')
    original = record['request_event']
    if type(original) is not int or not 0 < original < dispatch.review_event:
        raise ValueError('Installer receiver request is invalid.')
    return original


def qualify_receiver_database_material(payload: object) -> URL:
    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'DATABASE_URL'}
        or payload['schema'] != 'kaori.inventory.editor_receiver_database.v1'
        or not isinstance(payload['DATABASE_URL'], str)
    ):
        raise ValueError('Receiver database material is unqualified.')
    try:
        url = make_url(payload['DATABASE_URL'])
        if (
            url.drivername not in ('postgresql', 'postgresql+psycopg2')
            or url.username != 'kaori_inventory_receiver'
            or not url.password or url.host != 'db' or url.port not in (None, 5432) or url.database != 'kaori'
            or dict(url.query) != {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
        ):
            raise ValueError()
        return url
    except Exception:
        raise ValueError('Receiver database material is unqualified.') from None


def verify_receiver_privileges(connection: Connection) -> None:
    """Check effective DB authority, including grants inherited from PUBLIC."""
    try:
        eligible = connection.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_roles r
                WHERE r.rolname = 'kaori_inventory_receiver'
                  AND r.rolname = current_user AND r.rolname = session_user
                  AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                                           OR r.rolreplication OR r.rolbypassrls)
                  AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid)
            )
            AND current_setting('transaction_read_only') = 'on'
            AND NOT has_database_privilege(current_database(), 'CREATE')
            AND NOT EXISTS (
                SELECT 1 FROM pg_namespace n
                WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                  AND has_schema_privilege(n.oid, 'CREATE')
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                  AND (
                    CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'USAGE,UPDATE')
                    WHEN c.relkind IN ('r', 'p', 'v', 'm', 'f') THEN
                         has_table_privilege(c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                         OR has_any_column_privilege(c.oid, 'INSERT,UPDATE')
                         OR EXISTS (
                             SELECT 1 FROM pg_attribute a
                             WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                               AND a.attname ~* '(password|secret|token|credential|private_key)'
                               AND has_column_privilege(c.oid, a.attnum, 'SELECT')
                         )
                    ELSE false END
                  )
            )
        """))
    except SQLAlchemyError:
        raise ValueError('Receiver database privileges could not be verified.') from None
    if eligible is not True:
        raise ValueError('Receiver database privileges are not permitted.')


def create_receiver_app() -> Flask:
    material = '/run/kaori/inventory-database/postgresql-runtime.json'
    if (
        os.getenv('APP_ENV') != 'development'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
        or os.getenv('DATABASE_MATERIAL_FILE') != material
        or any(name in os.environ for name in (
            'DATABASE_URL', 'KAORI_DB_MIGRATION_URL', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD',
        ))
    ):
        raise ValueError('Receiver requires a protected Development database context.')
    value = read_protected_material(material, version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')))
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='development', SQLALCHEMY_DATABASE_URI=qualify_receiver_database_material(value),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={
            'pool_pre_ping': True, 'connect_args': {'connect_timeout': 5, 'options': '-c default_transaction_read_only=on'},
        },
    )
    db.init_app(app)
    with app.app_context():
        try:
            with db.engine.connect() as connection:
                verify_receiver_privileges(connection)
        except SQLAlchemyError:
            raise ValueError('Receiver database privileges could not be verified.') from None
    register_automation_provider_operations(app)
    operations = app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION]
    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = replace(
        operations, resolve_inventory_provider=partial(resolve_inventory_provider, metadata_only=True),
    )
    return app



def create_pending_reviewer_database_app() -> Flask:
    """Configure only the installed reviewer database, without starting a service."""
    material = '/run/kaori/inventory-database/postgresql-runtime.json'
    if (
        os.getenv('APP_ENV') != 'development'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
        or os.getenv('DATABASE_MATERIAL_FILE') != material
        or any(name in os.environ for name in (
            'DATABASE_URL', 'KAORI_DB_MIGRATION_URL', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD',
        ))
    ):
        raise ValueError('Reviewer requires a protected Development database context.')
    value = read_protected_material(material, version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')))
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='development', SQLALCHEMY_DATABASE_URI=qualify_reviewer_database_material(value),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={'pool_pre_ping': True, 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    register_automation_provider_operations(app)
    operations = app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION]
    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = replace(
        operations, resolve_inventory_provider=partial(resolve_inventory_provider, metadata_only=True),
    )
    return app


def _serve_reviewer(app, certificate: Path, key: Path) -> None:
    from gunicorn.app.base import BaseApplication

    class ReviewerServer(BaseApplication):
        def load_config(self):
            for name, value in {
                # A browser can hold an idle TLS connection while opening
                # another for navigation. Keep one isolated process with a
                # bounded thread pool; decision authority remains in its IPC.
                'bind': '127.0.0.1:5444', 'workers': 1, 'threads': 8, 'worker_class': 'gthread',
                'worker_connections': 16,
                'timeout': 20, 'graceful_timeout': 3, 'forwarded_allow_ips': '',
                'secure_scheme_headers': {}, 'accesslog': None,
                'certfile': str(certificate), 'keyfile': str(key), 'reload': False,
            }.items():
                self.cfg.set(name, value)

        def load(self):
            return app

    ReviewerServer().run()



def read_pending_decision() -> PendingReviewerRequest:
    raw = read_authority_file(CONFIG, 'pending.json', max_bytes=1024)
    scope = publisher_scope()
    if raw is None or scope is None:
        raise ValueError('No protected pending inventory review.')
    record = json.loads(raw, object_pairs_hook=_unique_pairs)
    fields = {'schema', 'project', 'cluster', 'connection', 'provider_id', 'maker_id', 'checker_id',
              'request_event_id', 'request_fingerprint', 'pod_cidr', 'service_cidr'}
    if (
        type(record) is not dict or set(record) != fields
        or record['schema'] != 'kaori.inventory.pending_reviewer.v1'
        or not isinstance(record['project'], str)
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', record['project'])
        or record['project'] != os.getenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET')
        or type(record['connection']) is not int or type(record['provider_id']) is not int
        or (record['cluster'], record['connection'], record['provider_id'])
        != (scope.cluster, scope.connection, scope.provider_id)
        or os.getenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID') != str(scope.provider_id)
        or os.getenv('KAORI_LOCAL_INVENTORY_KV_MOUNT') != 'kaori-automation'
        or {REVIEWER_UID, AUTHENTICATION_UID}.intersection((scope.web_uid, scope.writer_uid))
    ):
        raise ValueError('Pending review does not match the installer scope.')
    pod, service = pilot_networks(record['pod_cidr'], record['service_cidr'])
    return PendingReviewerRequest(
        LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
                                 str(pod), str(service)),
        record['maker_id'], record['checker_id'], record['request_event_id'], record['request_fingerprint'],
    )


def create_canonical_inventory_review_app() -> Flask:
    """Launch canonical KAORI in the installer-qualified immutable workspace.

    Only the existing request-bound session material and decision socket are
    delivered here. Canonical startup loads its own keyring; the Reviewer and
    publisher never receive it. Deployment must independently qualify the
    immutable source, exclusive listener and socket peer before serving.
    """
    from app import create_app
    from app.access.authentication.protected_review_session import ProtectedInventoryReviewSession
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
        CanonicalInventoryReviewAuthority,
    )

    scope = publisher_scope()
    if (
        scope is None or scope.web_uid != 1000 or scope.writer_uid == scope.web_uid
        or (os.geteuid(), os.getegid()) != (scope.web_uid, scope.web_uid)
        or os.getenv('KAORI_LOCAL_REVIEW_IMMUTABLE') != '1'
        or not os.statvfs('/').f_flag & os.ST_RDONLY
        or not os.statvfs(CANONICAL_AUTHENTICATION_SESSION).f_flag & os.ST_RDONLY
    ):
        raise ValueError('Immutable canonical Authentication runtime is not qualified.')
    pending = read_pending_decision()
    material = read_protected_material(
        CANONICAL_AUTHENTICATION_SESSION, version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')),
    )
    if (
        type(material) is not dict
        or set(material) != {'schema', 'connection', 'checker_id', 'request_event_id',
                             'request_fingerprint', 'session_key'}
        or material['schema'] != 'kaori.inventory.canonical_review_session.v1'
        or any(type(material[field]) is not int for field in ('connection', 'checker_id', 'request_event_id'))
        or (material['connection'], material['checker_id'], material['request_event_id'], material['request_fingerprint'])
        != (pending.intent.connection_id, pending.checker_id, pending.request_event_id, pending.request_fingerprint)
        or type(material['session_key']) is not str or re.fullmatch(r'[a-f0-9]{64}', material['session_key']) is None
    ):
        raise ValueError('Immutable canonical Authentication session binding is not qualified.')
    if not os.statvfs(CANONICAL_PROOF_DATABASE_MATERIAL).f_flag & os.ST_RDONLY:
        raise ValueError('Immutable canonical proof database material is required.')
    proof_db = _create_qualified_authentication_database_app(qualify_pending_authentication_database_material(
        read_protected_material(CANONICAL_PROOF_DATABASE_MATERIAL,
                                version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION'))),
    ))
    observe = partial(
        observe_pending_inventory_snapshot, DECISION_CHANNEL,
        reviewer_uid=REVIEWER_UID, authentication_uid=scope.web_uid,
    )
    application = create_app(
        _protected_inventory_session=ProtectedInventoryReviewSession(
            session_key=bytes.fromhex(material['session_key']), connection_id=pending.intent.connection_id,
            checker_id=pending.checker_id, request_event_id=pending.request_event_id,
            request_fingerprint=pending.request_fingerprint,
        ),
        _protected_inventory_authority=CanonicalInventoryReviewAuthority(
            intent=pending.intent, checker_id=pending.checker_id, request_event_id=pending.request_event_id,
            request_fingerprint=pending.request_fingerprint,
            observe_snapshot=observe,
            confirm_identity=partial(confirm_canonical_inventory_identity, proof_db, pending, observe),
            deliver_decision=partial(
                deliver_inventory_decision, DECISION_CHANNEL,
                reviewer_uid=REVIEWER_UID, authentication_uid=scope.web_uid,
            ),
        ),
    )
    # The canonical application is still the sole credential/keyring owner.
    # Share its loaded keyring and login budget only with the internal,
    # HTTP-less context for the existing restricted DB role.
    for name in ('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'SECRET_KEY', 'AUTH_LOGIN_BUDGET_PHASE',
                 'AUTH_LOGIN_BUDGET_KEY', 'RATELIMIT_STORAGE_URI', 'RATELIMIT_ENABLED',
                 'RATELIMIT_SWALLOW_ERRORS', 'RATELIMIT_IN_MEMORY_FALLBACK_ENABLED',
                 'RATELIMIT_IN_MEMORY_FALLBACK', 'AUTH_LOGIN_ORIGIN_BUDGET_ENABLED'):
        proof_db.config[name] = application.config.get(name)
    proof_db.extensions['kaori_integration_keyring'] = application.extensions['kaori_integration_keyring']
    return application


def confirm_canonical_inventory_identity(database_app, pending, observe_snapshot, *, expected_observation, **arguments):
    """Issue only a request-bound proof using the already-restricted Authentication role."""
    from app.access.authentication.action_proof import ActionProofDenied
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
        confirm_inventory_approval_identity,
    )
    from app.security.inventory_reviewer_locks import uses_authentication_lock_boundary

    def observe_binding(**identity):
        binding, expiry, _ = observe_snapshot(**identity)
        if (binding, expiry) != expected_observation:
            raise ActionProofDenied('Protected canonical reviewer observation changed.')
        return binding, expiry

    with database_app.app_context():
        if not uses_authentication_lock_boundary():
            raise ActionProofDenied('Protected Authentication database is required.')
        return confirm_inventory_approval_identity(pending.intent, **arguments, observe_binding=observe_binding)


def qualify_pending_authentication_database_material(payload: object) -> URL:
    """Match the dedicated installer envelope and exact bundled verified-TLS target."""
    error = 'Pending Authentication database material is unqualified.'
    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'DATABASE_URL'}
        or payload['schema'] != 'kaori.inventory.editor_authentication_database.v1'
        or type(payload['DATABASE_URL']) is not str
    ):
        raise ValueError(error)
    try:
        url = make_url(payload['DATABASE_URL'])
        if (
            url.drivername != 'postgresql' or url.username != 'kaori_inventory_authentication'
            or not url.password or url.host != 'db' or url.port != 5432 or url.database != 'kaori'
            or dict(url.query) != {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
        ):
            raise ValueError()
        return url
    except Exception:
        raise ValueError(error) from None


def read_pending_authentication_database_url() -> URL:
    """Read only the protected installer material; never select another DB role."""
    if (
        (os.geteuid(), os.getegid()) != (AUTHENTICATION_UID, AUTHENTICATION_UID)
        or os.getenv('APP_ENV') != 'development'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
        or os.getenv('DATABASE_MATERIAL_FILE') != AUTHENTICATION_DATABASE_MATERIAL
        or any(name in os.environ for name in (
            'DATABASE_URL', 'KAORI_DB_MIGRATION_URL', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD',
        ))
    ):
        raise ValueError('Pending Authentication requires a protected Development database context.')
    material = read_protected_material(
        AUTHENTICATION_DATABASE_MATERIAL, version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')),
    )
    return qualify_pending_authentication_database_material(material)


def create_pending_authentication_database_app() -> Flask:
    """Build only the scoped database context, without exposing an HTTP service."""
    return _create_qualified_authentication_database_app(read_pending_authentication_database_url())


def _create_qualified_authentication_database_app(uri: URL) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='development', SQLALCHEMY_DATABASE_URI=uri, SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={'pool_pre_ping': True, 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    try:
        with app.app_context(), db.engine.connect() as connection:
            eligible = connection.scalar(text("""
                SELECT current_user = 'kaori_inventory_authentication'
                    AND session_user = current_user
                    AND current_database() = 'kaori'
                    AND NOT pg_is_in_recovery()
                    AND r.rolcanlogin
                    AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                             OR r.rolreplication OR r.rolbypassrls OR r.rolinherit)
                    AND d.datdba <> r.oid
                    AND NOT EXISTS (SELECT 1 FROM pg_auth_members AS m WHERE m.member = r.oid)
                    AND EXISTS (SELECT 1 FROM pg_stat_ssl AS s WHERE s.pid = pg_backend_pid() AND s.ssl)
                    AND current_setting('search_path') = 'pg_catalog, kaori_pending_inventory_auth, pg_temp'
                    AND has_schema_privilege(r.oid, 'kaori_pending_inventory_auth', 'USAGE')
                    AND NOT has_schema_privilege(r.oid, 'kaori_pending_inventory_auth', 'CREATE')
                    AND NOT has_schema_privilege(r.oid, 'public', 'CREATE')
                    AND EXISTS (
                        SELECT 1 FROM pg_class AS c JOIN pg_namespace AS n ON c.relnamespace = n.oid
                        WHERE n.nspname = 'public' AND c.relname = 'audit_events'
                            AND NOT has_any_column_privilege(r.oid, c.oid, 'SELECT, INSERT, UPDATE')
                            AND NOT has_table_privilege(r.oid, c.oid, 'DELETE, TRUNCATE')
                    )
                FROM pg_roles AS r JOIN pg_database AS d ON d.datname = current_database()
                WHERE r.rolname = current_user
            """))
    except SQLAlchemyError:
        raise ValueError('Pending Authentication database privileges could not be verified.') from None
    if eligible is not True:
        raise ValueError('Pending Authentication database privileges are not permitted.')
    return app


def create_pending_authentication_surface(
    *, database_app: Flask, session_key: bytes, canonical_browser: bool = False,
) -> Flask:
    """Wire the isolated Authentication process to the installed pending reviewer.

    The installer supplies the independently qualified Authentication database
    app and session material. Approval always crosses the existing protected
    socket; this adapter has no local decision or publication fallback.
    """
    if (os.geteuid(), os.getegid()) != (AUTHENTICATION_UID, AUTHENTICATION_UID):
        raise ValueError('Pending Authentication process identity refused.')
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
        confirm_inventory_approval_identity,
    )
    from scripts.devcontainer.inventory_editor_reviewer_session import create_login_enabled_pending_reviewer_app

    pending = read_pending_decision()
    observe_binding = partial(
        observe_pending_inventory_binding, DECISION_CHANNEL, reviewer_uid=REVIEWER_UID,
        authentication_uid=AUTHENTICATION_UID,
    )
    return create_login_enabled_pending_reviewer_app(
        database_app=database_app,
        pending=pending,
        session_key=session_key,
        canonical_browser=canonical_browser,
        observe_snapshot=partial(
            observe_pending_inventory_snapshot, DECISION_CHANNEL, reviewer_uid=REVIEWER_UID,
            authentication_uid=AUTHENTICATION_UID,
        ),
        confirm_identity=partial(confirm_inventory_approval_identity, observe_binding=observe_binding),
        handoff_decision=partial(
            deliver_inventory_decision,
            DECISION_CHANNEL,
            reviewer_uid=REVIEWER_UID,
            authentication_uid=AUTHENTICATION_UID,
        ),
    )


def _pending_authentication_startup(
    *, material: object, observation: object, project: str, request_fingerprint: str, now: int,
    exclusive: bool = False, workspace_image: str | None = None,
) -> tuple[bytes, bytes, str, str, bool]:
    from app.access.authentication.login_protection import WINDOW_SECONDS

    error = 'Pending Authentication startup or independent overlap observation is not qualified.'
    if (
        type(material) is not dict
        or set(material) != {'schema', 'session_key', 'budget_key', 'redis_uri'}
        or material['schema'] != 'kaori.inventory.editor_authentication_startup.v1'
        or any(type(material[k]) is not str for k in ('session_key', 'budget_key', 'redis_uri'))
        or re.fullmatch(r'[0-9a-f]{64}', material['session_key']) is None
        or re.fullmatch(r'[0-9a-f]{64}', material['budget_key']) is None
        or material['session_key'] == material['budget_key']
    ):
        raise ValueError(error)
    try:
        uri = urlsplit(material['redis_uri'])
        if (
            uri.scheme != 'redis' or uri.hostname != 'redis' or uri.port != 6379 or uri.path != '/2'
            or uri.username != 'kaori_inventory_authentication_budget' or not uri.password
            or uri.query or uri.fragment or len(material['redis_uri']) > 1024
        ):
            raise ValueError()
    except ValueError:
        raise ValueError(error) from None
    fields = {'schema', 'project', 'request_fingerprint', 'budget_sha256', 'redis_uri_sha256',
              'started_at', 'finished_at', 'restricted_acl_verified', 'tls_sha256', 'origin_budget'}
    if type(exclusive) is not bool or type(observation) is not dict:
        raise ValueError(error)
    if exclusive:
        # A separate protected controller must sustain exclusion throughout the
        # checker window. This receipt never asserts immutable web overlap.
        fields |= {'web_exclusion_verified', 'workspace_id', 'workspace_image', 'workspace_started_at'}
        schema = 'kaori.inventory.editor_authentication_exclusive_observation.v1'
        if (
            observation.get('web_exclusion_verified') is not True
            or type(workspace_image) is not str or re.fullmatch(r'sha256:[a-f0-9]{64}', workspace_image) is None
            or observation.get('workspace_image') != workspace_image
            or type(observation.get('workspace_id')) is not str
            or re.fullmatch(r'[a-f0-9]{64}', observation['workspace_id']) is None
            or type(observation.get('workspace_started_at')) is not str
            or not observation['workspace_started_at'].endswith('Z')
        ):
            raise ValueError(error)
        try:
            datetime.fromisoformat(observation['workspace_started_at'])
        except ValueError:
            raise ValueError(error) from None
    else:
        fields.add('web_overlap_verified')
        schema = 'kaori.inventory.editor_authentication_overlap_observation.v1'
        if workspace_image is not None or observation.get('web_overlap_verified') is not True:
            raise ValueError(error)
    budget_key = bytes.fromhex(material['budget_key'])
    if (
        type(observation) is not dict or set(observation) != fields
        or observation['schema'] != schema
        or observation['project'] != project or observation['request_fingerprint'] != request_fingerprint
        or observation['budget_sha256'] != sha256(budget_key).hexdigest()
        or observation['redis_uri_sha256'] != sha256(material['redis_uri'].encode()).hexdigest()
        or type(observation['started_at']) is not int or type(observation['finished_at']) is not int
        or observation['finished_at'] - observation['started_at'] < WINDOW_SECONDS
        or not 0 <= now - observation['finished_at'] <= WINDOW_SECONDS
        or observation['restricted_acl_verified'] is not True
        or type(observation['tls_sha256']) is not str
        or re.fullmatch(r'[a-f0-9]{64}', observation['tls_sha256']) is None
        or type(observation['origin_budget']) is not bool
    ):
        raise ValueError(error)
    return (bytes.fromhex(material['session_key']), budget_key, material['redis_uri'],
            observation['tls_sha256'], observation['origin_budget'])


def _run_pending_authentication(*, exclusive: bool = False) -> int:
    from app.access.authentication.login_protection import probe_shared_login_protection

    pending = read_pending_decision()
    filename = 'exclusive-observation.json' if exclusive else 'overlap-observation.json'
    proof = read_authority_file(AUTHENTICATION_STARTUP, filename, max_bytes=4096)
    if proof is None:
        raise ValueError('No independently measured pending Authentication overlap.')
    material = read_protected_material(
        str(AUTHENTICATION_STARTUP / 'authentication.json'),
        version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')),
    )
    project = os.environ['KAORI_LOCAL_INVENTORY_WRITER_TARGET']
    session_key, budget_key, redis_uri, tls_sha256, origin_enabled = _pending_authentication_startup(
        material=material, observation=json.loads(proof, object_pairs_hook=_unique_pairs),
        project=project, request_fingerprint=pending.request_fingerprint, now=int(time()),
        exclusive=exclusive,
        workspace_image=os.getenv('KAORI_LOCAL_AUTHENTICATION_EXCLUSIVE_WORKSPACE_IMAGE') if exclusive else None,
    )
    certificate, key = (AUTHENTICATION_STARTUP / name for name in ('tls.crt', 'tls.key'))
    openssl = shutil.which('openssl')
    host = CANONICAL_REVIEWER_HOST if exclusive else REVIEWER_HOST
    if openssl is None or _check(openssl, certificate, key, host=host) != tls_sha256:
        raise ValueError('Independent Authentication TLS pin was not qualified.')
    database_app = create_pending_authentication_database_app()
    database_app.config.update(
        RATELIMIT_STORAGE_URI=redis_uri, RATELIMIT_ENABLED=True,
        RATELIMIT_SWALLOW_ERRORS=False, RATELIMIT_IN_MEMORY_FALLBACK_ENABLED=False,
        AUTH_LOGIN_BUDGET_PHASE='dedicated', AUTH_LOGIN_BUDGET_KEY=budget_key,
        AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=origin_enabled,
    )
    try:
        with Redis.from_url(redis_uri, socket_connect_timeout=2, socket_timeout=2) as redis:
            if redis.acl_whoami() not in ('kaori_inventory_authentication_budget', b'kaori_inventory_authentication_budget'):
                raise ValueError('Pending Authentication Redis identity did not qualify.')
        with database_app.app_context():
            probe_shared_login_protection()
    except RedisError:
        raise ValueError('Pending Authentication Redis check failed.') from None
    app = create_pending_authentication_surface(
        database_app=database_app, session_key=session_key, canonical_browser=exclusive,
    )
    _serve_reviewer(app, certificate, key)
    return 0


def _run_pending_decision(*, with_publisher_handoff: bool = False, canonical_authority: bool = False) -> int:
    pending = read_pending_decision()
    database_app = create_pending_reviewer_database_app()
    handoff = None
    stopping = Event()
    restored_at: datetime | None = None

    def maker_restored(_signal, _frame):
        nonlocal restored_at
        if restored_at is None:
            restored_at = datetime.now(UTC)

    def wait_for_maker(intent, reviewed_at):
        return await_canonical_maker_readiness(
            intent, reviewed_at, restored=lambda: restored_at, stopping=stopping.is_set,
            observe=lambda restored, now: observe_canonical_maker_activity(intent.actor, restored, now),
        )

    peer = AUTHENTICATION_UID
    if canonical_authority:
        scope = publisher_scope()
        if scope is None or scope.web_uid != 1000 or scope.web_uid in (scope.writer_uid, REVIEWER_UID):
            raise ValueError('Canonical reviewer peer is not independently qualified.')
        # This role is projected only on the installer-owned canonical
        # decision channel; the existing listener verifies the exact GID
        # and each incoming kernel peer. The mutable editor has no mount.
        peer = scope.web_uid
    if with_publisher_handoff:
        scope = publisher_scope()
        if scope is None or not os.statvfs(PENDING_SIGNER_CUSTODY).f_flag & os.ST_RDONLY:
            raise ValueError('Pending publication requires independent read-only signer custody.')
        handoff = pending_publication_handoff(
            pending=pending, scope=scope, project=os.environ['KAORI_LOCAL_INVENTORY_WRITER_TARGET'],
            signer_custody=PENDING_SIGNER_CUSTODY, installer_socket=PENDING_GRANT_SOCKET,
            **({"await_maker": wait_for_maker} if canonical_authority else {}),
        )

    def stop(_signal, _frame):
        stopping.set()

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    if canonical_authority:
        previous[signal.SIGUSR1] = signal.signal(signal.SIGUSR1, maker_restored)
    try:
        return 0 if serve_pending_decision(
            directory=DECISION_CHANNEL, reviewer_uid=REVIEWER_UID, authentication_uid=peer,
            authentication_gid=peer, database_app=database_app, pending=pending,
            stop_requested=stopping.is_set, after_commit=handoff,
            **({"defer_after_commit": True} if canonical_authority else {}),
        ) else 2
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run(role: str) -> int:
    expected = {
        'receiver': (0, 0),
        'pending-grant-receiver': (0, 0), 'reviewer': (REVIEWER_UID, REVIEWER_GID),
        'pending-authentication': (AUTHENTICATION_UID, AUTHENTICATION_UID),
        'pending-authentication-exclusive': (AUTHENTICATION_UID, AUTHENTICATION_UID),
        'pending-decision': (REVIEWER_UID, REVIEWER_GID),
        'pending-decision-publication': (REVIEWER_UID, REVIEWER_GID),
        'pending-decision-canonical-publication': (REVIEWER_UID, REVIEWER_GID),
    }
    if role not in expected or (os.geteuid(), os.getegid()) != expected[role]:
        raise ValueError('Inventory service process identity refused.')
    if role in ('pending-authentication', 'pending-authentication-exclusive'):
        return _run_pending_authentication(exclusive=role == 'pending-authentication-exclusive')
    if role in ('pending-decision', 'pending-decision-publication', 'pending-decision-canonical-publication'):
        return _run_pending_decision(
            with_publisher_handoff=role != 'pending-decision',
            canonical_authority=role == 'pending-decision-canonical-publication',
        )
    if role == 'pending-grant-receiver':
        scope = publisher_scope()
        if scope is None:
            raise ValueError('Pending grant receiver requires the installed publisher scope.')
        pending = read_pending_decision()
        stopping = Event()

        def stop_pending(_signal, _frame):
            stopping.set()

        previous = {sig: signal.signal(sig, stop_pending) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            return 0 if receiver_for_pending_review(
                database_app=create_receiver_app(), pending=pending, scope=scope,
                reviewer_uid=REVIEWER_UID, reviewer_gid=REVIEWER_GID, socket_directory=PENDING_GRANT_SOCKET.parent,
                inbox=INBOX, stop_requested=stopping.is_set,
            ) else 2
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    binding, dispatch, tls_sha256 = read_review()
    if role == 'receiver':
        original = read_receiver_request(binding, dispatch)
        receiver_db = create_receiver_app()
        stopping = Event()

        def stop(_signal, _frame):
            stopping.set()

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            return 0 if receiver_for_review(
                database_app=receiver_db, dispatch=dispatch, reviewer_id=binding.reviewer_id,
                expected_request_event_id=original,
                reviewer_uid=REVIEWER_UID, reviewer_gid=REVIEWER_GID, socket_directory=CHANNEL,
                inbox=INBOX, stop_requested=stopping.is_set,
            ) else 2
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    db_app = create_publisher_app()
    certificate, key = (CUSTODY / 'reviewer-tls' / name for name in ('tls.crt', 'tls.key'))
    openssl = shutil.which('openssl')
    if openssl is None or _check(openssl, certificate, key) != tls_sha256:
        raise ValueError('Independent reviewer TLS pin was not qualified.')
    app = reviewer_for_review(
        database_app=db_app, custody=CUSTODY, binding=binding, dispatch=dispatch,
        installer_socket=CHANNEL / 'grant.sock',
    )
    _serve_reviewer(app, certificate, key)
    return 0


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise ValueError('One installed inventory service role is required.')
        raise SystemExit(run(sys.argv[1]))
    except (OSError, RuntimeError, ValueError, KeyError):
        raise SystemExit('Inventory approval service refused to start; preserve the installed target.') from None
