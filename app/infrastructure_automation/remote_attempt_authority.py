"""Explicit short-lived read-only attempt intent and atomic-consumption boundary (#5562).

A current independently signed pair must authorize the same exact intent.
Only the locked owner may consume it while the original measurement is fresh,
and must bind the result to the durable one-use checkpoint and exact launch.
These pure value helpers neither authenticate signatures nor grant access.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_preflight_source import REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence, _digest, _time
from scripts.devcontainer.remote_attempt_policy import MAX_READ_ONLY_ATTEMPT_SECONDS

_SCHEMA = 'kaori.automation.read_only_attempt_intent.v1'
_MAX_FRESHNESS = timedelta(seconds=60)
_MAX_ATTEMPT = timedelta(seconds=MAX_READ_ONLY_ATTEMPT_SECONDS)
_ALLOWED_SIGNED_ATTEMPT_SECONDS = frozenset({60, MAX_READ_ONLY_ATTEMPT_SECONDS})


@dataclass(frozen=True, slots=True, repr=False)
class ReadOnlyAttemptIntent:
    request_fingerprint: str
    preparation_fingerprint: str
    transition_fingerprint: str
    target_authority_ref: str
    measurement_fingerprint: str
    freshness_expires_at: datetime
    not_after: datetime
    schema: str = _SCHEMA
    operation: str = REMOTE_OPERATION
    max_seconds: int = MAX_READ_ONLY_ATTEMPT_SECONDS
    use_limit: int = 1
    execution_authorized: bool = False
    mutation_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class ConsumedAttemptAuthority:
    intent_fingerprint: str
    measurement_fingerprint: str
    admission_fingerprint: str
    transition_receipt_fingerprint: str
    consumed_at: datetime
    freshness_expires_at: datetime
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _utc(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _measurement_valid(measurement: RuntimeMeasurementEvidence) -> bool:
    return (
        type(measurement) is RuntimeMeasurementEvidence
        and _digest(measurement.fingerprint)
        and _utc(measurement.measured_at)
        and _utc(measurement.expires_at)
        and timedelta(0) < measurement.expires_at - measurement.measured_at <= _MAX_FRESHNESS
        and measurement.runtime_activation_authorized is False
        and measurement.execution_authorized is False
        and measurement.mutation_authorized is False
    )


def _valid_intent(intent: ReadOnlyAttemptIntent) -> bool:
    return (
        type(intent) is ReadOnlyAttemptIntent
        and intent.schema == _SCHEMA
        and intent.operation == REMOTE_OPERATION
        and type(intent.max_seconds) is int
        and intent.max_seconds in _ALLOWED_SIGNED_ATTEMPT_SECONDS
        and type(intent.use_limit) is int
        and intent.use_limit == 1
        and intent.execution_authorized is False
        and intent.mutation_authorized is False
        and all(
            _digest(value)
            for value in (
                intent.request_fingerprint,
                intent.preparation_fingerprint,
                intent.transition_fingerprint,
                intent.target_authority_ref,
                intent.measurement_fingerprint,
            )
        )
        and _utc(intent.freshness_expires_at)
        and _utc(intent.not_after)
        and intent.not_after <= intent.freshness_expires_at + timedelta(seconds=intent.max_seconds)
    )


def attempt_intent_wire(intent: ReadOnlyAttemptIntent) -> bytes:
    if not _valid_intent(intent):
        raise ValueError('Invalid read-only attempt intent')
    return canonical_statement(
        {
            **asdict(intent),
            'freshness_expires_at': intent.freshness_expires_at.isoformat(),
            'not_after': intent.not_after.isoformat(),
        }
    )


def decode_attempt_intent(raw: bytes) -> ReadOnlyAttemptIntent | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 4096:
            return None
        data = json.loads(raw)
        freshness, ceiling = _time(data['freshness_expires_at']), _time(data['not_after'])
        if freshness is None or ceiling is None:
            return None
        value = ReadOnlyAttemptIntent(**{**data, 'freshness_expires_at': freshness, 'not_after': ceiling})
        return value if _valid_intent(value) and attempt_intent_wire(value) == raw else None
    except (ValueError, TypeError, AttributeError, KeyError, UnicodeError, RecursionError):
        return None


def build_attempt_intent(
    measurement: RuntimeMeasurementEvidence,
    *,
    request_fingerprint: str,
    preparation_fingerprint: str,
    transition_fingerprint: str,
    target_authority_ref: str,
    authority_not_after: datetime,
    freshness_expires_at: datetime,
    now: datetime,
    _signed_max_seconds: int = MAX_READ_ONLY_ATTEMPT_SECONDS,
) -> ReadOnlyAttemptIntent | None:
    """Derive intent from already qualified canonical authority; no signing."""
    if (
        not _measurement_valid(measurement)
        or type(_signed_max_seconds) is not int
        or _signed_max_seconds not in _ALLOWED_SIGNED_ATTEMPT_SECONDS
        or not all(_utc(value) for value in (authority_not_after, freshness_expires_at, now))
        or not measurement.measured_at <= now < freshness_expires_at <= measurement.expires_at
        or now >= authority_not_after
    ):
        return None
    value = ReadOnlyAttemptIntent(
        request_fingerprint,
        preparation_fingerprint,
        transition_fingerprint,
        target_authority_ref,
        measurement.fingerprint,
        freshness_expires_at,
        min(authority_not_after, freshness_expires_at + timedelta(seconds=_signed_max_seconds)),
        max_seconds=_signed_max_seconds,
    )
    return value if _valid_intent(value) else None


def consume_attempt_intent(
    intent: ReadOnlyAttemptIntent,
    *,
    expected: ReadOnlyAttemptIntent,
    measurement: RuntimeMeasurementEvidence,
    consumed_at: datetime,
    authority_not_after: datetime,
    admission_fingerprint: str,
    transition_receipt_fingerprint: str,
) -> ConsumedAttemptAuthority | None:
    """Resolve absolute attempt expiry only during an authenticated fresh atomic transition.

    The caller separately verifies both signatures, exact expected canonical
    intent and one-use consumption with durable job/launch. This never
    accepts expired measurement to establish a new authority.
    """
    if (
        not _valid_intent(intent)
        or intent != expected
        or not _measurement_valid(measurement)
        or intent.measurement_fingerprint != measurement.fingerprint
        or not all(_utc(value) for value in (consumed_at, authority_not_after))
        or not measurement.measured_at <= consumed_at < intent.freshness_expires_at <= measurement.expires_at
        or consumed_at >= min(intent.not_after, authority_not_after)
        or not _digest(admission_fingerprint)
        or not _digest(transition_receipt_fingerprint)
        or admission_fingerprint == transition_receipt_fingerprint
    ):
        return None
    deadline = min(consumed_at + timedelta(seconds=intent.max_seconds), intent.not_after, authority_not_after)
    if consumed_at >= deadline:
        return None
    return ConsumedAttemptAuthority(
        sha256(attempt_intent_wire(intent)).hexdigest(),
        measurement.fingerprint,
        admission_fingerprint,
        transition_receipt_fingerprint,
        consumed_at,
        intent.freshness_expires_at,
        deadline,
    )


def consumed_attempt_wire(authority: ConsumedAttemptAuthority) -> bytes:
    return canonical_statement(
        {
            **asdict(authority),
            'consumed_at': authority.consumed_at.isoformat(),
            'freshness_expires_at': authority.freshness_expires_at.isoformat(),
            'expires_at': authority.expires_at.isoformat(),
        }
    )


def decode_consumed_attempt(raw: bytes) -> ConsumedAttemptAuthority | None:
    """Shape validation only; never accept a row as independent authentication."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 4096:
            return None
        data = json.loads(raw)
        times = {k: _time(data[k]) for k in ('consumed_at', 'freshness_expires_at', 'expires_at')}
        if any(v is None for v in times.values()):
            return None
        value = ConsumedAttemptAuthority(**{**data, **times})
        if (
            value.execution_authorized is not False
            or value.mutation_authorized is not False
            or not all(
                _digest(v)
                for v in (
                    value.intent_fingerprint,
                    value.measurement_fingerprint,
                    value.admission_fingerprint,
                    value.transition_receipt_fingerprint,
                )
            )
            or value.admission_fingerprint == value.transition_receipt_fingerprint
            or not value.consumed_at < value.freshness_expires_at
            or not value.consumed_at < value.expires_at <= value.consumed_at + _MAX_ATTEMPT
        ):
            return None
        return value if consumed_attempt_wire(value) == raw else None
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, RecursionError):
        return None


def consumed_attempt_current(authority: ConsumedAttemptAuthority, *, now: datetime) -> bool:
    """Bound time/shape only. Caller must rederive the signed intent and current authority."""
    try:
        return (
            type(authority) is ConsumedAttemptAuthority
            and _utc(now)
            and decode_consumed_attempt(consumed_attempt_wire(authority)) == authority
            and authority.consumed_at <= now < authority.expires_at
        )
    except (ValueError, TypeError, AttributeError):
        return False
