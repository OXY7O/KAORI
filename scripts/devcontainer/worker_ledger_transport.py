"""Fixed private reviewer authentication and database-only ledger/owner transport (#6460/#5562).

The signer has only the appointed reviewer identity, no network or database.
The reader has the native runtime database material and public pins, no private
role or custody identity. The signer accepts only fixed ledger read challenges
or typed result-owner intents; no generic signing facility or authority receipt.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.worker_authority_ledger_operator import ledger_read_ref, read_bound_ledger_result
from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.worker_attachment_install import _read_public, read_context
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    read_protected_appointment,
    role_statement,
    verify_role_proof,
)

_ID = re.compile(r'[a-f0-9]{64}')
_KEY = Path('/run/kaori/principal-role/identity.pem')
_DB = Path('/run/kaori/setup-db/postgresql-runtime.json')
_MAX = 16384


def _deny() -> ValueError:
    return ValueError('Protected worker ledger transport unqualified.')


def prove_ledger_read(p: PrincipalAppointment, key: Ed25519PrivateKey, *, nonce: str, now: datetime) -> RoleProof:
    if not isinstance(key, Ed25519PrivateKey) or key.public_key().public_bytes_raw() != p.reviewer_key:
        raise _deny()
    statement = role_statement(
        p,
        role='reviewer',
        operation='read-ledger',
        content_ref=ledger_read_ref(p),
        nonce=nonce,
        issued_at=now,
        expires_at=now + timedelta(seconds=60),
    )
    proof = RoleProof(statement, key.sign(statement), nonce)
    if not verify_role_proof(
        p,
        proof.statement,
        proof.signature,
        role='reviewer',
        operation='read-ledger',
        content_ref=ledger_read_ref(p),
        nonce=nonce,
        now=now,
    ):
        raise _deny()
    return proof


def encode_read_proof(proof: RoleProof) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.ledger_role_proof.v1',
            'nonce': proof.nonce,
            'statement': proof.statement.hex(),
            'signature': proof.signature.hex(),
        }
    )


def decode_read_proof(raw: bytes, *, expected_nonce: str) -> RoleProof | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX or _ID.fullmatch(expected_nonce) is None:
            return None
        obj = json.loads(raw)
        if (
            type(obj) is not dict
            or obj.get('nonce') != expected_nonce
            or obj.get('schema') != 'kaori.automation.ledger_role_proof.v1'
        ):
            return None
        p = RoleProof(bytes.fromhex(obj['statement']), bytes.fromhex(obj['signature']), expected_nonce)
        if not 0 < len(p.statement) <= 4096 or len(p.signature) != 64 or encode_read_proof(p) != raw:
            return None
        return p
    except (TypeError, ValueError, KeyError, AttributeError, UnicodeError, RecursionError):
        return None


def _role_key() -> Ed25519PrivateKey:
    fd = os.open(_KEY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= 4096
            or not os.fstatvfs(f.fileno()).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        raw = f.read(4097)
        if len(raw) != info.st_size:
            raise _deny()
        key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise _deny()
    return key


def _context(project: str, cluster: str, native_source: str, image: str, connection: int, *, writer: bool = False):
    completed = read_context(project, cluster, native_source, image)
    intake = json.loads(_read_public('intake.json'))
    refs = []
    for purpose in ('review', 'measurement'):
        public = serialization.load_pem_public_key(intake[purpose + '_public_key'].encode('ascii'))
        refs.append(
            hashlib.sha256(
                public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            ).hexdigest()
        )
    native = (refs[0], refs[1], completed.review_root, completed.measurement_root)
    p = read_protected_appointment(
        project=project, cluster=cluster, connection_id=connection, verified_native=native, writer=writer
    )
    return p, native


def create_locked_ledger_app(version: int):
    """Minimal existing native database role; row locks necessitate read committed.

    No web app/session/startup signer, provider credential or redis. The fixed
    authenticated reader owns the transaction and always rolls it back.
    """
    from flask import Flask
    from sqlalchemy.engine import make_url

    from app.bootstrap.automation_operations import register_automation_provider_operations
    from app.extensions.db import db
    from app.infrastructure_automation.provider_operations import AUTOMATION_PROVIDER_OPERATIONS_EXTENSION
    from app.integrations.secrets_management.secrets_pki.providers.automation_inventory_store import (
        resolve_inventory_provider,
    )
    from app.security.protected_startup_material import read_protected_material
    from app.security.runtime_connection_contract import qualify_database_payload

    if (
        os.geteuid() != 1000
        or os.getenv('APP_ENV') != 'development'
        or not os.statvfs(_DB).f_flag & os.ST_RDONLY
        or any(
            os.getenv(k)
            for k in (
                'DATABASE_URL',
                'SECRET_KEY',
                'POSTGRES_PASSWORD',
                'KAORI_MIGRATOR_PASSWORD',
                'INTEGRATION_CREDENTIAL_KEY',
                'REDIS_URL',
            )
        )
    ):
        raise _deny()
    uri = make_url(qualify_database_payload(read_protected_material(str(_DB), version=version)))
    settings = {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
    if (uri.username, uri.host, uri.port or 5432, uri.database) != ('kaori_runtime', 'db', 5432, 'kaori') or any(
        settings.get(name) != value for name, value in uri.query.items()
    ):
        raise _deny()
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='development',
        SQLALCHEMY_DATABASE_URI=uri.set(query=settings),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={'isolation_level': 'READ COMMITTED', 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    register_automation_provider_operations(app)
    operations = app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION]
    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = replace(
        operations, resolve_inventory_provider=partial(resolve_inventory_provider, metadata_only=True)
    )
    return app


def main() -> None:
    if len(sys.argv) != 9 or os.geteuid() != 1000:
        raise _deny()
    operation, project, cluster, native_source, image, connection, nonce, version = sys.argv[1:]
    if re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None or _ID.fullmatch(nonce) is None:
        raise _deny()
    p, native = _context(project, cluster, native_source, image, int(connection))
    if operation in ('combined-post-prove', 'combined-post-run', 'combined-post-review'):
        from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
        from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
        from scripts.devcontainer.worker_combined_technical_poststart_transport import (
            MAX_PACKET,
            approve_replacement_review,
            execute_poststart_owner,
            prove_poststart_owner,
        )

        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        if not 0 < len(raw) <= MAX_PACKET:
            raise _deny()

        def pin_reader():
            return read_native_owner_pins(p, image)

        if operation in ('combined-post-prove', 'combined-post-review'):
            if version != '-' or _DB.exists() or Path(SOURCE_PATH).exists():
                raise _deny()
            if operation == 'combined-post-prove':
                proof = prove_poststart_owner(
                    p, _role_key(), raw=raw, nonce=nonce, now=datetime.now(UTC), read_pins=pin_reader
                )
                result = encode_read_proof(proof) if proof is not None else None
            else:
                result = approve_replacement_review(p, _role_key(), raw, now=datetime.now(UTC), read_pins=pin_reader)
            if result is None:
                raise _deny()
            sys.stdout.buffer.write(result)
            return
        if (
            _KEY.exists()
            or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
            or not os.statvfs(SOURCE_PATH).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
            with app.app_context():
                result = execute_poststart_owner(p, native, nonce=nonce, raw=raw, read_pins=pin_reader)
        sys.stdout.buffer.write(result)
        return
    if operation in ('combined-start-prove', 'combined-start-run'):
        from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
        from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
        from scripts.devcontainer.worker_combined_technical_start_transport import (
            MAX_PACKET,
            execute_start_owner,
            prove_start_owner,
        )

        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        if not 0 < len(raw) <= MAX_PACKET:
            raise _deny()

        def pin_reader():
            return read_native_owner_pins(p, image)

        if operation == 'combined-start-prove':
            if version != '-' or _DB.exists() or Path(SOURCE_PATH).exists():
                raise _deny()
            proof = prove_start_owner(p, _role_key(), nonce=nonce, raw=raw, now=datetime.now(UTC), read_pins=pin_reader)
            if proof is None:
                raise _deny()
            sys.stdout.buffer.write(encode_read_proof(proof))
            return
        if (
            _KEY.exists()
            or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
            or not os.statvfs(SOURCE_PATH).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
            with app.app_context():
                result = execute_start_owner(p, native, nonce=nonce, raw=raw, read_pins=pin_reader)
        sys.stdout.buffer.write(result)
        return
    if operation in ('combined-owner-prove', 'combined-owner-run'):
        from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
        from scripts.devcontainer.worker_combined_technical_owner_transport import (
            MAX_PACKET,
            execute_admission_owner,
            prove_admission_owner,
            read_native_owner_pins,
        )

        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        if not 0 < len(raw) <= MAX_PACKET:
            raise _deny()

        def pin_reader():
            return read_native_owner_pins(p, image)

        if operation == 'combined-owner-prove':
            if version != '-' or _DB.exists() or Path(SOURCE_PATH).exists():
                raise _deny()
            proof = prove_admission_owner(
                p, _role_key(), nonce=nonce, raw=raw, now=datetime.now(UTC), read_pins=pin_reader
            )
            if proof is None:
                raise _deny()
            sys.stdout.buffer.write(encode_read_proof(proof))
            return
        if (
            _KEY.exists()
            or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
            or not os.statvfs(SOURCE_PATH).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
            with app.app_context():
                result = execute_admission_owner(p, native, nonce=nonce, raw=raw, read_pins=pin_reader)
        sys.stdout.buffer.write(result)
        return
    if operation in ('combined-request-prove', 'combined-request-read'):
        from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
        from scripts.devcontainer.worker_combined_technical_request_transport import (
            MAX_PACKET,
            execute_request_read,
            prove_request_read,
        )

        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        if not 0 < len(raw) <= MAX_PACKET:
            raise _deny()
        if operation == 'combined-request-prove':
            if version != '-' or _DB.exists() or Path(SOURCE_PATH).exists():
                raise _deny()
            proof = prove_request_read(p, _role_key(), nonce=nonce, raw=raw, now=datetime.now(UTC))
            if proof is None:
                raise _deny()
            sys.stdout.buffer.write(encode_read_proof(proof))
            return
        if (
            _KEY.exists()
            or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
            or not os.statvfs(SOURCE_PATH).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
            with app.app_context():
                result = execute_request_read(p, native, nonce=nonce, raw=raw)
        sys.stdout.buffer.write(result)
        return
    if operation in ('owner-prove', 'owner-failure-prove', 'owner-run', 'owner-failure-run'):
        from scripts.devcontainer.worker_result_transaction_transport import (
            MAX_PACKET,
            execute_owner_packet,
            outcome_wire,
            sign_request,
        )

        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        if not 0 < len(raw) <= MAX_PACKET:
            raise _deny()
        if operation in ('owner-prove', 'owner-failure-prove'):
            if version != '-' or _DB.exists():
                raise _deny()
            proof = sign_request(p, _role_key(), operation, nonce, raw, now=datetime.now(UTC))
            if proof is None:
                raise _deny()
            sys.stdout.buffer.write(encode_read_proof(proof))
            return
        if (
            _KEY.exists()
            or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
            or not os.statvfs('/run/kaori/remote-preflight-source').f_flag & os.ST_RDONLY
        ):
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
            with app.app_context():
                result = execute_owner_packet(p, native, operation, nonce, raw)
        sys.stdout.buffer.write(outcome_wire(result, nonce))
        return
    if operation in ('decision-prove', 'decision-read', 'result-prove', 'result-read'):
        from app.bootstrap.result_key_operator import read_bound_result_context, result_read_ref, valid_result_scope
        from app.bootstrap.runtime_decision_operator import decision_read_ref, read_bound_decisions, valid_scope

        is_result = operation.startswith('result-')
        action = 'read-result-key' if is_result else 'read-decisions'
        read_ref = result_read_ref if is_result else decision_read_ref
        read_bound = read_bound_result_context if is_result else read_bound_decisions
        validate_scope = valid_result_scope if is_result else valid_scope

        raw = sys.stdin.buffer.read(4 * _MAX + 1)
        if not 0 < len(raw) <= 4 * _MAX:
            raise _deny()
        packet = json.loads(raw)
        decision = packet['scope']
        if not validate_scope(decision):
            raise _deny()
        if operation in ('decision-prove', 'result-prove'):
            if set(packet) != {'scope'} or version != '-' or _DB.exists():
                raise _deny()
            key = _role_key()
            if key.public_key().public_bytes_raw() != p.reviewer_key:
                raise _deny()
            now = datetime.now(UTC)
            statement = role_statement(
                p,
                role='reviewer',
                operation=action,
                content_ref=read_ref(p, decision),
                nonce=nonce,
                issued_at=now,
                expires_at=now + timedelta(seconds=60),
            )
            sys.stdout.buffer.write(encode_read_proof(RoleProof(statement, key.sign(statement), nonce)))
            return
        if set(packet) != {'scope', 'proof'} or _KEY.exists() or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None:
            raise _deny()
        proof = decode_read_proof(bytes.fromhex(packet['proof']), expected_nonce=nonce)
        if proof is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation=action,
            content_ref=read_ref(p, decision),
            nonce=nonce,
            now=datetime.now(UTC),
        ):
            raise _deny()
        if is_result and not os.statvfs('/run/kaori/remote-preflight-source').f_flag & os.ST_RDONLY:
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))
            with app.app_context():
                result = read_bound(
                    p=p,
                    verified_native=native,
                    scope=decision,
                    nonce=nonce,
                    statement=proof.statement,
                    signature=proof.signature,
                )
        sys.stdout.buffer.write(
            canonical_statement(
                {
                    'schema': 'kaori.automation.result_key_transport_result.v1'
                    if is_result
                    else 'kaori.automation.runtime_decision_transport_result.v1',
                    'nonce': nonce,
                    'state': 'current' if result else 'not_qualified',
                    'wire': result.hex() if result else None,
                }
            )
        )
        return
    if operation == 'prove':
        if version != '-' or _DB.exists():
            raise _deny()
        proof = prove_ledger_read(p, _role_key(), nonce=nonce, now=datetime.now(UTC))
        sys.stdout.buffer.write(encode_read_proof(proof))
        return
    if operation != 'read' or _KEY.exists() or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None:
        raise _deny()
    proof = decode_read_proof(sys.stdin.buffer.read(_MAX + 1), expected_nonce=nonce)
    if proof is None or not verify_role_proof(
        p,
        proof.statement,
        proof.signature,
        role='reviewer',
        operation='read-ledger',
        content_ref=ledger_read_ref(p),
        nonce=nonce,
        now=datetime.now(UTC),
    ):
        raise _deny()
    with redirect_stdout(sys.stderr):
        app = create_locked_ledger_app(int(version))
        with app.app_context():
            result = read_bound_ledger_result(
                project=project,
                cluster=cluster,
                connection_id=int(connection),
                verified_native=native,
                nonce=nonce,
                statement=proof.statement,
                signature=proof.signature,
            )
    if result is None:
        raise _deny()
    sys.stdout.buffer.write(
        canonical_statement(
            {
                'schema': 'kaori.automation.ledger_transport_result.v1',
                'nonce': nonce,
                'state': result.state,
                'wire': result.wire.hex() if result.wire is not None else None,
            }
        )
    )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected ledger transport refused; no runtime or execution authority.') from None
