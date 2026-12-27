"""Locked preparation composition; no activation, live authority or provider."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.infrastructure_automation import remote_runtime_preparation as service
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent, _SourceOnlyRuntimeScope
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS

_SCOPE = {
    'connection_id': 31,
    'maker_id': 7,
    'checker_id': 9,
    'request_fingerprint': 'a' * 64,
    'worker_identity': 'automation@fixture',
    'runtime_identity': 'container:fixture',
}


def _snapshot(state, *, scope_override: Any = ..., ack_override: Any = ...):
    scope = state.scope if scope_override is ... else scope_override
    ack = state.ack if ack_override is ... else ack_override
    if scope is None or state.request is None or ack is None:
        return None
    return scope, state.request, ack


@pytest.fixture
def preparation(monkeypatch):
    now = datetime.now(UTC)
    intent = SourceOnlyActivationIntent(
        31,
        7,
        SOURCE_CANDIDATE_SHA,
        'sha256:' + 'b' * 64,
        'c' * 64,
        'd' * 64,
        'e' * 64,
        now + timedelta(minutes=2),
    )
    state = SimpleNamespace(
        scope=_SourceOnlyRuntimeScope(intent, _TARGETS),
        request={
            **service._selector(intent),
            'request_fingerprint': _SCOPE['request_fingerprint'],
            'expires_at': intent.expires_at.isoformat(),
        },
        ack={
            'request_fingerprint': _SCOPE['request_fingerprint'],
            'acknowledgement_fingerprint': 'f' * 64,
            'connection_id': _SCOPE['connection_id'],
            'requested_by': _SCOPE['maker_id'],
            'acknowledged_by': _SCOPE['checker_id'],
            'expires_at': intent.expires_at.isoformat(),
        },
        measurement=RuntimeMeasurementEvidence('1' * 64, now - timedelta(seconds=1), now + timedelta(seconds=40)),
    )
    monkeypatch.setattr(
        service,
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
    monkeypatch.setattr(service, 'review_current_activation_snapshot', lambda **kwargs: _snapshot(state))
    monkeypatch.setattr(service, '_read_locked_measurement', lambda **kwargs: state.measurement)
    return state


def test_preparation_preserves_distinct_fingerprint_and_expiry(preparation):
    result = service.resolve_current_runtime_preparation(**_SCOPE)
    assert result is not None
    assert result.fingerprint != preparation.scope.intent.access_fingerprint
    assert result.targets == _TARGETS
    assert result.expires_at == preparation.measurement.expires_at
    assert result.runtime_activation_authorized is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


@pytest.mark.parametrize('missing', ['scope', 'request', 'ack', 'measurement'])
def test_missing_current_prerequisite_denies(preparation, missing):
    setattr(preparation, missing, None)
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_source_only_fingerprint_drift_denies(preparation):
    preparation.scope = replace(
        preparation.scope, intent=replace(preparation.scope.intent, access_fingerprint='9' * 64)
    )
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_missing_target_denies(preparation):
    preparation.scope = replace(preparation.scope, targets=_TARGETS[:-1])
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_changed_target_during_final_readback_denies(preparation, monkeypatch):
    changed = replace(_TARGETS[0], asset_id='00000000-0000-4000-8000-000000000099')
    replies = iter((preparation.scope, replace(preparation.scope, targets=(changed, *_TARGETS[1:]))))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: _snapshot(preparation, scope_override=next(replies)),
    )
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_revoked_ack_during_final_readback_denies(preparation, monkeypatch):
    replies = iter((preparation.ack, None))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: _snapshot(preparation, ack_override=next(replies)),
    )
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_expired_measurement_denies(preparation):
    preparation.measurement = replace(preparation.measurement, expires_at=datetime.now(UTC))
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_changed_measurement_during_final_readback_denies(preparation, monkeypatch):
    replies = iter((preparation.measurement, replace(preparation.measurement, fingerprint='9' * 64)))
    monkeypatch.setattr(service, '_read_locked_measurement', lambda **kwargs: next(replies))
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_non_postgresql_transaction_denied(preparation, monkeypatch):
    session = service.db.session()
    monkeypatch.setattr(session, 'get_bind', lambda: SimpleNamespace(dialect=SimpleNamespace(name='sqlite')))
    monkeypatch.setattr(service.db, 'session', lambda: session)
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def _ledger_scope():
    return {key: value for key, value in _SCOPE.items() if key not in ('worker_identity', 'runtime_identity')}


def _complete_ack(preparation):
    preparation.ack.update(
        connection_id=_SCOPE['connection_id'],
        requested_by=_SCOPE['maker_id'],
        acknowledged_by=_SCOPE['checker_id'],
        expires_at=(datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
    )


def test_deployment_ledger_available_before_measurement(preparation, monkeypatch):
    _complete_ack(preparation)
    monkeypatch.setattr(service, '_read_locked_measurement', lambda **kwargs: pytest.fail('measurement read'))
    result = service.resolve_current_runtime_ledger(**_ledger_scope())
    assert result is not None
    assert result.intent == replace(preparation.scope.intent, expires_at=result.expires_at)
    assert result.request == preparation.request
    assert result.acknowledgement == preparation.ack
    assert result.expires_at.isoformat() == preparation.ack['expires_at']
    assert not hasattr(result, 'targets')
    assert not hasattr(result, 'measurement')
    assert result.runtime_activation_authorized is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


def test_deployment_ledger_uses_committed_window_when_sliding_scope_expiry_moves(preparation, monkeypatch):
    _complete_ack(preparation)
    deadline = datetime.fromisoformat(preparation.ack['expires_at'])
    first = replace(
        preparation.scope, intent=replace(preparation.scope.intent, expires_at=deadline + timedelta(minutes=5))
    )
    second = replace(first, intent=replace(first.intent, expires_at=first.intent.expires_at + timedelta(seconds=4)))
    replies = iter((first, second))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: _snapshot(preparation, scope_override=next(replies)),
    )

    result = service.resolve_current_runtime_ledger(**_ledger_scope())

    assert result is not None
    assert result.expires_at == deadline
    assert result.intent.expires_at == deadline
    assert result.intent.access_fingerprint == first.intent.access_fingerprint


def test_deployment_ledger_refuses_shortening_below_committed_window(preparation, monkeypatch):
    _complete_ack(preparation)
    deadline = datetime.fromisoformat(preparation.ack['expires_at'])
    first = preparation.scope
    second = replace(first, intent=replace(first.intent, expires_at=deadline - timedelta(seconds=5)))
    replies = iter((first, second))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: _snapshot(preparation, scope_override=next(replies)),
    )

    assert service.resolve_current_runtime_ledger(**_ledger_scope()) is None


@pytest.mark.parametrize('missing', ['scope', 'request', 'ack'])
def test_deployment_ledger_requires_current_prerequisites(preparation, missing):
    _complete_ack(preparation)
    setattr(preparation, missing, None)
    assert service.resolve_current_runtime_ledger(**_ledger_scope()) is None


def test_deployment_ledger_refuses_expired_ack(preparation):
    _complete_ack(preparation)
    preparation.ack['expires_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    assert service.resolve_current_runtime_ledger(**_ledger_scope()) is None


def test_deployment_ledger_refuses_changed_check_after_readback(preparation, monkeypatch):
    _complete_ack(preparation)
    replies = iter((preparation.ack, {**preparation.ack, 'acknowledgement_fingerprint': '8' * 64}))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: _snapshot(preparation, ack_override=next(replies)),
    )
    assert service.resolve_current_runtime_ledger(**_ledger_scope()) is None


def test_deployment_ledger_refuses_changed_target_after_readback(preparation, monkeypatch):
    _complete_ack(preparation)
    changed = replace(_TARGETS[0], asset_id='00000000-0000-4000-8000-000000000099')
    replies = iter((preparation.scope, replace(preparation.scope, targets=(changed, *_TARGETS[1:]))))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: _snapshot(preparation, scope_override=next(replies)),
    )
    assert service.resolve_current_runtime_ledger(**_ledger_scope()) is None


def test_deployment_ledger_refuses_non_postgresql_transaction(preparation, monkeypatch):
    _complete_ack(preparation)
    session = service.db.session()
    monkeypatch.setattr(session, 'get_bind', lambda: SimpleNamespace(dialect=SimpleNamespace(name='sqlite')))
    monkeypatch.setattr(service.db, 'session', lambda: session)
    assert service.resolve_current_runtime_ledger(**_ledger_scope()) is None


def test_deployment_ledger_real_postgresql_current_and_revoked(monkeypatch):
    import os
    from uuid import uuid4

    from app import create_app
    from app.extensions.db import db
    from app.infrastructure_automation import remote_activation_request as activation
    from app.models.audit import AuditEvent
    from app.models.integration import IntegrationInstance
    from app.models.user import User

    if os.getenv('KAORI_QA_POSTGRES_RUNTIME_ADMISSION') != '1':
        pytest.skip('Requires disposable PostgreSQL runtime admission fixture')
    app = create_app('testing')
    with app.app_context():
        assert db.engine.dialect.name == 'postgresql'
        unique = uuid4().hex
        now = datetime.now(UTC)
        with db.session.begin():
            maker = User()
            maker.username, maker.email = f'maker-{unique}', f'maker-{unique}@example.invalid'
            checker = User()
            checker.username, checker.email = f'checker-{unique}', f'checker-{unique}@example.invalid'
            connection = IntegrationInstance()
            connection.integration_type = 'configuration_automation'
            connection.provider_key = 'ansible'
            connection.adapter_key = 'ansible'
            connection.name = f'ledger-{unique}'
            connection.enabled = False
            db.session.add_all([maker, checker, connection])
            db.session.flush()
            conn, maker_id, checker_id = connection.id, maker.id, checker.id
            intent = SourceOnlyActivationIntent(
                conn,
                maker_id,
                SOURCE_CANDIDATE_SHA,
                'sha256:' + 'b' * 64,
                'c' * 64,
                'd' * 64,
                'e' * 64,
                now + timedelta(minutes=2),
            )
            request = activation._record(intent, issued_at=now, expires_at=intent.expires_at)
            ack = activation._ack_record(request, checker_id=checker_id, acknowledged_at=now)
            db.session.add_all(
                [
                    AuditEvent(
                        actor_user_id=maker_id,
                        target_type=activation._TARGET,
                        target_id=str(conn),
                        action=activation._ACTION,
                        summary='Fixture request',
                        metadata_json=request,
                    ),
                    AuditEvent(
                        actor_user_id=checker_id,
                        target_type=activation._ACK_TARGET,
                        target_id=str(conn),
                        action=activation._ACK_ACTION,
                        summary='Fixture acknowledgement',
                        metadata_json=ack,
                    ),
                ]
            )
        # The fixture substitutes only independent access qualification. The
        # actual ledger queries, PostgreSQL locks and record validation run.
        monkeypatch.setattr(activation, 'review_enabled', lambda: True)
        monkeypatch.setattr(activation, 'lock_explicit_permissions', lambda *args: True)
        monkeypatch.setattr(activation, '_runtime_super_checker', lambda actor: actor == checker_id)
        monkeypatch.setattr(activation, 'review_source_only_activation_intent', lambda **kwargs: intent)
        monkeypatch.setattr(
            activation, '_review_source_only_runtime_scope', lambda **kwargs: _SourceOnlyRuntimeScope(intent, _TARGETS)
        )
        args: service._AcknowledgementScope = {
            'connection_id': conn,
            'maker_id': maker_id,
            'checker_id': checker_id,
            'request_fingerprint': request['request_fingerprint'],
        }
        with db.session.begin():
            result = service.resolve_current_runtime_ledger(**args)
            assert result is not None
            assert (result.request, result.acknowledgement) == (request, ack)
            assert not result.execution_authorized
            assert service.discover_current_runtime_ledger(connection_id=conn) == result
        with db.session.begin():
            revoked = activation._revocation_record(ack, actor_id=checker_id, now=datetime.now(UTC))
            db.session.add(
                AuditEvent(
                    actor_user_id=checker_id,
                    target_type=activation._ACK_TARGET,
                    target_id=str(conn),
                    action=activation._ACK_REVOKE,
                    summary='Fixture revocation',
                    metadata_json=revoked,
                )
            )
        with db.session.begin():
            assert service.resolve_current_runtime_ledger(**args) is None
            assert service.discover_current_runtime_ledger(connection_id=conn) is None


def test_preparation_reads_exact_signed_measurement_in_two_locked_passes(preparation, monkeypatch):
    from hashlib import sha256

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation import remote_activation_request as activation
    from app.infrastructure_automation import remote_runtime_measurement as measurement_service

    now = datetime.now(UTC)
    intent = preparation.scope.intent
    request = activation._record(intent, issued_at=now - timedelta(seconds=2), expires_at=intent.expires_at)
    ack = activation._ack_record(request, checker_id=_SCOPE['checker_id'], acknowledged_at=now - timedelta(seconds=1))
    scope = {**_SCOPE, 'request_fingerprint': request['request_fingerprint']}
    selector = measurement_service._selector(request, ack, **scope)
    assert selector is not None
    key = Ed25519PrivateKey.generate()
    expiry = now + timedelta(seconds=40)
    payload = {
        'schema': measurement_service._SCHEMA,
        'state': 'active',
        'selector': selector,
        'measured_image_digest': request['execution_environment_digest'],
        'measurement_evidence_ref': '1' * 64,
        'provenance_evidence_ref': '2' * 64,
        'target_authority_ref': '3' * 64,
        'measurer_id': 11,
        'measured_at': now.isoformat(),
        'issued_at': now.isoformat(),
        'expires_at': expiry.isoformat(),
    }
    raw = canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    name = 'measurement-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
    files = {'runtime-root.pub': key.public_key().public_bytes_raw().hex().encode('ascii'), name: raw}
    scope_reads = []
    receipt_reads = []

    def snapshot(**kwargs):
        scope_reads.append(kwargs)
        return preparation.scope, request, ack

    def read_file(filename):
        receipt_reads.append(filename)
        return files.get(filename)

    monkeypatch.setattr(service, 'review_current_activation_snapshot', snapshot)
    monkeypatch.setattr(measurement_service, 'review_current_activation_snapshot', snapshot)
    monkeypatch.setattr(measurement_service, '_read_measurement_file', read_file)
    monkeypatch.setattr(service, '_read_locked_measurement', measurement_service._read_locked_measurement)
    result = service.resolve_current_runtime_preparation(**scope)
    assert result is not None and result.measurement.fingerprint == sha256(raw).hexdigest()
    assert result.expires_at == expiry
    assert result.execution_authorized is False
    assert len(scope_reads) == 2
    assert receipt_reads == ['runtime-root.pub', name, 'runtime-root.pub', name]
