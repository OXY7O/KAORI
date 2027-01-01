"""Exact five-key pre-enrollment review and protected one-shot native cycle.

The authenticated installer derives the source plan, including the independent
network owner selection. The user reviews one authority and four provider keys.
Approval is not registration, signing access, host access or execution.
The protected native root lifecycle must be separately available; no root
credential or native admin execution can be requested through this module's
public presentation. Partial claims remain held, not automatically retried.
"""

from __future__ import annotations

import fcntl
from dataclasses import asdict, dataclass
from hashlib import sha256

from scripts.devcontainer import managed_issuer_host_controller as host_signer
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer import native_vmware_authority_key as authority
from scripts.devcontainer.combined_linux_native_sources import PURPOSES, qualify_binding_shape
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_public_review_primitives import source_manifest_fingerprint

SCHEMA = 'kaori.automation.native_five_key_intent.v1'
APPROVAL_SCHEMA = 'kaori.automation.native_five_key_approval.v1'
KEYS = ('network_authority', *sorted(PURPOSES))


def _deny():
    return ValueError('Protected five-key approval unavailable or uncertain; preserve attempt')


@dataclass(frozen=True, slots=True, repr=False)
class FiveKeyIntent:
    authority_plan: authority.VMwareAuthorityKeyPlan
    assets: tuple[str, ...]
    bindings: tuple[tuple[str, str, object], ...]
    source_fingerprints: tuple[tuple[str, str], ...]
    fingerprint: str

    def presentation(self):
        return dict(
            state='approval_required',
            key_count=5,
            authority_count=1,
            provider_count=4,
            network_forwarding='unknown',
            provider_registration_authorized=False,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )


def _body(plan, assets, bindings, fingerprints):
    # The future authority pin is intentionally unknown until native readback.
    # Bind the complete source cohort independently of that new public key.
    return dict(
        schema=SCHEMA,
        authority_plan_fingerprint=plan.fingerprint,
        scope=asdict(plan.scope),
        independent_owner_ref=plan.independent_owner_ref,
        network_source_fingerprint=plan.source.source_fingerprint,
        assets=list(assets),
        bindings=[dict(purpose=p, asset=a, binding=asdict(b)) for p, a, b in bindings],
        source_fingerprints=dict(fingerprints),
        keys=list(KEYS),
        issued_at=plan.issued_at.isoformat(),
        expires_at=plan.expires_at.isoformat(),
        provider_registration_authorized=False,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )


def _fingerprint(plan, assets, bindings, fingerprints):
    authority.authority_key_approval_payload(plan)
    return sha256(canonical(_body(plan, assets, bindings, fingerprints))).hexdigest()


def _binding_pass(assets, read_binding, *, parallel):
    """Read the same exact cohort once, independently of any previous pass.

    The managed host may opt in only for bounded independent read ports.
    Each machine is read serially, with at most four machines in flight.
    No authority, scope, clock, workspace frame or signer runs in a thread.
    """
    keys = tuple(
        (purpose, asset)
        for purpose in sorted(PURPOSES)
        for asset in (('reference',) if purpose == 'independent_clock_reference' else assets)
    )
    if type(parallel) is not bool:
        raise _deny()
    if not parallel:
        return {(purpose, asset): read_binding(purpose, asset) for purpose, asset in keys}
    from concurrent.futures import ThreadPoolExecutor

    def read_machine(asset):
        return {
            (purpose, member): read_binding(purpose, member)
            for purpose, member in keys
            if member == asset
        }

    with ThreadPoolExecutor(max_workers=4) as executor:
        groups = tuple(executor.map(read_machine, (*assets, 'reference')))
    rows = {key: value for group in groups for key, value in group.items()}
    if set(rows) != set(keys):
        raise _deny()
    return rows


