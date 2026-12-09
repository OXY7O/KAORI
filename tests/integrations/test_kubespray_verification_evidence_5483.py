"""Partial observation candidate and caller-owned staging contract."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, insert
from sqlalchemy.orm import Session

from app.infrastructure_automation.kubernetes import verification_evidence as service
from app.infrastructure_automation.kubernetes.inventory_document import digest, network_intent_fingerprint
from app.infrastructure_automation.kubernetes.verification import (
    ExpectedPilotNode,
    PilotReadback,
    PilotVerificationIntent,
    verification_intent_fingerprint,
)
from app.models.audit import AuditEvent

_CLUSTER = '00000000-0000-4000-8000-000000000001'
_NAMESPACE = '00000000-0000-4000-8000-000000000002'
_PLAN = 'a' * 64
_TARGET = (41, 42, 43)
_NODES = tuple(
    ExpectedPilotNode(str(uuid4()), f'node-{i}', f'10.0.0.{i}', 'control_plane' if i == 1 else 'worker')
    for i in (1, 2, 3)
)
_INTENT = PilotVerificationIntent(_PLAN, _CLUSTER, _NAMESPACE, _NODES, '10.244.0.0/16', '10.96.0.0/16')


@pytest.fixture
def readback():
    return PilotReadback(
        digest(
            {
                'schema': 'kaori.kubespray.native_cluster_identity.v2',
                'cluster_id': _CLUSTER,
                'namespace_uid': _NAMESPACE,
                'kubernetes_connection_id': 41,
                'integration_instance_id': 42,
                'primary_binding_id': 43,
            }
        ),
        'b' * 64,
        _PLAN,
        datetime.now(UTC),
        'c' * 64,
        'd' * 64,
        verification_intent_fingerprint(_INTENT),
    )


def test_intent_fingerprint_is_order_independent_and_exact(readback):
    assert verification_intent_fingerprint(replace(_INTENT, nodes=_NODES[::-1])) == readback.intent_fingerprint
    assert verification_intent_fingerprint(replace(_INTENT, namespace_uid=_CLUSTER)) != readback.intent_fingerprint
    assert verification_intent_fingerprint(replace(_INTENT, service_cidr='10.97.0.0/16')) != readback.intent_fingerprint
    changed = (replace(_NODES[0], name='other'), *_NODES[1:])
    assert verification_intent_fingerprint(replace(_INTENT, nodes=changed)) != readback.intent_fingerprint


@pytest.mark.parametrize(
    'changes',
    [
        {'plan_fingerprint': 'f' * 64},
        {'intent_fingerprint': 'f' * 64},
        {'cluster_identity_fingerprint': 'f' * 64},
        {'node_identity_fingerprint': 'invalid'},
        {'node_runtime_fingerprint': None},
        {'dns_endpoint_fingerprint': 'invalid'},
        {'node_count': True},
        {'node_count': 4},
        {'control_plane_count': 2},
        {'worker_count': 1},
        {'api_ready': False},
        {'api_etcd_ready': False},
        {'core_components_ready': False},
        {'dns_deployment_ready': False},
        {'provisioning_verified': True},
        {'mutation_authorized': True},
    ],
)
def test_unqualified_observation_denied(readback, changes):
    now = readback.observed_at
    with pytest.raises(service.VerificationEvidenceDenied):
        service._qualify_observation(
            replace(readback, **changes),
            _INTENT,
            started_at=now - timedelta(minutes=5),
            now=now,
            target=_TARGET,
        )


@pytest.mark.parametrize('offset', [-121, 1])
def test_stale_or_future_observation_denied(readback, offset):
    now = readback.observed_at
    with pytest.raises(service.VerificationEvidenceDenied):
        service._qualify_observation(
            replace(readback, observed_at=now + timedelta(seconds=offset)),
            _INTENT,
            started_at=now - timedelta(minutes=5),
            now=now,
            target=_TARGET,
        )


@pytest.fixture
def staging(monkeypatch, readback):
    plan = Obj(
        public_id=str(uuid4()),
        integration_instance_id=31,
        result_summary_json={
            'host_registry_fingerprint': 'e' * 64,
            'network_intent_fingerprint': network_intent_fingerprint(_INTENT.pod_cidr, _INTENT.service_cidr),
        },
    )
    run = Obj(
        public_id=str(uuid4()),
        status='running',
        attempt_count=1,
        cancel_requested_at=None,
        started_at=readback.observed_at - timedelta(seconds=30),
        result_summary_json=None,
    )
    ansible = Obj(id=31, enabled=True, environment='laboratory')
    assignments = [
        Obj(host=Obj(id=node.asset_id, name=node.name, address=node.address), role=node.role) for node in _NODES
    ]
    keys = {service.connection_resource(31)}
    for node in _NODES:
        keys.update((service.host_resource(node.asset_id), service.endpoint_resource(node.address)))
    claims = [Obj(resource_key=key) for key in keys]
    audits, events = [], []
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: True)
    monkeypatch.setattr(service, '_lock_adopted_run', lambda *args: (plan, run, _PLAN))
    monkeypatch.setattr(
        service,
        'preview_inventory_intent',
        lambda *args: Obj(
            inventory_fingerprint='e' * 64,
            host_count=3,
        ),
    )
    monkeypatch.setattr(service, '_reservation_rows', lambda *args: claims)
    monkeypatch.setattr(service, '_candidate_audits', lambda *args: audits)
    monkeypatch.setattr(service, 'canonical_pilot_target', lambda *args, **kwargs: _TARGET)
    monkeypatch.setattr(service, 'db', Obj(session=Obj(add=audits.append, flush=lambda: events.append('flush'))))
    kwargs = dict(
        reservation_id=str(uuid4()),
        actor_id=9,
        ansible=ansible,
        assignments=assignments,
        kubernetes=Obj(
            cluster=Obj(environment='laboratory'), verify_ssl=True, allow_weak_tls=False, server='https://fixture:6443'
        ),
        intent=_INTENT,
        readback=readback,
    )
    return Obj(run=run, kwargs=kwargs, claims=claims, audits=audits, events=events)


def test_stage_only_preserves_run_state_and_stages_audit(staging):
    previous = vars(staging.run).copy()
    evidence = service.stage_partial_verification_evidence(**staging.kwargs)
    assert evidence['status'] == 'partial_observation_candidate'
    for flag in ('provisioning_verified', 'reservation_released', 'execution_authorized', 'mutation_authorized'):
        assert evidence[flag] is False
    assert staging.run.result_summary_json == {service._SLOT: evidence}
    assert all(getattr(staging.run, key) == value for key, value in previous.items() if key != 'result_summary_json')
    assert staging.audits[0].metadata_json == evidence
    assert staging.events == ['flush']
    assert '10.0.0.' not in str(evidence)
    assert _NAMESPACE not in str(evidence)
    with pytest.raises(service.VerificationEvidenceDenied):
        service.stage_partial_verification_evidence(**staging.kwargs)
    assert len(staging.audits) == 1


@pytest.mark.parametrize(
    'failure',
    [
        'permission',
        'disabled_review',
        'queued',
        'terminal',
        'canceled',
        'attempt',
        'pre_start',
        'recovery_hold',
        'registry',
        'foreign_host',
        'missing_host',
        'claim',
        'target',
        'environment',
        'invalid_reservation',
        'tls',
        'weak_tls',
        'origin',
    ],
)
def test_stage_denies_before_write(staging, monkeypatch, failure):
    run = staging.run
    observed = staging.kwargs['readback'].observed_at
    if failure == 'permission':
        monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: False)
    elif failure == 'disabled_review':
        monkeypatch.setattr(service, 'local_security_review_enabled', lambda: False)
    elif failure in ('queued', 'terminal'):
        run.status = 'queued' if failure == 'queued' else 'succeeded'
    elif failure == 'canceled':
        run.cancel_requested_at = observed
    elif failure == 'attempt':
        run.attempt_count = 2
    elif failure == 'pre_start':
        run.started_at = observed + timedelta(seconds=1)
    elif failure == 'recovery_hold':
        run.result_summary_json = {'recovery_hold': {}}
    elif failure == 'registry':
        monkeypatch.setattr(
            service,
            'preview_inventory_intent',
            lambda *args: Obj(
                inventory_fingerprint='f' * 64,
                host_count=3,
            ),
        )
    elif failure == 'foreign_host':
        staging.kwargs['assignments'][0].host.name = 'foreign'
    elif failure == 'missing_host':
        staging.kwargs['assignments'][0].host = None
    elif failure == 'invalid_reservation':
        staging.kwargs['reservation_id'] = 'invalid'
    elif failure == 'tls':
        staging.kwargs['kubernetes'].verify_ssl = False
    elif failure == 'weak_tls':
        staging.kwargs['kubernetes'].allow_weak_tls = True
    elif failure == 'origin':
        staging.kwargs['kubernetes'].server = 'http://fixture'
    elif failure == 'claim':
        staging.claims.pop()
    elif failure == 'target':
        monkeypatch.setattr(service, 'canonical_pilot_target', lambda *args, **kwargs: None)
    else:
        staging.kwargs['kubernetes'].cluster.environment = 'testing'
    before = vars(run).copy()
    with pytest.raises(service.VerificationEvidenceDenied):
        service.stage_partial_verification_evidence(**staging.kwargs)
    assert vars(run) == before
    assert staging.audits == []
    assert staging.events == []


def test_flush_failure_is_propagated_to_transaction_owner(staging, monkeypatch):
    def fail():
        raise RuntimeError('fixture transaction failure')

    monkeypatch.setattr(service.db.session, 'flush', fail)
    with pytest.raises(RuntimeError, match='fixture transaction failure'):
        service.stage_partial_verification_evidence(**staging.kwargs)
    assert staging.run.status == 'running'
    # The owner must roll back staged changes; this primitive never commits.
    assert len(staging.audits) == 1


def _review(staging):
    kwargs = {key: value for key, value in staging.kwargs.items() if key != 'readback'}
    return service.review_current_partial_verification_evidence(**kwargs)


def test_candidate_readback_matches_exact_audit_without_writes(staging, monkeypatch):
    evidence = service.stage_partial_verification_evidence(**staging.kwargs)
    monkeypatch.setattr(service, '_candidate_audits', lambda *args: staging.audits)
    before = vars(staging.run).copy()
    assert _review(staging) == evidence
    assert vars(staging.run) == before
    assert staging.events == ['flush']
    assert len(staging.audits) == 1


@pytest.mark.parametrize(
    'failure',
    [
        'missing',
        'duplicate',
        'audit_actor',
        'audit_drift',
        'record_extra',
        'schema_bool',
        'nested_extra',
        'authority',
        'record_future',
        'record_before_observation',
        'missing_readback',
        'stale',
        'permission',
        'recovery_hold',
        'target',
        'canceled',
    ],
)
def test_current_candidate_denies_unqualified_record_or_context(staging, monkeypatch, failure):
    evidence = service.stage_partial_verification_evidence(**staging.kwargs)
    rows = list(staging.audits)
    monkeypatch.setattr(service, '_candidate_audits', lambda *args: rows)
    candidate = deepcopy(evidence)
    if failure == 'missing':
        rows.clear()
    elif failure == 'duplicate':
        rows.append(rows[0])
    elif failure == 'audit_actor':
        rows[0].actor_user_id = 10
    elif failure == 'audit_drift':
        rows[0].metadata_json = {**candidate, 'status': 'other'}
    elif failure == 'record_extra':
        candidate['extra'] = 'fixture'
    elif failure == 'schema_bool':
        candidate['schema_version'] = True
    elif failure == 'nested_extra':
        candidate['readback']['extra'] = 'fixture'
    elif failure == 'authority':
        candidate['provisioning_verified'] = True
    elif failure == 'record_future':
        candidate['recorded_at'] = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    elif failure == 'record_before_observation':
        candidate['recorded_at'] = (staging.kwargs['readback'].observed_at - timedelta(seconds=1)).isoformat()
    elif failure == 'missing_readback':
        del candidate['readback']
    elif failure == 'stale':

        class FutureClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(minutes=3)

        monkeypatch.setattr(service, 'datetime', FutureClock)
        # Use real datetime type for parsing/awareness checks in this clock test.
        monkeypatch.setattr(
            service, '_aware', lambda value: isinstance(value, datetime) and value.utcoffset() is not None
        )
    elif failure == 'permission':
        monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: False)
    elif failure == 'target':
        monkeypatch.setattr(service, 'canonical_pilot_target', lambda *args, **kwargs: (41, 42, 99))
    elif failure == 'canceled':
        staging.run.cancel_requested_at = datetime.now(UTC)
    # Even recomputed fingerprints and matching audit mirrors cannot extend the schema.
    if failure in (
        'record_extra',
        'schema_bool',
        'nested_extra',
        'authority',
        'record_future',
        'record_before_observation',
        'missing_readback',
    ):
        material = {key: value for key, value in candidate.items() if key != 'evidence_fingerprint'}
        candidate['evidence_fingerprint'] = service.payload_fingerprint(material)
        rows[0].metadata_json = deepcopy(candidate)
        staging.run.result_summary_json = {service._SLOT: candidate}
    if failure == 'recovery_hold':
        staging.run.result_summary_json = {service._SLOT: candidate, 'recovery_hold': {}}
    before = vars(staging.run).copy()
    with pytest.raises(service.VerificationEvidenceDenied):
        _review(staging)
    assert vars(staging.run) == before
    assert staging.events == ['flush']


def test_orphaned_audit_prevents_second_candidate(staging):
    service.stage_partial_verification_evidence(**staging.kwargs)
    staging.run.result_summary_json = None
    with pytest.raises(service.VerificationEvidenceDenied):
        service.stage_partial_verification_evidence(**staging.kwargs)
    assert staging.run.result_summary_json is None
    assert len(staging.audits) == 1
    assert staging.events == ['flush']


def test_candidate_audit_lookup_is_scoped_and_bounded(monkeypatch):
    metadata = MetaData()
    Table('users', metadata, Column('id', Integer, primary_key=True))
    table = AuditEvent.__table__.to_metadata(metadata)
    engine = create_engine('sqlite://')
    try:
        run = str(uuid4())
        with engine.begin() as connection:
            metadata.create_all(connection)
            connection.execute(
                insert(table),
                [
                    {
                        'id': index,
                        'target_type': target_type,
                        'target_id': target_id,
                        'action': action,
                        'summary': 'fixture',
                    }
                    for index, (target_type, target_id, action) in enumerate(
                        (
                            ('other', run, service._ACTION),
                            ('job_execution', run, service._ACTION),
                            ('job_execution', str(uuid4()), service._ACTION),
                            ('job_execution', run, 'other'),
                            ('job_execution', run, service._ACTION),
                            ('job_execution', run, service._ACTION),
                        ),
                        start=1,
                    )
                ],
            )
        with Session(engine) as session:
            monkeypatch.setattr(service, 'AuditEvent', Obj(id=AuditEvent.id, query=session.query(AuditEvent)))
            assert [row.id for row in service._candidate_audits(run)] == [2, 5]
            assert service._candidate_audits(str(uuid4())) == []
    finally:
        engine.dispose()


def test_observation_for_different_network_cannot_be_staged_even_with_matching_intent_digest(staging):
    intent = replace(_INTENT, service_cidr='10.97.0.0/16')
    staging.kwargs['intent'] = intent
    staging.kwargs['readback'] = replace(
        staging.kwargs['readback'],
        intent_fingerprint=verification_intent_fingerprint(intent),
    )
    with pytest.raises(service.VerificationEvidenceDenied):
        service.stage_partial_verification_evidence(**staging.kwargs)
    assert staging.run.result_summary_json is None
    assert staging.audits == []
