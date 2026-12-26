"""Deployment-side worker evidence controller, not runtime admission (#6460).

Ports must be supplied by independently authenticated deployment owners.
The application, maker/checker, and worker must never control these ports or
their trust pins. The caller may prepare an in-memory candidate, or invoke
the existing independent deployment writer under an authenticated delivery
policy. No key creation, mount installer, provider client or execution caller.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_preflight_target import RemoteTargetReview, SourceOnlyActivationIntent
from app.infrastructure_automation.remote_runtime_measurement import _selector, _time
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
from app.infrastructure_automation.remote_worker_review import worker_review_selector
from scripts.devcontainer.portable_docker import PROJECT
from scripts.devcontainer.worker_authority_delivery import (
    install_worker_authority_candidate,
    qualify_worker_authority_writer,
    review_worker_authority_delivery,
)
from scripts.devcontainer.worker_authority_inputs import (
    RegistryProvenance,
    WorkerArtifact,
    WorkerInputComparison,
    WorkerObservation,
    WorkerReviewInputs,
    compare_worker_authority_inputs,
    compare_worker_measurement_inputs,
)
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    ObservedWorkerAndEE,
    VerifiedRegistryWorker,
)

_HEX = re.compile(r'[a-f0-9]{64}')
_CONFIG = re.compile(r'sha256:[a-f0-9]{64}')
_REVIEW_AGE = timedelta(hours=1)
_MEASUREMENT_AGE = timedelta(seconds=60)
_MAX_MEASUREMENT_VALIDITY = timedelta(minutes=5)


@dataclass(frozen=True, slots=True, repr=False)
class AuthorityPolicy:
    """Project-bound, externally authenticated role bindings and purpose pins.

    The deployment authority owns provisioning and rotation. Merely constructing
    this value does not authenticate the ports or authorize actual delivery.
    """

    project: str
    reviewer_id: int
    observer_id: int
    provenance_verifier_id: int
    custodian_id: int
    review_root: bytes
    runtime_root: bytes


@dataclass(frozen=True, slots=True, repr=False)
class DeploymentReview:
    current: WorkerReviewInputs
    volume: object
    consumers: object
    target_authority_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class MeasurementReview:
    """Current locked-ledger projection and exact independent EE observation.

    A deployment port must authenticate the observation separately from the
    ledger request and acknowledgement. No request/ack is created here.
    """

    request: dict
    acknowledgement: dict
    checker_id: int
    measured_ee_digest: str
    measurement_evidence_ref: str
    observer_id: int
    runtime_id: str
    measured_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class CustodianSignature:
    custodian_id: int
    signature: bytes


@dataclass(frozen=True, slots=True, repr=False)
class SignedArtifactCandidate:
    name: str
    content: bytes
    expires_at: datetime
    delivery_authorized: bool = field(default=False, init=False)
    runtime_activation_authorized: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True, repr=False)
class _Snapshot:
    deployment: DeploymentReview
    observations: tuple[WorkerObservation, ...]
    provenance: tuple[RegistryProvenance, ...]
    measurement: MeasurementReview | None


@dataclass(frozen=True, slots=True, repr=False)
class _Prepared:
    name: str
    payload: dict
    deadline: datetime


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _hex(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _utc(value: object) -> bool:
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def _policy_valid(policy: AuthorityPolicy) -> bool:
    if (
        type(policy) is not AuthorityPolicy
        or type(policy.project) is not str
        or PROJECT.fullmatch(policy.project) is None
    ):
        return False
    actors = (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id)
    return (
        all(_actor(actor) for actor in actors)
        and len(set(actors)) == len(actors)
        and all(type(key) is bytes and len(key) == 32 for key in (policy.review_root, policy.runtime_root))
        and policy.review_root != policy.runtime_root
    )


def _qualify(
    policy: AuthorityPolicy, snapshot: _Snapshot, *, purpose: Literal['review', 'measurement'], now: datetime
) -> WorkerInputComparison | None:
    """Re-use accepted checks and bind the actual inspected worker configuration."""
    deployment = snapshot.deployment
    if type(deployment) is not DeploymentReview or type(deployment.current) is not WorkerReviewInputs:
        return None
    current = deployment.current
    if (
        (current.reviewer_id, current.observer_id, current.provenance_verifier_id)
        != (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id)
        or not _actor(current.target.actor_id)
        or current.target.actor_id
        in (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id)
        or not _hex(deployment.target_authority_ref)
        or type(current.artifact.config_digest) is not str
        or _CONFIG.fullmatch(current.artifact.config_digest) is None
    ):
        return None
    if purpose == 'review':
        comparison = compare_worker_authority_inputs(current, snapshot.observations, snapshot.provenance, now=now)
    else:
        measurement = snapshot.measurement
        if type(measurement) is not MeasurementReview:
            return None
        comparison = compare_worker_measurement_inputs(
            current,
            snapshot.observations,
            snapshot.provenance,
            request=measurement.request,
            acknowledgement=measurement.acknowledgement,
            checker_id=measurement.checker_id,
            now=now,
        )
    if comparison is None:
        return None
    mount = review_worker_authority_delivery(policy.project, deployment.volume, deployment.consumers)
    if mount.status != 'mount_metadata_matched':
        return None
    consumers = deployment.consumers
    if type(consumers) is not dict:
        return None
    worker = consumers['automation-worker']
    # Classic image stores expose the config digest; the X300 containerd store
    # exposes the exact single-platform manifest. The independent comparison
    # above must qualify both digests together. Never accept an index digest.
    artifact = current.artifact
    image = worker.get('Image')
    identities = (artifact.config_digest,)
    if artifact.index_digest is None:
        identities += (artifact.manifest_digest,)
    if worker['Id'] != current.runtime_id or type(image) is not str or image not in identities:
        return None
    return comparison


def _prepare_worker(snapshot: _Snapshot, comparison: WorkerInputComparison, *, issued: datetime) -> _Prepared:
    selector = dict(comparison.selector)
    expires = min(comparison.expires_at, issued + _REVIEW_AGE)
    return _Prepared(
        'worker-' + sha256(canonical_statement(selector)).hexdigest() + '.json',
        {
            'schema': 'kaori.automation.remote_worker_review.v1',
            'state': 'active',
            'selector': selector,
            'provenance_evidence_ref': snapshot.provenance[0].evidence_ref,
            'target_authority_ref': snapshot.deployment.target_authority_ref,
            'reviewer_id': snapshot.deployment.current.reviewer_id,
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
        },
        expires,
    )


def _prepare_measurement(
    policy: AuthorityPolicy, snapshot: _Snapshot, comparison: WorkerInputComparison, *, issued: datetime, now: datetime
) -> _Prepared | None:
    measurement = snapshot.measurement
    if type(measurement) is not MeasurementReview:
        return None
    current = snapshot.deployment.current
    observer = snapshot.observations[0]
    target = current.target
    maker = target.actor_id
    checker = measurement.checker_id
    request, ack = measurement.request, measurement.acknowledgement
    if (
        type(target) is not SourceOnlyActivationIntent
        or type(request) is not dict
        or type(ack) is not dict
        or not _actor(checker)
        or checker
        in (maker, policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id)
        or not _actor(measurement.observer_id)
        or measurement.observer_id != observer.observer_id
        or measurement.runtime_id != observer.runtime_id
        or not _utc(measurement.measured_at)
        or measurement.measured_at != observer.observed_at
        or measurement.measured_ee_digest != target.ee_digest
        or not _hex(measurement.measurement_evidence_ref)
        or not _hex(request.get('request_fingerprint'))
        or not all(
            _actor(record.get(key))
            for record, key in (
                (request, 'connection_id'),
                (ack, 'connection_id'),
                (request, 'requested_by'),
                (ack, 'requested_by'),
                (ack, 'acknowledged_by'),
            )
        )
        or any(
            request.get(key) != value
            for key, value in (
                ('inventory_fingerprint', target.inventory_fingerprint),
                ('host_registry_fingerprint', target.host_registry_fingerprint),
                ('access_fingerprint', target.access_fingerprint),
                ('execution_environment_digest', target.ee_digest),
            )
        )
    ):
        return None
    selector = _selector(
        request,
        ack,
        connection_id=target.connection_id,
        maker_id=maker,
        checker_id=checker,
        worker_identity=current.worker_identity,
        runtime_identity=current.runtime_id,
        request_fingerprint=request['request_fingerprint'],
    )
    acknowledged, deadline = (_time(ack.get(key)) for key in ('acknowledged_at', 'expires_at'))
    measured = measurement.measured_at
    if (
        selector is None
        or tuple(sorted(selector.items())) != comparison.selector
        or acknowledged is None
        or deadline is None
        or not acknowledged <= measured <= issued <= now < deadline
    ):
        return None
    expires = min(comparison.expires_at, deadline, issued + _MAX_MEASUREMENT_VALIDITY, measured + _MEASUREMENT_AGE)
    if not now < expires:
        return None
    return _Prepared(
        'measurement-' + sha256(canonical_statement(selector)).hexdigest() + '.json',
        {
            'schema': 'kaori.automation.remote_runtime_measurement.v1',
            'state': 'active',
            'selector': selector,
            'measured_image_digest': measurement.measured_ee_digest,
            'measurement_evidence_ref': measurement.measurement_evidence_ref,
            'provenance_evidence_ref': snapshot.provenance[0].evidence_ref,
            'target_authority_ref': snapshot.deployment.target_authority_ref,
            'measurer_id': observer.observer_id,
            'measured_at': measured.isoformat(),
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
        },
        expires,
    )


def bind_verified_worker_ports(
    policy: AuthorityPolicy,
    deployment: DeploymentReview,
    observed: ObservedDeploymentWorker,
    verified: VerifiedRegistryWorker,
    *,
    authenticate_observer: Callable[[AuthorityPolicy, dict[str, object], ObservedDeploymentWorker], bool],
    authenticate_provenance: Callable[[AuthorityPolicy, VerifiedRegistryWorker], bool],
    now: datetime,
    ledger: RemoteRuntimeLedger | None = None,
) -> tuple[WorkerObservation, RegistryProvenance] | None:
    """Bind the two concrete evidence sources to already authenticated ports.

    Actor appointment and both authentication callbacks belong to the protected
    deployment authority, never web, worker or the observations themselves.
    The callbacks must authenticate the exact observation plus selector and
    the exact independent registry result respectively. This is still only
    controller input, not EE measurement, a signature or a delivery permit.
    """
    try:
        if (
            not _policy_valid(policy)
            or not _utc(now)
            or type(deployment) is not DeploymentReview
            or type(deployment.current) is not WorkerReviewInputs
            or type(observed) is not ObservedDeploymentWorker
            or type(verified) is not VerifiedRegistryWorker
            or not callable(authenticate_observer)
            or not callable(authenticate_provenance)
            or authenticate_observer is authenticate_provenance
            or not _utc(observed.observed_at)
            or not _utc(verified.verified_at)
            or not _utc(verified.expires_at)
            or not verified.verified_at <= now < verified.expires_at
            or not timedelta(0) < verified.expires_at - verified.verified_at <= timedelta(minutes=15)
            or not _hex(verified.evidence_ref)
            or observed.project != policy.project
            or observed.release != verified.release
            or observed.volume != deployment.volume
            or observed.consumers != deployment.consumers
            or not _hex(deployment.target_authority_ref)
        ):
            return None
        current = deployment.current
        artifact = WorkerArtifact(
            observed.release.platform,
            None,
            observed.release.manifest_digest,
            observed.release.config_digest,
        )
        if (
            current.artifact != artifact
            or current.runtime_id != observed.runtime_id
            or current.runtime_revision != observed.runtime_revision
            or observed.runtime_revision != observed.release.source_revision
            or current.worker_identity != observed.worker_identity
            or (current.reviewer_id, current.observer_id, current.provenance_verifier_id)
            != (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id)
            or current.target.actor_id
            in (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id)
            or review_worker_authority_delivery(policy.project, observed.volume, observed.consumers).status
            != 'mount_metadata_matched'
        ):
            return None
        if ledger is None and type(current.target) is RemoteTargetReview:
            selector = worker_review_selector(current.source, current.target, worker_identity=current.worker_identity)
        elif (
            type(ledger) is RemoteRuntimeLedger
            and type(current.target) is SourceOnlyActivationIntent
            and ledger.intent == current.target
            and ledger.expires_at > now
        ):
            checker = ledger.acknowledgement.get('acknowledged_by')
            if (
                type(checker) is not int
                or checker <= 0
                or checker
                in (
                    policy.reviewer_id,
                    policy.observer_id,
                    policy.provenance_verifier_id,
                    policy.custodian_id,
                )
            ):
                return None
            selector = _selector(
                ledger.request,
                ledger.acknowledgement,
                connection_id=current.target.connection_id,
                maker_id=current.target.actor_id,
                checker_id=checker,
                worker_identity=current.worker_identity,
                runtime_identity=current.runtime_id,
                request_fingerprint=ledger.request['request_fingerprint'],
            )
            if selector is None:
                return None
        else:
            return None
        # Preserve immutable comparison across the independently authenticated
        # port callbacks. No mutable callback changes may silently enter the
        # existing controller's snapshot.
        original = deepcopy((policy, deployment, observed, verified, selector, ledger))
        if authenticate_observer(policy, selector, observed) is not True:
            return None
        if authenticate_provenance(policy, verified) is not True:
            return None
        if original != (policy, deployment, observed, verified, selector, ledger):
            return None
        obs = WorkerObservation(
            policy.observer_id,
            dict(selector),
            observed.runtime_id,
            observed.runtime_revision,
            artifact,
            observed.observed_at,
        )
        provenance = RegistryProvenance(
            policy.provenance_verifier_id, artifact, verified.evidence_ref, verified.expires_at
        )
        if ledger is None:
            comparison = compare_worker_authority_inputs(current, (obs,), (provenance,), now=now)
        else:
            comparison = compare_worker_measurement_inputs(
                current,
                (obs,),
                (provenance,),
                request=ledger.request,
                acknowledgement=ledger.acknowledgement,
                checker_id=ledger.acknowledgement['acknowledged_by'],
                now=now,
            )
        return (obs, provenance) if comparison is not None else None
    except Exception:
        return None


def bind_verified_ee_measurement(
    policy: AuthorityPolicy,
    deployment: DeploymentReview,
    paired: ObservedWorkerAndEE,
    verified_worker: VerifiedRegistryWorker,
    verified_ee: VerifiedRegistryWorker,
    *,
    ledger: RemoteRuntimeLedger,
    authenticate_observer: Callable[[AuthorityPolicy, dict[str, object], ObservedWorkerAndEE], bool],
    authenticate_provenance: Callable[[AuthorityPolicy, VerifiedRegistryWorker], bool],
    now: datetime,
) -> tuple[WorkerObservation, RegistryProvenance, MeasurementReview] | None:
    """Bind the separately qualified selected EE to the exact current ledger.

    The observer authenticates the whole paired measurement, and the registry
    port authenticates both exact artifact proofs. Neither is the custodian.
    """
    try:
        if (
            not _policy_valid(policy)
            or not _utc(now)
            or type(deployment) is not DeploymentReview
            or type(paired) is not ObservedWorkerAndEE
            or type(paired.worker) is not ObservedDeploymentWorker
            or type(verified_worker) is not VerifiedRegistryWorker
            or type(verified_ee) is not VerifiedRegistryWorker
            or type(ledger) is not RemoteRuntimeLedger
            or type(ledger.intent) is not SourceOnlyActivationIntent
            or ledger.intent != deployment.current.target
            or not callable(authenticate_observer)
            or not callable(authenticate_provenance)
            or authenticate_observer is authenticate_provenance
            or not _utc(paired.measured_at)
            or paired.measured_at != paired.worker.observed_at
            or not paired.measured_at <= now < paired.measured_at + _MEASUREMENT_AGE
            or not _utc(verified_ee.verified_at)
            or not _utc(verified_ee.expires_at)
            or not verified_ee.verified_at <= paired.measured_at <= now < verified_ee.expires_at
            or not timedelta(0) < verified_ee.expires_at - verified_ee.verified_at <= timedelta(minutes=15)
            or not _hex(verified_ee.evidence_ref)
            or not _hex(paired.measurement_evidence_ref)
            or paired.ee_release != verified_ee.release
            or paired.ee_registry_evidence_ref != verified_ee.evidence_ref
            or paired.ee_release.manifest_digest != ledger.intent.ee_digest
            or paired.request_fingerprint != ledger.request.get('request_fingerprint')
            or paired.acknowledgement_fingerprint != ledger.acknowledgement.get('acknowledgement_fingerprint')
        ):
            return None
        acknowledged = _time(ledger.acknowledgement.get('acknowledged_at'))
        if acknowledged is None or not acknowledged <= paired.measured_at <= now < ledger.expires_at:
            return None
        snapshot = deepcopy((policy, deployment, paired, verified_worker, verified_ee, ledger))

        def observer_auth(p: AuthorityPolicy, selector: dict[str, object], observed: ObservedDeploymentWorker) -> bool:
            return observed == paired.worker and authenticate_observer(p, selector, paired) is True

        def registry_auth(p: AuthorityPolicy, verified: VerifiedRegistryWorker) -> bool:
            return authenticate_provenance(p, verified) is True and authenticate_provenance(p, verified_ee) is True

        bound = bind_verified_worker_ports(
            policy,
            deployment,
            paired.worker,
            verified_worker,
            authenticate_observer=observer_auth,
            authenticate_provenance=registry_auth,
            now=now,
            ledger=ledger,
        )
        if bound is None or snapshot != (policy, deployment, paired, verified_worker, verified_ee, ledger):
            return None
        observation, provenance = bound
        provenance = replace(provenance, expires_at=min(provenance.expires_at, verified_ee.expires_at))
        measurement = MeasurementReview(
            dict(ledger.request),
            dict(ledger.acknowledgement),
            ledger.acknowledgement['acknowledged_by'],
            paired.ee_release.manifest_digest,
            paired.measurement_evidence_ref,
            policy.observer_id,
            paired.worker.runtime_id,
            paired.measured_at,
        )
        return observation, provenance, measurement
    except Exception:
        return None


class WorkerAuthorityController:
    """Coordinate purpose-bound evidence through separately authenticated ports.

    Re-read the exact snapshot after custody returns. No self-attestation,
    automatic retry, key installation, admission or dispatch.
    """

    def __init__(
        self,
        *,
        read_policy: Callable[[], AuthorityPolicy],
        read_deployment: Callable[[], DeploymentReview],
        read_observations: Callable[[], tuple[WorkerObservation, ...]],
        read_provenance: Callable[[], tuple[RegistryProvenance, ...]],
        request_worker_review: Callable[[bytes], CustodianSignature],
        request_runtime_measurement: Callable[[bytes], CustodianSignature],
        clock: Callable[[], datetime],
    ) -> None:
        self._read_policy = read_policy
        self._read_deployment = read_deployment
        self._read_observations = read_observations
        self._read_provenance = read_provenance
        self._request_worker_review = request_worker_review
        self._request_runtime_measurement = request_runtime_measurement
        self._clock = clock

    def _capture(self, read_measurement: Callable[[], MeasurementReview] | None) -> _Snapshot:
        # Copy before calling custody so an aliased mutable snapshot cannot
        # silently change the previous comparison or canonical statement.
        return deepcopy(
            _Snapshot(
                self._read_deployment(),
                self._read_observations(),
                self._read_provenance(),
                read_measurement() if read_measurement is not None else None,
            )
        )

    def _prepare(
        self,
        purpose: Literal['review', 'measurement'],
        read_measurement: Callable[[], MeasurementReview] | None,
        authorize_delivery: Callable[[AuthorityPolicy, Literal['review', 'measurement'], bytes], bool] | None = None,
    ) -> SignedArtifactCandidate | None:
        try:
            policy, started = self._read_policy(), self._clock()
            if not _policy_valid(policy) or not _utc(started):
                return None
            snapshot = self._capture(read_measurement)
            current_policy = self._read_policy()
            issued = self._clock()
            if not _policy_valid(current_policy) or current_policy != policy or not _utc(issued) or issued < started:
                return None
            comparison = _qualify(policy, snapshot, purpose=purpose, now=issued)
            if comparison is None:
                return None
            if purpose == 'review':
                prepared = _prepare_worker(snapshot, comparison, issued=issued)
                pin, request = policy.review_root, self._request_worker_review
            else:
                prepared = _prepare_measurement(policy, snapshot, comparison, issued=issued, now=issued)
                pin, request = policy.runtime_root, self._request_runtime_measurement
            if prepared is None or not issued < prepared.deadline:
                return None
            statement = canonical_statement(prepared.payload)
            if authorize_delivery is not None and (
                authorize_delivery(policy, purpose, statement) is not True
                or not qualify_worker_authority_writer(policy.project, policy.review_root, policy.runtime_root)
            ):
                return None
            signed = request(statement)
            if (
                type(signed) is not CustodianSignature
                or not _actor(signed.custodian_id)
                or signed.custodian_id != policy.custodian_id
                or type(signed.signature) is not bytes
                or len(signed.signature) != 64
            ):
                return None
            final = self._capture(read_measurement)
            final_policy = self._read_policy()
            now = self._clock()
            if (
                not _policy_valid(final_policy)
                or final_policy != policy
                or not _utc(now)
                or not issued <= now < prepared.deadline
                or final != snapshot
            ):
                return None
            final_comparison = _qualify(policy, final, purpose=purpose, now=now)
            if final_comparison is None:
                return None
            final_prepared = (
                _prepare_worker(final, final_comparison, issued=issued)
                if purpose == 'review'
                else _prepare_measurement(policy, final, final_comparison, issued=issued, now=now)
            )
            if final_prepared != prepared or not verify_statement(
                statement,
                issued_at=issued,
                expires_at=prepared.deadline,
                signature=signed.signature,
                verification_key=Ed25519PublicKey.from_public_bytes(pin),
                now=now,
            ):
                return None
            content = canonical_statement({'payload': prepared.payload, 'signature': signed.signature.hex()})
            if len(content) > 16384:
                return None
            candidate = SignedArtifactCandidate(prepared.name, content, prepared.deadline)
            if authorize_delivery is not None:

                def verify_current() -> datetime:
                    current = self._capture(read_measurement)
                    current_policy = self._read_policy()
                    timestamp = self._clock()
                    if (
                        current != snapshot
                        or current_policy != policy
                        or not _utc(timestamp)
                        or not issued <= timestamp < prepared.deadline
                        or authorize_delivery(policy, purpose, statement) is not True
                        or _qualify(policy, current, purpose=purpose, now=timestamp) != comparison
                    ):
                        raise ValueError('Independent worker delivery context changed.')
                    return timestamp

                if not install_worker_authority_candidate(
                    project=policy.project,
                    purpose=purpose,
                    name=candidate.name,
                    content=candidate.content,
                    review_root=policy.review_root,
                    runtime_root=policy.runtime_root,
                    verify_current=verify_current,
                ):
                    return None
            return candidate
        except (AttributeError, KeyError, OSError, RecursionError, RuntimeError, TypeError, ValueError):
            # Neither failures nor external port diagnostics are returned or
            # logged; no partial signed candidate escapes on any refusal.
            return None

    def prepare_worker_review(self) -> SignedArtifactCandidate | None:
        return self._prepare('review', None)

    def prepare_runtime_measurement(
        self, read_measurement: Callable[[], MeasurementReview]
    ) -> SignedArtifactCandidate | None:
        return self._prepare('measurement', read_measurement)

    def deliver_worker_review(
        self, *, authorize_delivery: Callable[[AuthorityPolicy, Literal['review', 'measurement'], bytes], bool]
    ) -> bool:
        """Independently authorized root writer only; no deployment activation."""
        return self._prepare('review', None, authorize_delivery) is not None

    def deliver_runtime_measurement(
        self,
        read_measurement: Callable[[], MeasurementReview],
        *,
        authorize_delivery: Callable[[AuthorityPolicy, Literal['review', 'measurement'], bytes], bool],
    ) -> bool:
        """Deliver only fresh request/ack-bound measurement through the same writer."""
        return self._prepare('measurement', read_measurement, authorize_delivery) is not None
