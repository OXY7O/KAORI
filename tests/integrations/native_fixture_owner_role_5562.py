"""Disposable-only database owner process for exact production role-wire QA.

The fixed prewarmed RoleSession and owner_response are unmodified. The
database is the isolated fixture loopback database and random test schema;
typed issuer, inventory and console witnesses are explicitly fixture-only
public representations. No reviewer identity, native key, actual user
database credential, or live provider call is available in this process.
"""

from __future__ import annotations

import os
import re
import signal
import stat
import sys
import time
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

from app.common.credential_version_proof import canonical_statement

_PUBLIC = Path('/fixture-owner-public/public.json')
_DSN = 'postgresql://postgres:fixture-owner-test@127.0.0.1:55447/kaori_test'


def require(ok):
    if not ok:
        raise ValueError('Fixture separated owner refused')


def read_public():
    import json

    fd = os.open(_PUBLIC, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1)
        require(stat.S_IMODE(info.st_mode) == 0o400 and 0 < info.st_size <= 65536)
        require(os.statvfs(_PUBLIC).f_flag & os.ST_RDONLY)
        raw = stream.read(65537)
    value = json.loads(raw)
    require(canonical_statement(value) == raw)
    require(
        set(value)
        == {
            'schema',
            'connection_id',
            'db_schema',
            'typed_proof',
            'console_files',
            'inventory_receipt',
            'issuer_files',
            'issuer_scope',
            'issuer_public_key',
            'real_public_proofs',
        }
    )
    require(value['schema'] == 'kaori.qa.disposable_owner_public.v1' and type(value['real_public_proofs']) is bool)
    require(re.fullmatch(r'activation_5184_[a-f0-9]{32}', value['db_schema']) is not None)
    return raw, value


def configure_public_adapters(p, value):
    from app.bootstrap import remote_ssh_material_operator as material
    from app.infrastructure_automation import (
        credential_evidence,
        remote_paired_activation,
        remote_preflight_target,
        ssh_trust_authority,
    )
    from app.infrastructure_automation.kubernetes.inventory_receipt import InventoryReceiptReview
    from app.secrets_pki.issuer_authority import TypedCredentialEvidence
    from tests.integrations.native_fixture_issuer_5562 import select_fixture_credential, select_fixture_issuer

    require(value['connection_id'] == p.connection_id)
    item = value['typed_proof']
    require(
        set(item) == {'evidence_ref', 'issued_at', 'expires_at'}
        and re.fullmatch(r'[a-f0-9]{64}', item['evidence_ref']) is not None
    )
    proof = TypedCredentialEvidence(
        item['evidence_ref'], datetime.fromisoformat(item['issued_at']), datetime.fromisoformat(item['expires_at'])
    )
    require(proof.issued_at <= datetime.now(UTC) < proof.expires_at)
    receipt = InventoryReceiptReview(**value['inventory_receipt'])
    require(receipt.execution_authorized is False and receipt.parser_verified is True and receipt.fingerprint)
    files = {k: bytes.fromhex(v) for k, v in value['console_files'].items()}
    require(
        len(files) == 4
        and 'root.pub' in files
        and all(re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,127}', k) is not None for k in files)
    )

    def fixture_proof(policy, target, *, now):
        require(target.ansible_connection_id == p.connection_id)
        return proof if proof.issued_at <= now < proof.expires_at else None

    def fixture_inventory(connection):
        require(connection.id == p.connection_id)
        return receipt

    # Shared signed disposable receipt through the actual mounted resolver.
    select_fixture_issuer(value, now=datetime.now(UTC))
    if value['real_public_proofs']:
        # Both credential proof and console verification now use the
        # original production resolvers against actual RO authority mounts.
        # The historical inventory receipt is now canonical persisted fixture
        # evidence; the owner rederives it via the unchanged production reader.
        from app.secrets_pki import issuer_authority

        require(
            all(issuer_authority._read_authority_file(k) == bytes.fromhex(v) for k, v in value['issuer_files'].items())
        )
        require(all(ssh_trust_authority._read_console_file(k) == v for k, v in files.items()))
    else:
        remote_preflight_target.committed_inventory_receipt_review = fixture_inventory
        remote_paired_activation.committed_inventory_receipt_review = fixture_inventory
        credential_evidence._resolve_qualified_credential_evidence = fixture_proof
        ssh_trust_authority._read_console_file = files.get
        material._qualify_credential_evidence_selection = select_fixture_credential(value, proof, p)