def prepare_five_key_review(*, read_authority_plan, read_assets, read_binding, clock, parallel_bindings=False):
    try:
        plan = read_authority_plan()
        authority.authority_key_approval_payload(plan)
        assets = tuple(sorted(read_assets()))
        if (
            len(assets) != 3
            or len(set(assets)) != 3
            or assets != tuple(sorted(m.asset_id for m in plan.source.members))
            or not plan.issued_at <= clock() < plan.expires_at
        ):
            raise _deny()
        bindings, fingerprints = [], {}
        observed = _binding_pass(assets, read_binding, parallel=parallel_bindings)
        for purpose in sorted(PURPOSES):
            selected = ('reference',) if purpose == 'independent_clock_reference' else assets
            rows = {asset: observed[purpose, asset] for asset in selected}
            for asset, b in rows.items():
                qualify_binding_shape(b, purpose)
                if b.asset_id != asset:
                    raise _deny()
                bindings.append((purpose, asset, b))
            fingerprints[purpose] = source_manifest_fingerprint(purpose, assets, rows.__getitem__)
        frozen = tuple(bindings)
        by = {(p, a): b for p, a, b in frozen}
        machines = {a: by['dns_resolution', a].machine_fingerprint for a in assets}
        if (
            len(set(machines.values())) != 3
            or any(
                by[p, a].machine_fingerprint != machines[a]
                for p in ('network_path_policy', 'privileged_identity')
                for a in assets
            )
            or by['independent_clock_reference', 'reference'].machine_fingerprint in machines.values()
            or len(set(fingerprints.values())) != 4
            or _binding_pass(assets, read_binding, parallel=parallel_bindings) != by
            or read_authority_plan() != plan
            or tuple(sorted(read_assets())) != assets
            or not plan.issued_at <= clock() < plan.expires_at
        ):
            raise _deny()
        refs = tuple(sorted(fingerprints.items()))
        return FiveKeyIntent(plan, assets, frozen, refs, _fingerprint(plan, assets, frozen, refs))
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class PreparedFiveKeyOffer:
    intent: FiveKeyIntent
    offer_wire: bytes


def prepare_current_five_key_offer(
    *,
    scope,
    read_scope,
    read_source,
    read_deployment,
    read_deployment_owner,
    read_assets,
    read_binding,
    clock,
    issued_at,
    expires_at,
    parallel_bindings=False,
):
    """Derive the public review from the current authenticated deployment and native cohort.

    This producer contains no signing, grant, key creation, or provider mutation.
    Recompute the typed authority plan on every cohort read so a topology,
    owner or deployment change cannot publish a stale or caller-built offer.
    """
    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer.portable_native_setup_display import _utc

    try:
        scope_wire = asdict(scope)
        deployment = dict(offer.qualify_deployment_context(read_deployment(), scope=scope_wire, now=clock()))
        effective_expiry = min(expires_at, _utc(deployment['expires_at']))

        def current_deployment():
            observed = offer.qualify_deployment_context(read_deployment(), scope=scope_wire, now=clock())
            if observed != deployment or read_scope() != scope:
                raise _deny()
            return observed

        def independent_owner():
            return offer.independent_owner_ref(scope_wire, current_deployment())

        def read_plan():
            current_deployment()
            return authority.prepare_vmware_authority_key_plan(
                scope=scope,
                source=read_source(),
                read_scope=read_scope,
                read_source=read_source,
                read_deployment_owner=read_deployment_owner,
                read_independent_owner_ref=independent_owner,
                read_assets=read_assets,
                clock=clock,
                issued_at=issued_at,
                expires_at=effective_expiry,
            )

        intent = prepare_five_key_review(
            read_authority_plan=read_plan, read_assets=read_assets, read_binding=read_binding,
            clock=clock, parallel_bindings=parallel_bindings,
        )
        raw = offer.build_key_offer(intent, current_deployment(), now=clock())
        if (
            read_plan() != intent.authority_plan
            or offer.build_key_offer(intent, current_deployment(), now=clock()) != raw
        ):
            raise _deny()
        return PreparedFiveKeyOffer(intent, raw)
    except Exception:
        raise _deny() from None


def public_intent_wire(intent):
    five_key_approval_payload(intent)
    return canonical(_body(intent.authority_plan, intent.assets, intent.bindings, intent.source_fingerprints))


def five_key_approval_payload(intent):
    if type(intent) is not FiveKeyIntent or intent.fingerprint != _fingerprint(
        intent.authority_plan, intent.assets, intent.bindings, intent.source_fingerprints
    ):
        raise _deny()
    p = intent.authority_plan
    return dict(
        schema=APPROVAL_SCHEMA,
        operation='create_exact_five_native_keys',
        scope=asdict(p.scope),
        intent_fingerprint=intent.fingerprint,
        independent_owner_ref=p.independent_owner_ref,
        deployment_owner=p.deployment_owner.hex(),
        keys=list(KEYS),
        issued_at=p.issued_at.isoformat(),
        expires_at=p.expires_at.isoformat(),
        key_creation_authorized=True,
        provider_registration_authorized=False,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )


