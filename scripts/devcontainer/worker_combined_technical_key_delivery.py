"""Fixed native combined result key receipt and exact observed worker start.

Only the existing measurement custody purpose can sign this one typed receipt.
No host material, private worker key, generic statement or native execution.
The protected owner must independently re-read the exact consumed attempt.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_controller import CombinedWorkerStartEvidence
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLifecycleObservation,
    lifecycle_statement,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    CombinedWorkerAuthority,
    combined_key_offer_statement,
    combined_start_statement,
)
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer.worker_authority_observation import selected_ee_release
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    appointment_fingerprint,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import (
    MountedCombinedAuthority,
    combined_authority_files,
    decode_mounted_combined_authority,
)

_START_WINDOW = timedelta(seconds=5)


@dataclass(frozen=True, slots=True, repr=False)
class CombinedKeyContext:
    mounted: MountedCombinedAuthority
    offer: CombinedKeyOffer
    started_at: datetime
    observation: CombinedLifecycleObservation


@dataclass(frozen=True, slots=True, repr=False)
class CombinedReceiptPreparationContext(CombinedKeyContext):
    """Distinct source-only custody phase; never a legacy start context."""


@dataclass(frozen=True, slots=True, repr=False)
class CombinedResultKeyCandidate:
    statement: bytes
    issued_at: datetime
    expires_at: datetime


def _deny():
    return ValueError('Combined result key or observed start refused; preserve attempt')


def _deadline(value):
    return min(
        value.started_at + _START_WINDOW, value.observation.expires_at, value.mounted.attempt.consumed.expires_at
    )


def _receipt_deadline(value):
    if type(value) is CombinedReceiptPreparationContext:
        return min(value.observation.expires_at, value.mounted.attempt.consumed.expires_at)
    if type(value) is CombinedKeyContext:
        return _deadline(value)
    raise _deny()


def qualify_key_context(p, pins, roots, value, *, now, read_current):
    return type(value) is CombinedKeyContext and _qualify_receipt_context(
        p, pins, roots, value, now=now, read_current=read_current
    )


def _qualify_receipt_context(p, pins, roots, value, *, now, read_current):
    try:
        if (
            type(value) not in (CombinedKeyContext, CombinedReceiptPreparationContext)
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
        ):
            return False
        mounted = value.mounted
        release = selected_ee_release()
        if (
            type(mounted) is not MountedCombinedAuthority
            or type(value.offer) is not CombinedKeyOffer
            or type(value.observation) is not CombinedLifecycleObservation
            or type(value.started_at) is not datetime
            or value.started_at.utcoffset() != timedelta(0)
            or mounted.binding.ee_digest != release.manifest_digest
            # Match the same two exact immutable image identities already
            # accepted by the independent launch observer (classic/containerd).
            or value.observation.worker_image_digest not in (release.manifest_digest, release.config_digest)
            or mounted.reservation != value.observation.reservation
            or value.offer.public_key != value.observation.offer_key
            or value.observation.observed_at >= value.started_at + _START_WINDOW
            or not mounted.attempt.consumed.consumed_at
            <= value.started_at
            <= value.observation.observed_at
            <= now
            < _receipt_deadline(value)
            or decode_mounted_combined_authority(
                *combined_authority_files(mounted),
                p=p,
                runtime_pins=pins,
                roots=roots,
                reservation=mounted.reservation,
                now=now,
            )
            != mounted
            or value.offer.public_key
            in (
                mounted.authority.result_root_key,
                mounted.authority.reviewer_key,
                mounted.authority.evidence.observer_key,
                mounted.authority.evidence.maker_key,
                mounted.authority.evidence.checker_key,
            )
            or not verify_lifecycle_observation(
                mounted.binding,
                mounted.attempt,
                value.observation,
                mounted.reservation,
                mounted.authority,
                phase='created',
                now=now,
            )
        ):
            return False
        Ed25519PublicKey.from_public_bytes(value.offer.public_key).verify(
            value.offer.signature,
            combined_key_offer_statement(
                mounted.binding,
                mounted.reservation.task_id,
                value.offer.public_key,
                value.started_at,
                mounted.attempt.consumed.expires_at,
            ),
        )
        return read_current() == mounted.attempt
    except Exception:
        return False


def prepare_combined_result_key(p, pins, roots, value, *, issued_at, now, read_current):
    if type(value) is not CombinedKeyContext:
        return None
    return _prepare_result_key(p, pins, roots, value, issued_at=issued_at, now=now, read_current=read_current)


def prepare_split_result_key(p, pins, roots, value, *, issued_at, now, read_current):
    if type(value) is not CombinedReceiptPreparationContext:
        return None
    return _prepare_result_key(p, pins, roots, value, issued_at=issued_at, now=now, read_current=read_current)


def _prepare_result_key(p, pins, roots, value, *, issued_at, now, read_current):
    try:
        if (
            not _qualify_receipt_context(p, pins, roots, value, now=now, read_current=read_current)
            or type(issued_at) is not datetime
            or issued_at.utcoffset() != timedelta(0)
            or not value.observation.observed_at <= issued_at <= now < _receipt_deadline(value)
        ):
            return None
        m = value.mounted
        statement = canonical_statement(
            {
                'schema': 'kaori.automation.combined_technical_result_key.v1',
                'purpose': 'combined_technical_observation_result',
                'state': 'active',
                'binding': m.binding.statement(),
                'public_key': value.offer.public_key.hex(),
                'issued_at': issued_at.isoformat(),
                'expires_at': m.attempt.consumed.expires_at.isoformat(),
            }
        )
        return CombinedResultKeyCandidate(statement, issued_at, m.attempt.consumed.expires_at)
    except Exception:
        return None


def result_key_ref(p, value, candidate):
    m = value.mounted
    return sha256(
        canonical_statement(
            {
                'schema': (
                    'kaori.automation.combined_split_receipt_authorization.v1'
                    if type(value) is CombinedReceiptPreparationContext
                    else 'kaori.automation.combined_result_key_authorization.v1'
                ),
                'appointment': appointment_fingerprint(p),
                'binding': m.binding.statement(),
                'consumption_fingerprint': m.attempt.consumption_fingerprint,
                'task_id': m.reservation.task_id,
                'launch_nonce': m.reservation.nonce,
                'launch_observation_fingerprint': sha256(
                    lifecycle_statement(
                        m.binding,
                        m.attempt,
                        value.observation,
                        observer_ref=m.authority.evidence.observer_authority_ref,
                    )
                    + value.observation.signature
                ).hexdigest(),
                'offer_signature_fingerprint': sha256(value.offer.signature).hexdigest(),
                'result_key_statement_sha256': sha256(candidate.statement).hexdigest(),
                'start_at': value.started_at.isoformat(),
                'expires_at': candidate.expires_at.isoformat(),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
    ).hexdigest()


def authorize_combined_result_key(p, pins, roots, value, candidate, reviewer, *, nonce, now, read_current):
    if type(value) is not CombinedKeyContext:
        return None
    return _authorize_result_key(
        p, pins, roots, value, candidate, reviewer, nonce=nonce, now=now, read_current=read_current
    )


def authorize_split_result_key(p, pins, roots, value, candidate, reviewer, *, nonce, now, read_current):
    if type(value) is not CombinedReceiptPreparationContext:
        return None
    return _authorize_result_key(
        p, pins, roots, value, candidate, reviewer, nonce=nonce, now=now, read_current=read_current
    )


def _authorize_result_key(p, pins, roots, value, candidate, reviewer, *, nonce, now, read_current):
    try:
        if (
            not isinstance(reviewer, Ed25519PrivateKey)
            or reviewer.public_key().public_bytes_raw() != p.reviewer_key
            or type(candidate) is not CombinedResultKeyCandidate
            or _prepare_result_key(
                p, pins, roots, value, issued_at=candidate.issued_at, now=now, read_current=read_current
            )
            != candidate
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='authorize-combined-result-key',
            content_ref=result_key_ref(p, value, candidate),
            nonce=nonce,
            issued_at=now,
            expires_at=_receipt_deadline(value),
        )
        return RoleProof(statement, reviewer.sign(statement), nonce)
    except Exception:
        return None


def sign_combined_result_key(p, pins, roots, value, candidate, authorization, *, nonce, clock, read_current):
    if type(value) is not CombinedKeyContext:
        raise _deny()
    return _sign_result_key(
        p, pins, roots, value, candidate, authorization, nonce=nonce, clock=clock, read_current=read_current
    )


def sign_split_result_key(p, pins, roots, value, candidate, authorization, *, nonce, clock, read_current):
    if type(value) is not CombinedReceiptPreparationContext:
        raise _deny()
    return _sign_result_key(
        p, pins, roots, value, candidate, authorization, nonce=nonce, clock=clock, read_current=read_current
    )


def _sign_result_key(p, pins, roots, value, candidate, authorization, *, nonce, clock, read_current):
    """Independently re-derive exact receipt, verify native pin twice, one sign."""
    try:

        def check():
            now = clock()
            if (
                type(authorization) is not RoleProof
                or authorization.nonce != nonce
                or type(candidate) is not CombinedResultKeyCandidate
                or _prepare_result_key(
                    p, pins, roots, value, issued_at=candidate.issued_at, now=now, read_current=read_current
                )
                != candidate
                or not verify_role_proof(
                    p,
                    authorization.statement,
                    authorization.signature,
                    role='reviewer',
                    operation='authorize-combined-result-key',
                    content_ref=result_key_ref(p, value, candidate),
                    nonce=nonce,
                    now=now,
                )
            ):
                raise _deny()
            if type(value) is CombinedReceiptPreparationContext:
                now = clock()
                if now >= _receipt_deadline(value) or not verify_role_proof(
                    p,
                    authorization.statement,
                    authorization.signature,
                    role='reviewer',
                    operation='authorize-combined-result-key',
                    content_ref=result_key_ref(p, value, candidate),
                    nonce=nonce,
                    now=now,
                ):
                    raise _deny()
            return now

        check()
        transport, token = acquire_worker_custody_token(
            project=p.project,
            purpose='measurement',
            cluster_id=p.cluster,
            expected_public_sha256=p.measurement_identity_ref,
        )
        _, _, mount, key = worker_custody_contract(p.project, 'measurement')
        binding = TransitIssuerBinding(
            'openbao', 'https://secret-store:8200', p.cluster, '', mount, key, 1, sha256(p.runtime_root).hexdigest()
        )

        def verify_pin():
            _require_current_cluster(transport, cluster_id=p.cluster)
            status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
            if status != 200 or qualify_transit_public_key(response.get('data'), binding) != p.runtime_root:
                raise _deny()

        verify_pin()
        check()
        status, response = transport._request(
            f'/v1/{mount}/sign/{key}',
            method='POST',
            token=token,
            payload={'input': base64.b64encode(candidate.statement).decode('ascii'), 'key_version': 1},
        )
        sig = (
            decode_transit_signature(response.get('data', {}).get('signature'), key_version=1)
            if status == 200
            else None
        )
        verify_pin()
        if sig is None:
            raise _deny()
        now = check()
        receipt = canonical_statement({'payload': json.loads(candidate.statement), 'signature': sig.hex()})
        m = value.mounted
        verified = verify_combined_technical_key_receipt(
            receipt,
            binding=m.binding,
            root_key=Ed25519PublicKey.from_public_bytes(p.runtime_root),
            not_before=value.started_at,
            not_after=m.attempt.consumed.expires_at,
            now=now,
        )
        if verified.result_key != value.offer.public_key or verified.expires_at != candidate.expires_at:
            raise _deny()
        return receipt
    except Exception:
        raise _deny() from None


def authorize_combined_worker_start(p, pins, roots, value, receipt, reviewer, *, now, read_current):
    try:
        if (
            not isinstance(reviewer, Ed25519PrivateKey)
            or reviewer.public_key().public_bytes_raw() != p.reviewer_key
            or not qualify_key_context(p, pins, roots, value, now=now, read_current=read_current)
        ):
            return None
        m = value.mounted
        verified = verify_combined_technical_key_receipt(
            receipt,
            binding=m.binding,
            root_key=Ed25519PublicKey.from_public_bytes(p.runtime_root),
            not_before=value.started_at,
            not_after=m.attempt.consumed.expires_at,
            now=now,
        )
        if (
            verified.result_key != value.offer.public_key
            or verified.expires_at != m.attempt.consumed.expires_at
            or verified.issued_at < value.observation.observed_at
        ):
            return None
        worker = CombinedWorkerAuthority(
            m.binding.statement()['parameter_fingerprint'],
            m.reservation.task_id,
            p.runtime_root,
            receipt,
            p.reviewer_key,
            m.authority.reviewer_authority_ref,
        )
        proof = reviewer.sign(
            combined_start_statement(
                m.binding, m.reservation.task_id, worker, value.started_at, m.attempt.consumed.expires_at
            )
        )
        return CombinedWorkerStartEvidence(value.offer, worker, proof, value.started_at, value.observation)
    except Exception:
        return None
