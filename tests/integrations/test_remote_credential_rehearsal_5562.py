"""Disposable PostgreSQL revision and audit rehearsal; authority is synthetic."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select, text

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_credential_admission as admission
from app.infrastructure_automation import remote_credential_rehearsal as service
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _ReplacementMember,
)
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.notification import Notification
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision


@pytest.fixture
def postgres_rehearsal(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Requires disposable PostgreSQL CI fixture')
    from app import create_app
    from app.extensions.db import db
    from app.models.integration import IntegrationInstance
    from app.models.rbac import Permission
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        session = db.session()
        assert db.engine.dialect.name == 'postgresql'
        now = datetime.now(UTC)
        expiry = now + timedelta(minutes=5)
        unique = uuid4().hex
        members = []
        with session.begin():
            users = [User(username=f'qa-{unique}-{i}', email=f'{unique}-{i}@example.invalid') for i in range(4)]
            provider = IntegrationInstance(
                integration_type='secrets_pki',
                provider_key='openbao',
                adapter_key='openbao_http_v1',
                name=f'qa-{unique}',
                enabled=False,
            )
            session.add_all([*users, provider])
            permission = session.execute(
                select(Permission).where(Permission.key == CREDENTIAL_USE_PERMISSION)
            ).scalar_one_or_none()
            if permission is None:
                session.add(
                    Permission(key=CREDENTIAL_USE_PERMISSION, module='secrets_pki', action='use_automation_credential')
                )
            session.flush()
            actor, requester, checker, old_checker = (user.id for user in users)
            provider_id = provider.id
            for i in range(3):
                ids = []
                for remote in (False, True):
                    policy = ScopeAccessPolicy(
                        principal_user_id=actor,
                        integration_instance_id=provider_id,
                        permission_key=CREDENTIAL_USE_PERMISSION,
                        scope_level='automation_credential',
                        provider_namespace='',
                        mount='ssh',
                        current_revision=1 if remote else 2,
                    )
                    session.add(policy)
                    session.flush()
                    ids.append(policy.id)
                    common = {
                        'policy_id': policy.id,
                        'effective_from': now - timedelta(minutes=1),
                        'effective_until': expiry,
                        'requested_by_user_id': requester,
                        'change_reason': 'operational_access',
                    }
                    session.add(ScopeAccessPolicyRevision(revision_number=1, lifecycle_status='draft', **common))
                    if not remote:
                        session.add(
                            ScopeAccessPolicyRevision(
                                revision_number=2,
                                lifecycle_status='active',
                                approved_by_user_id=old_checker,
                                approved_at=now - timedelta(seconds=10),
                                credential_evidence_ref='c' * 64,
                                **common,
                            )
                        )
                members.append(_ReplacementMember(str(uuid4()), i + 1, ids[0], 2, ids[1], 1, str(i + 1) * 64, expiry))
        review = RemoteCredentialTransitionReview('d' * 64, 'e' * 64, tuple(members), expiry)
        kwargs = {
            'connection_id': provider_id,
            'maker_id': actor,
            'checker_id': checker,
            'request_fingerprint': sha256(unique.encode('ascii')).hexdigest(),
            'worker_identity': 'automation@fixture',
            'runtime_identity': 'container:fixture',
        }
        monkeypatch.setattr(service, 'review_remote_credential_transition', lambda **kw: review)

        def begin():
            assert session.execute(text('SHOW transaction_isolation')).scalar_one() == 'read committed'

        monkeypatch.setattr(service, 'begin_security_review_transaction', begin)
        yield session, review, kwargs


def _snapshot(session, review, checker):
    ids = [identity for member in review.members for identity in (member.local_policy_id, member.remote_policy_id)]
    policies = session.scalars(select(ScopeAccessPolicy).where(ScopeAccessPolicy.id.in_(ids))).all()
    revisions = session.scalars(
        select(ScopeAccessPolicyRevision).where(ScopeAccessPolicyRevision.policy_id.in_(ids))
    ).all()
    events = session.scalars(select(Notification).where(Notification.user_id == checker)).all()
    return (
        sorted((policy.id, policy.current_revision) for policy in policies),
        sorted((row.policy_id, row.revision_number, row.lifecycle_status) for row in revisions),
        len(events),
    )


@pytest.mark.parametrize('failure', ['none', 'audit', 'readback'])
def test_postgres_rehearsal_rolls_back_all_six_revisions_and_audit(postgres_rehearsal, monkeypatch, failure):
    session, review, kwargs = postgres_rehearsal
    checker = kwargs['checker_id']
    with session.begin():
        before = _snapshot(session, review, checker)
    original = service.stage_operational_activity
    calls = []

    def audit(**values):
        result = original(**values)
        calls.append(values)
        if failure == 'audit' and len(calls) == 3:
            raise RuntimeError('synthetic audit failure')
        return result

    def readback(**values):
        staged = _snapshot(session, review, checker)
        assert len(staged[1]) == len(before[1]) + 6
        assert staged[2] == before[2] + 6
        assert all(
            (member.local_policy_id, 3, 'revoked') in staged[1] and (member.remote_policy_id, 2, 'active') in staged[1]
            for member in review.members
        )
        if failure == 'readback':
            return None
        return SimpleNamespace(fingerprint='f' * 64, execution_authorized=False, mutation_authorized=False)

    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    monkeypatch.setattr(service, '_review_replacement_readback', readback)
    if failure == 'none':
        assert service.rehearse_remote_credential_replacement(**kwargs) == 'f' * 64
    else:
        with pytest.raises(AutomationPilotDenied):
            service.rehearse_remote_credential_replacement(**kwargs)
    assert not session.in_transaction()
    with session.begin():
        assert _snapshot(session, review, checker) == before


@pytest.fixture
def signed_admission(monkeypatch):
    def prepare(review, scope, now):
        # Separate fixture-only transition and measurement issuers.
        key = Ed25519PrivateKey.generate()
        measurement = Ed25519PrivateKey.generate()
        selector = admission._selector(review, **scope)
        assert selector is not None
        payload = {
            'schema': admission._SCHEMA,
            'state': 'replacement_approved',
            'selector': selector,
            'issuer_id': max(scope['maker_id'], scope['checker_id']) + 1,
            'source_acceptance_ref': 'b' * 64,
            'target_authority_ref': 'c' * 64,
            'issued_at': (now - timedelta(seconds=1)).isoformat(),
            'expires_at': min(now + timedelta(seconds=30), review.expires_at).isoformat(),
        }
        name = 'transition-' + sha256(canonical_statement(selector)).hexdigest() + '.json'

        def sign(value):
            return canonical_statement({'payload': value, 'signature': key.sign(canonical_statement(value)).hex()})

        files = {
            'transition-root.pub': key.public_key().public_bytes_raw().hex().encode('ascii'),
            'runtime-root.pub': measurement.public_key().public_bytes_raw().hex().encode('ascii'),
            name: sign(payload),
        }
        monkeypatch.setattr(admission, 'read_authority_file', lambda directory, filename: files.get(filename))
        return SimpleNamespace(files=files, name=name, payload=payload, sign=sign)

    return prepare


@pytest.mark.parametrize(
    'drift',
    ['none', 'wrong_scope', 'same_issuer', 'same_root', 'expired', 'foreign_operation', 'missing_receipt', 'extra'],
)
def test_independent_transition_receipt_exact_scope(signed_admission, drift):
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=40)
    review = RemoteCredentialTransitionReview(
        'd' * 64,
        'e' * 64,
        tuple(
            _ReplacementMember(str(uuid4()), i, f'local-{i}', 2, f'remote-{i}', 1, 'a' * 64, expiry)
            for i in range(1, 4)
        ),
        expiry,
    )
    scope = {
        'connection_id': 31,
        'maker_id': 7,
        'checker_id': 9,
        'request_fingerprint': 'a' * 64,
        'worker_identity': 'automation@fixture',
        'runtime_identity': 'container:fixture',
    }
    fixture = signed_admission(review, scope, now)
    if drift == 'wrong_scope':
        scope['runtime_identity'] = 'container:other'
    elif drift == 'same_issuer':
        fixture.payload['issuer_id'] = scope['checker_id']
    elif drift == 'same_root':
        fixture.files['runtime-root.pub'] = fixture.files['transition-root.pub']
    elif drift == 'expired':
        fixture.payload['expires_at'] = now.isoformat()
    elif drift == 'foreign_operation':
        fixture.payload['selector']['operation'] = 'kubernetes.apply'
    elif drift == 'extra':
        fixture.payload['execution_authorized'] = True
    fixture.files[fixture.name] = fixture.sign(fixture.payload)
    if drift == 'missing_receipt':
        fixture.files.pop(fixture.name)
    result = admission.read_transition_admission(review, **scope, now=now)
    if drift == 'none':
        assert result is not None
        assert result.execution_authorized is False
        assert result.mutation_authorized is False
    else:
        assert result is None


@pytest.mark.parametrize('failure', ['none', 'missing', 'revoked', 'measurement_revoked', 'consumed'])
def test_postgres_independent_receipt_rehearsal_rolls_back(postgres_rehearsal, signed_admission, monkeypatch, failure):
    session, review, kwargs = postgres_rehearsal
    checker = kwargs['checker_id']
    with session.begin():
        before = _snapshot(session, review, checker)
    fixture = signed_admission(review, kwargs, datetime.now(UTC))
    deadline = datetime.now(UTC) + timedelta(seconds=30)
    request_record = {'request_fingerprint': kwargs['request_fingerprint']}
    with session.begin():
        session.add(
            AuditEvent(
                actor_user_id=kwargs['maker_id'],
                target_type='automation_remote_activation_request',
                target_id=str(kwargs['connection_id']),
                action=admission._ACTION,
                summary='Synthetic locked request fixture',
                metadata_json=request_record,
            )
        )
        if failure == 'consumed':
            session.add(
                AuditEvent(
                    actor_user_id=checker,
                    target_type=admission._CONSUMPTION_TARGET,
                    target_id=kwargs['request_fingerprint'],
                    action=admission._CONSUMPTION_ACTION,
                    summary='Synthetic previously consumed request',
                )
            )
    snapshot = SimpleNamespace(
        deadline=deadline,
        measurement=SimpleNamespace(expires_at=deadline, fingerprint='b' * 64),
        connection_id=kwargs['connection_id'],
        maker_id=kwargs['maker_id'],
        checker_id=checker,
        request_wire=canonical_statement(request_record),
    )
    monkeypatch.setattr(service, '_capture_transition_measurement', lambda *args, **kw: snapshot)
    monkeypatch.setattr(service, '_transition_measurement_current', lambda *args: failure != 'measurement_revoked')
    if failure == 'missing':
        fixture.files.pop(fixture.name)
    calls = []

    def readback(**values):
        calls.append(1)
        staged = _snapshot(session, review, checker)
        assert len(staged[1]) == len(before[1]) + 6
        assert staged[2] == before[2] + 6
        if failure == 'revoked':
            fixture.files.pop(fixture.name)
        return SimpleNamespace(fingerprint='f' * 64, execution_authorized=False, mutation_authorized=False)

    monkeypatch.setattr(service, '_review_replacement_readback', readback)
    if failure == 'none':
        assert service.rehearse_independent_remote_credential_replacement(**kwargs) == 'f' * 64
    else:
        with pytest.raises(AutomationPilotDenied):
            service.rehearse_independent_remote_credential_replacement(**kwargs)
    assert len(calls) == (0 if failure in ('missing', 'consumed') else 1)
    assert not session.in_transaction()
    with session.begin():
        assert _snapshot(session, review, checker) == before
        markers = session.scalars(
            select(AuditEvent).where(
                AuditEvent.target_type == admission._CONSUMPTION_TARGET,
                AuditEvent.target_id == kwargs['request_fingerprint'],
            )
        ).all()
        assert len(markers) == (1 if failure == 'consumed' else 0)


@pytest.mark.parametrize(
    'drift', ['none', 'request', 'ack_revoked', 'actor', 'permission', 'measurement', 'expired', 'late_revocation']
)
def test_post_replacement_measurement_keeps_exact_ledger(monkeypatch, drift):
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=30)
    request = SimpleNamespace(action=admission._ACTION, actor_user_id=7, metadata_json={'request': 'a' * 64})
    ack = SimpleNamespace(
        action=admission._ACK_ACTION,
        actor_user_id=9,
        metadata_json={'expires_at': deadline.isoformat()},
    )
    measurement = RuntimeMeasurementEvidence('b' * 64, now, deadline)
    snapshot = admission._TransitionMeasurementSnapshot(
        canonical_statement(request.metadata_json),
        canonical_statement(ack.metadata_json),
        canonical_statement({'fixture': 'selector'}),
        measurement,
        31,
        7,
        9,
        now,
        deadline if drift != 'expired' else now,
    )
    monkeypatch.setattr(admission, 'lock_explicit_permissions', lambda *args: drift != 'permission')
    monkeypatch.setattr(admission, '_latest_request', lambda *args: request)
    monkeypatch.setattr(admission, '_latest_ack', lambda *args: ack)
    if drift == 'request':
        request.metadata_json['request'] = 'c' * 64
    elif drift == 'ack_revoked':
        ack.action = 'automation.remote.activation_acknowledgement_revoked'
    elif drift == 'actor':
        ack.actor_user_id = 7

    def verify(*args, **kwargs):
        if drift == 'late_revocation':
            ack.action = 'automation.remote.activation_acknowledgement_revoked'
        return None if drift == 'measurement' else measurement

    monkeypatch.setattr(admission, '_verify_receipt', verify)
    assert admission._transition_measurement_current(snapshot) is (drift == 'none')


def test_postgres_committed_consumption_marker_rejects_replay(postgres_rehearsal):
    session, review, kwargs = postgres_rehearsal
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=30)
    request_record = {'request_fingerprint': kwargs['request_fingerprint']}
    with session.begin():
        session.add(
            AuditEvent(
                actor_user_id=kwargs['maker_id'],
                target_type='automation_remote_activation_request',
                target_id=str(kwargs['connection_id']),
                action=admission._ACTION,
                summary='Synthetic locked request fixture',
                metadata_json=request_record,
            )
        )
    snapshot = admission._TransitionMeasurementSnapshot(
        canonical_statement(request_record),
        b'{}',
        b'{}',
        RuntimeMeasurementEvidence('b' * 64, now, deadline),
        kwargs['connection_id'],
        kwargs['maker_id'],
        kwargs['checker_id'],
        now,
        deadline,
    )
    receipt = admission.TransitionAdmissionReceipt('c' * 64, now, deadline)
    values = {
        'snapshot': snapshot,
        'review': review,
        'receipt': receipt,
        'request_fingerprint': kwargs['request_fingerprint'],
        'replacement_fingerprint': 'f' * 64,
    }
    with session.begin():
        before = _snapshot(session, review, kwargs['checker_id'])
        fingerprint = admission._stage_transition_consumption(**values)
        assert fingerprint is not None
        assert admission._stage_transition_consumption(**values) is None
    # Only the synthetic audit marker commits; actual grants remain unchanged.
    with session.begin():
        assert _snapshot(session, review, kwargs['checker_id']) == before
        assert admission._stage_transition_consumption(**values) is None
        reissued = admission.TransitionAdmissionReceipt('d' * 64, now, deadline)
        assert admission._stage_transition_consumption(**(values | {'receipt': reissued})) is None
        row = session.scalars(
            select(AuditEvent).where(
                AuditEvent.target_type == admission._CONSUMPTION_TARGET,
                AuditEvent.target_id == kwargs['request_fingerprint'],
            )
        ).one()
        assert row.metadata_json is not None
        assert row.metadata_json['consumption_fingerprint'] == fingerprint
        assert row.metadata_json['execution_authorized'] is False
        assert row.metadata_json['mutation_authorized'] is False


@pytest.mark.parametrize('failure', ['none', 'late_receipt'])
def test_paired_owner_stages_all_six_real_revisions_with_inert_job(
    postgres_rehearsal, signed_admission, monkeypatch, failure
):
    from dataclasses import replace

    from app.infrastructure_automation import remote_facts_attempt_binding as binding
    from app.infrastructure_automation import remote_facts_attempt_state as state
    from app.infrastructure_automation import remote_facts_job_admission as jobs
    from app.infrastructure_automation import remote_facts_worker_claim as claim
    from app.infrastructure_automation import remote_paired_activation as paired
    from app.infrastructure_automation import remote_runtime_consumption as consumption
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
    from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
    from app.infrastructure_automation.remote_runtime_admission import RemoteRuntimeAdmissionEvidence
    from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimePreparation
    from app.models.integration import IntegrationInstance
    from app.models.job import JobExecution

    session, review, scope = postgres_rehearsal
    with session.begin():
        before = _snapshot(session, review, scope['checker_id'])
        connection = IntegrationInstance(
            integration_type='configuration_automation',
            provider_key='ansible',
            adapter_key='ansible',
            name='qa-paired-' + uuid4().hex,
            enabled=False,
        )
        session.add(connection)
        session.flush()
        scope['connection_id'] = connection.id
        request = {'request_fingerprint': scope['request_fingerprint']}
        session.add(
            AuditEvent(
                actor_user_id=scope['maker_id'],
                target_type='automation_remote_activation_request',
                target_id=str(connection.id),
                action=admission._ACTION,
                summary='Synthetic paired request',
                metadata_json=request,
            )
        )
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=30)
    review = replace(review, expires_at=deadline)
    targets = tuple(
        RemoteFactsTarget(f'kaori-{member.assignment_id}', member.asset_id, 'control_plane' if i == 0 else 'worker')
        for i, member in enumerate(review.members)
    )
    measurement = RuntimeMeasurementEvidence('1' * 64, now - timedelta(seconds=1), deadline)
    prep = RemoteRuntimePreparation(review.preparation_fingerprint, targets, measurement, deadline)
    signed = signed_admission(review, scope, now)
    evidence = RemoteRuntimeAdmissionEvidence(
        '2' * 64,
        prep.fingerprint,
        deadline,
        issuer_id=signed.payload['issuer_id'] + 1,
        source_acceptance_ref=signed.payload['source_acceptance_ref'],
        target_authority_ref=signed.payload['target_authority_ref'],
    )
    snapshot = admission._TransitionMeasurementSnapshot(
        canonical_statement(request),
        b'{}',
        b'{}',
        measurement,
        scope['connection_id'],
        scope['maker_id'],
        scope['checker_id'],
        now,
        deadline,
    )
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '3' * 64)
    for module in (binding, jobs, claim, consumption):
        monkeypatch.setattr(module, 'read_current_remote_runtime_admission', lambda **_: evidence)
    for module in (binding,):
        monkeypatch.setattr(module, 'resolve_current_runtime_preparation', lambda **_: prep)
        monkeypatch.setattr(module, 'review_remote_source_candidate', lambda _: source)
    monkeypatch.setattr(state, '_read_current_admission_and_preparation', lambda _: (evidence, prep))
    monkeypatch.setattr(state, 'review_remote_source_candidate', lambda _: source)
    monkeypatch.setattr(paired, 'review_remote_source_candidate', lambda _: source)
    monkeypatch.setattr(
        paired,
        '_read_paired_predecessors',
        lambda _: paired._PairedPredecessors(
            None, prep, review, evidence, paired.read_transition_admission(review, **scope, now=now), snapshot
        ),
    )
    monkeypatch.setattr(
        paired,
        '_recheck_paired_predecessors',
        lambda scope, expected: paired._read_paired_predecessors(scope) == expected,
    )
    monkeypatch.setattr(paired, '_transition_measurement_current', lambda _: True)
    readback = SimpleNamespace(
        fingerprint='f' * 64, expires_at=deadline, execution_authorized=False, mutation_authorized=False
    )

    def readback_revisions(**_):
        observed = _snapshot(session, review, scope['checker_id'])
        assert len(observed[1]) == len(before[1]) + 6 and observed[2] == before[2] + 6
        assert all(
            (m.local_policy_id, 3, 'revoked') in observed[1] and (m.remote_policy_id, 2, 'active') in observed[1]
            for m in review.members
        )
        return readback

    monkeypatch.setattr(paired, '_review_replacement_readback', readback_revisions)
    monkeypatch.setattr(paired, '_review_replaced_target', lambda **_: '7' * 64)
    monkeypatch.setattr(
        paired,
        '_read_bound_runtime_admission',
        lambda *_, **kw: (
            None
            if failure == 'late_receipt'
            or ((kw.get('_validate') is not None and not kw['_validate'](evidence)) or not kw['current']())
            else evidence
        ),
    )
    tx = session.begin()
    checkpoint = paired._stage_paired_runtime_activation(source_path='/synthetic', **scope)
    observed = (
        session.execute(select(JobExecution).where(JobExecution.integration_instance_id == scope['connection_id']))
        .scalars()
        .all()
    )
    if failure == 'none':
        assert checkpoint is not None and len(observed) == 1
        assert observed[0].public_id == checkpoint.job_public_id and observed[0].celery_task_id is None
        assert observed[0].status == 'queued'
        assert len(_snapshot(session, review, scope['checker_id'])[1]) == len(before[1]) + 6
    else:
        assert checkpoint is None and observed == []
        assert _snapshot(session, review, scope['checker_id']) == before
    tx.rollback()
    with session.begin():
        assert _snapshot(session, review, scope['checker_id']) == before
        assert (
            session.execute(select(JobExecution).where(JobExecution.integration_instance_id == scope['connection_id']))
            .scalars()
            .all()
            == []
        )