def execute_approved_five_key_batch(
    *,
    intent,
    directory,
    checkout,
    offer_wire,
    read_current_offer,
    read_dual_approval,
    transport,
    root,
    read_current_intent,
    read_approval_wire,
    read_owner_pin,
    read_independent_owner_ref,
    require_native_lifecycle,
    sign_owner_phase,
    clock,
):
    """Restricted protected native consumer. Requires actual root and installer lock.

    Only exact native key operations are invoked. The phase permits are created
    from the verified batch and cannot be reused for arbitrary admin/signing.
    The durable scope claim is created before the first native write. Any
    interrupted attempt remains held, including mount-created partial states.
    """
    from scripts.devcontainer import native_provider_key_bootstrap as provider
    from scripts.devcontainer.combined_native_witness_producer import _envelope, _valid_signature

    fd = None
    try:
        expected = five_key_approval_payload(intent)
        p = intent.authority_plan
        from scripts.devcontainer import combined_native_setup_host_job as host_job
        from scripts.devcontainer import native_five_key_offer as offer

        scope = asdict(p.scope)
        state = host_job._require_host_context(scope, checkout)
        public = offer.parse_key_offer(offer_wire, now=clock())
        offer_ref = sha256(offer_wire).hexdigest()
        if (
            not callable(require_native_lifecycle)
            or public['scope'] != scope
            or public['intent_fingerprint'] != intent.fingerprint
            or public['independent_owner_ref'] != p.independent_owner_ref
            or public['network_source_fingerprint'] != p.source.source_fingerprint
        ):
            raise _deny()
        approval = read_dual_approval(offer_ref)
        if (
            type(approval) is not dict
            or approval.get('scope') != scope
            or approval.get('offer_fingerprint') != offer_ref
            or approval.get('intent_fingerprint') != intent.fingerprint
            or approval.get('independent_owner_ref') != p.independent_owner_ref
            or not all(offer._hex(approval.get(k)) for k in ('owner_decision', 'checker_decision'))
            or approval['owner_decision'] == approval['checker_decision']
            or any(approval.get(k) is not False for k in offer.FLAGS)
        ):
            raise _deny()

        def current():
            require_native_lifecycle()
            host_job._locks(state)
            if host_job._require_host_context(scope, checkout) != state:
                raise _deny()
            pin = read_owner_pin()
            wire = read_approval_wire()
            body, sig = _envelope(wire, 4096)
            if (
                pin != p.deployment_owner
                or body != expected
                or not _valid_signature(body, sig, pin, clock())
                or read_independent_owner_ref() != p.independent_owner_ref
                or read_current_intent() != intent
                or read_current_offer() != offer_wire
                or read_dual_approval(offer_ref) != approval
                or read_owner_pin() != pin
                or read_approval_wire() != wire
                or read_independent_owner_ref() != p.independent_owner_ref
                or not p.issued_at <= clock() < p.expires_at
            ):
                raise _deny()
            if read_current_offer() != offer_wire or read_current_intent() != intent:
                raise _deny()
            host_job._locks(state)
            offer.parse_key_offer(offer_wire, now=clock())
            if not p.issued_at <= clock() < p.expires_at:
                raise _deny()

        current()
        fd = host_signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        claim_name = 'native-five-key-' + sha256(canonical(asdict(p.scope))).hexdigest() + '.pending'
        result_name = claim_name.removesuffix('.pending') + '.json'
        claim = canonical(dict(schema=SCHEMA, scope=asdict(p.scope), intent_fingerprint=intent.fingerprint))

        def bound():
            current()
            if host_signer._pin(fd) != p.deployment_owner or journal._optional(fd, claim_name) != claim:
                raise _deny()

        if journal._optional(fd, claim_name) is not None or journal._optional(fd, result_name) is not None:
            raise _deny()
        current()
        if host_signer._pin(fd) != p.deployment_owner:
            raise _deny()
        journal._create(fd, claim_name, claim)
        bound()

        def sign_phase(payload):
            bound()
            signature = sign_owner_phase(canonical(payload))
            if not _valid_signature(payload, signature, p.deployment_owner, clock()):
                raise _deny()
            bound()
            return canonical(dict(payload=payload, signature=signature.hex()))

        authority_wire = sign_phase(authority.authority_key_approval_payload(p))
        selected = authority.provision_approved_vmware_authority_key(
            transport=transport,
            root=root,
            plan=p,
            read_current_plan=lambda: (bound(), p)[1],
            read_owner_pin=read_owner_pin,
            read_approval_wire=lambda: (bound(), authority_wire)[1],
            read_independent_owner_ref=read_independent_owner_ref,
            clock=clock,
        )
        rows = {(purpose, asset): b for purpose, asset, b in intent.bindings}

        def read_binding(purpose, asset):
            bound()
            return rows[purpose, asset]

        def provider_plan():
            bound()
            return provider.prepare_provider_key_batch(
                scope=p.scope,
                assets=intent.assets,
                read_scope=lambda: (bound(), p.scope)[1],
                read_assets=lambda: (bound(), intent.assets)[1],
                read_owner_key=read_owner_pin,
                read_binding=read_binding,
                read_network_authority=lambda: (bound(), selected)[1],
                issued_at=p.issued_at,
                expires_at=p.expires_at,
                clock=clock,
            )

        q = provider_plan()
        refs = dict(intent.source_fingerprints)
        refs['network_path_policy'] = source_manifest_fingerprint(
            'network_path_policy',
            intent.assets,
            lambda a: read_binding('network_path_policy', a),
            network_authority=selected,
        )
        if dict(q.source_fingerprints) != refs:
            raise _deny()
        provider_wire = sign_phase(provider.provider_key_approval_payload(q))
        keys = provider.provision_approved_provider_key_batch(
            transport=transport,
            root=root,
            plan=q,
            read_current_plan=provider_plan,
            read_owner_pin=read_owner_pin,
            read_approval_wire=lambda: (bound(), provider_wire)[1],
            clock=clock,
        )
        bound()
        result = canonical(
            dict(
                schema='kaori.automation.native_five_key_result.v1',
                intent_fingerprint=intent.fingerprint,
                authority=selected.public_payload(),
                provider_keys=keys,
                provider_registration_authorized=False,
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )
        )
        journal._create(fd, result_name, result)
        bound()
        if journal._optional(fd, result_name) != result:
            raise _deny()
        return result
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            import os

            os.close(fd)