def main():
    from flask import Flask
    from sqlalchemy import event, text

    from app.bootstrap import runtime_decision_operator as decision
    from app.bootstrap.automation_operations import register_automation_provider_operations
    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from app.extensions.db import db
    from app.infrastructure_automation import remote_paired_activation as paired
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context
    from scripts.devcontainer.worker_result_ledger_session import RoleSession, owner_response, serve_role

    require(len(sys.argv) == 11 and os.geteuid() == 1000 and os.environ.get('KAORI_QA_FIXTURE_OWNER_ROLE') == '1')
    role, project, cluster, native_source, image, connection, task, launch_nonce, container, version = sys.argv[1:]
    require(role == 'owner' and version == '1' and re.fullmatch(r'[1-9][0-9]{0,8}', connection) is not None)
    require(not _KEY.exists() and _DB.read_bytes() == b'{"version":1}')
    require(os.statvfs('/run/kaori/remote-preflight-source').f_flag & os.ST_RDONLY)
    require(os.environ.get('APP_ENV') == 'development')
    require(
        not any(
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
    )
    raw, value = read_public()
    p, native = _context(project, cluster, native_source, image, int(connection))
    require(value['connection_id'] == p.connection_id)
    configure_public_adapters(p, value)
    app = Flask(__name__, static_folder=None)
    app.config.update(
        APP_ENV='development',
        SQLALCHEMY_DATABASE_URI=_DSN,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={
            'isolation_level': 'READ COMMITTED',
            'connect_args': {'options': '-c search_path=' + value['db_schema'], 'connect_timeout': 5},
        },
    )
    db.init_app(app)
    register_automation_provider_operations(app)
    with app.app_context():
        try:
            dbname, schema = db.session.execute(text('SELECT current_database(), current_schema()')).one()
            require(dbname == 'kaori_test' and schema == value['db_schema'])
        finally:
            db.session.rollback()

    # Record exact independent read counts (no SQL text, row payloads, or
    # credentials). The fixture only invokes actual persisted owner functions.
    passes = [0, 0]
    sql_metrics = [0, 0.0]

    def before_sql(_conn, _cursor, _statement, _params, context, _many):
        context._fixture_5562_start = time.monotonic()
        sql_metrics[0] += 1

    def after_sql(_conn, _cursor, _statement, _params, context, _many):
        sql_metrics[1] += time.monotonic() - context._fixture_5562_start

    with app.app_context():
        event.listen(db.engine, 'before_cursor_execute', before_sql)
        event.listen(db.engine, 'after_cursor_execute', after_sql)
    original_preparation = decision._read_preparation_pass
    original_replacement = paired._review_replacement_readback

    def preparation(*a, **kw):
        passes[0] += 1
        return original_preparation(*a, **kw)

    def replacement(*a, **kw):
        passes[1] += 1
        return original_replacement(*a, **kw)

    decision._read_preparation_pass = preparation
    paired._review_replacement_readback = replacement

    signal.alarm(180)
    session = RoleSession(p, LaunchIdentity(task, launch_nonce, container), 'owner')

    def current():
        return (
            _context(project, cluster, native_source, image, int(connection)) == (p, native) and read_public()[0] == raw
        )

    def invoke(op, nonce, wire):
        start = time.monotonic()
        passes[:] = [0, 0]
        sql_metrics[:] = [0, 0.0]
        with redirect_stdout(sys.stderr), app.app_context():
            result = owner_response(session, native, op, nonce, wire)
            require(not db.session().in_transaction())
        if op == 'decision-read':
            require(passes[0] == 2)
        if op == 'result-read':
            require(passes[1] == 2)
        print(
            f'FIXTURE_OWNER_PIPE_PROFILE={op}; elapsed_ms={int((time.monotonic() - start) * 1000)}; prep_passes={passes[0]}; replacement_passes={passes[1]}; sql_count={sql_metrics[0]}; sql_ms={int(sql_metrics[1] * 1000)}',
            file=sys.stderr,
            flush=True,
        )
        return result

    serve_role(session, sys.stdin.buffer, sys.stdout.buffer, invoke=invoke, current=current)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('FIXTURE_OWNER_PIPE_EXCEPTION=' + type(exc).__name__, file=sys.stderr, flush=True)
        raise SystemExit('Disposable separated owner refused') from None
