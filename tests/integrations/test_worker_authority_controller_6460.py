"""Isolated controller behavior; no actual credentials, roots, mounts or dispatch."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
from app.infrastructure_automation.remote_preflight_target import RemoteTargetReview
from app.infrastructure_automation.remote_worker_review import worker_review_selector
from scripts.devcontainer.worker_authority_inputs import (
    RegistryProvenance,
    WorkerArtifact,
    WorkerObservation,
    WorkerReviewInputs,
)

NOW = datetime(2026, 12, 26, tzinfo=UTC)
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
VOLUME = PROJECT + '-automation-worker-authority'
DEST = '/run/kaori/automation-worker-authority'
MOUNT = '/var/lib/docker/volumes/' + VOLUME + '/_data'
EE = 'sha256:' + '2' * 64


def _fixture():
    from scripts.devcontainer.worker_authority_controller import AuthorityPolicy, DeploymentReview

    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '1' * 64)
    target = RemoteTargetReview(
        7,
        8,
        SOURCE_CANDIDATE_SHA,
        EE,
        '3' * 64,
        '4' * 64,
        '5' * 64,
        (),
        NOW + timedelta(minutes=5),
    )
    artifact = WorkerArtifact('linux/amd64', 'sha256:' + '6' * 64, 'sha256:' + '7' * 64, 'sha256:' + '8' * 64)
    current = WorkerReviewInputs(
        source,
        target,
        'automation@fixture',
        '9' * 64,
        'a' * 40,
        artifact,
        10,
        11,
        12,
        NOW - timedelta(minutes=2),
    )
    selector = worker_review_selector(source, target, worker_identity=current.worker_identity)
    observation = WorkerObservation(
        11, selector, current.runtime_id, current.runtime_revision, artifact, NOW - timedelta(seconds=10)
    )
    provenance = RegistryProvenance(12, artifact, 'b' * 64, NOW + timedelta(minutes=3))
    volume = [
        {
            'Name': VOLUME,
            'Driver': 'local',
            'Mountpoint': MOUNT,
            'Options': {},
            'Scope': 'local',
            'Labels': {
                'org.kaori.automation-worker-authority.project': PROJECT,
                'org.kaori.automation-worker-authority.purpose': 'independent-review',
            },
        }
    ]
    consumers = {}
    for service, identity in (('workspace', '1' * 64), ('automation-worker', current.runtime_id)):
        consumers[service] = {
            'Id': identity,
            'Image': artifact.config_digest,
            'State': {'Running': True, 'Paused': False, 'Restarting': False},
            'Config': {'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': service}},
            'HostConfig': {
                'Privileged': False,
                'Binds': None,
                'VolumesFrom': None,
                'Mounts': [
                    {
                        'Type': 'volume',
                        'Source': VOLUME,
                        'Target': DEST,
                        'ReadOnly': True,
                        'VolumeOptions': {'NoCopy': True},
                    }
                ],
            },
            'Mounts': [
                {'Type': 'volume', 'Name': VOLUME, 'Source': MOUNT, 'Destination': DEST, 'Driver': 'local', 'RW': False}
            ],
        }
    review_key = Ed25519PrivateKey.generate()
    measurement_key = Ed25519PrivateKey.generate()
    policy = AuthorityPolicy(
        PROJECT,
        10,
        11,
        12,
        13,
        review_key.public_key().public_bytes_raw(),
        measurement_key.public_key().public_bytes_raw(),
    )
    deployment = DeploymentReview(current, volume, consumers, 'c' * 64)
    return policy, deployment, observation, provenance, review_key, measurement_key


class Harness:
    def __init__(self):
        self.policy, self.deployment, self.observation, self.provenance, self.review_key, self.measurement_key = (
            _fixture()
        )
        self.now = NOW
        self.requests = []
        self.after_sign = lambda: None
        self.signer = self.review_key
        self.signer_id = 13

    def controller(self):
        from scripts.devcontainer.worker_authority_controller import WorkerAuthorityController

        return WorkerAuthorityController(
            read_policy=lambda: self.policy,
            read_deployment=lambda: self.deployment,
            read_observations=lambda: (self.observation,),
            read_provenance=lambda: (self.provenance,),
            request_worker_review=self.sign_review,
            request_runtime_measurement=self.sign_measurement,
            clock=lambda: self.now,
        )

    def sign_review(self, statement):
        from scripts.devcontainer.worker_authority_controller import CustodianSignature

        self.requests.append(('review', statement))
        signature = self.signer.sign(statement)
        self.after_sign()
        return CustodianSignature(self.signer_id, signature)

    def sign_measurement(self, statement):
        from scripts.devcontainer.worker_authority_controller import CustodianSignature

        self.requests.append(('measurement', statement))
        signature = self.measurement_key.sign(statement)
        self.after_sign()
        return CustodianSignature(self.signer_id, signature)


def test_worker_review_orchestrates_independent_evidence_and_verifies_exact_canonical_output():
    harness = Harness()
    result = harness.controller().prepare_worker_review()
    assert result is not None
    assert result.name == 'worker-' + sha256(canonical_statement(harness.observation.selector)).hexdigest() + '.json'
    envelope = json.loads(result.content)
    assert envelope['payload'] == {
        'schema': 'kaori.automation.remote_worker_review.v1',
        'state': 'active',
        'selector': harness.observation.selector,
        'provenance_evidence_ref': 'b' * 64,
        'target_authority_ref': 'c' * 64,
        'reviewer_id': 10,
        'issued_at': NOW.isoformat(),
        'expires_at': (NOW + timedelta(minutes=3)).isoformat(),
    }
    assert harness.requests == [('review', canonical_statement(envelope['payload']))]
    harness.review_key.public_key().verify(bytes.fromhex(envelope['signature']), harness.requests[0][1])
    assert result.expires_at == NOW + timedelta(minutes=3)
    assert not result.execution_authorized
    assert not result.delivery_authorized
    assert not result.runtime_activation_authorized


@pytest.mark.parametrize('identity', ['config_digest', 'manifest_digest'])
def test_worker_review_binds_classic_and_containerd_engine_image_identity(identity):
    h = Harness()
    # Actual X300 engine records the single-platform registry manifest as Image.
    artifact = replace(h.deployment.current.artifact, index_digest=None)
    h.deployment = replace(h.deployment, current=replace(h.deployment.current, artifact=artifact))
    h.observation = replace(h.observation, artifact=artifact)
    h.provenance = replace(h.provenance, artifact=artifact)
    h.deployment.consumers['automation-worker']['Image'] = getattr(artifact, identity)
    assert h.controller().prepare_worker_review() is not None
    assert len(h.requests) == 1


def test_worker_review_rejects_manifest_from_unverified_provenance():
    h = Harness()
    artifact = h.deployment.current.artifact
    h.deployment.consumers['automation-worker']['Image'] = artifact.manifest_digest
    h.provenance = replace(h.provenance, artifact=replace(artifact, config_digest='sha256:' + 'f' * 64))
    assert h.controller().prepare_worker_review() is None
    assert h.requests == []


@pytest.mark.parametrize('identity', ['index_digest', 'manifest_digest'])
def test_worker_review_rejects_unqualified_indexed_image_identity(identity):
    h = Harness()
    h.deployment.consumers['automation-worker']['Image'] = getattr(h.deployment.current.artifact, identity)
    assert h.controller().prepare_worker_review() is None
    assert h.requests == []


@pytest.mark.parametrize(
    'case',
    [
        'same-custodian',
        'wrong-reviewer',
        'same-key',
        'wrong-project',
        'missing-volume',
        'writable',
        'wrong-container',
        'wrong-config',
        'absent-config',
        'wrong-observer',
        'wrong-provenance',
        'stale-provenance',
        'bad-owner-proof',
    ],
)
def test_invalid_scope_refuses_before_asking_custodian(case):
    h = Harness()
    if case == 'same-custodian':
        h.policy = replace(h.policy, custodian_id=11)
    elif case == 'wrong-reviewer':
        h.policy = replace(h.policy, reviewer_id=99)
    elif case == 'same-key':
        h.policy = replace(h.policy, runtime_root=h.policy.review_root)
    elif case == 'wrong-project':
        h.policy = replace(h.policy, project='kaori-dev-fresh-vscode-' + 'f' * 16)
    elif case == 'missing-volume':
        h.deployment = replace(h.deployment, volume=[])
    elif case == 'writable':
        h.deployment.consumers['automation-worker']['Mounts'][0]['RW'] = True
    elif case == 'wrong-container':
        h.deployment.consumers['automation-worker']['Id'] = 'f' * 64
    elif case == 'wrong-config':
        h.deployment.consumers['automation-worker']['Image'] = 'sha256:' + 'f' * 64
    elif case == 'absent-config':
        artifact = replace(h.deployment.current.artifact, config_digest=None)
        h.deployment = replace(h.deployment, current=replace(h.deployment.current, artifact=artifact))
        h.observation = replace(h.observation, artifact=artifact)
        h.provenance = replace(h.provenance, artifact=artifact)
    elif case == 'wrong-observer':
        h.observation = replace(h.observation, observer_id=99)
    elif case == 'wrong-provenance':
        h.provenance = replace(h.provenance, verifier_id=99)
    elif case == 'stale-provenance':
        h.provenance = replace(h.provenance, expires_at=NOW)
    elif case == 'bad-owner-proof':
        h.deployment = replace(h.deployment, target_authority_ref='bad')
    assert h.controller().prepare_worker_review() is None
    assert h.requests == []


@pytest.mark.parametrize(
    'case',
    [
        'wrong-key',
        'wrong-custodian',
        'expired',
        'mount-mutated-in-place',
        'scope-replaced',
        'clock-rollback',
        'root-rotation',
    ],
)
def test_invalid_custodian_or_changed_readback_never_yields_candidate(case):
    h = Harness()
    if case == 'wrong-key':
        h.signer = h.measurement_key
    elif case == 'wrong-custodian':
        h.signer_id = 12
    elif case == 'expired':
        h.after_sign = lambda: setattr(h, 'now', NOW + timedelta(minutes=3))
    elif case == 'mount-mutated-in-place':
        h.after_sign = lambda: h.deployment.consumers['automation-worker']['Mounts'][0].update(RW=True)
    elif case == 'scope-replaced':
        h.after_sign = lambda: setattr(h, 'deployment', replace(h.deployment, target_authority_ref='d' * 64))
    elif case == 'clock-rollback':
        h.after_sign = lambda: setattr(h, 'now', NOW - timedelta(seconds=1))
    elif case == 'root-rotation':
        h.after_sign = lambda: setattr(
            h, 'policy', replace(h.policy, review_root=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        )
    assert h.controller().prepare_worker_review() is None
    assert len(h.requests) == 1


def _measurement(h):
    from scripts.devcontainer.worker_authority_controller import MeasurementReview

    current = h.deployment.current
    expiry = (NOW + timedelta(minutes=2)).isoformat()
    request = {
        'connection_id': 7,
        'requested_by': 8,
        'request_fingerprint': 'd' * 64,
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'expires_at': expiry,
        'inventory_fingerprint': current.target.inventory_fingerprint,
        'host_registry_fingerprint': current.target.host_registry_fingerprint,
        'access_fingerprint': current.target.access_fingerprint,
        'execution_environment_digest': EE,
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    acknowledgement = {
        'connection_id': 7,
        'requested_by': 8,
        'acknowledged_by': 14,
        'request_fingerprint': 'd' * 64,
        'acknowledgement_fingerprint': 'e' * 64,
        'expires_at': expiry,
        'acknowledged_at': (NOW - timedelta(seconds=20)).isoformat(),
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    return MeasurementReview(
        request, acknowledgement, 14, EE, 'f' * 64, 11, h.observation.runtime_id, h.observation.observed_at
    )


def _source_only_measurement(h):
    from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
    from app.infrastructure_automation.remote_runtime_measurement import _selector

    current = h.deployment.current
    target = current.target
    intent = SourceOnlyActivationIntent(
        target.connection_id,
        target.actor_id,
        target.source_sha,
        target.ee_digest,
        target.inventory_fingerprint,
        target.host_registry_fingerprint,
        target.access_fingerprint,
        target.expires_at,
    )
    h.deployment = replace(h.deployment, current=replace(current, target=intent))
    measurement = _measurement(h)
    selector = _selector(
        measurement.request,
        measurement.acknowledgement,
        connection_id=intent.connection_id,
        maker_id=intent.actor_id,
        checker_id=measurement.checker_id,
        worker_identity=current.worker_identity,
        runtime_identity=current.runtime_id,
        request_fingerprint=measurement.request['request_fingerprint'],
    )
    assert selector is not None
    h.observation = replace(h.observation, selector=selector)
    return measurement


def test_source_only_activation_measurement_precedes_runtime_admission():
    h = Harness()
    m = _source_only_measurement(h)
    result = h.controller().prepare_runtime_measurement(lambda: m)
    assert result is not None
    assert json.loads(result.content)['payload']['selector'] == h.observation.selector
    assert not result.runtime_activation_authorized
    assert not result.execution_authorized
    assert h.controller().prepare_worker_review() is None
    assert len(h.requests) == 1


def test_source_only_controller_output_reaches_existing_runtime_preparation(monkeypatch):
    from types import SimpleNamespace

    from app.infrastructure_automation import remote_runtime_measurement as reader
    from app.infrastructure_automation import remote_runtime_preparation as preparation
    from app.infrastructure_automation.remote_preflight_target import _SourceOnlyRuntimeScope
    from tests.integrations.test_remote_result_handoff_5555 import _TARGETS

    h = Harness()
    m = _source_only_measurement(h)
    result = h.controller().prepare_runtime_measurement(lambda: m)
    assert result is not None
    current = h.deployment.current
    scope = _SourceOnlyRuntimeScope(current.target, _TARGETS)
    state = SimpleNamespace(request=m.request, ack=m.acknowledgement)
    files = {'runtime-root.pub': h.policy.runtime_root.hex().encode('ascii'), result.name: result.content}

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(preparation, 'datetime', FixtureClock)
    monkeypatch.setattr(
        preparation,
        'db',
        SimpleNamespace(
            session=lambda: SimpleNamespace(
                in_transaction=lambda: True,
                new=set(),
                dirty=set(),
                deleted=set(),
                get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),
                execute=lambda statement: SimpleNamespace(scalar_one=lambda: 'read committed'),
            )
        ),
    )
    monkeypatch.setattr(
        reader,
        'review_current_activation_snapshot',
        lambda **kwargs: (scope, state.request, state.ack) if state.request and state.ack else None,
    )
    monkeypatch.setattr(
        preparation,
        'review_current_activation_snapshot',
        lambda **kwargs: (scope, state.request, state.ack) if state.request and state.ack else None,
    )
    monkeypatch.setattr(reader, '_read_measurement_file', files.get)
    args = {
        'connection_id': current.target.connection_id,
        'maker_id': current.target.actor_id,
        'checker_id': m.checker_id,
        'request_fingerprint': m.request['request_fingerprint'],
        'worker_identity': current.worker_identity,
        'runtime_identity': current.runtime_id,
    }
    prepared = preparation.resolve_current_runtime_preparation(**args)
    assert prepared is not None
    assert prepared.measurement.fingerprint == sha256(result.content).hexdigest()
    assert prepared.targets == _TARGETS
    assert not prepared.runtime_activation_authorized
    assert not prepared.execution_authorized
    assert not prepared.mutation_authorized
    state.ack = None
    assert preparation.resolve_current_runtime_preparation(**args) is None


def test_measurement_rejects_enabled_target_review_as_activation_intent():
    h = Harness()
    m = _measurement(h)
    assert h.controller().prepare_runtime_measurement(lambda: m) is None
    assert h.requests == []


def test_measurement_refuses_observation_from_worker_review_selector_domain():
    h = Harness()
    old = h.observation
    m = _source_only_measurement(h)
    h.observation = old
    assert h.controller().prepare_runtime_measurement(lambda: m) is None
    assert h.requests == []


@pytest.mark.parametrize('case', ['expired', 'wrong-source', 'scope-drift'])
def test_source_only_measurement_rejects_stale_or_changed_canonical_intent(case):
    h = Harness()
    m = _source_only_measurement(h)
    current = h.deployment.current
    target = current.target
    if case == 'expired':
        target = replace(target, expires_at=NOW)
    elif case == 'wrong-source':
        target = replace(target, source_sha='0' * 40)
    else:
        target = replace(target, access_fingerprint='0' * 64)
    h.deployment = replace(h.deployment, current=replace(current, target=target))
    assert h.controller().prepare_runtime_measurement(lambda: m) is None
    assert h.requests == []


def test_measurement_binds_ack_and_fresh_observation_to_separate_pinned_key():
    h = Harness()
    measurement = _source_only_measurement(h)
    result = h.controller().prepare_runtime_measurement(lambda: measurement)
    assert result is not None
    envelope = json.loads(result.content)
    payload = envelope['payload']
    assert payload['schema'] == 'kaori.automation.remote_runtime_measurement.v1'
    assert payload['selector']['request_fingerprint'] == 'd' * 64
    assert payload['selector']['acknowledgement_fingerprint'] == 'e' * 64
    assert payload['selector']['runtime_identity'] == '9' * 64
    assert payload['selector']['checker_id'] == 14
    assert payload['measurer_id'] == 11
    assert payload['measured_image_digest'] == EE
    assert payload['measurement_evidence_ref'] == 'f' * 64
    assert payload['measured_at'] == (NOW - timedelta(seconds=10)).isoformat()
    assert result.expires_at == NOW + timedelta(seconds=50)
    assert result.name == 'measurement-' + sha256(canonical_statement(payload['selector'])).hexdigest() + '.json'
    assert h.requests == [('measurement', canonical_statement(payload))]
    h.measurement_key.public_key().verify(bytes.fromhex(envelope['signature']), h.requests[0][1])
    assert not result.execution_authorized
    assert not result.runtime_activation_authorized


@pytest.mark.parametrize(
    'case',
    [
        'checker-is-custodian',
        'checker-is-maker',
        'wrong-ee',
        'wrong-measurer',
        'wrong-runtime',
        'measurement-time-drift',
        'wrong-target',
        'old-observation',
        'pre-ack-observation',
        'expired-ack',
        'changed-ack',
        'expired-during-sign',
        'wrong-key',
    ],
)
def test_measurement_refuses_invalid_or_changed_request_ack_and_evidence(case):
    h = Harness()
    m = _source_only_measurement(h)
    if case == 'checker-is-custodian':
        m = replace(m, checker_id=13, acknowledgement=m.acknowledgement | {'acknowledged_by': 13})
    elif case == 'checker-is-maker':
        m = replace(m, checker_id=8, acknowledgement=m.acknowledgement | {'acknowledged_by': 8})
    elif case == 'wrong-ee':
        m = replace(m, measured_ee_digest='sha256:' + '0' * 64)
    elif case == 'wrong-measurer':
        m = replace(m, observer_id=12)
    elif case == 'wrong-runtime':
        m = replace(m, runtime_id='0' * 64)
    elif case == 'measurement-time-drift':
        m = replace(m, measured_at=NOW - timedelta(seconds=9))
    elif case == 'wrong-target':
        m.request['inventory_fingerprint'] = '0' * 64
    elif case == 'old-observation':
        h.observation = replace(h.observation, observed_at=NOW - timedelta(seconds=60))
        m = replace(m, measured_at=h.observation.observed_at)
        m.acknowledgement['acknowledged_at'] = (NOW - timedelta(seconds=70)).isoformat()
    elif case == 'pre-ack-observation':
        m.acknowledgement['acknowledged_at'] = (NOW - timedelta(seconds=5)).isoformat()
    elif case == 'expired-ack':
        m.request['expires_at'] = m.acknowledgement['expires_at'] = NOW.isoformat()
    elif case == 'changed-ack':
        h.after_sign = lambda: m.acknowledgement.update(acknowledgement_fingerprint='0' * 64)
    elif case == 'expired-during-sign':
        h.after_sign = lambda: setattr(h, 'now', NOW + timedelta(seconds=50))
    elif case == 'wrong-key':
        h.measurement_key = h.review_key
    assert h.controller().prepare_runtime_measurement(lambda: m) is None
    assert len(h.requests) == (1 if case in ('changed-ack', 'expired-during-sign', 'wrong-key') else 0)


def test_worker_candidate_is_accepted_by_existing_reader_and_tamper_refused(monkeypatch):
    from app.infrastructure_automation import remote_worker_review

    h = Harness()
    result = h.controller().prepare_worker_review()
    assert result is not None
    files = {'root.pub': h.policy.review_root.hex().encode('ascii'), result.name: result.content}
    monkeypatch.setattr(remote_worker_review, '_read_worker_file', files.get)
    current = h.deployment.current
    verified = remote_worker_review.resolve_remote_worker_review(
        current.source,
        current.target,
        worker_identity=current.worker_identity,
        now=NOW,
    )
    assert verified is not None
    assert verified.fingerprint == sha256(result.content).hexdigest()
    assert not verified.execution_authorized
    envelope = json.loads(result.content)
    envelope['payload']['target_authority_ref'] = '0' * 64
    files[result.name] = canonical_statement(envelope)
    assert (
        remote_worker_review.resolve_remote_worker_review(
            current.source,
            current.target,
            worker_identity=current.worker_identity,
            now=NOW,
        )
        is None
    )


def test_measurement_candidate_matches_existing_reader_and_expires_at_freshness_boundary(monkeypatch):
    from app.infrastructure_automation import remote_runtime_measurement

    h = Harness()
    m = _source_only_measurement(h)
    result = h.controller().prepare_runtime_measurement(lambda: m)
    assert result is not None
    selector = json.loads(result.content)['payload']['selector']
    files = {'runtime-root.pub': h.policy.runtime_root.hex().encode('ascii'), result.name: result.content}
    monkeypatch.setattr(remote_runtime_measurement, '_read_measurement_file', files.get)
    verified = remote_runtime_measurement._verify_receipt(
        selector,
        acknowledged_at=NOW - timedelta(seconds=20),
        deadline=NOW + timedelta(minutes=2),
        now=NOW,
    )
    assert verified is not None
    assert verified.fingerprint == sha256(result.content).hexdigest()
    assert verified.expires_at == result.expires_at
    assert not verified.execution_authorized
    assert (
        remote_runtime_measurement._verify_receipt(
            selector,
            acknowledged_at=NOW - timedelta(seconds=20),
            deadline=NOW + timedelta(minutes=2),
            now=result.expires_at,
        )
        is None
    )


def test_external_observer_failure_never_requests_custody():
    h = Harness()
    controller = h.controller()

    def unavailable():
        raise RuntimeError('synthetic unavailable observer')

    controller._read_observations = unavailable
    assert controller.prepare_worker_review() is None
    assert h.requests == []


def test_delivery_without_independent_deployment_authorization_never_requests_custody():
    h = Harness()
    assert not h.controller().deliver_worker_review(authorize_delivery=lambda policy, purpose, statement: False)
    assert h.requests == []


def test_delivery_cannot_be_invoked_from_consumer_without_writer_mount():
    h = Harness()
    assert not h.controller().deliver_worker_review(authorize_delivery=lambda policy, purpose, statement: True)
    assert h.requests == []


def test_writer_authorization_binds_exact_canonical_statement_before_custody():
    h = Harness()
    seen = []

    def deny(policy, purpose, statement):
        seen.append((policy, purpose, json.loads(statement)))
        return False

    assert not h.controller().deliver_worker_review(authorize_delivery=deny)
    assert h.requests == []
    assert len(seen) == 1
    policy, purpose, payload = seen[0]
    assert policy == h.policy and purpose == 'review'
    assert payload['selector'] == h.observation.selector
    assert payload['target_authority_ref'] == h.deployment.target_authority_ref


def test_native_workload_custody_purpose_contract_is_project_and_key_scoped():
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        worker_custody_contract,
        worker_custody_enrollment,
        worker_custody_policy,
    )

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    cluster = '12345678-1234-4234-8234-123456789abc'
    review = worker_custody_contract(PROJECT, 'review')
    runtime = worker_custody_contract(PROJECT, 'measurement')
    assert review != runtime
    review_enrollment = worker_custody_enrollment(
        project=PROJECT, purpose='review', cluster_id=cluster, public_key=key.public_key()
    )
    runtime_enrollment = worker_custody_enrollment(
        project=PROJECT, purpose='measurement', cluster_id=cluster, public_key=key.public_key()
    )
    assert review_enrollment.mount != runtime_enrollment.mount
    assert review_enrollment.role_config['bound_subject'] != runtime_enrollment.role_config['bound_subject']
    assert review_enrollment.role_config['token_policies'] == [review[1]]
    assert review_enrollment.role_config['token_type'] == 'batch'
    policy = worker_custody_policy(PROJECT, 'review')
    assert f'path "{review[2]}/sign/{review[3]}" {{ capabilities = ["update"] }}' in policy
    assert f'path "{runtime[2]}/sign/{runtime[3]}"' not in policy
    assert '*' not in policy
    with pytest.raises(ValueError):
        worker_custody_contract(PROJECT, 'apply')


def test_native_custody_rejects_unapproved_statement_before_native_auth(monkeypatch):
    from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody

    h = Harness()
    native_calls = []

    def denied_login(**kwargs):
        native_calls.append(kwargs)
        raise AssertionError('unapproved custody must not authenticate')

    monkeypatch.setattr('scripts.devcontainer.worker_authority_custody.acquire_worker_custody_token', denied_login)
    port = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id='12345678-1234-4234-8234-123456789abc',
        purpose='review',
        key_version=1,
        workload_public_sha256='a' * 64,
        authorize_statement=lambda policy, purpose, statement: False,
        clock=lambda: NOW,
    )

    def signer(statement):
        return port.sign(statement)

    controller = h.controller()
    controller._request_worker_review = signer
    assert controller.prepare_worker_review() is None
    assert native_calls == []


def test_native_custody_refuses_other_selector_shape_even_when_callback_would_allow(monkeypatch):
    from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody

    h = Harness()
    candidate = h.controller().prepare_worker_review()
    assert candidate is not None
    payload = json.loads(candidate.content)['payload']
    payload['selector']['repository'] = 'not-the-reviewed-source'
    seen = []

    def denied_login(**kwargs):
        seen.append(kwargs)
        raise AssertionError('invalid selector must not authenticate')

    monkeypatch.setattr('scripts.devcontainer.worker_authority_custody.acquire_worker_custody_token', denied_login)
    port = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id='12345678-1234-4234-8234-123456789abc',
        purpose='review',
        key_version=1,
        workload_public_sha256='a' * 64,
        authorize_statement=lambda policy, purpose, statement: True,
        clock=lambda: NOW,
    )
    with pytest.raises(ValueError):
        port.sign(canonical_statement(payload))
    assert seen == []


def _verified_port_fixture():
    from scripts.devcontainer.worker_authority_observation import (
        ObservedDeploymentWorker,
        VerifiedRegistryWorker,
        WorkerRelease,
    )

    policy, deployment, observation, provenance, *_ = _fixture()
    artifact = replace(deployment.current.artifact, index_digest=None)
    current = replace(deployment.current, artifact=artifact)
    deployment = replace(deployment, current=current)
    assert artifact.config_digest is not None
    assert isinstance(deployment.volume, list) and isinstance(deployment.consumers, dict)
    release = WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + artifact.manifest_digest,
        current.runtime_revision,
        artifact.config_digest,
        artifact.platform,
    )
    observed = ObservedDeploymentWorker(
        release,
        policy.project,
        current.worker_identity,
        current.runtime_id,
        current.runtime_revision,
        observation.observed_at,
        deployment.volume,
        deployment.consumers,
    )
    verified = VerifiedRegistryWorker(
        release, provenance.evidence_ref, NOW - timedelta(seconds=20), provenance.expires_at
    )
    return policy, deployment, observed, verified


def test_real_data_port_binding_requires_two_separate_authenticated_sources():
    from scripts.devcontainer.worker_authority_controller import bind_verified_worker_ports

    policy, deployment, observed, verified = _verified_port_fixture()
    calls = []

    target = deployment.current.target
    assert isinstance(target, RemoteTargetReview)

    def observer(p, selector, value):
        calls.append(('observer', p.observer_id))
        return (
            p == policy
            and selector
            == worker_review_selector(
                deployment.current.source, target, worker_identity=deployment.current.worker_identity
            )
            and value == observed
        )

    def registry(p, value):
        calls.append(('registry', p.provenance_verifier_id))
        return p == policy and value == verified

    result = bind_verified_worker_ports(
        policy,
        deployment,
        observed,
        verified,
        authenticate_observer=observer,
        authenticate_provenance=registry,
        now=NOW,
    )
    assert result is not None
    assert calls == [('observer', policy.observer_id), ('registry', policy.provenance_verifier_id)]
    observation, provenance = result
    assert observation.observer_id == policy.observer_id
    assert provenance.verifier_id == policy.provenance_verifier_id
    assert observation.artifact == provenance.artifact == deployment.current.artifact
    assert observation.runtime_id == observed.runtime_id
    assert provenance.evidence_ref == verified.evidence_ref


@pytest.mark.parametrize(
    'defect',
    [
        'observer-denied',
        'registry-denied',
        'same-port',
        'wrong-runtime',
        'wrong-release',
        'expired',
        'changed-mount',
        'actor-mismatch',
        'measurement-without-ledger',
    ],
)
def test_verified_data_ports_fail_closed(defect):
    from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
    from scripts.devcontainer.worker_authority_controller import bind_verified_worker_ports

    policy, deployment, observed, verified = _verified_port_fixture()

    def observer(*args):
        return defect != 'observer-denied'

    def registry_port(*args):
        return defect != 'registry-denied'

    registry = observer if defect == 'same-port' else registry_port
    if defect == 'wrong-runtime':
        observed = replace(observed, runtime_id='1' * 64)
    elif defect == 'wrong-release':
        verified = replace(verified, release=replace(verified.release, source_revision='0' * 40))
    elif defect == 'expired':
        verified = replace(verified, expires_at=NOW)
    elif defect == 'changed-mount':
        observed = replace(observed, consumers={})
    elif defect == 'actor-mismatch':
        deployment = replace(deployment, current=replace(deployment.current, observer_id=77))
    elif defect == 'measurement-without-ledger':
        t = deployment.current.target
        target = SourceOnlyActivationIntent(
            t.connection_id,
            t.actor_id,
            t.source_sha,
            t.ee_digest,
            t.inventory_fingerprint,
            t.host_registry_fingerprint,
            t.access_fingerprint,
            t.expires_at,
        )
        deployment = replace(deployment, current=replace(deployment.current, target=target))
    assert (
        bind_verified_worker_ports(
            policy,
            deployment,
            observed,
            verified,
            authenticate_observer=observer,
            authenticate_provenance=registry,
            now=NOW,
        )
        is None
    )


def test_verified_ports_bind_source_only_ledger_and_existing_measurement_controller():
    from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
    from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
    from scripts.devcontainer.worker_authority_controller import bind_verified_worker_ports
    from scripts.devcontainer.worker_authority_observation import (
        ObservedDeploymentWorker,
        VerifiedRegistryWorker,
        WorkerRelease,
    )

    h = Harness()
    artifact = replace(h.deployment.current.artifact, index_digest=None)
    current = replace(h.deployment.current, artifact=artifact)
    h.deployment = replace(h.deployment, current=current)
    h.observation = replace(h.observation, artifact=artifact)
    h.provenance = replace(h.provenance, artifact=artifact)
    m = _source_only_measurement(h)
    assert artifact.config_digest is not None
    assert isinstance(h.deployment.volume, list) and isinstance(h.deployment.consumers, dict)
    assert isinstance(h.deployment.current.target, SourceOnlyActivationIntent)
    release = WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + artifact.manifest_digest,
        current.runtime_revision,
        artifact.config_digest,
        artifact.platform,
    )
    observed = ObservedDeploymentWorker(
        release,
        h.policy.project,
        current.worker_identity,
        current.runtime_id,
        current.runtime_revision,
        h.observation.observed_at,
        h.deployment.volume,
        h.deployment.consumers,
    )
    verified = VerifiedRegistryWorker(
        release, h.provenance.evidence_ref, NOW - timedelta(seconds=25), h.provenance.expires_at
    )
    ledger = RemoteRuntimeLedger(h.deployment.current.target, m.request, m.acknowledgement, NOW + timedelta(minutes=2))

    def observer(policy, selector, value):
        return policy == h.policy and selector == h.observation.selector and value == observed

    def registry(policy, value):
        return policy == h.policy and value == verified

    result = bind_verified_worker_ports(
        h.policy,
        h.deployment,
        observed,
        verified,
        authenticate_observer=observer,
        authenticate_provenance=registry,
        now=NOW,
        ledger=ledger,
    )
    assert result is not None
    h.observation, h.provenance = result
    # Independent synthetic EE measurement and custody remain separate input.
    h.signer = h.measurement_key
    signed = h.controller().prepare_runtime_measurement(lambda: m)
    assert signed is not None
    assert not signed.execution_authorized
    assert json.loads(signed.content)['payload']['selector'] == h.observation.selector
    assert (
        bind_verified_worker_ports(
            h.policy,
            h.deployment,
            observed,
            verified,
            authenticate_observer=observer,
            authenticate_provenance=registry,
            now=NOW,
            ledger=replace(ledger, expires_at=NOW),
        )
        is None
    )


@pytest.mark.parametrize(
    'defect',
    [
        None,
        'wrong-ee',
        'expired-ee',
        'wrong-request',
        'wrong-ack',
        'untrusted-observer',
        'untrusted-ee',
        'old-observation',
    ],
)
def test_bind_paired_selected_ee_into_existing_controller(defect):
    from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
    from scripts.devcontainer.worker_authority_controller import bind_verified_ee_measurement
    from scripts.devcontainer.worker_authority_observation import (
        ObservedDeploymentWorker,
        ObservedWorkerAndEE,
        VerifiedRegistryWorker,
        WorkerRelease,
    )

    h = Harness()
    artifact = replace(h.deployment.current.artifact, index_digest=None)
    h.deployment = replace(h.deployment, current=replace(h.deployment.current, artifact=artifact))
    h.provenance = replace(h.provenance, artifact=artifact)
    h.observation = replace(h.observation, artifact=artifact)
    m = _source_only_measurement(h)
    cur = h.deployment.current
    worker = WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@' + artifact.manifest_digest,
        cur.runtime_revision,
        artifact.config_digest,
        artifact.platform,
    )
    ee = WorkerRelease('ghcr.io/oxy7o/kaori-automation-worker@' + EE, '1' * 40, 'sha256:' + '3' * 64, 'linux/amd64')
    vw = VerifiedRegistryWorker(worker, h.provenance.evidence_ref, NOW - timedelta(seconds=25), h.provenance.expires_at)
    ve = VerifiedRegistryWorker(
        ee, '4' * 64, NOW - timedelta(seconds=25), NOW if defect == 'expired-ee' else NOW + timedelta(minutes=1)
    )
    observed = ObservedDeploymentWorker(
        worker,
        h.policy.project,
        cur.worker_identity,
        cur.runtime_id,
        cur.runtime_revision,
        h.observation.observed_at,
        h.deployment.volume,
        h.deployment.consumers,
    )
    pair = ObservedWorkerAndEE(
        observed,
        worker if defect == 'wrong-ee' else ee,
        ve.evidence_ref,
        '0' * 64 if defect == 'wrong-request' else m.request['request_fingerprint'],
        '0' * 64 if defect == 'wrong-ack' else m.acknowledgement['acknowledgement_fingerprint'],
        NOW - timedelta(seconds=70) if defect == 'old-observation' else observed.observed_at,
        '5' * 64,
    )
    ledger = RemoteRuntimeLedger(cur.target, m.request, m.acknowledgement, NOW + timedelta(minutes=2))

    def observer(policy, selector, value):
        return (
            defect != 'untrusted-observer'
            and policy == h.policy
            and selector == h.observation.selector
            and value == pair
        )

    def registry(policy, value):
        return policy == h.policy and (value == vw or (value == ve and defect != 'untrusted-ee'))

    result = bind_verified_ee_measurement(
        h.policy,
        h.deployment,
        pair,
        vw,
        ve,
        ledger=ledger,
        authenticate_observer=observer,
        authenticate_provenance=registry,
        now=NOW,
    )
    if defect is not None:
        assert result is None
    else:
        assert result is not None
        h.observation, h.provenance, measurement = result
        assert measurement.measured_ee_digest == EE
        assert h.provenance.expires_at == min(vw.expires_at, ve.expires_at)
        assert measurement.measurement_evidence_ref == pair.measurement_evidence_ref
        h.signer = h.measurement_key
        candidate = h.controller().prepare_runtime_measurement(lambda: measurement)
        assert candidate is not None
        assert not candidate.execution_authorized and not candidate.delivery_authorized
        assert json.loads(candidate.content)['payload']['measured_image_digest'] == EE
