"""Source-only worker evidence comparisons; no runtime or provider access."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
from app.infrastructure_automation.remote_preflight_target import RemoteTargetReview
from app.infrastructure_automation.remote_worker_review import worker_review_selector
from scripts.devcontainer.worker_authority_inputs import (
    RegistryProvenance,
    WorkerArtifact,
    WorkerObservation,
    WorkerReviewInputs,
    compare_worker_authority_inputs,
)

NOW = datetime(2026, 12, 21, tzinfo=UTC)


@pytest.fixture
def evidence():
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '1' * 64)
    target = RemoteTargetReview(
        7, 8, SOURCE_CANDIDATE_SHA, 'sha256:' + '2' * 64,
        '3' * 64, '4' * 64, '5' * 64, (), NOW + timedelta(minutes=5),
    )
    artifact = WorkerArtifact('linux/amd64', 'sha256:' + '6' * 64, 'sha256:' + '7' * 64)
    selector = worker_review_selector(source, target, worker_identity='automation@x300')
    current = WorkerReviewInputs(
        source, target, 'automation@x300', '9' * 64, 'a' * 40, artifact, 10, 11, 12,
        NOW - timedelta(minutes=2),
    )
    observation = WorkerObservation(
        11, selector, current.runtime_id, current.runtime_revision, artifact, NOW - timedelta(minutes=1),
    )
    provenance = RegistryProvenance(12, artifact, 'b' * 64, NOW + timedelta(minutes=3))
    return current, observation, provenance


def test_exact_current_evidence_only_returns_comparison(evidence):
    current, observation, provenance = evidence
    result = compare_worker_authority_inputs(current, (observation,), (provenance,), now=NOW)
    assert result is not None
    assert dict(result.selector) == observation.selector
    assert result.expires_at == provenance.expires_at
    assert result.execution_authorized is False
    assert not hasattr(result, 'signature')
    assert not hasattr(result, 'payload')
    assert set(dict(result.selector)) == set(observation.selector)


@pytest.mark.parametrize('case', [
    'absent-observer', 'two-observers', 'absent-provenance', 'two-provenance', 'same-owner',
    'same-provenance-owner', 'wrong-observer', 'wrong-provenance-owner', 'wrong-platform',
    'wrong-artifact', 'wrong-manifest', 'wrong-target', 'wrong-queue', 'ambiguous-selector-type',
    'changed-worker', 'replacement-runtime', 'changed-head', 'changed-source', 'changed-profile',
    'changed-inventory', 'unqualified-evidence', 'stale-review', 'old-observation',
    'future-observation', 'stale-provenance', 'target-expired', 'execution-enabled',
])
def test_incomplete_or_noncurrent_evidence_denies(evidence, case):
    current, observation, provenance = evidence
    if case == 'same-owner':
        current = replace(current, observer_id=current.reviewer_id)
        observation = replace(observation, observer_id=current.reviewer_id)
    if case == 'same-provenance-owner':
        current = replace(current, provenance_verifier_id=current.observer_id)
        provenance = replace(provenance, verifier_id=current.observer_id)
    if case == 'wrong-observer':
        observation = replace(observation, observer_id=99)
    if case == 'wrong-provenance-owner':
        provenance = replace(provenance, verifier_id=99)
    if case == 'wrong-platform':
        provenance = replace(provenance, artifact=replace(provenance.artifact, platform='linux/arm64'))
    if case == 'wrong-artifact':
        provenance = replace(provenance, artifact=replace(provenance.artifact, index_digest='sha256:' + 'c' * 64))
    if case == 'wrong-manifest':
        observation = replace(observation, artifact=replace(observation.artifact, manifest_digest='sha256:' + 'c' * 64))
    selector_changes = {
        'wrong-target': {'connection_id': 9}, 'wrong-queue': {'queue': 'default'},
        'ambiguous-selector-type': {'connection_id': 7.0},
        'changed-worker': {'worker_identity': 'automation@other'},
        'changed-inventory': {'inventory_fingerprint': 'c' * 64},
    }
    if case in selector_changes:
        observation = replace(observation, selector=observation.selector | selector_changes[case])
    if case == 'replacement-runtime':
        current = replace(current, runtime_id='e' * 64)
    if case == 'changed-head':
        current = replace(current, runtime_revision='c' * 40)
    if case == 'changed-source':
        current = replace(current, source=replace(current.source, revision='c' * 40))
    if case == 'changed-profile':
        current = replace(current, target=replace(current.target, source_sha='c' * 40))
    if case == 'unqualified-evidence':
        provenance = replace(provenance, evidence_ref='')
    if case == 'stale-review':
        current = replace(current, reviewed_at=NOW - timedelta(hours=1))
    if case == 'old-observation':
        observation = replace(observation, observed_at=current.reviewed_at - timedelta(seconds=1))
    if case == 'future-observation':
        observation = replace(observation, observed_at=NOW + timedelta(seconds=1))
    if case == 'stale-provenance':
        provenance = replace(provenance, expires_at=NOW)
    if case == 'target-expired':
        current = replace(current, target=replace(current.target, expires_at=NOW))
    if case == 'execution-enabled':
        current = replace(current, target=replace(current.target, execution_authorized=True))
    observations = () if case == 'absent-observer' else (observation,) * (2 if case == 'two-observers' else 1)
    attestations = () if case == 'absent-provenance' else (provenance,) * (2 if case == 'two-provenance' else 1)
    assert compare_worker_authority_inputs(current, observations, attestations, now=NOW) is None


def test_single_platform_manifest_with_exact_config_is_comparable(evidence):
    current, observation, provenance = evidence
    artifact = WorkerArtifact('linux/amd64', None, 'sha256:' + '7' * 64, 'sha256:' + '8' * 64)
    result = compare_worker_authority_inputs(
        replace(current, artifact=artifact),
        (replace(observation, artifact=artifact),),
        (replace(provenance, artifact=artifact),),
        now=NOW,
    )
    assert result is not None
    assert result.execution_authorized is False


@pytest.mark.parametrize('changes', [
    {'index_digest': None},
    {'index_digest': ''},
    {'index_digest': 'sha256:' + '7' * 64},
    {'index_digest': None, 'config_digest': ''},
    {'index_digest': None, 'config_digest': 'sha256:' + '7' * 64},
    {'config_digest': 'sha256:' + '6' * 64},
    {'config_digest': 'invalid'},
])
def test_matching_but_invalid_artifact_shape_denies(evidence, changes):
    current, observation, provenance = evidence
    artifact = replace(current.artifact, **changes)
    assert compare_worker_authority_inputs(
        replace(current, artifact=artifact),
        (replace(observation, artifact=artifact),),
        (replace(provenance, artifact=artifact),),
        now=NOW,
    ) is None


@pytest.mark.parametrize('changes', [
    {'config_digest': None},
    {'config_digest': 'sha256:' + 'c' * 64},
    {'index_digest': 'sha256:' + '6' * 64},
    {'platform': 'linux/arm64'},
])
def test_single_platform_manifest_drift_denies(evidence, changes):
    current, observation, provenance = evidence
    artifact = WorkerArtifact('linux/amd64', None, 'sha256:' + '7' * 64, 'sha256:' + '8' * 64)
    assert compare_worker_authority_inputs(
        replace(current, artifact=artifact),
        (replace(observation, artifact=artifact),),
        (replace(provenance, artifact=replace(artifact, **changes)),),
        now=NOW,
    ) is None
