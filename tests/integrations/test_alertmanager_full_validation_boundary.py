"""Full Validation publishes evidence only for a completed Alertmanager observation."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.observability.alert_source.providers.alertmanager import provider_implementation, validation
from app.integrations.observability.alert_source.providers.alertmanager.client import AlertmanagerClient
from app.integrations.observability.alert_source.providers.alertmanager.exceptions import (
    AlertmanagerAuthError,
    AlertmanagerConnectionError,
    AlertmanagerResponseError,
)
from app.integrations.validation import completion, tasks

_STATUS = '/api/v2/status'
_ALERTS = '/api/v2/alerts'
_SILENCES = '/api/v2/silences'


@pytest.fixture
def source_fixture(monkeypatch):
    endpoint = 'https://alertmanager.example.invalid'
    client = AlertmanagerClient(endpoint=endpoint)
    request = Mock(side_effect=lambda *, path, **_kw: {'versionInfo': {'version': '0.28.0'}} if path == _STATUS else [])
    monkeypatch.setattr(client, '_request_json', request)
    monkeypatch.setattr(validation, 'build_client', lambda _: client)
    session = Mock()
    monkeypatch.setattr(validation, 'db', SimpleNamespace(session=session))
    source = SimpleNamespace(
        id=7,
        integration_instance_id=24,
        name='Source',
        endpoint=endpoint,
        timeout=5,
        capabilities=['status_v2'],
        readiness_status='ready',
        last_status='connected',
        detected_version='0.27.0',
        last_validated_at='previous validation',
    )
    return source, client, request, session


def test_real_client_accepts_authentic_empty_capability_arrays(source_fixture):
    source, _client, request, session = source_fixture
    result = validation.validate_source(source, source_label=source.name)
    assert result.connected
    assert set(result.capabilities) == {'status_v2', 'alerts_v2', 'silences_v2'}
    assert source.detected_version == '0.28.0'
    assert [entry.kwargs['path'] for entry in request.call_args_list] == [_STATUS, _ALERTS, _SILENCES]
    session.commit.assert_called_once_with()


@pytest.mark.parametrize(
    'fault,code',
    [
        (AlertmanagerAuthError('upstream-marker'), 'authentication_failed'),
        (AlertmanagerConnectionError('connection refused upstream-marker'), 'connection_refused'),
        (AlertmanagerResponseError('upstream-marker'), 'invalid_response'),
    ],
)
def test_expected_status_failure_blocks_and_persists_safe_evidence(source_fixture, caplog, fault, code):
    source, client, request, session = source_fixture
    client.get_status = Mock(side_effect=fault)
    result = validation.validate_source(source, source_label=source.name)
    assert not result.connected and result.failure_code == code
    assert source.last_status == 'disconnected' and source.readiness_status == 'blocked'
    assert not result.capabilities
    assert 'upstream-marker' not in caplog.text + repr(result) + source.validation_message
    request.assert_not_called()
    session.commit.assert_called_once_with()


def test_malformed_status_payload_never_earns_status_capability(source_fixture):
    source, _client, request, session = source_fixture
    request.side_effect = None
    request.return_value = {'versionInfo': {}}
    result = validation.validate_source(source, source_label=source.name)
    assert not result.connected and result.failure_code == 'invalid_response'
    assert result.capabilities == ()
    assert source.readiness_status == 'blocked'
    session.commit.assert_called_once_with()


def test_expected_capability_error_neither_earns_capability_nor_exposes_provider_body(source_fixture, caplog):
    source, client, _request, session = source_fixture
    client.get_alerts = Mock(side_effect=AlertmanagerResponseError('Alertmanager returned status 502: body-marker'))
    result = validation.validate_source(source, source_label=source.name)
    assert set(result.capabilities) == {'status_v2', 'silences_v2'}
    step = next(step for step in result.validation_steps if step.key == 'alerts_v2')
    assert step.status == 'failed'
    assert 'HTTP 502' in step.detail
    assert 'body-marker' not in caplog.text + repr(result) + source.validation_message
    session.commit.assert_called_once_with()


@pytest.mark.parametrize(
    'probe,adapter_owns_evidence',
    [('test_connection', True), ('get_silences', True), ('test_connection', False)],
)
def test_execution_fault_runs_terminal_worker_cleanup_without_rewriting_evidence(
    source_fixture, monkeypatch, caplog, probe, adapter_owns_evidence
):
    source, client, _request, provider_session = source_fixture
    fault = LookupError('private-internal-marker')
    setattr(client, probe, Mock(side_effect=fault))
    before = vars(source).copy()
    worker_session = Mock()
    implementation = (
        provider_implementation
        if adapter_owns_evidence
        else replace(provider_implementation, owns_validation_failure_evidence=False)
    )
    module = SimpleNamespace(
        require_record_for_canonical=Mock(return_value=source),
        implementation_for_record=Mock(return_value=implementation),
    )
    monkeypatch.setattr(tasks, 'db', SimpleNamespace(session=worker_session))
    monkeypatch.setattr(tasks, '_canceled_before_worker_start', lambda _: False)
    monkeypatch.setattr(tasks, '_store_progress', Mock())
    monkeypatch.setattr(tasks, '_update_worker_phase', Mock())
    monkeypatch.setattr(tasks, 'get_integration', lambda _: module)
    monkeypatch.setattr(tasks, 'ensure_provider_operational', Mock())
    fallback = Mock()
    monkeypatch.setattr(tasks, '_persist_failure_observation', fallback)
    new_observation = Mock()
    monkeypatch.setattr(tasks.runtime_refresh, 'persist_runtime_state', new_observation)
    feedback = Mock(return_value=None)
    metadata = Mock()
    release = Mock()
    monkeypatch.setattr(tasks, '_record_completion', feedback)
    monkeypatch.setattr(tasks, '_store_metadata_safely', metadata)
    monkeypatch.setattr(tasks, '_release_job_safely', release)
    fail_job = Mock()
    monkeypatch.setattr(completion, 'mark_job_failed', fail_job)

    task = tasks.validate_integration_instance
    task.push_request(id='fixture-task')
    try:
        result = task.run(integration_type='alert_source', integration_instance_id=24, requested_by_user_id=1)
    finally:
        task.pop_request()

    assert result['status'] == 'error'
    if adapter_owns_evidence:
        assert 'private-internal-marker' not in caplog.text + repr(result) + repr(feedback.call_args)
        fallback.assert_not_called()
    else:
        fallback.assert_called_once()
        assert fallback.call_args.kwargs['error'] is fault
    fail_job.assert_called_once_with('fixture-task', error=result['detail'], error_code='operation_failed')
    assert vars(source) == before
    getattr(client, probe).assert_called_once_with()
    provider_session.commit.assert_not_called()
    worker_session.rollback.assert_called_once_with()
    new_observation.assert_not_called()
    feedback.assert_called_once()
    metadata.assert_called_once_with(task_id='fixture-task', metadata=result)
    release.assert_called_once_with(
        task_id='fixture-task', integration_type='alert_source', operation='full_validation', integration_instance_id=24
    )
