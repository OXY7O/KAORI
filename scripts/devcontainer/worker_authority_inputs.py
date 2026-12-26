"""Compare review evidence supplied by distinct, separately trusted owners.

This pure primitive does not discover, retrieve, authenticate, sign or install
evidence. Its result is for independent review only, never for a runtime reader.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
from app.infrastructure_automation.remote_preflight_target import RemoteTargetReview, SourceOnlyActivationIntent
from app.infrastructure_automation.remote_runtime_measurement import _selector as measurement_selector
from app.infrastructure_automation.remote_worker_review import _WORKER, _worker_scope_current, worker_review_selector

_HEX = re.compile(r'[a-f0-9]{64}')
_SHA = re.compile(r'[a-f0-9]{40}')
_DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
_PLATFORM = re.compile(r'linux/[a-z0-9]{1,32}(?:/[a-z0-9]{1,16})?')
_MAX_REVIEW_AGE = timedelta(hours=1)


@dataclass(frozen=True, slots=True, repr=False)
class WorkerArtifact:
    platform: str
    index_digest: str | None
    manifest_digest: str
    config_digest: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class WorkerReviewInputs:
    """Current committed scope and runtime identity from the deployment owner."""

    source: RemoteSourceReview
    target: RemoteTargetReview | SourceOnlyActivationIntent
    worker_identity: str
    runtime_id: str
    runtime_revision: str
    artifact: WorkerArtifact
    reviewer_id: int
    observer_id: int
    provenance_verifier_id: int
    reviewed_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class WorkerObservation:
    observer_id: int
    selector: dict[str, object]
    runtime_id: str
    runtime_revision: str
    artifact: WorkerArtifact
    observed_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class RegistryProvenance:
    verifier_id: int
    artifact: WorkerArtifact
    evidence_ref: str
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class WorkerInputComparison:
    selector: tuple[tuple[str, object], ...]
    expires_at: datetime
    execution_authorized: bool = field(default=False, init=False)


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _aware(value: object) -> bool:
    return type(value) is datetime and value.utcoffset() is not None


def _valid_artifact(artifact: object) -> bool:
    return (
        type(artifact) is WorkerArtifact
        and _matches(_PLATFORM, artifact.platform)
        and _matches(_DIGEST, artifact.manifest_digest)
        and (
            (artifact.index_digest is None and _matches(_DIGEST, artifact.config_digest))
            or (_matches(_DIGEST, artifact.index_digest) and artifact.index_digest != artifact.manifest_digest)
        )
        and (
            artifact.config_digest is None
            or (
                _matches(_DIGEST, artifact.config_digest)
                and artifact.config_digest not in (artifact.index_digest, artifact.manifest_digest)
            )
        )
    )


def compare_worker_authority_inputs(
    current: WorkerReviewInputs,
    observations: tuple[WorkerObservation, ...],
    attestations: tuple[RegistryProvenance, ...],
    *,
    now: datetime,
) -> WorkerInputComparison | None:
    """Review evidence is only valid for the enabled runtime's exact target."""
    if (
        type(current) is not WorkerReviewInputs
        or type(current.source) is not RemoteSourceReview
        or type(current.target) is not RemoteTargetReview
        or not all(_aware(value) for value in (now, current.reviewed_at, current.target.expires_at))
        or not _worker_scope_current(current.source, current.target, worker_identity=current.worker_identity, now=now)
    ):
        return None
    selector = worker_review_selector(current.source, current.target, worker_identity=current.worker_identity)
    return _compare_artifact_and_observation(current, observations, attestations, selector=selector, now=now)


