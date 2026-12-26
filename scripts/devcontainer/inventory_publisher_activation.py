"""Offline preflight for activating an already enrolled inventory publisher."""

from __future__ import annotations

import argparse
import fcntl
import hmac
import json
import os
import re
import stat
import sys
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.devcontainer.portable_docker import render_local_activation
from scripts.inventory_native_enrollment import verify_completed_local_enrollment


def read_protected(root: Path, name: str, mode: int, *, size: int = 32768) -> tuple[bytes, datetime]:
    if not name or '/' in name or name in ('.', '..'):
        raise ValueError('Invalid protected receipt name.')
    fd = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 1000
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != mode
            or not 0 < info.st_size <= size
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise ValueError('Publisher receipt is not protected.')
        raw = stream.read(size + 1)
        if len(raw) != info.st_size:
            raise ValueError('Publisher receipt changed.')
        return raw, datetime.fromtimestamp(info.st_mtime, UTC)


def activation_inputs(
    state: Path,
    *,
    target: str,
    source: str,
    tooling: str,
    image: str,
    cluster: str,
    public_pem: str,
    now: datetime,
) -> dict:
    """Resolve exact completed enrollment only; do not start or authorize a writer."""
    if os.path.lexists(state / 'local-inventory-enrollment.pending'):
        raise ValueError('Preserve pending publisher enrollment for audit.')
    try:
        raw, _ = read_protected(state, 'local-inventory-enrollment-admission.json', 0o444)
        staged, _ = read_protected(state, 'local-inventory-enrollment-staged', 0o444, size=512)
        digest = sha256(raw).hexdigest()
        # The portable staging writer and recovery reader both use this order.
        expected_stage = f'{source} {tooling} {cluster} {image} {digest}\n'.encode('ascii')
        if not hmac.compare_digest(staged, expected_stage):
            raise ValueError()
        receipt, recorded_at = read_protected(state, f'local-inventory-enrollment-{digest}.verified', 0o600, size=512)
        reference, enrolled_key = verify_completed_local_enrollment(
            raw,
            receipt,
            target=target,
            source=source,
            original_image=image,
            cluster=cluster,
            recorded_at=recorded_at,
            now=now,
            pending=False,
        )
        if not hmac.compare_digest(public_pem.encode('ascii'), enrolled_key.encode('ascii')):
            raise ValueError()
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError('Completed enrollment, exact image and publisher public key are required.') from exc
    return {
        'schema': 'kaori.inventory.publisher.local_activation_inputs.v1',
        'target': target,
        'installed_source': source,
        'enrollment_image': image,
        'enrollment_sha256': digest,
        'scope': {'connection': reference.connection_id, 'provider_id': reference.provider_id, 'cluster': cluster},
        'publisher_public_sha256': sha256(public_pem.encode('ascii')).hexdigest(),
        'publication_authorized': False,
        'execution_authorized': False,
    }


def _require_directory(path: Path, uid: int, mode: int, *, gid: int | None = None) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != mode
        or (gid is not None and info.st_gid != gid)
    ):
        raise ValueError('Publisher material directory is not protected.')
    return info


def _read_qualified_writer_sources(state: Path, key_mount: Path, db_version: int, public_sha: str) -> dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from sqlalchemy.engine import make_url

    from app.security.protected_startup_material import _unique_object
    from app.security.runtime_connection_contract import qualify_database_payload

    key, _ = read_protected(key_mount.parent, key_mount.name, 0o600, size=8192)
    signer = serialization.load_pem_private_key(key, password=None)
    if not isinstance(signer, rsa.RSAPrivateKey) or signer.key_size != 3072:
        raise ValueError('Publisher identity is not qualified.')
    public = signer.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    if not hmac.compare_digest(sha256(public).hexdigest(), public_sha):
        raise ValueError('Publisher identity does not match completed enrollment.')
    _require_directory(state / 'startup', 1000, 0o700)
    db, _ = read_protected(state / 'startup', 'postgresql-runtime.json', 0o600)
    envelope = json.loads(db, object_pairs_hook=_unique_object)
    if (type(envelope) is not dict or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int or envelope['version'] != db_version):
        raise ValueError('Publisher DB envelope version does not match.')
    url = make_url(qualify_database_payload(envelope['material']))
    approved_query = {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
    if (url.username, url.host, url.port or 5432, url.database) != ('kaori_runtime', 'db', 5432, 'kaori') or any(
        approved_query.get(name) != value for name, value in url.query.items()
    ):
        raise ValueError('Publisher DB envelope does not target the scoped runtime identity.')
    _require_directory(state / 'ca', 1000, 0o700)
    openbao_ca, _ = read_protected(state, 'public-ca.crt', 0o644)
    postgres_ca, _ = read_protected(state / 'ca', 'ca.crt', 0o600)
    for pem in (openbao_ca, postgres_ca):
        chain = x509.load_pem_x509_certificates(pem)
        if not chain or not all(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca for cert in chain):
            raise ValueError('Publisher trust anchor is not a CA.')
    return {'publisher.pem': key, 'postgresql-runtime.json': db,
            'openbao-ca.crt': openbao_ca, 'postgres-ca.crt': postgres_ca}


def _material_file(path: Path, payload: bytes, uid: int, gid: int, mode: int, *, verify: bool) -> None:
    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    if verify:
        with os.fdopen(os.open(path, os.O_RDONLY | flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != uid or info.st_gid != gid
                    or stat.S_IMODE(info.st_mode) != mode or info.st_size != len(payload)
                    or not hmac.compare_digest(stream.read(len(payload) + 1), payload)):
                raise ValueError('Existing publisher material differs; preserve it for review.')
    else:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600), 'wb') as stream:
            stream.write(payload)
            stream.flush()
            # Set final mode while the installer still owns the file.
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), uid, gid)
            os.fsync(stream.fileno())


