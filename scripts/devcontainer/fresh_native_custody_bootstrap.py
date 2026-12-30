"""Fresh native custody cohort using only the existing protected bootstrap authority.

All three public intakes and the exact independently authenticated installer
approval must qualify before any native write. The caller holds lifecycle
locks and supplies the transient existing bootstrap root privately. No root
acquisition, App route, user secret input, provider registration, host access,
signing or execution. Pending native pins are not final public handoffs.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import provision_native_startup as native
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES, qualify_public_handoff


def _deny():
    return ValueError('Fresh native custody cohort unqualified or incomplete; preserve target, do not retry')


@dataclass(frozen=True, slots=True, repr=False)
class FreshCustodyBinding:
    project: str
    cluster: str
    source: str
    image: str


@dataclass(frozen=True, slots=True, repr=False)
class FreshCustodyReadPorts:
    """Authenticated private installer read ports, never user or App input."""

    read_binding: Callable
    read_intakes: Callable
    clock: Callable
    read_approval: Callable


@dataclass(frozen=True, slots=True, repr=False)
class FreshCustodyCohort:
    binding: FreshCustodyBinding
    raw_intakes: tuple[bytes, ...]
    intakes: tuple[recovery.RecoveryIntake, ...]
    preparation_time: datetime
    fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class PendingFreshCustody:
    binding: FreshCustodyBinding
    cohort_fingerprint: str
    pins: tuple[tuple[tuple[str, str], ...], ...]


@dataclass(frozen=True, slots=True, repr=False)
class FreshCustodyRetirement:
    """Only the independently verified existing installer retirement readback."""

    binding: FreshCustodyBinding
    cohort_fingerprint: str
    root_retired: bool
    native_proxy_registered: bool
    recovery_verified: bool


def _binding_valid(binding):
    return (
        type(binding) is FreshCustodyBinding
        and type(binding.project) is str
        and re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', binding.project) is not None
        and str(UUID(binding.cluster)) == binding.cluster
        and type(binding.source) is str
        and re.fullmatch(r'[a-f0-9]{40}', binding.source) is not None
        and type(binding.image) is str
        and re.fullmatch(r'sha256:[a-f0-9]{64}', binding.image) is not None
    )


def _parse(binding, raw, now):
    if not _binding_valid(binding) or type(raw) is not tuple or len(raw) != 3:
        raise _deny()
    intakes = tuple(
        recovery.parse_intake(
            wire,
            project=binding.project,
            cluster=binding.cluster,
            source=binding.source,
            image=binding.image,
            now=now,
            runtime=index == 1,
            technical=index == 2,
        )
        for index, wire in enumerate(raw)
    )
    plans = tuple(row.plan for row in intakes)
    purposes = tuple(tuple(item.purpose for item in plan.purposes) for plan in plans)
    items = tuple(item for plan in plans for item in plan.purposes)
    if (
        purposes != (('review', 'measurement'), ('admission', 'transition'), TECHNICAL_PURPOSES)
        or len(items) != 10
        or len({item.public_sha256 for item in items}) != 10
        or len({item.policy for item in items}) != 10
        or len({item.enrollment.mount for item in items}) != 10
        or len({p.transit_mount for p in plans}) != 3
    ):
        raise _deny()
    fingerprint = sha256(
        recovery.canonical(
            {
                'schema': 'kaori.native_fresh_custody.cohort.v1',
                'binding': asdict(binding),
                'intakes': [{'sha256': row.intake_sha256, 'plan': row.plan.fingerprint} for row in intakes],
                'execution_authorized': False,
                'mutation_authorized': False,
                'provider_registration_authorized': False,
            }
        )
    ).hexdigest()
    return FreshCustodyCohort(binding, raw, intakes, now, fingerprint)


def prepare_fresh_custody_cohort(*, binding, ports):
    """Independently read and qualify all three exact public intakes; no native action."""
    try:
        if (
            type(ports) is not FreshCustodyReadPorts
            or not all(
                callable(port) for port in (ports.read_binding, ports.read_intakes, ports.clock, ports.read_approval)
            )
            or ports.read_binding() != binding
        ):
            raise _deny()
        value = _parse(binding, ports.read_intakes(), ports.clock())
        again = _parse(binding, ports.read_intakes(), ports.clock())
        if (
            ports.read_binding() != binding
            or again.fingerprint != value.fingerprint
            or again.raw_intakes != value.raw_intakes
        ):
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def _qualified_pins(value, pins):
    if type(pins) is not tuple or len(pins) != 3:
        raise _deny()
    roots = []
    for intake, group in zip(value.intakes, pins, strict=True):
        expected = {item.purpose for item in intake.plan.purposes}
        if (
            type(group) is not tuple
            or len(group) != len(expected)
            or any(
                type(row) is not tuple
                or len(row) != 2
                or type(row[1]) is not str
                or re.fullmatch(r'[a-f0-9]{64}', row[1]) is None
                for row in group
            )
            or {p for p, _ in group} != expected
            or group != tuple(sorted(group))
        ):
            raise _deny()
        roots.extend(pin for _, pin in group)
    if len(roots) != 10 or len(set(roots)) != 10:
        raise _deny()
    return pins


def provision_fresh_custody_cohort(value, *, transport, root, ports):
    """Use the canonical native provisioner under existing initial bootstrap root.

    A separately authenticated installer must hold both lifecycle locks and
    confirm the exact entire cohort. Preflight all ten paths before the first
    native mutation. The root never leaves this private operation. Any partial
    error is retained by the create-only native resource contract.
    """
    try:
        if (
            type(value) is not FreshCustodyCohort
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != value.binding.project
            or os.getenv('KAORI_SERVER_NATIVE_TARGET')
            or transport.endpoint != native.bootstrap.ENDPOINT
            or transport.namespace
        ):
            raise _deny()

        def current():
            read = prepare_fresh_custody_cohort(binding=value.binding, ports=ports)
            if (
                read.fingerprint != value.fingerprint
                or read.raw_intakes != value.raw_intakes
                or read.intakes != value.intakes
                or ports.read_approval() != value.fingerprint
            ):
                raise _deny()

        current()
        native._require_current_cluster(transport, cluster_id=value.binding.cluster)
        owner = native.bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
        if (
            not isinstance(owner, dict)
            or owner.get('policies') != ['root']
            or owner.get('identity_policies') not in (None, [])
        ):
            raise _deny()
        mounts = native.bootstrap._read_metadata(transport, root, '/v1/sys/mounts')
        auth = native.bootstrap._read_metadata(transport, root, '/v1/sys/auth')
        if type(mounts) is not dict or type(auth) is not dict:
            raise _deny()
        for intake in value.intakes:
            plan = intake.plan
            if plan.transit_mount + '/' in mounts:
                raise _deny()
            for item in plan.purposes:
                if (
                    item.enrollment.mount + '/' in auth
                    or native.bootstrap._data(transport, root, '/v1/sys/policies/acl/' + item.policy) is not None
                ):
                    raise _deny()
        current()
        groups = []
        for intake in value.intakes:
            plan = intake.plan

            def authority_current(fingerprint, exact=plan.fingerprint):
                current()
                return fingerprint == exact

            pins = native.provision_worker_custody(
                transport=transport, root=root, plan=plan, authority_current=authority_current
            )
            if type(pins) is not dict:
                raise _deny()
            groups.append(tuple(sorted(pins.items())))
            current()
        return PendingFreshCustody(value.binding, value.fingerprint, _qualified_pins(value, tuple(groups)))
    except Exception:
        raise _deny() from None


def finalize_fresh_custody(value, pending, *, read_retirement, read_native_pin):
    """Construct legacy-compatible public receipts only after independent retirement and native readback.

    This method neither writes a receipt nor retires a root. Its two
    independently authenticated read ports belong to the protected installer.
    A bare boolean, stale source, changed root, partial role or synthetic
    registration flag presented by the application is not evidence.
    """
    try:
        if (
            type(value) is not FreshCustodyCohort
            or type(pending) is not PendingFreshCustody
            or pending.binding != value.binding
            or pending.cohort_fingerprint != value.fingerprint
            or not callable(read_retirement)
            or not callable(read_native_pin)
        ):
            raise _deny()
        original = _parse(value.binding, value.raw_intakes, value.preparation_time)
        if original != value:
            raise _deny()
        pins = _qualified_pins(value, pending.pins)
        expected = FreshCustodyRetirement(value.binding, value.fingerprint, True, True, True)

        def bind():
            retirement = read_retirement()
            if type(retirement) is not FreshCustodyRetirement or retirement != expected:
                raise _deny()
            if any(read_native_pin(purpose) != pin for group in pins for purpose, pin in group):
                raise _deny()

        bind()
        outputs = []
        roots = []
        for index, (intake, group) in enumerate(zip(value.intakes, pins, strict=True)):
            raw = recovery.canonical(
                {
                    'schema': recovery.readback_schema(runtime=index == 1, technical=index == 2),
                    'project': value.binding.project,
                    'cluster': value.binding.cluster,
                    'source': value.binding.source,
                    'image': value.binding.image,
                    'plan_fingerprint': intake.plan.fingerprint,
                    'intake_sha256': intake.intake_sha256,
                    'pins': dict(group),
                }
            )
            qualified = qualify_public_handoff(
                value.raw_intakes[index],
                raw,
                project=value.binding.project,
                cluster=value.binding.cluster,
                source=value.binding.source,
                image=value.binding.image,
                runtime=index == 1,
                technical=index == 2,
            )
            roots.extend(qualified.roots)
            outputs.append(raw)
        if len(roots) != 10 or len(set(roots)) != 10:
            raise _deny()
        bind()
        return tuple(outputs)
    except Exception:
        raise _deny() from None
