"""Protected same-source renewal cycle before the earliest verified expiry.

The existing installer/controller supplies the exact independently selected
catalog, package and standing owner approval. This is not a service install,
a route, provider enrollment or activation. It cannot renew expired evidence
or silently use an absent/unqualified source as current authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from app.infrastructure_automation.remote_combined_setup_status import parse_setup_status
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_source_identity as identity
from scripts.devcontainer.combined_native_setup_status_delivery import read_installed_setup_status
from scripts.devcontainer.combined_native_source_active_selection import require_active_package_selection
from scripts.devcontainer.combined_native_source_owner_job import (
    ManagedSourceRenewal,
    _selection,
    prepare_managed_source_renewal,
)
from scripts.devcontainer.combined_native_witness_producer import _envelope


@dataclass(frozen=True, slots=True, repr=False)
class ManagedSourceRenewalCycle:
    state: str
    current_expires_at: datetime
    due_at: datetime
    next_expires_at: datetime | None = None
    successor: ManagedSourceRenewal | None = None
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False


def _deny():
    return AutomationPilotDenied('Managed native source renewal unavailable or unqualified; preserve current selection')


def _receipt_window(*, scope, purpose, source, catalog, clock):
    """Read the exact public receipt window on its protected generation."""
    target = identity.IDENTITY_PATHS[purpose]
    identity._require_mount(scope, purpose, catalog)
    wire = identity.read_authority_file(target, identity.FILE)
    identity._qualify_wire(wire, scope, source, clock(), catalog)
    marker = identity._commit_bytes(wire)
    if identity.read_authority_file(target, identity.COMMIT) != marker:
        raise _deny()
    payload, _ = _envelope(wire, 16384)
    identity._require_mount(scope, purpose, catalog)
    if (
        identity.read_authority_file(target, identity.FILE) != wire
        or identity.read_authority_file(target, identity.COMMIT) != marker
    ):
        raise _deny()
    identity._qualify_wire(wire, scope, source, clock(), catalog)
    return _timestamp(payload['issued_at']), _timestamp(payload['expires_at']), sha256(wire).hexdigest()


def _due_window(windows):
    # Lead is bounded to 120 seconds or a third of the earliest validity
    # window, avoiding immediate churn for normal short-lived test evidence.
    issued, expires, _ = min(windows, key=lambda row: (row[1], row[0], row[2]))
    lead = min(timedelta(seconds=120), (expires - issued) / 3)
    if lead <= timedelta(0):
        raise _deny()
    return expires, expires - lead


def run_managed_source_renewal_cycle(
    *,
    scope,
    read_scope,
    read_owner_key,
    read_catalog,
    read_expected_fingerprint,
    read_native_pin,
    clock,
    excluded_keys,
    read_renewal_approval,
    package_read_ports,
    read_role_mounts,
    sign_owner,
):
    """One due cycle, with exact deterministic successor expiry for safe recovery."""
    try:
        selection_ports = dict(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_catalog=read_catalog,
            read_expected_fingerprint=read_expected_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        status_ports = dict(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)

        def qualify():
            owner, catalog, wire, approval = _selection(**selection_ports)
            prior, _ = _envelope(wire, 16384)
            status_wire = read_installed_setup_status(**status_ports)
            status = parse_setup_status(status_wire)
            active = require_active_package_selection(package_read_ports, status_wire=status_wire)
            if active is None or active.scope != scope or active.catalog_fingerprint != catalog:
                raise _deny()
            expectation = identity.bind_native_source_expectation_catalog(**selection_ports)
            read_source = identity.bind_native_provider_source_reader(
                scope=scope,
                read_scope=read_scope,
                read_expectation=expectation,
                read_native_pin=read_native_pin,
                clock=clock,
                excluded_keys=(owner, *excluded_keys),
            )
            windows = [
                (_timestamp(prior['issued_at']), _timestamp(prior['expires_at']), catalog),
                (_timestamp(status['issued_at']), _timestamp(status['expires_at']), sha256(status_wire).hexdigest()),
            ]
            sources = []
            for purpose in sorted(PURPOSES):
                expected = expectation(purpose)
                source = read_source(purpose)
                if expected.source != source or expected.catalog_fingerprint != catalog:
                    raise _deny()
                if source is not None:
                    sources.append(source)
                    windows.append(
                        _receipt_window(scope=scope, purpose=purpose, source=source, catalog=catalog, clock=clock)
                    )
                    if read_source(purpose) != source:
                        raise _deny()
            if (
                tuple(sources) != package_read_ports['intent'].sources
                or sorted(s.purpose for s in sources) != status['registered']
                or sorted(PURPOSES - {s.purpose for s in sources}) != status['unavailable']
                or _selection(**selection_ports) != (owner, catalog, wire, approval)
                or require_active_package_selection(package_read_ports, status_wire=status_wire) != active
                or read_installed_setup_status(**status_ports) != status_wire
            ):
                raise _deny()
            expires, due = _due_window(windows)
            if not clock() < expires:
                raise _deny()
            return (owner, catalog, wire, approval, active, tuple(windows), expires, due, len(sources))

        baseline = qualify()
        if qualify() != baseline:
            raise _deny()
        _, _, prior_wire, approval, _, _, expires, due, count = baseline
        if count == 0:
            return ManagedSourceRenewalCycle('setup_required', expires, due)
        if clock() < due:
            return ManagedSourceRenewalCycle('scheduled', expires, due)
        if read_renewal_approval() != approval:
            return ManagedSourceRenewalCycle('approval_required', expires, due)
        # Fixed deadline, never based on a retry's wall time. The new
        # catalog expires no later than the 24h standing owner ceiling.
        next_expires = due + timedelta(hours=24)
        prior_payload, _ = _envelope(prior_wire, 16384)
        if not _timestamp(prior_payload['expires_at']) < next_expires:
            raise _deny()

        def sign(statement):
            if qualify() != baseline or read_renewal_approval() != approval or not callable(sign_owner):
                raise _deny()
            return sign_owner(statement)

        successor = prepare_managed_source_renewal(
            **selection_ports,
            read_native_pin=read_native_pin,
            expires_at=next_expires,
            sign_owner=sign,
            read_renewal_approval=read_renewal_approval,
        )
        if qualify() != baseline or read_renewal_approval() != approval:
            raise _deny()
        return ManagedSourceRenewalCycle('prepared', expires, due, next_expires, successor)
    except Exception:
        raise _deny() from None
