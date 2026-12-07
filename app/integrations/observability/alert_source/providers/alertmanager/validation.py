from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from app.common.integration_errors import describe_integration_failure
from app.extensions.db import db
from app.integrations.compatibility import evaluate_compatibility
from app.integrations.observability.alert_source.providers.alertmanager.client_factory import build_client
from app.integrations.observability.alert_source.providers.alertmanager.contracts import (
    ValidationResult,
    ValidationStep,
)
from app.integrations.observability.alert_source.providers.alertmanager.exceptions import (
    AlertmanagerError,
    AlertmanagerResponseError,
)
from app.integrations.observability.alert_source.providers.alertmanager.requirements import evaluate_module_readiness
from app.integrations.observability.alert_source.providers.alertmanager.status import mark_status
from app.models.alertmanager import AlertmanagerInstance

logger = logging.getLogger(__name__)


def validate_source(source: AlertmanagerInstance, *, source_label: str) -> ValidationResult:
    if not source.endpoint:
        return ValidationResult(
            connected=False,
            label='Alertmanager Not Configured',
            error='Alertmanager endpoint is not configured.',
            reason='Integration is not configured',
            failure_code='not_configured',
        )

    try:
        client = build_client(source)
        connection = client.test_connection()
    except AlertmanagerError as exc:
        return _connection_failure(source, exc, source_label=source_label)

    steps = [
        ValidationStep(
            'status_v2',
            'Status API',
            'success',
            'Alertmanager status and build information are readable.',
            int(connection.get('response_time_ms') or 0),
        )
    ]
    capabilities = {'status_v2'}
    capability_errors: list[str] = []
    for capability, label, path, operation in (
        ('alerts_v2', 'Alerts API', '/api/v2/alerts', client.get_alerts),
        ('silences_v2', 'Silences API', '/api/v2/silences', client.get_silences),
    ):
        try:
            operation()
            capabilities.add(capability)
            steps.append(ValidationStep(capability, label, 'success', f'{label} is readable.'))
        except AlertmanagerError as exc:
            failure = _describe_failure(source, exc, path=path)
            capability_errors.append(f'{capability}: {failure["reason"]}')
            steps.append(ValidationStep(capability, label, 'failed', failure['detail']))
            logger.warning('%s capability probe failed for %s (%s).', capability, source_label, failure['code'])

    version = str(connection.get('version') or 'unknown')
    compatibility = evaluate_compatibility('alertmanager', version, capabilities=capabilities)
    capability_profile = compatibility.profile_key or 'alertmanager-api-v2-contract-v1'
    module_readiness = evaluate_module_readiness(capabilities)

    message = compatibility.message
    if capability_errors and compatibility.readiness != 'blocked':
        message = f'{message} Capability warnings: {"; ".join(capability_errors)}'

    source.detected_version = version
    source.compatibility_status = compatibility.status
    source.compatibility_profile = compatibility.profile_key
    source.capability_profile = capability_profile
    if hasattr(source, 'capabilities'):
        setattr(source, 'capabilities', sorted(capabilities))
    source.readiness_status = compatibility.readiness
    source.validation_message = message
    source.last_validated_at = datetime.now(UTC)
    mark_status(
        source,
        status='connected' if compatibility.readiness != 'blocked' else 'incompatible',
        error=None if compatibility.readiness != 'blocked' else message,
        response_time_ms=int(connection.get('response_time_ms') or 0),
        commit=False,
    )
    db.session.commit()

    steps.append(
        ValidationStep(
            'compatibility',
            'Compatibility Profile',
            'success' if compatibility.readiness != 'blocked' else 'failed',
            f'{capability_profile}: {message}',
        )
    )
    return ValidationResult(
        connected=compatibility.readiness != 'blocked',
        label='Alertmanager Ready' if compatibility.readiness == 'ready' else 'Alertmanager Requires Attention',
        response_time_ms=int(connection.get('response_time_ms') or 0),
        version=version,
        compatibility_status=compatibility.status,
        readiness_status=compatibility.readiness,
        compatibility_profile=compatibility.profile_key,
        capabilities=tuple(sorted(capabilities)),
        capability_profile=capability_profile,
        validation_steps=tuple(steps),
        module_readiness=tuple(module_readiness),
        error=None if compatibility.readiness != 'blocked' else message,
        reason=message,
        failure_code=None if compatibility.readiness != 'blocked' else compatibility.status,
    )


def _describe_failure(source: AlertmanagerInstance, exc: AlertmanagerError, *, path: str) -> dict[str, Any]:
    failure = describe_integration_failure(
        exc,
        service_name='Alertmanager',
        endpoint=source.endpoint,
        request_path=path,
        timeout_seconds=min(max(int(source.timeout or 5), 1), 30),
    )
    if isinstance(exc, AlertmanagerResponseError) and failure['code'] == 'connection_failed':
        failure.update(
            code='invalid_response',
            reason='Alertmanager returned an invalid response',
            detail=f'Alertmanager did not return usable API v2 evidence for {path}. Verify the endpoint and proxy.',
        )
    return failure


def _connection_failure(source: AlertmanagerInstance, exc: AlertmanagerError, *, source_label: str) -> ValidationResult:
    failure = _describe_failure(source, exc, path='/api/v2/status')
    logger.warning('Alertmanager validation failed for %s (%s).', source_label, failure['code'])
    source.readiness_status = 'blocked'
    source.compatibility_status = 'validation_failed'
    source.validation_message = failure['detail']
    source.last_validated_at = datetime.now(UTC)
    mark_status(source, status='disconnected', error=failure['detail'], response_time_ms=None, commit=False)
    db.session.commit()
    return ValidationResult(
        connected=False,
        label='Alertmanager Disconnected',
        error=failure['detail'],
        reason=failure['reason'],
        failure_code=failure['code'],
        endpoint_host=failure['endpoint_host'],
        endpoint_port=failure['endpoint_port'],
        request_path=failure['request_path'],
        validation_steps=(ValidationStep('connection', 'Connection', 'failed', failure['detail']),),
    )
