"""Public, exact-challenge custody preparation and isolated immutable publication.

No token, signing key, provider write, enrollment, or approval is handled here.
The native issuer signs the committed possession statement independently; the
deployment operator signs only the resulting qualified custody payload.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import decode_transit_signature
from app.secrets_pki.credential_issuer_resolution import (
    IssuerPossessionChallenge,
    IssuerResolutionTarget,
    issuer_possession_statement,
    verify_issuer_possession,
)
from app.secrets_pki.issuer_authority import (
    _CUSTODY_SCHEMA,
    _DEPLOYMENT_SCHEMA,
    _deployment_fields,
    _utc_time,
    inspect_signed_authority,
)
from scripts.devcontainer.issuer_receipt import _LIMIT, _bounded, _read_public_install_file, _write_once_public_receipt


def _expected(bundle: dict) -> IssuerPossessionChallenge:
    if type(bundle) is not dict or set(bundle) != {
        'possession',
        'public_key_hex',
        'key_version',
        'deployment_evidence_ref',
        'checker_id',
    }:
        raise ValueError('Invalid public custody bundle.')
    try:
        possession = bundle['possession']
        target = IssuerResolutionTarget(**possession['target'])
        expected = IssuerPossessionChallenge(
            target,
            possession['key_sha256'],
            possession['challenge_sha256'],
            possession['source_owner_id'],
            _utc_time(possession['issued_at']),
            _utc_time(possession['expires_at']),
        )
        if target.provider_key != 'openbao' or issuer_possession_statement(expected) != canonical_statement(possession):
            raise ValueError('Invalid committed possession statement.')
        if (
            not re.fullmatch(r'[a-f0-9]{64}', bundle['public_key_hex'])
            or type(bundle['checker_id']) is not int
            or bundle['checker_id'] == expected.source_owner_id
        ):
            raise ValueError('Invalid possession participants or key.')
        return expected
    except (TypeError, KeyError, AttributeError):
        raise ValueError('Invalid public custody fields.') from None


def _authority_directory(directory: Path) -> int:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        os.close(fd)
        raise ValueError('Unsafe authority directory.')
    return fd


def _qualify(fd: int, bundle: dict, signature: str, now: datetime) -> tuple[dict, bytes, bytes, str]:
    expected = _expected(bundle)
    target = expected.target
    pin = _read_public_install_file(fd, 'root.pub', 66)
    name = f'deployment-{target.deployment_ref}.json'
    deployment = _read_public_install_file(fd, name, _LIMIT)
    current = inspect_signed_authority(deployment, pin, schema=_DEPLOYMENT_SCHEMA, now=now)
    scope = CredentialIssuerScope(
        target.integration_instance_id,
        target.provider_key,
        target.provider_namespace,
        target.mount,
        target.deployment_ref,
    )
    transit = _deployment_fields(current[0], scope) if current is not None else None
    if (
        current is None
        or transit is None
        or (
            current[3] != bundle['deployment_evidence_ref']
            or current[0]['source_owner_id'] != expected.source_owner_id
            or current[0]['checker_id'] != bundle['checker_id']
            or transit.key_sha256 != expected.key_sha256
            or type(bundle['key_version']) is not int
            or bundle['key_version'] != transit.key_version
            or not expected.issued_at <= now < min(expected.expires_at, current[2])
            or expected.expires_at - expected.issued_at > timedelta(minutes=10)
        )
    ):
        raise ValueError('Current exact signed deployment and challenge are required.')
    native = decode_transit_signature(signature, key_version=transit.key_version)
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(bundle['public_key_hex']))
    if native is None or not verify_issuer_possession(expected, signature=native, verification_key=key, now=now):
        raise ValueError('Native possession signature does not match the committed statement.')
    payload = {
        'schema': _CUSTODY_SCHEMA,
        'state': 'active',
        'deployment_evidence_ref': current[3],
        'key_sha256': expected.key_sha256,
        'revision_number': target.revision_number,
        'challenge_sha256': expected.challenge_sha256,
        'source_owner_id': expected.source_owner_id,
        'checker_id': bundle['checker_id'],
        'issued_at': now.isoformat(),
        'expires_at': min(expected.expires_at, current[2]).isoformat(),
    }
    return payload, pin, deployment, name


def make_custody_payload(bundle: dict, signature: str, directory: Path, *, now: datetime) -> dict:
    fd = _authority_directory(directory)
    try:
        return _qualify(fd, bundle, signature, now)[0]
    finally:
        os.close(fd)


def published_possession_digest(bundle: dict, directory: Path, *, now: datetime) -> str | None:
    """A current complete pair is idempotent; partial or conflicting evidence is a hold.

    This is a protected publisher-side readback, not approval or native access.
    """
    expected = _expected(bundle)
    fd = _authority_directory(directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        values = []
        for kind in ('custody', 'possession'):
            try:
                values.append(_read_public_install_file(fd, f'{kind}-{expected.challenge_sha256}.json', _LIMIT))
            except FileNotFoundError:
                values.append(None)
        signed, proof = values
        if signed is None and proof is None:
            return None
        if signed is None or proof is None:
            raise ValueError('Partial issuer evidence exists; preserve and reconcile.')
        digest = sha256(signed).hexdigest()
        data = json.loads(proof)
        if (
            not isinstance(data, dict)
            or set(data) != {'schema', 'challenge_sha256', 'custody_evidence_ref', 'signature'}
            or canonical_statement(data) != proof
            or data['schema'] != 'kaori.secrets.issuer_possession_delivery.v1'
            or data['challenge_sha256'] != expected.challenge_sha256
            or data['custody_evidence_ref'] != digest
        ):
            raise ValueError('Existing public proof conflicts; preserve evidence.')
        current, pin, _, _ = _qualify(fd, bundle, data['signature'], now)
        verified = inspect_signed_authority(signed, pin, schema=_CUSTODY_SCHEMA, now=now)
        if verified is None or {k: v for k, v in verified[0].items() if k != 'issued_at'} != {
            k: v for k, v in current.items() if k != 'issued_at'
        }:
            raise ValueError('Existing signed custody is unqualified.')
        if _qualify(fd, bundle, data['signature'], verified[1])[0] != verified[0]:
            raise ValueError('Existing custody issuance context is unqualified.')
        return digest
    finally:
        os.close(fd)


def install_custody(
    bundle: dict, signature: str, approved: dict, signed: bytes, directory: Path, *, now: datetime
) -> str:
    fd = _authority_directory(directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        actual, pin, deployment, deployment_name = _qualify(fd, bundle, signature, now)
        issued = _utc_time(approved.get('issued_at')) if isinstance(approved, dict) else None
        if issued is None or issued > now or _qualify(fd, bundle, signature, issued)[0] != approved:
            raise ValueError('Custody payload differs from the approved exact challenge.')
        if {k: v for k, v in actual.items() if k != 'issued_at'} != {
            k: v for k, v in approved.items() if k != 'issued_at'
        }:
            raise ValueError('Custody context changed before installation.')
        verified = inspect_signed_authority(signed, pin, schema=_CUSTODY_SCHEMA, now=now)
        if verified is None or verified[0] != approved or signed != signed.strip():
            raise ValueError('Invalid independent signed custody evidence.')
        name = f'custody-{approved["challenge_sha256"]}.json'

        def verify_context():
            if (
                _read_public_install_file(fd, 'root.pub', 66) != pin
                or _read_public_install_file(fd, deployment_name, _LIMIT) != deployment
            ):
                raise ValueError('Deployment authority changed.')

        digest = sha256(signed).hexdigest()
        proof_name = f'possession-{approved["challenge_sha256"]}.json'
        proof = canonical_statement(
            {
                'schema': 'kaori.secrets.issuer_possession_delivery.v1',
                'challenge_sha256': approved['challenge_sha256'],
                'custody_evidence_ref': digest,
                'signature': signature,
            }
        )
        # Preflight both immutable names under the existing directory lock.
        # Deliver the proof first: it is unusable without the independently
        # signed matching custody receipt, which remains the commit marker.
        for filename, expected in ((name, signed), (proof_name, proof)):
            try:
                previous = _read_public_install_file(fd, filename, _LIMIT)
            except FileNotFoundError:
                continue
            if previous != expected:
                raise ValueError('Conflicting public issuer evidence exists; preserve it.')
        if _write_once_public_receipt(fd, proof_name, proof, verify_context) != proof:
            raise ValueError('Conflicting possession evidence exists; preserve it.')
        if _write_once_public_receipt(fd, name, signed, verify_context) != signed:
            raise ValueError('Conflicting custody evidence exists; preserve it.')
        verify_context()
        if _read_public_install_file(fd, proof_name, _LIMIT) != proof:
            raise ValueError('Possession evidence changed during installation.')
        return digest
    finally:
        os.close(fd)


def prepare_pending_bundle(connection_id: int, *, allow_empty: bool = False) -> dict | None:
    """Read exactly one committed current pending challenge; never create it."""
    from sqlalchemy import select

    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.models.integration import IntegrationInstance
    from app.models.secrets_pki import SecretCredentialIssuerChallenge, SecretCredentialIssuerRevision
    from app.secrets_pki.issuer_authority import resolve_deployment_authority
    from app.secrets_pki.issuer_lifecycle import (
        _challenge,
        _scope_admission,
        begin_issuer_transaction,
        require_local_issuer_preparation,
    )
    from app.secrets_pki.issuer_web import local_issuer_setup_review_scope

    scope = local_issuer_setup_review_scope()
    now = datetime.now(UTC)
    authority = resolve_deployment_authority(scope, now=now) if scope else None
    if authority is None or not review.local_connection(db.session.get(IntegrationInstance, connection_id)):
        raise ValueError('Qualified current local deployment required.')
    event = review._latest(connection_id, scope)
    status, receipt = review._current_review(event, scope)
    if status != 'verified' or receipt != authority:
        raise ValueError('Independent setup verification is not current.')
    db.session.rollback()
    try:
        begin_issuer_transaction()
        require_local_issuer_preparation(scope)
        for actor, permission in (
            (authority.source_owner_id, 'request_credential_issuer'),
            (authority.checker_id, 'approve_credential_issuer'),
        ):
            _scope_admission(actor, scope, 'secrets_pki.' + permission, now)
        draft = db.session.scalar(
            select(SecretCredentialIssuerRevision)
            .where(
                SecretCredentialIssuerRevision.integration_instance_id == scope.instance_id,
                SecretCredentialIssuerRevision.provider_namespace == scope.provider_namespace,
                SecretCredentialIssuerRevision.mount == scope.mount,
            )
            .order_by(SecretCredentialIssuerRevision.revision_number.desc())
            .limit(1)
        )
        if draft is None:
            if allow_empty:
                return None
            raise ValueError('No exact current issuer draft.')
        if draft.deployment_ref != scope.deployment_ref or draft.provider_key != scope.provider_key or draft.key_sha256 != authority.transit.key_sha256:
            raise ValueError('Issuer draft differs from the current deployment.')
        if draft.lifecycle_status != 'draft':
            if allow_empty and draft.lifecycle_status in ('active', 'revoked', 'expired'):
                return None
            raise ValueError('No exact current issuer draft.')
        if draft.requested_by_user_id != authority.source_owner_id:
            raise ValueError('Issuer draft requester differs from the current deployment.')
        model = SecretCredentialIssuerChallenge
        pending = db.session.scalars(
            select(model)
            .where(
                model.integration_instance_id == scope.instance_id,
                model.provider_key == scope.provider_key,
                model.provider_namespace == scope.provider_namespace,
                model.mount == scope.mount,
                model.deployment_ref == scope.deployment_ref,
                model.revision_number == draft.revision_number + 1,
                model.lifecycle_status == 'pending',
                model.expires_at > now,
            )
            .limit(2)
        ).all()
        if not pending and allow_empty:
            return None
        if (
            len(pending) != 1
            or pending[0].source_owner_id != authority.source_owner_id
            or pending[0].key_sha256 != authority.transit.key_sha256
        ):
            raise ValueError('No unique current possession challenge.')
        expected = _challenge(scope, pending[0])
        statement = issuer_possession_statement(expected)
        if statement is None or sha256(bytes.fromhex(draft.public_key_hex)).hexdigest() != expected.key_sha256:
            raise ValueError('Draft public key differs from the committed challenge.')
        return {
            'possession': json.loads(statement),
            'public_key_hex': draft.public_key_hex,
            'key_version': authority.transit.key_version,
            'deployment_evidence_ref': authority.evidence_ref,
            'checker_id': authority.checker_id,
        }
    finally:
        db.session.rollback()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'observe', 'readback', 'qualify', 'install'))
    parser.add_argument('--connection', type=int)
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--signature', type=Path)
    parser.add_argument('--approved', type=Path)
    parser.add_argument('--signed', type=Path)
    options = parser.parse_args()
    try:
        if options.action in ('prepare', 'observe'):
            import runpy
            from contextlib import redirect_stdout

            if (
                not options.connection
                or any((options.bundle, options.signature, options.approved, options.signed))
                or os.getenv('APP_ENV') != 'development'
            ):
                raise ValueError('Exact local connection required.')
            os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
            with redirect_stdout(sys.stderr):
                from run import app

                with app.app_context():
                    result = prepare_pending_bundle(options.connection, allow_empty=options.action == 'observe')
            if options.action == 'observe':
                result = {'schema': 'kaori.issuer.controller_pending.v1', 'bundle': result}
            sys.stdout.buffer.write(canonical_statement(result))
            return 0
        if os.geteuid() != 0 or not options.bundle or options.connection is not None:
            raise ValueError('Isolated authority publisher required.')
        directory = Path('/run/kaori/issuer-authority')
        bundle = json.loads(_bounded(options.bundle, _LIMIT))
        now = datetime.now(UTC)
        if options.action == 'readback' and not any((options.signature, options.approved, options.signed)):
            digest = published_possession_digest(bundle, directory, now=now)
            sys.stdout.buffer.write(canonical_statement({'schema':'kaori.issuer.controller_readback.v1','digest':digest}))
            return 0
        if not options.signature:
            raise ValueError('Native possession proof required.')
        signature = _bounded(options.signature, 128).decode('ascii')
        if options.action == 'qualify' and options.approved is None and options.signed is None:
            sys.stdout.buffer.write(canonical_statement(make_custody_payload(bundle, signature, directory, now=now)))
            return 0
        if options.action == 'install' and options.approved and options.signed:
            approved = json.loads(_bounded(options.approved, _LIMIT))
            result = install_custody(bundle, signature, approved, _bounded(options.signed, _LIMIT), directory, now=now)
            print('ISSUER_CUSTODY_INSTALLED=' + result)
            return 0
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        parser.exit(1, 'Issuer custody qualification refused; retain existing evidence.\n')
    parser.error('Invalid custody publisher invocation.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