def stage_local_material(
    source_state: Path, destination_state: Path, verified: dict, *,
    expected_target: str, expected_image: str, db_version: int, key_mount: Path,
) -> dict:
    """Create a writer-only bundle for one verified enrollment, never launch a service."""
    if os.geteuid() != 0:
        raise ValueError('Publisher bundle preparation requires the isolated installer.')
    a = _require_directory(source_state, 1000, 0o700)
    b = _require_directory(destination_state, 1000, 0o700)
    if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
        raise ValueError('Publisher bundle must be prepared on the source installation.')
    plan = render_local_activation(verified, expected_target=expected_target, expected_image=expected_image,
                                   db_version=db_version)
    inputs = _read_qualified_writer_sources(source_state, key_mount, db_version, verified['publisher_public_sha256'])
    base = destination_state / 'inventory-publisher'
    base.mkdir(mode=0o700, exist_ok=True)
    _require_directory(base, 0, 0o700, gid=0)
    final = base / plan['enrollment_sha256']
    writer = plan['scope']['writer_uid']
    directories = {'authority': (0, 0, 0o755), 'private': (writer, writer, 0o700),
                   'trust': (0, 0, 0o755), 'socket': (writer, writer, 0o750)}
    files = {
        'authority/publisher-scope.json': (json.dumps(plan['scope'], sort_keys=True).encode('ascii') + b'\n', 0, 0, 0o644),
        **{f'private/{name}': (inputs[name], writer, writer, 0o600)
           for name in ('publisher.pem', 'postgresql-runtime.json')},
        **{f'trust/{name}': (inputs[name], 0, 0, 0o644) for name in ('openbao-ca.crt', 'postgres-ca.crt')},
    }
    lock_fd = os.open(base / '.prepare.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(lock_fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('Publisher material lock is not protected.')
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(final):
            _require_directory(final, 0, 0o700, gid=0)
            for name, (uid, gid, mode) in directories.items():
                _require_directory(final / name, uid, mode, gid=gid)
            for name, (data, uid, gid, mode) in files.items():
                _material_file(final / name, data, uid, gid, mode, verify=True)
            return plan

        with TemporaryDirectory(prefix='.prepare-', dir=base) as temp:
            draft = Path(temp) / 'bundle'
            draft.mkdir(mode=0o700)
            for name, (uid, gid, mode) in directories.items():
                part = draft / name
                part.mkdir(mode=0o700)
                part.chmod(mode)
                os.chown(part, uid, gid)
            for name, (data, uid, gid, mode) in files.items():
                _material_file(draft / name, data, uid, gid, mode, verify=False)
            if os.path.lexists(final):
                raise ValueError('Publisher material already exists; preserve it.')
            draft.rename(final)
    return plan



def qualify_recovery_relation_grants(role: str, columns: set[tuple], effective: set[tuple]) -> None:
    """Compare effective column rights to the existing installer contract."""
    from scripts.server_database_boundary import (
        _INVENTORY_REVIEWER_APPEND,
        _INVENTORY_REVIEWER_READ,
        _INVENTORY_REVIEWER_UPDATE,
        INVENTORY_RECEIVER_READ_COLUMNS,
    )

    expected = set()

    def allow(schema, relation, privilege, names=None):
        matched = {column for ns, table, column in columns if (ns, table) == (schema, relation)}
        requested = matched if names is None else set(names)
        if not requested or not requested <= matched:
            raise ValueError('Existing restricted relation is missing.')
        expected.update((schema, relation, column, privilege) for column in requested)

    if role == 'receiver':
        for table, names in INVENTORY_RECEIVER_READ_COLUMNS.items():
            allow('public', table, 'SELECT', names)
    elif role == 'reviewer':
        for table in _INVENTORY_REVIEWER_READ:
            allow('public', table, 'SELECT')
        allow('public', 'openbao_instances', 'SELECT', INVENTORY_RECEIVER_READ_COLUMNS['openbao_instances'])
        allow('public', 'notifications', 'SELECT', ('id',))
        for table in _INVENTORY_REVIEWER_APPEND:
            allow('public', table, 'INSERT')
        for table, names in _INVENTORY_REVIEWER_UPDATE.items():
            allow('public', table, 'UPDATE', names)
    elif role == 'authentication':
        schema = 'kaori_pending_inventory_auth'
        for table in ('users', 'authentication_mfa_factors', 'roles', 'role_permissions', 'permissions',
                      'external_identity_links', 'authentication_security_policies'):
            allow(schema, table, 'SELECT')
        allow(schema, 'users', 'UPDATE', _INVENTORY_REVIEWER_UPDATE['users'])
        allow(schema, 'authentication_mfa_factors', 'UPDATE', ('last_accepted_step', 'updated_at'))
        allow(schema, 'authentication_action_proofs', 'INSERT', (
            'token_digest', 'user_id', 'session_generation', 'purpose', 'intent_digest', 'issued_at', 'expires_at',
        ))
        allow(schema, 'notifications', 'SELECT', ('id',))
        allow(schema, 'notifications', 'INSERT', (
            'user_id', 'event_type', 'category_key', 'actor_key', 'actor_label', 'actor_snapshot_json',
            'status', 'title', 'message', 'detail', 'action_url', 'metadata_json', 'deck_visible', 'created_at', 'read_at',
        ))
    else:
        raise ValueError('Unknown restricted recovery role.')
    if expected != effective:
        raise ValueError('Effective restricted relation privileges differ from the installer contract.')


def verify_recovery_role_catalog(cursor, *, role: str) -> None:
    """Read effective grants through an authenticated role connection."""
    cursor.execute("""
        SELECT n.nspname,c.relname,a.attname,p.privilege,
               has_column_privilege(c.oid,a.attnum,p.privilege)
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          JOIN pg_attribute a ON a.attrelid=c.oid
          CROSS JOIN (VALUES ('SELECT'),('INSERT'),('UPDATE'),('REFERENCES')) p(privilege)
         WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
           AND c.relkind IN ('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped
    """)
    rows = cursor.fetchall()
    qualify_recovery_relation_grants(role, {tuple(row[:3]) for row in rows},
                                     {tuple(row[:4]) for row in rows if row[4]})
    cursor.execute("""
        SELECT n.nspname,c.relname,p.privilege
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          CROSS JOIN (VALUES ('DELETE'),('TRUNCATE'),('TRIGGER')) p(privilege)
         WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
           AND c.relkind IN ('r','p','v','m','f') AND has_table_privilege(c.oid,p.privilege)
    """)
    if cursor.fetchall():
        raise ValueError('Existing restricted role has additional table authority.')
    cursor.execute("""
        SELECT n.nspname,c.relname,p.privilege
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          CROSS JOIN (VALUES ('USAGE'),('SELECT'),('UPDATE')) p(privilege)
         WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
           AND c.relkind='S' AND has_sequence_privilege(c.oid,p.privilege)
    """)
    expected = {
        'receiver': set(), 'reviewer': {('public', 'audit_events_id_seq', 'USAGE'),
                                        ('public', 'notifications_id_seq', 'USAGE')},
        'authentication': {('public', 'notifications_id_seq', 'USAGE')},
    }
    if set(cursor.fetchall()) != expected[role]:
        raise ValueError('Existing restricted sequence authority differs.')
    cursor.execute("""
        SELECT n.nspname,p.proname,r.rolname,p.proconfig
          FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          JOIN pg_roles r ON r.oid=p.proowner
         WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
           AND p.prosecdef AND has_function_privilege(p.oid,'EXECUTE')
    """)
    functions = cursor.fetchall()
    from app.security.inventory_reviewer_locks import AUDIT_FUNCTION, POLICY_FUNCTION

    allowed = {
        'receiver': set(),
        'reviewer': {('public', name) for name in
                     (AUDIT_FUNCTION, POLICY_FUNCTION, 'kaori_reviewer_lock_access', 'kaori_reviewer_lock_source')},
        'authentication': {('kaori_pending_inventory_auth', 'kaori_authentication_lock_login_policy')},
    }
    if ({tuple(row[:2]) for row in functions} != allowed[role]
            or len(functions) != len(allowed[role])
            or any(row[2:] != ('kaori_migrator', ['search_path=pg_catalog']) for row in functions)):
        raise ValueError('Existing restricted lock function authority differs.')


def verify_existing_pending_roles(credentials: dict, *, ca: Path, version: int, checker: int) -> None:
    """Re-authenticate each original restricted role over pinned PostgreSQL TLS.

    No DDL, DML, credential rotation or proof issuance. Check effective rights
    including PUBLIC grants, not merely the existence of the role.
    """
    import psycopg2

    from app.security.inventory_reviewer_locks import qualify_reviewer_database_material
    from app.security.protected_startup_material import _unique_object
    from scripts.devcontainer.inventory_editor_launch import (
        qualify_pending_authentication_database_material,
        qualify_receiver_database_material,
    )

    qualifiers = {'receiver': qualify_receiver_database_material, 'reviewer': qualify_reviewer_database_material,
                  'authentication': qualify_pending_authentication_database_material}
    if set(credentials) != {role + '_db' for role in qualifiers}:
        raise ValueError('Existing restricted credentials are incomplete.')
    try:
        for role, qualify in qualifiers.items():
            envelope = json.loads(credentials[role + '_db'], object_pairs_hook=_unique_object)
            if set(envelope) != {'version', 'material'} or envelope['version'] != version:
                raise ValueError('Existing restricted credentials have changed version.')
            url = qualify(envelope['material'])
            with closing(psycopg2.connect(
                host=url.host, port=url.port or 5432, dbname=url.database, user=url.username, password=url.password,
                sslmode='verify-full', sslrootcert=str(ca), connect_timeout=5,
            )) as database:
                database.set_session(readonly=True)
                with database, database.cursor() as cursor:
                    cursor.execute("""
                        SELECT current_user = %s AND session_user = %s AND current_database() = 'kaori'
                         AND current_setting('transaction_read_only') = 'on'
                         AND EXISTS (SELECT 1 FROM pg_stat_ssl WHERE pid = pg_backend_pid() AND ssl)
                         AND EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = current_user AND rolcanlogin
                           AND NOT (rolinherit OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                           AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid))
                         AND NOT has_database_privilege(current_database(), 'CREATE')
                         AND NOT EXISTS (SELECT 1 FROM pg_namespace n
                           WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                           AND has_schema_privilege(n.oid, 'CREATE'))
                    """, (url.username, url.username))
                    if cursor.fetchone() != (True,):
                        raise ValueError('Existing restricted database identity differs.')
                    verify_recovery_role_catalog(cursor, role=role)
                    if role == 'authentication':
                        cursor.execute('SELECT id FROM kaori_pending_inventory_auth.users ORDER BY id LIMIT 2')
                        if cursor.fetchall() != [(checker,)]:
                            raise ValueError('Existing Authentication checker view is no longer scoped.')
    except (psycopg2.Error, KeyError, TypeError):
        raise ValueError('Existing restricted role readback could not be qualified.') from None


def archive_failed_pending_launch(source_state: Path, destination_state: Path, *, evidence: dict,
                                  authentication_log: bytes | None = None) -> None:
    """Protected one-shot archive; operator still holds global/target locks.

    No provider or database mutation, no container daemon socket. Retain the
    active startup receipt until the operator verifies exact stopped-container
    removal. A partial archive leaves the caller's pending journal in place.
    """
    import psycopg2
    from redis import Redis
    from redis.exceptions import RedisError

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_material import (
        _directory,
        _private_installer_payload,
        _read_generation_material,
        _sync_directory,
        _write,
        install_existing_authentication_budget,
        prepare_installer_pending_custody,
        verify_failed_request_history,
    )
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    denied = 'Failed launch archive not qualified; preserve target.'
    a = _require_directory(source_state, 1000, 0o700)
    b = _require_directory(destination_state, 1000, 0o700)
    if os.geteuid() != 0 or (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
        raise ValueError(denied)
    marker = evidence.get('activation_name', 'local-pending-publication-activation.pending')
    markers = {'local-pending-publication-activation.pending', 'local-pending-publication-activation.verified'}
    if marker not in markers or any(os.path.lexists(source_state / name) for name in markers - {marker}):
        raise ValueError(denied)
    from scripts.devcontainer.portable_docker import (
        FAILED_LAUNCH_AUTH_LOG_LIMIT,
        failed_launch_authentication_log_evidence,
    )

    if marker.endswith('.verified'):
        if authentication_log is None or evidence.get('authentication_log') != failed_launch_authentication_log_evidence(authentication_log):
            raise ValueError('Failed launch Authentication archive digest differs.')
    elif authentication_log is not None or 'authentication_log' in evidence:
        raise ValueError('Unexpected Authentication log for unstarted checker.')
    raw, _ = read_protected(source_state, marker, 0o600, size=4096)
    journal, _ = read_protected(source_state, 'failed-launch-cleanup.pending', 0o600, size=16384)
    if json.loads(journal) != evidence or evidence['activation_sha256'] != sha256(raw).hexdigest():
        raise ValueError(denied)
    receipt = json.loads(raw)
    target = source_state.name
    digest = receipt['enrollment_sha256']
    if (receipt['target'] != target or evidence['project'] != target or receipt['exclusive_editor'] is not True
            or receipt['tool_image'] != evidence['attempt_image'] or receipt['tooling_source'] != evidence['attempt_source']
            or receipt['publication_authorized'] is not False or receipt['execution_authorized'] is not False
            or receipt['editor_dispatch_authorized'] is not False or re.fullmatch(r'[a-f0-9]{64}', digest) is None
            or any(os.path.lexists(source_state / name) for name in
                   ('local-pending-publication-dispatch.verified',))):
        raise ValueError(denied)
    root = source_state / 'inventory-publisher' / digest
    destination = destination_state / 'inventory-publisher' / digest
    old = root / 'editor-pending-review'
    config = json.loads(_read_generation_material(old / 'config/pending.json', uid=0, gid=0, mode=0o444))
    committed = json.loads(_private_installer_payload(root, 'editor-pending-install.verified'))
    scope = PublisherScope(**receipt['scope'])
    if (committed['scope'] != receipt['scope'] or committed['request_event_id'] != config['request_event_id']
            or committed['request_fingerprint'] != config['request_fingerprint']
            or committed['publication_authorized'] is not False or committed['execution_authorized'] is not False
            or os.path.lexists(root / 'editor-pending-install.pending')):
        raise ValueError(denied)
    pending = PendingReviewerRequest(
        LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
                                  config['pod_cidr'], config['service_cidr']),
        config['maker_id'], config['checker_id'], config['request_event_id'], config['request_fingerprint'],
    )
    if (pending.request_event_id != evidence['request_event_id']
            or any(list(path.iterdir()) for path in (root / 'socket', old / 'decision-channel', old / 'grant-channel'))
            or {path.name for path in (old / 'publish-authority').iterdir()} != {'editor-publish-reviewer.pub'}):
        raise ValueError(denied)
    obs_path = old / 'authentication-startup/exclusive-observation.json'
    observation = _read_generation_material(obs_path, uid=0, gid=1203, mode=0o440, limit=4096)
    observed = json.loads(observation)
    if (observed['schema'] != 'kaori.inventory.editor_authentication_exclusive_observation.v1'
            or observed['project'] != target or observed['request_fingerprint'] != pending.request_fingerprint
            or observed['workspace_id'] != evidence['workspace_id']
            or observed['workspace_started_at'] != evidence['workspace_started_at']
            or observed['workspace_image'] != receipt['image'] or observed['web_exclusion_verified'] is not True
            or observed['restricted_acl_verified'] is not True):
        raise ValueError(denied)
    version = committed['database_version']
    budget_raw, _ = read_protected(source_state / 'redis', 'inventory-authentication-budget.json', 0o600)
    budget = json.loads(budget_raw)
    redis_raw, _ = read_protected(source_state / 'redis', 'redis.env', 0o600)
    redis_password = redis_raw.decode('ascii').strip().split('=', 1)[1]
    try:
        with closing(Redis(host='redis', port=6379, password=redis_password, decode_responses=True,
                           socket_connect_timeout=5, socket_timeout=5)) as redis:
            actual_budget = install_existing_authentication_budget(source_state / 'redis', redis=redis,
                                                                   default_password=redis_password, existing_only=True)
    except RedisError:
        raise ValueError(denied) from None
    if actual_budget != budget:
        raise ValueError(denied)
    signer, startup = prepare_installer_pending_custody(root, project=target, scope=scope, pending=pending,
                                                        database_version=version, budget=budget)
    for name, value in signer.items():
        if _read_generation_material(old / 'signer' / name, uid=1202, gid=1202, mode=0o600) != value:
            raise ValueError(denied)
    for name, value in startup.items():
        if _read_generation_material(old / 'authentication-startup' / name, uid=1203, gid=1203, mode=0o600) != value:
            raise ValueError(denied)
    if _read_generation_material(old / 'publish-authority/editor-publish-reviewer.pub',
                                 uid=0, gid=0, mode=0o444) != signer['root.pub'].strip() + b'\n':
        raise ValueError(denied)
    credentials = {role + '_db': _read_generation_material(old / (role + '-postgresql-runtime.json'),
                                                           uid=uid, gid=uid, mode=0o600)
                   for role, uid in (('receiver', 0), ('reviewer', 1202), ('authentication', 1203))}
    verify_existing_pending_roles(credentials, ca=source_state / 'ca' / 'ca.crt', version=version, checker=pending.checker_id)
    owner_raw, _ = read_protected(source_state / 'postgres-credentials', 'postgres-bootstrap.env', 0o600)
    fields = dict(line.split('=', 1) for line in owner_raw.decode('ascii').splitlines())
    password = fields['POSTGRES_PASSWORD']
    with closing(psycopg2.connect(host='db', port=5432, dbname='kaori', user='postgres', password=password,
                                  sslmode='verify-full', sslrootcert=str(source_state / 'ca/ca.crt'),
                                  connect_timeout=5)) as owner:
        owner.set_session(readonly=True)
        with owner, owner.cursor() as cursor:
            verify_failed_request_history(cursor, scope=scope, pending=pending, now=datetime.now(UTC))
            archive = destination / f'failed-launch-{pending.request_event_id}'
            _directory(archive, 0, 0, 0o700)
            _write(archive / ('activation.verified' if marker.endswith('.verified') else 'activation.pending'),
                   raw, 0, 0, 0o600)
            _write(archive / 'attempt.json', journal, 0, 0, 0o600)
            _write(archive / 'exclusive-observation.json', observation, 0, 0, 0o600)
            if authentication_log is not None:
                _write(archive / 'authentication.log', authentication_log, 0, 0, 0o600)
                if _read_generation_material(archive / 'authentication.log', uid=0, gid=0, mode=0o600,
                                             limit=FAILED_LAUNCH_AUTH_LOG_LIMIT) != authentication_log:
                    raise ValueError('Failed launch Authentication archive readback differs.')
            _sync_directory(archive)
            _sync_directory(destination)
            # Evidence is durably preserved. Clear only the stale observation,
            # not the old generation or its committed receipt. The pending
            # activation/journal gates still block all new work.
            exact = destination / 'editor-pending-review/authentication-startup/exclusive-observation.json'
            if exact.read_bytes() != observation:
                raise ValueError(denied)
            exact.unlink()
            _sync_directory(exact.parent)
    print('FAILED_LAUNCH_ARCHIVE=PASS; no publication authorized.')


def stage_existing_pending_material(
    source_state: Path, destination_state: Path, verified: dict, *,
    expected_target: str, expected_image: str, db_version: int, key_mount: Path,
    prepare_budget: bool = False, reconcile: bool = False,
) -> None:
    """Protected installer-owned caller for writer custody and the pending review.

    No review approval, dispatch, or provider mutation is performed here.
    """
    import psycopg2

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from scripts.devcontainer.inventory_editor_material import (
        install_existing_authentication_budget,
        observe_native_pending_review,
        prepare_installer_pending_custody,
        prepare_native_pending_review_installation,
        reconcile_native_pending_review_installation,
    )

    if os.geteuid() != 0:
        raise ValueError('The protected material installer is required.')
    plan = render_local_activation(verified, expected_target=expected_target, expected_image=expected_image,
                                   db_version=db_version)
    scope = PublisherScope(**plan['scope'])
    enrollment_root = destination_state / 'inventory-publisher' / plan['enrollment_sha256']
    if reconcile:
        if not prepare_budget or any(os.path.lexists(destination_state / name) for name in (
            'local-pending-publication-activation.pending', 'local-pending-publication-activation.verified',
            'failed-launch-cleanup.pending',
        )):
            raise ValueError('Preserve existing publication activation evidence.')
        _require_directory(enrollment_root, 0, 0o700, gid=0)
        if not (enrollment_root / 'editor-pending-install.verified').is_file():
            raise ValueError('Existing committed generation required.')
        if list((enrollment_root / 'socket').iterdir()):
            raise ValueError('Preserve existing publisher socket state.')
    budget = None
    if not prepare_budget:
        budget_raw, _ = read_protected(source_state / 'redis', 'inventory-authentication-budget.json', 0o600)
        budget = json.loads(budget_raw)
        if (
            type(budget) is not dict or set(budget) != {'schema', 'budget_key', 'password'}
            or budget['schema'] != 'kaori.login_budget.redis_acl.v1'
            or any(type(budget[k]) is not str or re.fullmatch(r'[a-f0-9]{64}', budget[k]) is None
                   for k in ('budget_key', 'password')) or budget['budget_key'] == budget['password']
        ):
            raise ValueError('Independent Authentication budget material is not available.')
    owner_raw, _ = read_protected(source_state / 'postgres-credentials', 'postgres-bootstrap.env', 0o600)
    fields = [line.split('=', 1) for line in owner_raw.decode('ascii').splitlines()]
    if (len(fields) != 2 or any(len(pair) != 2 for pair in fields)
            or set(pair[0] for pair in fields) != {'POSTGRES_PASSWORD', 'KAORI_RUNTIME_PASSWORD'}
            or any(re.fullmatch(r'[A-Za-z0-9_-]{32,256}', pair[1]) is None for pair in fields)
            or fields[0][1] == fields[1][1]):
        raise ValueError('Exact private native database bootstrap material is required.')
    password = dict(fields)['POSTGRES_PASSWORD']
    try:
        with closing(psycopg2.connect(
            host='db', port=5432, dbname='kaori', user='postgres', password=password,
            sslmode='verify-full', sslrootcert=str(source_state / 'ca' / 'ca.crt'), connect_timeout=5,
        )) as owner:
            del password
            # Resolve current request from the independently connected DB before
            # preparing any writer bundle, signer, or role.
            with owner, owner.cursor() as cursor:
                pending = observe_native_pending_review(cursor, scope=scope)
            staged = stage_local_material(source_state, destination_state, verified,
                                          expected_target=expected_target, expected_image=expected_image,
                                          db_version=db_version, key_mount=key_mount)
            if staged['scope'] != plan['scope'] or staged['enrollment_sha256'] != plan['enrollment_sha256']:
                raise ValueError('Staged material does not match verified enrollment.')
            enrollment_root = destination_state / 'inventory-publisher' / plan['enrollment_sha256']
            if prepare_budget:
                from redis import Redis
                from redis.exceptions import RedisError

                redis_raw, _ = read_protected(source_state / 'redis', 'redis.env', 0o600)
                match = re.fullmatch(rb'REDIS_PASSWORD=([A-Za-z0-9_-]{32,256})\n', redis_raw)
                if match is None:
                    raise ValueError('Exact private Redis administration material unavailable.')
                default_password = match.group(1).decode('ascii')
                try:
                    with closing(Redis(host='redis', port=6379, password=default_password,
                                       decode_responses=True, socket_connect_timeout=5, socket_timeout=5)) as client:
                        budget = install_existing_authentication_budget(
                            destination_state / 'redis', redis=client, default_password=default_password,
                            existing_only=reconcile,
                        )
                except RedisError:
                    raise ValueError('Restricted Redis budget setup failed; preserve exact target.') from None
            if budget is None:
                raise ValueError('Protected Authentication budget unavailable.')
            if reconcile:
                from scripts.server_database_boundary import reconcile_pending_authentication_audit_view

                def qualify_roles(credentials):
                    verify_existing_pending_roles(
                        credentials, ca=source_state / 'ca' / 'ca.crt', version=db_version,
                        checker=pending.checker_id,
                    )
                    with owner.cursor() as cursor:
                        reconcile_pending_authentication_audit_view(
                            cursor, checker_id=pending.checker_id, connection_id=scope.connection,
                        )

                reconcile_native_pending_review_installation(
                    enrollment_root, owner=owner, project=expected_target, scope=scope, pending=pending,
                    database_version=db_version, budget=budget,
                    qualify_existing_roles=qualify_roles,
                )
                return
            signer, startup = prepare_installer_pending_custody(
                enrollment_root, project=expected_target, scope=scope, pending=pending,
                database_version=db_version, budget=budget,
            )
            prepare_native_pending_review_installation(
                enrollment_root, owner=owner, project=expected_target, scope=scope, pending=pending,
                database_version=db_version, authentication_startup=startup, signer_custody=signer,
            )
    except psycopg2.Error:
        raise ValueError('Protected pending database material could not be installed; preserve target.') from None


def _open_global_lifecycle_lock():
    """Read-only mount of the existing global lock, never create a new lock."""
    path = Path('/kaori-global.lock')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'rb')
    try:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY):
            raise ValueError('Existing global lifecycle lock is not qualified.')
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stream
    except BaseException:
        stream.close()
        raise


