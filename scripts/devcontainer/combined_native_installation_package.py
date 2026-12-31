"""Prepare an exact owner-approved native installation and provider registry.

This is source-only composition for an independent protected deployment owner.
It never creates or configures native roles, writes a receipt, mounts a
volume, starts an observer or grants runtime authority. Read ports must
independently authenticate native role and provider metadata, and the signing
ports must enforce the owner's exact approved intent, not accept generic
caller-selected bytes. Unavailable sources remain explicitly unavailable.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_provider_registration import (
    REGISTRY_SCHEMA,
    NativeProviderRegistration,
    NativeProviderRegistry,
    qualify_native_provider_registry,
)
from scripts.devcontainer.combined_native_witness_custody import _ROLE_PURPOSES
from scripts.devcontainer.combined_native_witness_installer import (
    NativeWitnessTopology,
    _native_witness_topology_projection,
)
from scripts.devcontainer.combined_native_witness_producer import (
    INSTALL_SCHEMA,
    NativePublicPin,
    NativeWitnessInstallation,
    NativeWitnessScope,
    _envelope,
    _pin_valid,
    _scope_valid,
    _sign,
    qualify_native_witness_installation,
)
from scripts.devcontainer.portable_technical_witness_install import (
    CompletedTechnicalCustody,
    PriorCustody,
    TechnicalCustodyPreflight,
)
from scripts.devcontainer.technical_witness_authority_install import derive_native_pin, qualify_technical_handoff

INTENT_SCHEMA = 'kaori.automation.combined_native_installation_intent.v1'
PACKAGE_SCHEMA = 'kaori.automation.combined_native_installation_package.v1'
_PACKAGE_LIMIT = 16384


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderSource:
    """Independently read source identity; not a worker-supplied observation."""

    purpose: str
    pin: NativePublicPin
    source_fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class NativeInstallationIntent:
    scope: NativeWitnessScope
    deployment_root: bytes
    excluded_keys: tuple[bytes, ...]
    custody_origin: str
    custody_fingerprint: str
    prior_custody_fingerprint: str
    pins: tuple[tuple[str, NativePublicPin], ...]
    sources: tuple[NativeProviderSource, ...]
    policy_generation: str | None
    issued_at: datetime
    expires_at: datetime
    fingerprint: str
    source_catalog_fingerprint: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class NativeInstallationPackage:
    intent: NativeInstallationIntent
    installation_wire: bytes
    installation: NativeWitnessInstallation
    registry: NativeProviderRegistry
    topology: NativeWitnessTopology


@dataclass(frozen=True, slots=True, repr=False)
class NativeSetupPreparation:
    """Read-only installer posture; even a complete intent is not approval."""

    state: str
    intent: NativeInstallationIntent | None
    unavailable: tuple[str, ...]
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny():
    return AutomationPilotDenied('Exact native installation package unavailable or unqualified')


def _row(pin):
    return {'public_key': pin.public_key.hex(), 'authority_ref': pin.authority_ref}


def custody_pins(scope, raw, proof):
    """Derive exact purpose references from historical provision + native key.

    This deterministic public projection is not evidence of current native
    custody: the independently authenticated native pin port must agree.
    """
    try:
        if not _scope_valid(scope):
            raise _deny()
        parsed, public = qualify_technical_handoff(
            raw, proof, project=scope.project, cluster=scope.cluster, source=scope.source, image=scope.image
        )
        return tuple(
            (role, derive_native_pin(parsed, public, purpose)) for role, purpose in sorted(_ROLE_PURPOSES.items())
        )
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class QualifiedCompletedCustody:
    origin: str
    custody_fingerprint: str
    prior_fingerprint: str
    pins: tuple[tuple[str, NativePublicPin], ...]
    prior_roots: tuple[bytes, ...]


def qualify_completed_custody(scope, snapshot, *, qualify_origin):
    """Check the protected host's six native readbacks, not a public file alone.

    A caller must obtain this snapshot through the protected readback
    supervisor; public pins by themselves never establish native custody.
    """
    try:
        if (
            not _scope_valid(scope)
            or type(snapshot) is not CompletedTechnicalCustody
            or type(snapshot.prior) is not PriorCustody
            or qualify_origin(snapshot.origin, scope) is not True
        ):
            raise _deny()
        historical = replace(scope, source=snapshot.origin)
        if not _scope_valid(historical):
            raise _deny()
        _, public = qualify_technical_handoff(
            snapshot.intake,
            snapshot.proof,
            project=scope.project,
            cluster=scope.cluster,
            source=snapshot.origin,
            image=scope.image,
        )
        pins = custody_pins(historical, snapshot.intake, snapshot.proof)
        expected = {_ROLE_PURPOSES[role]: (pin.public_key.hex(), pin.authority_ref) for role, pin in pins}
        prior = snapshot.prior
        if (
            type(snapshot.pins) is not tuple
            or len(snapshot.pins) != len(expected)
            or any(type(row) is not tuple or len(row) != 3 for row in snapshot.pins)
            or {p: (key, ref) for p, key, ref in snapshot.pins} != expected
            or type(prior.workloads) is not tuple
            or type(prior.roots) is not tuple
            or len(set(prior.workloads)) != 4
            or len(prior.workloads) != 4
            or len(set(prior.roots)) != 4
            or len(prior.roots) != 4
            or any(not _digest(v) for v in prior.workloads + prior.roots)
            or set(prior.workloads) & set(public.workloads)
            or set(prior.roots) & set(public.roots)
        ):
            raise _deny()
        prior_fingerprint = sha256(
            canonical_statement({'workloads': sorted(prior.workloads), 'roots': sorted(prior.roots)})
        ).hexdigest()
        return QualifiedCompletedCustody(
            snapshot.origin,
            sha256(snapshot.proof).hexdigest(),
            prior_fingerprint,
            pins,
            tuple(sorted(bytes.fromhex(k) for k in prior.roots)),
        )
    except Exception:
        raise _deny() from None


def _source_rows(sources):
    registered = {s.purpose: s for s in sources}
    return {
        purpose: (
            {
                'state': 'registered',
                'public_key': registered[purpose].pin.public_key.hex(),
                'provider_authority_ref': registered[purpose].pin.authority_ref,
                'source_fingerprint': registered[purpose].source_fingerprint,
            }
            if purpose in registered
            else {'state': 'unavailable'}
        )
        for purpose in sorted(PURPOSES)
    }


def _window(issued, expires, now):
    return (
        type(issued) is type(expires) is type(now) is datetime
        and issued.utcoffset() == expires.utcoffset() == now.utcoffset() == timedelta(0)
        and issued <= now < expires <= issued + timedelta(hours=24)
    )


def _intention_wire(
    scope, root, excluded, origin, custody, prior_custody, pins, sources, policy, issued, expires, catalog
):
    return canonical_statement(
        {
            'schema': INTENT_SCHEMA,
            'scope': asdict(scope),
            'deployment_root': root.hex(),
            'excluded_keys': [k.hex() for k in excluded],
            'custody_origin': origin,
            'custody_fingerprint': custody,
            'prior_custody_fingerprint': prior_custody,
            'pins': {role: _row(pin) for role, pin in pins},
            'sources': _source_rows(sources),
            'policy_generation': policy,
            **({'source_catalog_fingerprint': catalog} if catalog is not None else {}),
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def _intention(*args):
    return sha256(_intention_wire(*args)).hexdigest()


def public_installation_intent_wire(intent):
    """Canonical exact approved intent for the existing isolated host signer."""
    if type(intent) is not NativeInstallationIntent:
        raise _deny()
    raw = _intention_wire(
        intent.scope,
        intent.deployment_root,
        intent.excluded_keys,
        intent.custody_origin,
        intent.custody_fingerprint,
        intent.prior_custody_fingerprint,
        intent.pins,
        intent.sources,
        intent.policy_generation,
        intent.issued_at,
        intent.expires_at,
        intent.source_catalog_fingerprint,
    )
    if sha256(raw).hexdigest() != intent.fingerprint:
        raise _deny()
    return raw


def prepare_installation_intent(
    *,
    scope,
    issued_at,
    expires_at,
    deployment_root,
    excluded_keys,
    read_scope,
    read_custody,
    read_custody_origin,
    qualify_custody_origin,
    read_owner_authorities,
    read_native_pin,
    read_provider_source,
    read_policy_generation,
    clock,
    read_source_catalog_fingerprint=None,
):
    """Read-only exact intent, with no signer or mount access."""
    try:
        if (
            not _scope_valid(scope)
            or not _window(issued_at, expires_at, clock())
            or read_scope() != scope
            or type(deployment_root) is not bytes
            or len(deployment_root) != 32
            or type(excluded_keys) is not tuple
            or any(type(key) is not bytes or len(key) != 32 for key in excluded_keys)
            or len(set(excluded_keys)) != len(excluded_keys)
            or deployment_root in excluded_keys
            or (read_source_catalog_fingerprint is not None and not callable(read_source_catalog_fingerprint))
        ):
            raise _deny()
        excluded = tuple(sorted(excluded_keys))
        owner = (deployment_root, excluded)

        def owner_current():
            received = read_owner_authorities()
            return (
                type(received) is tuple
                and len(received) == 2
                and type(received[1]) is tuple
                and (received[0], tuple(sorted(received[1]))) == owner
            )

        if not owner_current():
            raise _deny()
        origin = read_custody_origin()
        historical_scope = replace(scope, source=origin)
        if not _scope_valid(historical_scope) or qualify_custody_origin(origin, scope) is not True:
            raise _deny()
        record = read_custody()
        qualified = qualify_completed_custody(scope, record, qualify_origin=qualify_custody_origin)
        if qualified.origin != origin or not set(qualified.prior_roots) <= set(excluded):
            raise _deny()
        catalog = read_source_catalog_fingerprint() if read_source_catalog_fingerprint is not None else None
        if read_source_catalog_fingerprint is not None and not _digest(catalog):
            raise _deny()
        pin_rows = dict(qualified.pins)
        custody = qualified.custody_fingerprint
        prior_custody = qualified.prior_fingerprint
        sources = []
        for purpose in sorted(PURPOSES):
            source = read_provider_source(purpose)
            if source is None:
                continue
            if (
                type(source) is not NativeProviderSource
                or source.purpose != purpose
                or not _pin_valid(source.pin)
                or not _digest(source.source_fingerprint)
            ):
                raise _deny()
            sources.append(source)
            pin_rows['provider:' + purpose] = source.pin
        policy = read_policy_generation()
        has_dns = any(s.purpose == 'dns_resolution' for s in sources)
        if (has_dns and not _digest(policy)) or (not has_dns and policy is not None):
            raise _deny()
        pins = tuple(sorted(pin_rows.items()))
        source_rows = tuple(sources)
        roles = set(_ROLE_PURPOSES) | {'provider:' + p for p in PURPOSES}
        if (
            any(not _pin_valid(pin) for _, pin in pins)
            or len({pin.public_key for _, pin in pins}) != len(pins)
            or len({pin.authority_ref for _, pin in pins}) != len(pins)
            or {pin.public_key for _, pin in pins} & {*excluded, deployment_root}
            or any(read_native_pin(role) != pin_rows.get(role) for role in sorted(roles))
            or read_scope() != scope
            or read_custody() != record
            or read_custody_origin() != origin
            or qualify_custody_origin(origin, scope) is not True
            or not owner_current()
            or read_policy_generation() != policy
            or any(read_provider_source(p) != {s.purpose: s for s in source_rows}.get(p) for p in sorted(PURPOSES))
            or any(read_native_pin(role) != pin_rows.get(role) for role in sorted(roles))
            or (read_source_catalog_fingerprint is not None and read_source_catalog_fingerprint() != catalog)
            or not _window(issued_at, expires_at, clock())
        ):
            raise _deny()
        fingerprint = _intention(
            scope,
            deployment_root,
            excluded,
            origin,
            custody,
            prior_custody,
            pins,
            source_rows,
            policy,
            issued_at,
            expires_at,
            catalog,
        )
        return NativeInstallationIntent(
            scope,
            deployment_root,
            excluded,
            origin,
            custody,
            prior_custody,
            pins,
            source_rows,
            policy,
            issued_at,
            expires_at,
            fingerprint,
            catalog,
        )
    except Exception:
        raise _deny() from None


def _qualify_setup_preflight(result):
    """Verify typed, non-authorizing native custody readback before use."""
    if (
        type(result) is not TechnicalCustodyPreflight
        or type(result.prior) is not PriorCustody
        or result.execution_authorized is not False
        or result.enrollment_authorized is not False
        or result.provider_registration_authorized is not False
        or type(result.prior.workloads) is not tuple
        or type(result.prior.roots) is not tuple
        or len(result.prior.workloads) != 4
        or len(result.prior.roots) != 4
        or len(set(result.prior.workloads)) != 4
        or len(set(result.prior.roots)) != 4
        or any(not _digest(value) for value in result.prior.workloads + result.prior.roots)
    ):
        raise _deny()
    if result.state == 'custody_required':
        if result.completed is not None:
            raise _deny()
    elif result.state == 'qualified':
        if type(result.completed) is not CompletedTechnicalCustody or result.completed.prior != result.prior:
            raise _deny()
    else:
        raise _deny()
    return result


def _prepare_protected_setup(
    *,
    scope,
    issued_at,
    expires_at,
    deployment_root,
    excluded_keys,
    read_preflight,
    read_scope,
    qualify_custody_origin,
    read_owner_authorities,
    read_native_pin,
    read_provider_source,
    read_policy_generation,
    clock,
    read_source_catalog_fingerprint=None,
):
    """Compose existing host readback and exact intent, never enroll or sign.

    The protected supervisor supplies read_preflight by calling the canonical
    read_technical_custody_preflight for this exact scope. This is not a UI
    parameter or a generic provider-registration API.
    """
    try:

        def bind():
            if not _scope_valid(scope) or read_scope() != scope or not _window(issued_at, expires_at, clock()):
                raise _deny()

        def read():
            bind()
            result = read_preflight()
            _qualify_setup_preflight(result)
            bind()
            return result

        baseline = read()

        def current():
            result = read()
            if result != baseline:
                raise _deny()
            return result

        if baseline.completed is None:
            current()
            return NativeSetupPreparation('custody_required', None, tuple(sorted(PURPOSES))), None

        # The private continuation must use these exact canonical readbacks,
        # never a caller-supplied replacement of custody or provider ports.
        read_ports = dict(
            read_scope=read_scope,
            read_custody=lambda: current().completed,
            read_custody_origin=lambda: current().completed.origin,
            qualify_custody_origin=qualify_custody_origin,
            read_owner_authorities=read_owner_authorities,
            read_native_pin=read_native_pin,
            read_provider_source=read_provider_source,
            read_policy_generation=read_policy_generation,
            clock=clock,
        )
        if read_source_catalog_fingerprint is not None:
            read_ports['read_source_catalog_fingerprint'] = read_source_catalog_fingerprint
        intent = prepare_installation_intent(
            scope=scope,
            issued_at=issued_at,
            expires_at=expires_at,
            deployment_root=deployment_root,
            excluded_keys=excluded_keys,
            **read_ports,
        )
        current()
        if len({source.source_fingerprint for source in intent.sources}) != len(intent.sources):
            raise _deny()
        unavailable = tuple(sorted(PURPOSES - {s.purpose for s in intent.sources}))
        return NativeSetupPreparation(
            'sources_required' if unavailable else 'approval_required', intent, unavailable
        ), read_ports
    except Exception:
        raise _deny() from None


def prepare_protected_setup(
    *,
    scope,
    issued_at,
    expires_at,
    deployment_root,
    excluded_keys,
    read_preflight,
    read_scope,
    qualify_custody_origin,
    read_owner_authorities,
    read_native_pin,
    read_provider_source,
    read_policy_generation,
    clock,
    read_source_catalog_fingerprint=None,
):
    """Read-only preparation; the bound continuation is installer-private."""
    preparation, _ = _prepare_protected_setup(
        scope=scope,
        issued_at=issued_at,
        expires_at=expires_at,
        deployment_root=deployment_root,
        excluded_keys=excluded_keys,
        read_preflight=read_preflight,
        read_scope=read_scope,
        qualify_custody_origin=qualify_custody_origin,
        read_owner_authorities=read_owner_authorities,
        read_native_pin=read_native_pin,
        read_provider_source=read_provider_source,
        read_policy_generation=read_policy_generation,
        clock=clock,
        read_source_catalog_fingerprint=read_source_catalog_fingerprint,
    )
    return preparation


def _check_intent(intent, read_approval, ports):
    if type(intent) is not NativeInstallationIntent:
        raise _deny()
    current = prepare_installation_intent(
        scope=intent.scope,
        issued_at=intent.issued_at,
        expires_at=intent.expires_at,
        deployment_root=intent.deployment_root,
        excluded_keys=intent.excluded_keys,
        **ports,
    )
    if current != intent or read_approval() != intent.fingerprint:
        raise _deny()


def _common(intent):
    return {
        'scope': asdict(intent.scope),
        'issued_at': intent.issued_at.isoformat(),
        'expires_at': intent.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _installation_body(intent):
    return dict(
        _common(intent),
        schema=INSTALL_SCHEMA,
        purpose='combined_native_witness_installation',
        pins={role: _row(pin) for role, pin in intent.pins},
    )


def _registry_body(intent, installation):
    return dict(
        _common(intent),
        schema=REGISTRY_SCHEMA,
        purpose='combined_native_provider_registration',
        installation_fingerprint=installation.fingerprint,
        sources=_source_rows(intent.sources),
    )


def _read_installation(intent, wire, check, ports):
    check()
    body, _ = _envelope(wire, 16384)
    if canonical_statement(body) != canonical_statement(_installation_body(intent)):
        raise _deny()
    installation = qualify_native_witness_installation(
        wire,
        expected_fingerprint=sha256(wire).hexdigest(),
        deployment_root=intent.deployment_root,
        scope=intent.scope,
        now=ports['clock'](),
        read_native_pin=ports['read_native_pin'],
        excluded_keys=intent.excluded_keys,
    )
    check()
    return installation


def _read_package(intent, installation_wire, registry_wire, check, ports):
    # Each boundary rederives the complete approved intent against the
    # independently read custody, provider receipts, native metadata and
    # expiry. Inside this read-only computation verify both signatures and
    # topology using that exact immutable, already-qualified intent. Never
    # make a recursive native metadata call for each nested parse. There is
    # no memoization between boundaries or between package reads.
    check()
    pins = dict(intent.pins)
    sources = {source.purpose: source for source in intent.sources}
    snapshot = {**ports, 'read_native_pin': pins.get, 'read_provider_source': sources.get}

    def read_installation():
        return _read_installation(intent, installation_wire, lambda: None, snapshot)

    installation = read_installation()
    body, _ = _envelope(registry_wire, 16384)
    if canonical_statement(body) != canonical_statement(_registry_body(intent, installation)):
        raise _deny()

    def read_registration(purpose):
        source = sources.get(purpose)
        if source is None:
            return None
        return NativeProviderRegistration(
            installation.fingerprint, source.purpose, source.pin, source.source_fingerprint
        )

    def read_registry():
        return qualify_native_provider_registry(
            registry_wire,
            expected_fingerprint=sha256(registry_wire).hexdigest(),
            installation=installation,
            read_current=read_installation,
            clock=ports['clock'],
            read_source_registration=read_registration,
        )

    registry = read_registry()
    # Registry has just independently verified live sources and the actual
    # installation before and after reading them. Topology is data derived
    # from those exact signed objects; the final full intent currentness
    # check below revalidates pins, sources, policy and freshness. Repeating
    # recursive registry qualification merely multiplied native audit I/O.
    topology = _native_witness_topology_projection(
        installation,
        registry,
        policy_generation=intent.policy_generation,
    )
    check()
    return NativeInstallationPackage(intent, installation_wire, installation, registry, topology)


def compose_installation_package(intent, *, read_approval, sign_installation, sign_registry, **ports):
    """Sign only a rederived approved exact package; return no partial result.

    A protected independent owner supplies the ports. Missing/uncertain
    signing response requires reconciliation; no retry, persist or activate.
    """
    try:

        def check():
            _check_intent(intent, read_approval, ports)

        check()
        installation_wire = _sign(
            _installation_body(intent), sign_installation, intent.deployment_root, ports['clock']()
        )
        installation = _read_installation(intent, installation_wire, check, ports)
        check()
        registry_wire = _sign(
            _registry_body(intent, installation), sign_registry, intent.deployment_root, ports['clock']()
        )
        check()
        return _read_package(intent, installation_wire, registry_wire, check, ports)
    except Exception:
        raise _deny() from None


def public_package_wire(package):
    """Canonical public transport; independent exact readback is still required."""
    try:
        if type(package) is not NativeInstallationPackage:
            raise _deny()
        wire = canonical_statement(
            {
                'schema': PACKAGE_SCHEMA,
                'intent_fingerprint': package.intent.fingerprint,
                'installation': package.installation_wire.hex(),
                'registry': package.registry.wire.hex(),
            }
        )
        if len(wire) > _PACKAGE_LIMIT:
            raise _deny()
        return wire
    except Exception:
        raise _deny() from None


def qualify_public_package(wire, *, expected_fingerprint, intent, read_approval, **ports):
    """Requalify both exact signatures and independent bindings without a signer.

    The expected digest and approved intent come from the independent owner,
    not the transport itself. This does not install any declared mount.
    """
    try:
        if (
            type(wire) is not bytes
            or not 0 < len(wire) <= _PACKAGE_LIMIT
            or not _digest(expected_fingerprint)
            or sha256(wire).hexdigest() != expected_fingerprint
        ):
            raise _deny()
        payload = json.loads(wire)
        if (
            type(payload) is not dict
            or set(payload) != {'schema', 'intent_fingerprint', 'installation', 'registry'}
            or payload['schema'] != PACKAGE_SCHEMA
            or type(intent) is not NativeInstallationIntent
            or payload['intent_fingerprint'] != intent.fingerprint
            or canonical_statement(payload) != wire
            or any(
                type(payload[k]) is not str or re.fullmatch(r'(?:[a-f0-9]{2})+', payload[k]) is None
                for k in ('installation', 'registry')
            )
        ):
            raise _deny()

        def check():
            _check_intent(intent, read_approval, ports)

        return _read_package(
            intent, bytes.fromhex(payload['installation']), bytes.fromhex(payload['registry']), check, ports
        )
    except Exception:
        raise _deny() from None


def valid_native_package_read_ports(ports):
    """One exact read-only package contract, with mandatory catalog when bound."""
    if type(ports) is not dict or type(ports.get('intent')) is not NativeInstallationIntent:
        return False
    required = {
        'intent',
        'expected_fingerprint',
        'read_approval',
        'read_scope',
        'read_custody',
        'read_custody_origin',
        'qualify_custody_origin',
        'read_owner_authorities',
        'read_native_pin',
        'read_provider_source',
        'read_policy_generation',
        'clock',
    }
    generation = ports['intent'].source_catalog_fingerprint
    if generation is not None:
        if not _digest(generation) or not callable(ports.get('read_source_catalog_fingerprint')):
            return False
        required.add('read_source_catalog_fingerprint')
    return set(ports) == required