def sign_current_five_key_approval(
    intent,
    *,
    offer_wire,
    read_current_intent,
    read_current_offer,
    read_dual_approval,
    read_owner_pin,
    sign_owner,
    clock,
):
    """Protected owner signs only a current, committed two-actor key review."""
    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer.combined_native_witness_producer import _valid_signature

    try:
        expected = five_key_approval_payload(intent)
        plan = intent.authority_plan
        data = offer.parse_key_offer(offer_wire, now=clock())
        ref = sha256(offer_wire).hexdigest()
        if (
            data['intent_fingerprint'] != intent.fingerprint
            or data['scope'] != asdict(plan.scope)
            or data['independent_owner_ref'] != plan.independent_owner_ref
            or data['network_source_fingerprint'] != plan.source.source_fingerprint
        ):
            raise _deny()
        first = read_dual_approval(ref)

        def current():
            if (
                type(first) is not dict
                or first.get('offer_fingerprint') != ref
                or first.get('intent_fingerprint') != intent.fingerprint
                or first.get('scope') != data['scope']
                or first.get('independent_owner_ref') != plan.independent_owner_ref
                or not all(offer._hex(first.get(k)) for k in ('owner_decision', 'checker_decision'))
                or first['owner_decision'] == first['checker_decision']
                or any(first.get(k) is not False for k in offer.FLAGS)
                or read_owner_pin() != plan.deployment_owner
                or read_current_offer() != offer_wire
                or read_current_intent() != intent
                or read_dual_approval(ref) != first
                or not plan.issued_at <= clock() < plan.expires_at
            ):
                raise _deny()
            if read_current_offer() != offer_wire or read_current_intent() != intent:
                raise _deny()
            offer.parse_key_offer(offer_wire, now=clock())
            if not plan.issued_at <= clock() < plan.expires_at:
                raise _deny()

        current()
        signature = sign_owner(canonical(expected))
        if not _valid_signature(expected, signature, plan.deployment_owner, clock()):
            raise _deny()
        current()
        return canonical(dict(payload=expected, signature=signature.hex()))
    except Exception:
        raise _deny() from None
