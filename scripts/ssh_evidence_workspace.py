"""Development workspace side of the bounded SSH evidence ceremony.

Only stdin carries temporary provider credentials. Native inspection/signing
already has a strict shared implementation. Outputs are public evidence only.
No credential access, grant approval, file publication, or execution is admitted.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import runpy
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.secrets_pki.credential_evidence_publication import (
    _prepare_with_openbao_transit,
    finalize_openbao_credential_evidence,
)
from app.secrets_pki.issuer_authority import credential_evidence_history, credential_publication_name
from scripts.devcontainer.credential_evidence_intake import (
    PublicationSelection,
    _current_draft_rows,
    historical_draft_rows,
    qualify_current_publication_selection,
    qualify_equivalent_replacement,
)
from scripts.ssh_evidence_delegation import requalify_intake, retire_pair, serialize_intake, validate_intake


def _deny() -> ValueError:
    return ValueError('Exact SSH evidence workspace operation refused.')


class WorkspaceStageError(ValueError):
    def __init__(self, stage: str):
        super().__init__('Exact SSH evidence workspace boundary refused.')
        self.stage = stage


def current_selection(connection_id: int) -> PublicationSelection:
    try:
        return qualify_current_publication_selection(connection_id=connection_id, now=datetime.now(UTC))
    finally:
        db.session.rollback()


def prepare_native_proof(qualify: Callable[[], PublicationSelection], tokens: tuple[str, str], *, transport) -> bytes:
    try:
        if len(tokens) != 2 or len(set(tokens)) != 2:
            raise _deny()
        original = qualify()
        payload = _prepare_with_openbao_transit(
            original.native.selector,
            deployment=original.native.deployment,
            token=tokens[0],
            inspection_token=tokens[1],
            credential_path=original.native.path,
            issued_at=original.issued_at,
            expires_at=original.expires_at,
        )
        if qualify() != original:
            raise _deny()
        return payload
    finally:
        retire_pair(transport, tokens)


def _decode(value: str, *, limit: int) -> bytes:
    if not isinstance(value, str) or len(value) > 2 * limit:
        raise _deny()
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= limit or base64.b64encode(raw).decode('ascii') != value:
        raise _deny()
    return raw


def fixed_transport():
    return KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )


def retire_issued_tokens(intake: dict) -> bytes:
    if set(intake) != {'tokens'} or type(intake['tokens']) is not list or len(intake['tokens']) != 2:
        raise _deny()
    tokens = tuple(intake['tokens'])
    if len(set(tokens)) != 2 or any(
        not isinstance(t, str) or re.fullmatch(r'[!-~]{1,4096}', t) is None for t in tokens
    ):
        raise _deny()
    transport = fixed_transport()
    active = []
    failed = False
    for token in tokens:
        try:
            status, response = transport._request('/v1/auth/token/lookup-self', token=token)
            if status == 403:
                continue
            identity = response.get('data', {})
            policies = identity.get('policies')
            if (
                status != 200
                or type(policies) is not list
                or len(policies) != 1
                or re.fullmatch(r'kaori-ssh-evidence-(sign|inspect)-[a-f0-9]{64}', policies[0]) is None
                or identity.get('renewable') is not False
            ):
                failed = True
                continue
            active.append(token)
        except Exception:
            failed = True
    retire_pair(transport, tuple(active))
    if failed:
        raise _deny()
    return b'RETIRED'


def rebind_attested_checkpoint(connection_id: int, intake: dict) -> bytes:
    """Requalify a still-valid public signature for a distinct exact shorter draft cohort.

    Prior expired rows establish equivalence only. All authorization remains a
    separate current live decision. The original signed payload and deadline
    are never changed; no provider, signer, grant, or file write is invoked.
    """
    if set(intake) != {'bundle', 'cluster', 'record', 'created', 'payload', 'signature'}:
        raise _deny()
    if re.fullmatch(r'[a-f0-9]{128}', intake['signature']) is None:
        raise _deny()
    bundle = _decode(intake['bundle'], limit=16384)
    receipt = EnrolledSSHVersion(intake['cluster'], intake['record'], datetime.fromisoformat(intake['created']))
    now = datetime.now(UTC)
    try:
        original = validate_intake(bundle, receipt=receipt, cluster=intake['cluster'], now=now)
        if json.loads(bundle)['connection_id'] != connection_id:
            raise _deny()
        old_rows = historical_draft_rows(connection_id=connection_id, at=original.issued_at, now=now)
        _, new_rows = _current_draft_rows(connection_id=connection_id, now=now)
        current = qualify_current_publication_selection(connection_id=connection_id, now=now)
        cohort_ref = qualify_equivalent_replacement(original, old_rows, new_rows, connection_id=connection_id, now=now)
        if (
            cohort_ref != current.cohort_ref
            or original.native != current.native
            or original.issuer_evidence_ref != current.issuer_evidence_ref
            or original.verification_key_hex != current.verification_key_hex
            or original.expires_at > current.expires_at
        ):
            raise _deny()
        rebound = replace(original, cohort_ref=cohort_ref)
        new_bundle = serialize_intake(connection_id, rebound)
    finally:
        db.session.rollback()

    # Separate signed version evidence from the rollback-only cohort comparison.
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(rebound.verification_key_hex))
    artifact = finalize_openbao_credential_evidence(
        rebound.native.selector,
        deployment=rebound.native.deployment,
        verification_key=key,
        payload=_decode(intake['payload'], limit=16384),
        independent_signature=bytes.fromhex(intake['signature']),
        issued_at=rebound.issued_at,
        expires_at=rebound.expires_at,
        now=datetime.now(UTC),
    )
    if (
        artifact is None
        or requalify_intake(
            new_bundle,
            current_selection(connection_id),
            receipt=receipt,
            cluster=intake['cluster'],
            now=datetime.now(UTC),
        )
        != rebound
    ):
        raise _deny()
    return canonical_statement({**intake, 'bundle': base64.b64encode(new_bundle).decode('ascii')})


def operation(mode: str, connection_id: int, intake: dict) -> bytes:
    if mode == 'rebind':
        return rebind_attested_checkpoint(connection_id, intake)
    if mode == 'prepare':
        if intake:
            raise _deny()
        selection = current_selection(connection_id)
        history = credential_evidence_history(
            selection.native.selector,
            deployment=selection.native.deployment,
            issuer_evidence_ref=selection.issuer_evidence_ref,
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(selection.verification_key_hex)),
            now=selection.issued_at,
        )
        if (
            history is None
            or credential_publication_name(
                selection.native.selector, history, issued_at=selection.issued_at, evidence_ref=''
            )
            is None
        ):
            raise _deny()
        return serialize_intake(connection_id, selection)
    bundle = _decode(intake['bundle'], limit=16384)
    value = json.loads(bundle)
    if value['connection_id'] != connection_id:
        raise _deny()
    receipt = EnrolledSSHVersion(intake['cluster'], intake['record'], datetime.fromisoformat(intake['created']))
    cluster = intake['cluster']

    def qualify():
        return requalify_intake(
            bundle, current_selection(connection_id), receipt=receipt, cluster=cluster, now=datetime.now(UTC)
        )

    if mode == 'native':
        if set(intake) != {'bundle', 'cluster', 'record', 'created', 'tokens'}:
            raise _deny()
        tokens = tuple(intake['tokens'])
        if len(tokens) != 2 or any(not isinstance(t, str) or re.fullmatch(r'[!-~]{1,4096}', t) is None for t in tokens):
            raise _deny()
        # Use separately configured trusted transport for cleanup even when current DB selection refuses.
        transport = fixed_transport()
        return prepare_native_proof(qualify, tokens, transport=transport)
    if mode == 'qualify':
        if set(intake) != {'bundle', 'cluster', 'record', 'created'}:
            raise _deny()
        qualify()
        return b'QUALIFIED'
    if mode == 'readback':
        if (
            set(intake) != {'bundle', 'cluster', 'record', 'created', 'digest'}
            or re.fullmatch(r'[a-f0-9]{64}', intake['digest']) is None
        ):
            raise _deny()
        original = qualify()
        from app.infrastructure_automation.credential_evidence import resolve_source_only_credential_evidence
        from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
        from scripts.devcontainer.credential_evidence_intake import _current_draft_rows

        now = datetime.now(UTC)
        try:
            _, rows = _current_draft_rows(connection_id=connection_id, now=now)
            for policy, target, _ in rows:
                evidence = resolve_source_only_credential_evidence(
                    policy, target, now=now, remote_candidate=target.operation_key == REMOTE_PLAYBOOK
                )
                if (
                    evidence is None
                    or evidence.evidence_ref != intake['digest']
                    or evidence.expires_at != original.expires_at
                ):
                    raise _deny()
            return b'VERIFIED=6/6'
        finally:
            db.session.rollback()
    if mode == 'finalize':
        if set(intake) != {'bundle', 'cluster', 'record', 'created', 'payload', 'signature'}:
            raise _deny()
        try:
            original = qualify()
        except Exception:
            raise WorkspaceStageError('current-cohort') from None
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(original.verification_key_hex))
            artifact = finalize_openbao_credential_evidence(
                original.native.selector,
                deployment=original.native.deployment,
                verification_key=key,
                payload=_decode(intake['payload'], limit=16384),
                independent_signature=bytes.fromhex(intake['signature']),
                issued_at=original.issued_at,
                expires_at=original.expires_at,
                now=datetime.now(UTC),
            )
            if artifact is None:
                raise _deny()
        except Exception:
            raise WorkspaceStageError('signed-artifact') from None
        try:
            if qualify() != original:
                raise _deny()
        except Exception:
            raise WorkspaceStageError('cohort-recheck') from None
        return canonical_statement({'name': artifact[0], 'artifact': base64.b64encode(artifact[1]).decode('ascii')})
    raise _deny()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'qualify', 'native', 'finalize', 'readback', 'retire', 'rebind'))
    parser.add_argument('--connection', type=int, required=True)
    args = parser.parse_args()
    try:
        if os.getenv('APP_ENV') != 'development' or args.connection <= 0:
            raise _deny()
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise _deny()
        intake = json.loads(raw) if raw else {}
        if args.mode == 'retire':
            sys.stdout.buffer.write(retire_issued_tokens(intake))
            return
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                result = operation(args.mode, args.connection, intake)
        sys.stdout.buffer.write(result)
    except WorkspaceStageError as exc:
        print('SSH_WORKSPACE_STOPPED; mode=finalize; stage=' + exc.stage, file=sys.stderr, flush=True)
        raise SystemExit('Exact SSH evidence workspace operation refused; preserve target.') from None
    except Exception:
        raise SystemExit('Exact SSH evidence workspace operation refused; preserve target.') from None


if __name__ == '__main__':
    main()
