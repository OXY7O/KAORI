"""Read current Kubespray Apply admission evidence without authorizing a launch."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from sqlalchemy.exc import SQLAlchemyError

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.provision_access_binding import ProvisionAccessBinding
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding
from app.infrastructure_automation.kubernetes.provision_runtime_authority import (
    ProvisionRuntimeMeasurement,
    read_provision_runtime_measurement,
)
from app.infrastructure_automation.kubernetes.provision_runtime_guard import _utc_now
from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker
from app.infrastructure_automation.source import AutomationPilotDenied

_HEX = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionAdmissionReadback:
    fingerprint: str
    expires_at: datetime
    credentials_authorized: Literal[False] = field(default=False, init=False)
    execution_authorized: Literal[False] = field(default=False, init=False)


def _live(expiry: datetime, now: datetime) -> bool:
    return type(expiry) is datetime and expiry.tzinfo is UTC and now < expiry


def _qualifies(runtime: object, access: object, now: datetime) -> bool:
    return (
        type(runtime) is ProvisionRuntimeMeasurement
        and type(access) is ProvisionAccessBinding
        and runtime.credentials_authorized is False
        and runtime.execution_authorized is False
        and access.credentials_authorized is False
        and access.execution_authorized is False
        and type(runtime.fingerprint) is str
        and _HEX.fullmatch(runtime.fingerprint) is not None
        and type(access.fingerprint) is str
        and _HEX.fullmatch(access.fingerprint) is not None
        and _live(runtime.expires_at, now)
        and _live(access.expires_at, now)
    )


def _read_access_in_transaction(
    read_access: Callable[[ProvisionLaunchBinding, datetime], ProvisionAccessBinding | None],
    binding: ProvisionLaunchBinding,
    now: datetime,
) -> ProvisionAccessBinding | None:
    """Keep evidence locks local to one observation and leave no writes."""
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return None
    transaction = session.begin()
    try:
        observed = read_access(binding, now)
        if session.get_transaction() is not transaction or session.new or session.dirty or session.deleted:
            return None
        return observed
    finally:
        if session.in_transaction():
            session.rollback()


def read_current_provision_admission(
    prepared: PreparedProvisionWorker,
    *,
    read_access: Callable[[ProvisionLaunchBinding, datetime], ProvisionAccessBinding | None],
) -> ProvisionAdmissionReadback | None:
    """Re-observe both proofs around the committed claim without sharing a transaction.

    The internal access callback resolves canonical locked records and must not
    commit or close the observation transaction. Locks do not survive either
    observation. Agreement is not a permit, a credential read, or a launch.
    """
    if (
        type(prepared) is not PreparedProvisionWorker
        or prepared.credentials_authorized is not False
        or prepared.execution_authorized is not False
    ):
        return None
    try:
        evidence = prepared.evidence
        claim, grant, binding = evidence.claim, evidence.grant, evidence.binding
        if (
            evidence.execution_authorized is not False
            or claim.run_public_id != binding.run_public_id
            or grant.grant.binding != binding
            or prepared.cancel() is not False
        ):
            return None
        initial = _utc_now()
        runtime = read_provision_runtime_measurement(claim=claim, grant=grant, now=initial)
        access = _read_access_in_transaction(read_access, binding, initial)
        if not _qualifies(runtime, access, initial) or prepared.cancel() is not False:
            return None
        if runtime is None or access is None:
            return None
        current = _utc_now()
        if current < initial:
            return None
        runtime_check = read_provision_runtime_measurement(claim=claim, grant=grant, now=current)
        access_check = _read_access_in_transaction(read_access, binding, current)
        if runtime_check != runtime or access_check != access or prepared.cancel() is not False:
            return None
        final = _utc_now()
        expires = min(runtime.expires_at, access.expires_at, grant.grant.expires_at)
        if final < current or not _live(expires, final):
            return None
        material = {
            'schema': 'kaori.kubespray.provision_admission_readback.v1',
            'run': binding.run_public_id,
            'claim': claim.fingerprint,
            'grant': grant.fingerprint,
            'runtime': runtime.fingerprint,
            'access': access.fingerprint,
            'expires_at': expires.isoformat(),
        }
        return ProvisionAdmissionReadback(sha256(canonical_statement(material)).hexdigest(), expires)
    except (AutomationPilotDenied, SQLAlchemyError, OSError, TypeError, ValueError, RuntimeError):
        return None
