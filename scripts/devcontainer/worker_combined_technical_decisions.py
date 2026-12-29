"""Native v4 measurement, decision candidates and distinct purpose signing.

Source-only private role adapter. It never obtains user approval from a
caller-supplied hash. The protected deployment reader supplies current
canonical request/decision and exact actual observer/provenance evidence.
No role transport, writer, provider signing or deployment has been invoked
by registering this source.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_admission import (
    CombinedAttemptEvidence,
    combined_attempt_scope,
    combined_intent_role_statement,
    verify_combined_attempt_admission,
)
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from app.infrastructure_automation.remote_combined_technical_controller import CombinedControllerAuthority
from app.infrastructure_automation.remote_combined_technical_request import CombinedRequestDecision
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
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
from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
from scripts.devcontainer.worker_authority_delivery import review_worker_authority_delivery
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    ObservedWorkerAndEE,
    VerifiedRegistryWorker,
    _qualified,
    selected_ee_release,
)
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    appointment_fingerprint,
    authenticated_evidence_ports,
    authority_policy,
    observer_content_ref,
    registry_content_ref,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import CombinedNativePinset, qualify_combined_native_pins

ReadCurrent = Callable[[], tuple[CombinedRequestDecision, CombinedTechnicalContextSnapshot] | None]
_PURPOSES = {'admission': 'maker', 'transition': 'checker'}
_FLAGS = {'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class NativeCombinedObservation:
    paired: ObservedWorkerAndEE
    worker_registry: VerifiedRegistryWorker
    ee_registry: VerifiedRegistryWorker
    observer_proof: RoleProof
    observer_nonce: str
    registry_proofs: tuple[RoleProof, RoleProof]
    registry_nonces: tuple[str, str]


@dataclass(frozen=True, slots=True, repr=False)
class CombinedNativeRequest:
    source: CombinedTechnicalSourceReview
    target: CombinedTechnicalContextSnapshot
    decision: CombinedRequestDecision


@dataclass(frozen=True, slots=True, repr=False)
class CombinedMeasurementCandidate:
    binding: CombinedTechnicalResultBinding
    measurement_wire: bytes


@dataclass(frozen=True, slots=True, repr=False)
class CombinedNativeIntent:
    binding: CombinedTechnicalResultBinding
    measurement_wire: bytes
    intent_wire: bytes
    not_after: datetime
    freshness_expires_at: datetime
    checker_id: int


def _deny():
    return ValueError('Combined native decision refused; preserve target')


def _utc(value):
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def combined_observation_selector(request: CombinedNativeRequest) -> dict:
    r, t, s = request.decision.request, request.target, request.source
    if (
        type(request) is not CombinedNativeRequest
        or type(request.decision) is not CombinedRequestDecision
        or type(t) is not CombinedTechnicalContextSnapshot
        or type(s) is not CombinedTechnicalSourceReview
        or r.context_fingerprint != t.context_fingerprint
        or t.context.fingerprint(t.targets) != t.context_fingerprint
        or r.connection_id != t.context.connection_id
        or r.actor_id == request.decision.checker_id
        or not all(
            _digest(v) for v in (r.request_fingerprint, request.decision.acknowledgement_fingerprint, r.attempt_nonce)
        )
        or s.revision != TECHNICAL_CANDIDATE_SHA
        or s.fingerprint != combined_technical_source_fingerprint()
    ):
        raise _deny()
    profile, policy = combined_technical_source_policy_blobs()
    if (
        (s.profile_blob, s.policy_blob) != (profile, policy)
        or s.execution_authorized is not False
        or s.mutation_authorized is not False
        or t.source_revision != s.revision
        or t.execution_authorized is not False
        or t.mutation_authorized is not False
    ):
        raise _deny()
    return {
        'operation': 'linux.remote_preflight.technical.v4',
        'connection_id': r.connection_id,
        'actor_id': r.actor_id,
        'checker_id': request.decision.checker_id,
        'job_public_id': r.job_public_id,
        'attempt_nonce': r.attempt_nonce,
        'request_fingerprint': r.request_fingerprint,
        'acknowledgement_fingerprint': request.decision.acknowledgement_fingerprint,
        'source_review_fingerprint': s.fingerprint,
        'target_review_fingerprint': t.context_fingerprint,
        'host_registry_fingerprint': t.context.host_registry_fingerprint,
        'host_access_fingerprint': t.context.host_access_fingerprint,
        'inventory_store_binding': t.context.inventory_store_binding,
        'execution_environment_digest': t.execution_environment_digest,
        'targets_fingerprint': technical_targets_fingerprint(t.targets),
    }


def _current(request: CombinedNativeRequest, read_current: ReadCurrent, now: datetime) -> bool:
    try:
        r, d, t = request.decision.request, request.decision, request.target
        return (
            _utc(now)
            and r.issued_at <= d.acknowledged_at <= now < min(d.expires_at, r.expires_at, t.expires_at)
            and read_current() == (d, t)
        )
    except Exception:
        return False


def _measurement_inputs(
    p: PrincipalAppointment,
    pins: CombinedNativePinset,
    request: CombinedNativeRequest,
    observation: NativeCombinedObservation,
    *,
    now: datetime,
    read_current: ReadCurrent,
):
    selector = combined_observation_selector(request)
    if p.connection_id != selector['connection_id'] or not _current(request, read_current, now):
        raise _deny()
    if type(observation) is not NativeCombinedObservation:
        raise _deny()
    pair, wr, ee = observation.paired, observation.worker_registry, observation.ee_registry
    if (
        type(pair) is not ObservedWorkerAndEE
        or type(pair.worker) is not ObservedDeploymentWorker
        or type(wr) is not VerifiedRegistryWorker
        or type(ee) is not VerifiedRegistryWorker
        or not _qualified(wr.release)
        or not _qualified(ee.release)
        or pair.worker.project != p.project
        or pair.worker.release != wr.release
        or pair.ee_release != ee.release
        or pair.ee_release != selected_ee_release()
        or pair.ee_release.manifest_digest != selector['execution_environment_digest']
        or pair.worker.runtime_revision != wr.release.source_revision
        or not _digest(pair.worker.runtime_id)
        or pair.ee_registry_evidence_ref != ee.evidence_ref
        or pair.request_fingerprint != selector['request_fingerprint']
        or pair.acknowledgement_fingerprint != selector['acknowledgement_fingerprint']
        or not _digest(pair.measurement_evidence_ref)
        or not request.decision.acknowledged_at <= pair.measured_at <= now
        or pair.worker.observed_at != pair.measured_at
        or any(
            not v.verified_at <= pair.measured_at <= now < v.expires_at or not _digest(v.evidence_ref) for v in (wr, ee)
        )
        or any(v.execution_authorized is not False or v.delivery_authorized is not False for v in (pair, wr, ee))
    ):
        raise _deny()
    if (
        review_worker_authority_delivery(p.project, pair.worker.volume, pair.worker.consumers).status
        != 'mount_metadata_matched'
    ):
        raise _deny()
    worker = pair.worker.consumers['automation-worker']
    if worker['Id'] != pair.worker.runtime_id or worker['Image'] not in (
        wr.release.config_digest,
        wr.release.manifest_digest,
    ):
        raise _deny()
    ports = authenticated_evidence_ports(
        p,
        observer_proof=observation.observer_proof,
        observer_nonce=observation.observer_nonce,
        registry_proofs=observation.registry_proofs,
        registry_nonces=observation.registry_nonces,
        clock=lambda: now,
    )
    policy = authority_policy(p)
    if not (ports.observer(policy, selector, pair) and ports.provenance(policy, wr) and ports.provenance(policy, ee)):
        raise _deny()
    worker_ref = sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_worker_review.v1',
                'selector': selector,
                'observer_content_ref': observer_content_ref(selector, pair),
                'worker_registry_ref': registry_content_ref(wr),
                'ee_registry_ref': registry_content_ref(ee),
                'native_measurement_ref': pair.measurement_evidence_ref,
            }
        )
    ).hexdigest()
    t = request.target
    binding = CombinedTechnicalResultBinding(
        selector['job_public_id'],
        selector['actor_id'],
        selector['connection_id'],
        selector['attempt_nonce'],
        selector['source_review_fingerprint'],
        worker_ref,
        selector['target_review_fingerprint'],
        '0' * 64,
        '0' * 64,
        selector['host_registry_fingerprint'],
        selector['host_access_fingerprint'],
        selector['inventory_store_binding'],
        selector['execution_environment_digest'],
        selector['targets_fingerprint'],
    )
    ceiling = min(request.decision.expires_at, t.expires_at, wr.expires_at, ee.expires_at)
    proof_deadline = min(
        _timestamp(json.loads(proof.statement)['expires_at'])
        for proof in (observation.observer_proof, *observation.registry_proofs)
    )
    fresh = min(pair.measured_at + timedelta(seconds=60), ceiling, proof_deadline)
    if not now < fresh:
        raise _deny()
    measurement = {
        'schema': 'kaori.automation.combined_technical_measurement.v1',
        'scope': combined_attempt_scope(binding, t.targets),
        'observer_authority_ref': pins.observer_ref,
        'native_measurement_ref': pair.measurement_evidence_ref,
        'measured_at': pair.measured_at.isoformat(),
        'freshness_expires_at': fresh.isoformat(),
        'runtime_activation_authorized': False,
        **_FLAGS,
    }
    return binding, measurement, min(ceiling, fresh + timedelta(seconds=90)), fresh


def prepare_combined_native_measurement(
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    request: CombinedNativeRequest,
    observation: NativeCombinedObservation,
    observer: Ed25519PrivateKey,
    *,
    now: datetime,
    read_current: ReadCurrent,
) -> CombinedMeasurementCandidate | None:
    """Only the appointed independent observer signs exact current v4 measurement."""
    try:
        pins = qualify_combined_native_pins(p, runtime_pins, roots)
        if pins is None or observer.public_key().public_bytes_raw() != pins.observer_key:
            return None
        binding, measurement, _ceiling, _fresh = _measurement_inputs(
            p, pins, request, observation, now=now, read_current=read_current
        )
        wire = canonical_statement(
            {'payload': measurement, 'signature': observer.sign(canonical_statement(measurement)).hex()}
        )
        if not _current(request, read_current, now):
            return None
        return CombinedMeasurementCandidate(
            replace(binding, runtime_evidence_fingerprint=sha256(wire).hexdigest()), wire
        )
    except Exception:
        return None


def prepare_combined_native_intent(
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    request: CombinedNativeRequest,
    observation: NativeCombinedObservation,
    measured: CombinedMeasurementCandidate,
    *,
    now: datetime,
    read_current: ReadCurrent,
) -> CombinedNativeIntent | None:
    """Both purpose roles independently derive the identical exact intent."""
    try:
        pins = qualify_combined_native_pins(p, runtime_pins, roots)
        if pins is None or type(measured) is not CombinedMeasurementCandidate:
            return None
        binding, expected, ceiling, fresh = _measurement_inputs(
            p, pins, request, observation, now=now, read_current=read_current
        )
        if type(measured.measurement_wire) is not bytes or not 0 < len(measured.measurement_wire) <= 16384:
            return None
        envelope = json.loads(measured.measurement_wire)
        wire = canonical_statement(expected)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or envelope['payload'] != expected
            or canonical_statement(envelope) != measured.measurement_wire
            or not verify_statement(
                wire,
                issued_at=observation.paired.measured_at,
                expires_at=fresh,
                signature=bytes.fromhex(envelope['signature']),
                verification_key=Ed25519PublicKey.from_public_bytes(pins.observer_key),
                now=now,
            )
        ):
            return None
        binding = replace(binding, runtime_evidence_fingerprint=sha256(measured.measurement_wire).hexdigest())
        if measured.binding != binding:
            return None
        intent = {
            'schema': 'kaori.automation.combined_technical_attempt_intent.v1',
            'scope': combined_attempt_scope(binding, request.target.targets),
            'measurement_fingerprint': binding.runtime_evidence_fingerprint,
            'maker_authority_ref': pins.maker_ref,
            'checker_authority_ref': pins.checker_ref,
            'checker_id': request.decision.checker_id,
            'freshness_expires_at': fresh.isoformat(),
            'not_after': ceiling.isoformat(),
            'max_seconds': 90,
            'use_limit': 1,
            **_FLAGS,
        }
        raw = canonical_statement(intent)
        return CombinedNativeIntent(
            replace(binding, attempt_authority_fingerprint=sha256(raw).hexdigest()),
            measured.measurement_wire,
            raw,
            ceiling,
            fresh,
            request.decision.checker_id,
        )
    except Exception:
        return None


def _decision_ref(p: PrincipalAppointment, intent: CombinedNativeIntent, purpose: str) -> str:
    if purpose not in _PURPOSES:
        raise _deny()
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_native_decision_review.v1',
                'appointment': appointment_fingerprint(p),
                'binding': intent.binding.statement(),
                'purpose': purpose,
                'intent_sha256': sha256(intent.intent_wire).hexdigest(),
                'expires_at': intent.freshness_expires_at.isoformat(),
            }
        )
    ).hexdigest()


def authorize_combined_native_decision(
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    request: CombinedNativeRequest,
    observation: NativeCombinedObservation,
    measured: CombinedMeasurementCandidate,
    intent: CombinedNativeIntent,
    reviewer: Ed25519PrivateKey,
    *,
    purpose: str,
    nonce: str,
    now: datetime,
    read_current: ReadCurrent,
) -> RoleProof | None:
    try:
        if reviewer.public_key().public_bytes_raw() != p.reviewer_key or intent != prepare_combined_native_intent(
            p, runtime_pins, roots, request, observation, measured, now=now, read_current=read_current
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='authorize-statement',
            content_ref=_decision_ref(p, intent, purpose),
            nonce=nonce,
            issued_at=now,
            expires_at=min(intent.freshness_expires_at, now + timedelta(seconds=30)),
        )
        return RoleProof(statement, reviewer.sign(statement), nonce)
    except Exception:
        return None


def sign_combined_native_decision(
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    request: CombinedNativeRequest,
    observation: NativeCombinedObservation,
    measured: CombinedMeasurementCandidate,
    intent: CombinedNativeIntent,
    proof: RoleProof,
    *,
    purpose: str,
    nonce: str,
    clock: Callable[[], datetime],
    read_current: ReadCurrent,
) -> bytes:
    """Exact v4 purpose signer. No generic statement or other native key selection."""

    def current():
        now = clock()
        return (
            purpose in _PURPOSES
            and type(proof) is RoleProof
            and proof.nonce == nonce
            and intent
            == prepare_combined_native_intent(
                p, runtime_pins, roots, request, observation, measured, now=now, read_current=read_current
            )
            and verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='authorize-statement',
                content_ref=_decision_ref(p, intent, purpose),
                nonce=nonce,
                now=now,
            )
        )

    if not current():
        raise _deny()
    pin = runtime_pins.admission_root if purpose == 'admission' else runtime_pins.transition_root
    identity = runtime_pins.admission_identity if purpose == 'admission' else runtime_pins.transition_identity
    transport, token = acquire_worker_custody_token(
        project=p.project, purpose=purpose, cluster_id=p.cluster, expected_public_sha256=identity
    )
    _, _, mount, key = worker_custody_contract(p.project, purpose)
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', p.cluster, '', mount, key, 1, sha256(pin).hexdigest()
    )

    def verify_pin():
        _require_current_cluster(transport, cluster_id=p.cluster)
        status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
        if status != 200 or qualify_transit_public_key(response.get('data'), binding) != pin:
            raise _deny()

    verify_pin()
    if not current():
        raise _deny()
    statement = combined_intent_role_statement(json.loads(intent.intent_wire), _PURPOSES[purpose])
    status, response = transport._request(
        f'/v1/{mount}/sign/{key}',
        method='POST',
        token=token,
        payload={'input': base64.b64encode(statement).decode('ascii'), 'key_version': 1},
    )
    signature = (
        decode_transit_signature(response.get('data', {}).get('signature'), key_version=1) if status == 200 else None
    )
    verify_pin()
    if signature is None or not current():
        raise _deny()
    Ed25519PublicKey.from_public_bytes(pin).verify(signature, statement)
    return signature


def assemble_combined_native_authority(
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    request: CombinedNativeRequest,
    observation: NativeCombinedObservation,
    measured: CombinedMeasurementCandidate,
    intent: CombinedNativeIntent,
    *,
    maker_signature: bytes,
    checker_signature: bytes,
    now: datetime,
    read_current: ReadCurrent,
) -> CombinedControllerAuthority | None:
    try:
        pins = qualify_combined_native_pins(p, runtime_pins, roots)
        if pins is None or intent != prepare_combined_native_intent(
            p, runtime_pins, roots, request, observation, measured, now=now, read_current=read_current
        ):
            return None
        evidence = CombinedAttemptEvidence(
            pins.observer_key,
            pins.maker_key,
            pins.checker_key,
            pins.observer_ref,
            pins.maker_ref,
            pins.checker_ref,
            intent.checker_id,
            intent.not_after,
            intent.measurement_wire,
            intent.intent_wire,
            maker_signature,
            checker_signature,
        )
        verify_combined_attempt_admission(
            binding=intent.binding, targets=request.target.targets, evidence=evidence, consumed_at=now
        )
        return CombinedControllerAuthority(
            request.source,
            evidence,
            pins.result_root_key,
            pins.result_root_ref,
            pins.reviewer_key,
            pins.reviewer_ref,
            dns_policy_ref=request.target.context.dns_policy_ref,
            dns_requirements=request.target.context.dns_requirements,
        )
    except Exception:
        return None