def compare_worker_measurement_inputs(
    current: WorkerReviewInputs,
    observations: tuple[WorkerObservation, ...],
    attestations: tuple[RegistryProvenance, ...],
    *,
    request: dict,
    acknowledgement: dict,
    checker_id: int,
    now: datetime,
) -> WorkerInputComparison | None:
    """Measure the source-only request before admission; do not cast it as an enabled target."""
    if (
        type(current) is not WorkerReviewInputs
        or type(current.source) is not RemoteSourceReview
        or type(current.target) is not SourceOnlyActivationIntent
        or type(request) is not dict
        or type(acknowledgement) is not dict
        or type(checker_id) is not int
        or checker_id <= 0
        or not _aware(now)
    ):
        return None
    target = current.target
    if (
        not _aware(target.expires_at)
        or target.expires_at <= now
        or current.source.revision != REMOTE_CANDIDATE_SHA
        or target.source_sha != SOURCE_CANDIDATE_SHA
        or current.source.execution_authorized is not False
        or target.execution_authorized is not False
        or not _matches(_WORKER, current.worker_identity)
        or not _matches(_HEX, current.source.fingerprint)
        or not _matches(_HEX, current.runtime_id)
        or type(target.connection_id) is not int
        or target.connection_id <= 0
        or type(target.actor_id) is not int
        or target.actor_id <= 0
        or checker_id in (target.actor_id, current.reviewer_id, current.observer_id, current.provenance_verifier_id)
        or not _matches(_HEX, request.get('request_fingerprint'))
        or not all(
            type(record.get(key)) is int and record[key] > 0
            for record, key in (
                (request, 'connection_id'),
                (acknowledgement, 'connection_id'),
                (request, 'requested_by'),
                (acknowledgement, 'requested_by'),
                (acknowledgement, 'acknowledged_by'),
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
    selector = measurement_selector(
        request,
        acknowledgement,
        connection_id=target.connection_id,
        maker_id=target.actor_id,
        checker_id=checker_id,
        worker_identity=current.worker_identity,
        runtime_identity=current.runtime_id,
        request_fingerprint=request['request_fingerprint'],
    )
    if selector is None:
        return None
    return _compare_artifact_and_observation(current, observations, attestations, selector=selector, now=now)


def _compare_artifact_and_observation(
    current: WorkerReviewInputs,
    observations: tuple[WorkerObservation, ...],
    attestations: tuple[RegistryProvenance, ...],
    *,
    selector: dict[str, object],
    now: datetime,
) -> WorkerInputComparison | None:
    if (
        type(observations) is not tuple
        or len(observations) != 1
        or type(observations[0]) is not WorkerObservation
        or type(attestations) is not tuple
        or len(attestations) != 1
        or type(attestations[0]) is not RegistryProvenance
        or not all(_aware(value) for value in (now, current.reviewed_at, current.target.expires_at))
        or not _matches(_DIGEST, current.target.ee_digest)
        or type(current.target.connection_id) is not int
        or current.target.connection_id <= 0
    ):
        return None
    observer, provenance = observations[0], attestations[0]
    principals = (current.target.actor_id, current.reviewer_id, current.observer_id, current.provenance_verifier_id)
    if (
        any(type(identity) is not int or identity <= 0 for identity in principals)
        or len(set(principals)) != len(principals)
        or type(observer.observer_id) is not int
        or observer.observer_id != current.observer_id
        or type(provenance.verifier_id) is not int
        or provenance.verifier_id != current.provenance_verifier_id
        or not _matches(_HEX, current.runtime_id)
        or not _matches(_SHA, current.runtime_revision)
        or observer.runtime_id != current.runtime_id
        or observer.runtime_revision != current.runtime_revision
        or not all(_valid_artifact(value) for value in (current.artifact, observer.artifact, provenance.artifact))
        or observer.artifact != current.artifact
        or provenance.artifact != current.artifact
        or not _matches(_HEX, provenance.evidence_ref)
        or not _aware(observer.observed_at)
        or not _aware(provenance.expires_at)
        or not current.reviewed_at <= observer.observed_at <= now
        or now - current.reviewed_at >= _MAX_REVIEW_AGE
        or provenance.expires_at <= now
    ):
        return None
    observed = observer.selector
    if (
        type(observed) is not dict
        or observed.keys() != selector.keys()
        or any(type(observed[key]) is not type(value) or observed[key] != value for key, value in selector.items())
    ):
        return None
    expires_at = min(current.target.expires_at, current.reviewed_at + _MAX_REVIEW_AGE, provenance.expires_at)
    return WorkerInputComparison(tuple(sorted(selector.items())), expires_at)
