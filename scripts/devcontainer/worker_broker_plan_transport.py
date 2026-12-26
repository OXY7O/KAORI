"""Fixed authenticated private broker deployment read; no provider/root/material access."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.access.scope_policy import CredentialIssuerScope
from app.bootstrap.ssh_material_broker import material_broker_install_fingerprint
from app.bootstrap.ssh_material_broker_preparation import MaterialBrokerInstallIntent, _prepare_material_broker_install
from app.bootstrap.worker_authority_ledger_operator import _wire, decode_bound_ledger
from app.common.credential_version_proof import (
    CredentialVersionSelector,
    ProviderCredentialVersionSelector,
    canonical_statement,
)
from app.extensions.db import db
from app.infrastructure_automation.remote_runtime_preparation import discover_current_runtime_ledger
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    appointment_fingerprint,
    read_protected_appointment,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_ledger_transport import (
    _DB,
    _KEY,
    _context,
    _role_key,
    create_locked_ledger_app,
    decode_read_proof,
    encode_read_proof,
)

PUBLIC = Path('/run/kaori/broker-install/public.pem')
MAX = 16384
HEX = re.compile(r'[a-f0-9]{64}')


def public_key():
    fd = os.open(PUBLIC, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 4096
            and os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise ValueError
        raw = stream.read(4097)
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072:
        raise ValueError
    return key


def key_pin(key: rsa.RSAPublicKey) -> str:
    return sha256(
        key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()


def read_ref(p: PrincipalAppointment, key: rsa.RSAPublicKey) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.broker_install_read.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'public_key_sha256': key_pin(key),
            }
        )
    ).hexdigest()


def encode_plan(
    p: PrincipalAppointment, nonce: str, selection: NativeCredentialSelection, intent: MaterialBrokerInstallIntent
) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.broker_install_private_plan.v1',
            'appointment': appointment_fingerprint(p),
            'project': p.project,
            'connection_id': p.connection_id,
            'nonce': nonce,
            'selector': asdict(selection.selector),
            'path': selection.path,
            'deployment_evidence_ref': selection.deployment.evidence_ref,
            'intent': {
                **asdict(intent),
                'member_fingerprints': list(intent.member_fingerprints),
                'expires_at': intent.expires_at.isoformat(),
            },
        }
    )


def decode_plan(raw: bytes, p: PrincipalAppointment, nonce: str, key: rsa.RSAPublicKey, *, now: datetime):
    """Private provider-side decoder; independently verify current signed issuer."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX or HEX.fullmatch(nonce) is None:
            return None
        obj = json.loads(raw)
        args = dict(obj['selector'])
        args['credential'] = CredentialVersionSelector(**args['credential'])
        selector = ProviderCredentialVersionSelector(**args)
        c = selector.credential
        scope = CredentialIssuerScope(
            c.integration_instance_id, selector.provider_key, c.provider_namespace, c.mount, selector.deployment_ref
        )
        deployment = resolve_deployment_authority(scope, now=now)
        if (
            deployment is None
            or deployment.evidence_ref != obj['deployment_evidence_ref']
            or deployment.transit.cluster_id != p.cluster
        ):
            return None
        i = dict(obj['intent'])
        if i.pop('deployment_authorized') is not False or i.pop('execution_authorized') is not False:
            return None
        i['member_fingerprints'] = tuple(i['member_fingerprints'])
        i['expires_at'] = datetime.fromisoformat(i['expires_at'])
        intent = MaterialBrokerInstallIntent(**i)
        if (
            not now < intent.expires_at <= deployment.expires_at
            or len(intent.member_fingerprints) != 3
            or len(set(intent.member_fingerprints)) != 3
            or any(
                type(v) is not str or HEX.fullmatch(v) is None
                for v in (
                    intent.install_fingerprint,
                    intent.public_key_sha256,
                    intent.request_fingerprint,
                    intent.acknowledgement_fingerprint,
                    intent.source_evidence_sha256,
                    *intent.member_fingerprints,
                )
            )
            or intent.public_key_sha256 != key_pin(key)
        ):
            return None
        selection = NativeCredentialSelection(selector, deployment, obj['path'])
        _paths(selection)
        if intent.install_fingerprint != material_broker_install_fingerprint(
            selection, project=p.project, public_key=key
        ):
            return None
        return (selection, intent) if encode_plan(p, nonce, selection, intent) == raw else None
    except Exception:
        return None


def read_current(p: PrincipalAppointment, native, nonce: str, key: rsa.RSAPublicKey, proof: RoleProof):
    def current():
        return verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='read-broker-install',
            content_ref=read_ref(p, key),
            nonce=nonce,
            now=datetime.now(UTC),
        )

    if not current():
        return None
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return None
    try:
        begin_security_review_transaction()
        ledger = discover_current_runtime_ledger(connection_id=p.connection_id)
        if (
            ledger is None
            or decode_bound_ledger(_wire(ledger, p, nonce), appointment=p, nonce=nonce, now=datetime.now(UTC)) is None
        ):
            return None
        prepared = _prepare_material_broker_install(
            connection_id=p.connection_id,
            maker_id=ledger.intent.actor_id,
            checker_id=ledger.acknowledgement['acknowledged_by'],
            request_fingerprint=ledger.request['request_fingerprint'],
            project=p.project,
            public_key=key,
        )
        if (
            prepared is None
            or not current()
            or p
            != read_protected_appointment(
                project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=native
            )
        ):
            return None
        return encode_plan(p, nonce, *prepared)
    finally:
        session.rollback()


def main():
    if len(sys.argv) != 9 or os.geteuid() != 1000:
        raise ValueError
    operation, project, cluster, source, image, connection, nonce, version = sys.argv[1:]
    if re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None or HEX.fullmatch(nonce) is None:
        raise ValueError
    p, native = _context(project, cluster, source, image, int(connection))
    key = public_key()
    if operation == 'prove':
        if version != '-' or _DB.exists():
            raise ValueError
        signer = _role_key()
        if signer.public_key().public_bytes_raw() != p.reviewer_key:
            raise ValueError
        now = datetime.now(UTC)
        statement = role_statement(
            p,
            role='reviewer',
            operation='read-broker-install',
            content_ref=read_ref(p, key),
            nonce=nonce,
            issued_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        sys.stdout.buffer.write(encode_read_proof(RoleProof(statement, signer.sign(statement), nonce)))
        return
    if operation != 'read' or _KEY.exists() or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None:
        raise ValueError
    proof = decode_read_proof(sys.stdin.buffer.read(MAX + 1), expected_nonce=nonce)
    if proof is None:
        raise ValueError
    with redirect_stdout(sys.stderr):
        app = create_locked_ledger_app(int(version))
        with app.app_context():
            result = read_current(p, native, nonce, key, proof)
    if result is None:
        raise ValueError
    sys.stdout.buffer.write(result)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected broker plan read refused; no provider or execution authority.') from None