def _open_lifecycle_lock(state: Path):
    """Share the installer lock; never create an alternate lock or target."""
    _require_directory(state, 1000, 0o700)
    fd = os.open(state / 'lifecycle.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'r+b')
    try:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('Publisher target lifecycle lock is not protected.')
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stream
    except BaseException:
        stream.close()
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('target', 'source', 'tooling', 'image', 'cluster'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--plan-db-version', type=int)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--stage-material', action='store_true')
    action.add_argument('--stage-editor-pending', action='store_true')
    parser.add_argument('--expected-connection', type=int)
    parser.add_argument('--prepare-authentication-budget', action='store_true')
    parser.add_argument('--reconcile-expired', action='store_true')
    args = parser.parse_args()
    db_version = vars(args).pop('plan_db_version')
    stage_material = vars(args).pop('stage_material')
    stage_editor = vars(args).pop('stage_editor_pending')
    expected_connection = vars(args).pop('expected_connection')
    prepare_budget = vars(args).pop('prepare_authentication_budget')
    reconcile = vars(args).pop('reconcile_expired')
    mutating = stage_material or stage_editor
    if (os.getuid() != (0 if mutating else 1000) or (mutating and db_version is None)
            or (stage_editor and (type(expected_connection) is not int or expected_connection <= 0))
            or (not stage_editor and (expected_connection is not None or prepare_budget or reconcile))
            or (reconcile and not prepare_budget)):
        raise SystemExit('Local activation preflight requires the designated private installer identity.')
    state = Path('/kaori-state') / args.target
    try:
        if not state.is_dir() or state.is_symlink() or '/' in args.target or args.target in ('.', '..'):
            raise ValueError('Invalid existing state directory.')
        pem = sys.stdin.buffer.read(1025)
        if not 0 < len(pem) <= 1024 or not pem.startswith(b'-----BEGIN PUBLIC KEY-----\n'):
            raise ValueError('Public key unavailable.')
        destination = Path('/kaori-publisher-target')
        if stage_editor:
            # Preserve the canonical project name for request-bound custody.
            destination /= args.target
        with (_open_global_lifecycle_lock() if stage_editor else nullcontext()), \
                (_open_lifecycle_lock(destination) if mutating else nullcontext()):
            result = activation_inputs(state, **vars(args), public_pem=pem.decode('ascii'), now=datetime.now(UTC))
            if stage_editor:
                if result['scope']['connection'] != expected_connection:
                    raise ValueError('Protected installer connection differs from verified enrollment.')
                stage_existing_pending_material(
                    state, destination, result, expected_target=args.target,
                    expected_image=args.image, db_version=db_version,
                    key_mount=Path('/run/kaori/publisher-input/publisher.pem'), prepare_budget=prepare_budget,
                    **({'reconcile': True} if reconcile else {}),
                )
                print('PENDING_EDITOR_MATERIAL_STAGED=PASS; no review or publication authorized.')
                return 0
            if stage_material:
                stage_local_material(
                    state, destination, result, expected_target=args.target,
                    expected_image=args.image, db_version=db_version,
                    key_mount=Path('/run/kaori/publisher-input/publisher.pem'),
                )
                print('PUBLISHER_MATERIAL_STAGED=PASS; no writer started or inventory published')
                return 0
            if db_version is not None:
                result = render_local_activation(
                    result, expected_target=args.target, expected_image=args.image, db_version=db_version,
                )
    except (ValueError, OSError) as exc:
        # Never print arbitrary exception details from protected material.
        # Known, non-secret qualification outcomes are safe operator evidence.
        if mutating:
            reason = {
                'Pending installer review expired.': 'REQUEST_EXPIRED',
                'No current pending installer review.': 'NO_CURRENT_REQUEST',
                'Pending installer actors are not current.': 'ACTOR_ACCESS_CHANGED',
                'Expired pending generation cannot be reconciled.': 'REQUEST_HISTORY_NOT_QUALIFIED',
                'Existing pending generation is not qualified for reconciliation.': 'GENERATION_NOT_QUALIFIED',
                'Preserve existing publication activation evidence.': 'ACTIVATION_EVIDENCE_PRESENT',
            }.get(str(exc) if isinstance(exc, ValueError) else '', 'PROTECTED_PREREQUISITE_NOT_QUALIFIED')
            print(f'PUBLISHER_MATERIAL_NOT_STAGED; REASON={reason}', file=sys.stderr)
        else:
            print('PUBLISHER_ACTIVATION_PREFLIGHT=NO_MATCHING_COMPLETED_ENROLLMENT', file=sys.stderr)
        return 42
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
