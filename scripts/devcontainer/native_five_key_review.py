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
        **({'approval_expires_at': plan.approval_expires_at.isoformat()} if plan.approval_expires_at else {}),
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
        return {(purpose, member): read_binding(purpose, member) for purpose, member in keys if member == asset}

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
    legacy_binding=None,
    approval_expires_at=None,
):
    """Derive the public review from the current authenticated deployment and native cohort.

    This producer contains no signing, grant, key creation, or provider mutation.
    Recompute the typed authority plan on every cohort read so a topology,
    owner or deployment change cannot publish a stale or caller-built offer.
    """
    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer.portable_native_setup_display import _utc

    try:
        if approval_expires_at is not None and legacy_binding is None:
            raise _deny()
        scope_wire = asdict(scope)
        deployment = dict(offer.qualify_deployment_context(read_deployment(), scope=scope_wire, now=clock()))
        effective_expiry = min(expires_at, _utc(deployment['expires_at']))

        def current_deployment():
            observed = offer.qualify_deployment_context(read_deployment(), scope=scope_wire, now=clock())
            if observed != deployment or read_scope() != scope:
                raise _deny()
            return observed

        def read_plan():
            # Each outer plan checkpoint independently observes every physical
            # source once. The lower derivation is pure: repeated scalar reads
            # within that derivation refer only to this immutable observation.
            # No observation is reused across the initial, post-binding, or
            # final plan checkpoint (or across a signer / commit boundary).
            observed = current_deployment()
            source = read_source()
            owner = read_deployment_owner()
            assets = tuple(sorted(read_assets()))
            independent = offer.independent_owner_ref(scope_wire, observed)
            if current_deployment() != observed or read_scope() != scope:
                raise _deny()
            return authority.prepare_vmware_authority_key_plan(
                scope=scope,
                source=source,
                read_scope=lambda: scope,
                read_source=lambda: source,
                read_deployment_owner=lambda: owner,
                read_independent_owner_ref=lambda: independent,
                read_assets=lambda: assets,
                clock=clock,
                issued_at=issued_at,
                expires_at=effective_expiry,
                approval_expires_at=approval_expires_at,
            )

        intent = prepare_five_key_review(
            read_authority_plan=read_plan,
            read_assets=read_assets,
            read_binding=read_binding,
            clock=clock,
            parallel_bindings=parallel_bindings,
        )
        raw = offer.build_key_offer(intent, current_deployment(), now=clock(), legacy_binding=legacy_binding)
        if (
            read_plan() != intent.authority_plan
            or offer.build_key_offer(intent, current_deployment(), now=clock(), legacy_binding=legacy_binding) != raw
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


class _FiveKeyNativeBoundaryTransport:
    """Fixed create-only sequence. Requalify actual sources at physical writes.

    Scalar callbacks inside the lower pure plan derivations may return the last
    exact approved immutable cohort under the local claim. They cannot mutate:
    every native POST crosses this dedicated boundary independently.
    """

    def __init__(self, transport, root, plan, *, local, before_write, before_commit, after_write):
        from app.integrations.secrets_management.secrets_pki.providers.openbao import (
            native_provider_metadata_identity as metadata,
        )

        self._transport, self._root = transport, root
        self.endpoint, self.namespace = transport.endpoint, transport.namespace
        self._local = local
        self._before_write, self._before_commit, self._after_write = before_write, before_commit, after_write
        self._cluster_id = plan.scope.cluster
        self._uncertain = False
        key_payload = dict(
            type='ed25519', exportable=False, allow_plaintext_backup=False, derived=False, auto_rotate_period=0
        )
        contracts = [metadata.provider_metadata_contract(plan.scope.project, purpose) for purpose in sorted(PURPOSES)]
        mounts = {row[2] for row in contracts}
        if len(mounts) != 1:
            raise _deny()
        provider_mount = next(iter(mounts))
        if provider_mount == plan.mount:
            raise _deny()
        self._writes = (
            ('/v1/sys/mounts/' + plan.mount, {'type': 'transit'}),
            (f'/v1/{plan.mount}/keys/{authority.KEY}', key_payload),
            ('/v1/sys/mounts/' + provider_mount, {'type': 'transit'}),
            *((f'/v1/{mount}/keys/{key}', key_payload) for _, _, mount, key in contracts),
        )
        if len({path for path, _ in self._writes}) != 7:
            raise _deny()
        self._reads = {
            '/v1/sys/health',
            '/v1/sys/audit',
            '/v1/sys/mounts',
            '/v1/auth/token/lookup-self',
            *(path for path, _ in self._writes if '/keys/' in path),
        }
        self._index = 0

    def _request(self, path, token=None, method='GET', payload=None):
        self._local()
        if self._uncertain or self.endpoint != self._transport.endpoint or self.namespace != self._transport.namespace:
            raise _deny()
        if method == 'GET':
            if (
                path not in self._reads
                or payload is not None
                or (token is not None if path == '/v1/sys/health' else token != self._root)
            ):
                raise _deny()
            result = self._transport._request(path, token=token, method=method, payload=payload)
            self._local()
            return result
        if (
            method != 'POST'
            or token != self._root
            or self._index >= len(self._writes)
            or (path, payload) != self._writes[self._index]
        ):
            raise _deny()
        # No cached source/actor approval crosses a physical mutation.
        from scripts.devcontainer import native_provider_key_bootstrap as provider

        self._before_write()
        # The full independent cohort read can take time. Re-read the exact
        # active native cluster/audit/root and fresh create-only absence after
        # that read, immediately before the physical mutation.
        provider._require_current_cluster(self, cluster_id=self._cluster_id)
        provider.require_native_audit(self, self._root)
        identity = provider.bootstrap._data(self, self._root, '/v1/auth/token/lookup-self')
        if type(identity) is not dict or identity.get('policies') != ['root']:
            raise _deny()
        mounts = provider.bootstrap._read_metadata(self, self._root, '/v1/sys/mounts')
        if path.startswith('/v1/sys/mounts/'):
            if mounts.get(path.rsplit('/', 1)[1] + '/') is not None:
                raise _deny()
        else:
            mount = mounts.get(path.split('/')[2] + '/')
            if type(mount) is not dict or mount.get('type') != 'transit':
                raise _deny()
            if provider.bootstrap._data(self, self._root, path) is not None:
                raise _deny()
        # Native readbacks may themselves take time. The committed actor
        # decisions and current permit must still match after those reads.
        self._before_commit()
        self._local()
        self._index += 1  # A partial/uncertain physical mutation is never replayed.
        self._uncertain = True
        result = self._transport._request(path, token=token, method=method, payload=payload)
        if result[0] not in (200, 204):
            raise _deny()
        self._after_write()
        self._uncertain = False
        return result

    def complete(self):
        self._local()
        if self._uncertain or self._index != len(self._writes):
            raise _deny()


def _current_review_pair(ref, raw, *, read_current_review, read_current_offer, read_dual_approval):
    """Prefer the fixed atomic App offer+approval read, never fall back on refusal."""
    result = (
        read_current_review(ref) if read_current_review is not None else (read_current_offer(), read_dual_approval(ref))
    )
    if type(result) is not tuple or len(result) != 2 or result[0] != raw or type(result[1]) is not dict:
        raise _deny()
    return result[1]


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
    read_current_review=None,
    protected_lifecycle=None,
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
        if protected_lifecycle is None:
            state = host_job._require_host_context(scope, checkout)

            def local_host():
                host_job._locks(state)

            def current_host():
                local_host()
                if host_job._require_host_context(scope, checkout) != state:
                    raise _deny()
        else:
            # The native root-holding process never has the host Docker
            # socket. Accept only the signed exact private lifecycle, not
            # an arbitrary replacement callback or a detached token.
            from scripts.devcontainer.native_five_key_dispatch_native import ProtectedNativeLifecycle

            if type(protected_lifecycle) is not ProtectedNativeLifecycle or checkout is not None:
                raise _deny()
            client = protected_lifecycle._client
            if (
                getattr(read_current_review, '__self__', None) is not client
                or getattr(read_approval_wire, '__self__', None) is not client
                or getattr(sign_owner_phase, '__self__', None) is not client
            ):
                raise _deny()
            state = protected_lifecycle.require_exact(intent=intent, scope=scope, offer_wire=offer_wire)

            def local_host():
                if protected_lifecycle.local() != state:
                    raise _deny()

            def current_host():
                if protected_lifecycle.current() != state:
                    raise _deny()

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

        def review():
            return _current_review_pair(
                offer_ref,
                offer_wire,
                read_current_review=read_current_review,
                read_current_offer=read_current_offer,
                read_dual_approval=read_dual_approval,
            )

        approval = review()
        offer.qualify_operation_window(public, approval, now=clock())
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

        def current(*, deep):
            require_native_lifecycle()
            offer.qualify_operation_window(public, approval, now=clock())
            current_host()
            pin = read_owner_pin()
            wire = read_approval_wire()
            body, sig = _envelope(wire, 4096)
            if (
                pin != p.deployment_owner
                or body != expected
                or not _valid_signature(body, sig, pin, clock())
                or read_independent_owner_ref() != p.independent_owner_ref
                or review() != approval
                or read_owner_pin() != pin
                or read_approval_wire() != wire
                or read_independent_owner_ref() != p.independent_owner_ref
                or not p.issued_at <= clock() < p.expires_at
            ):
                raise _deny()
            if deep and read_current_intent() != intent:
                raise _deny()
            if (
                review() != approval
                or read_owner_pin() != pin
                or read_approval_wire() != wire
                or read_independent_owner_ref() != p.independent_owner_ref
            ):
                raise _deny()
            local_host()
            offer.parse_key_offer(offer_wire, now=clock())
            if not p.issued_at <= clock() < p.expires_at:
                raise _deny()

        current(deep=False)
        fd = host_signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        claim_name = 'native-five-key-' + sha256(canonical(asdict(p.scope))).hexdigest() + '.pending'
        result_name = claim_name.removesuffix('.pending') + '.json'
        claim = canonical(dict(schema=SCHEMA, scope=asdict(p.scope), intent_fingerprint=intent.fingerprint))

        def bound_local():
            local_host()
            if (
                host_signer._pin(fd) != p.deployment_owner
                or journal._optional(fd, claim_name) != claim
                or not p.issued_at <= clock() < p.expires_at
            ):
                raise _deny()

        def bound(*, deep):
            bound_local()
            current(deep=deep)
            bound_local()

        if journal._optional(fd, claim_name) is not None or journal._optional(fd, result_name) is not None:
            raise _deny()
        current(deep=True)
        if host_signer._pin(fd) != p.deployment_owner:
            raise _deny()
        journal._create(fd, claim_name, claim)
        bound(deep=False)
        native = _FiveKeyNativeBoundaryTransport(
            transport,
            root,
            p,
            local=bound_local,
            before_write=lambda: bound(deep=True),
            before_commit=lambda: bound(deep=False),
            after_write=lambda: bound(deep=False),
        )

        def sign_phase(payload):
            bound(deep=False)
            signature = sign_owner_phase(canonical(payload))
            if not _valid_signature(payload, signature, p.deployment_owner, clock()):
                raise _deny()
            bound(deep=False)
            return canonical(dict(payload=payload, signature=signature.hex()))

        authority_wire = sign_phase(authority.authority_key_approval_payload(p))
        selected = authority.provision_approved_vmware_authority_key(
            transport=native,
            root=root,
            plan=p,
            read_current_plan=lambda: (bound_local(), p)[1],
            read_owner_pin=lambda: (bound_local(), p.deployment_owner)[1],
            read_approval_wire=lambda: (bound_local(), authority_wire)[1],
            read_independent_owner_ref=lambda: (bound_local(), p.independent_owner_ref)[1],
            clock=clock,
        )
        rows = {(purpose, asset): b for purpose, asset, b in intent.bindings}

        def read_binding(purpose, asset):
            bound_local()
            return rows[purpose, asset]

        def provider_plan():
            bound_local()
            return provider.prepare_provider_key_batch(
                scope=p.scope,
                assets=intent.assets,
                read_scope=lambda: (bound_local(), p.scope)[1],
                read_assets=lambda: (bound_local(), intent.assets)[1],
                read_owner_key=lambda: (bound_local(), p.deployment_owner)[1],
                read_binding=read_binding,
                read_network_authority=lambda: (bound_local(), selected)[1],
                issued_at=p.issued_at,
                expires_at=p.expires_at,
                approval_expires_at=p.approval_expires_at,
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
            transport=native,
            root=root,
            plan=q,
            read_current_plan=provider_plan,
            read_owner_pin=lambda: (bound_local(), p.deployment_owner)[1],
            read_approval_wire=lambda: (bound_local(), provider_wire)[1],
            clock=clock,
        )
        native.complete()
        bound(deep=True)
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
        bound(deep=False)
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
    read_current_review=None,
):
    """Protected owner signs only a current, committed two-actor key review."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from scripts.devcontainer import native_five_key_offer as offer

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

        def review():
            return _current_review_pair(
                ref,
                offer_wire,
                read_current_review=read_current_review,
                read_current_offer=read_current_offer,
                read_dual_approval=read_dual_approval,
            )

        first = review()

        def current():
            offer.qualify_operation_window(data, first, now=clock())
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
                or review() != first
                or read_current_intent() != intent
                or not plan.issued_at <= clock() < plan.expires_at
            ):
                raise _deny()
            # The independently derived full intent just completed. Check
            # the exact current committed pair and pin again, rather than
            # perform the same complete cohort read twice at this boundary.
            if review() != first or read_owner_pin() != plan.deployment_owner:
                raise _deny()
            offer.parse_key_offer(offer_wire, now=clock())
            if not plan.issued_at <= clock() < plan.expires_at:
                raise _deny()

        current()
        signature = sign_owner(canonical(expected))
        # Public host signer runs outside Flask/App. The exact typed plan
        # fixes canonical bytes and the UTC validity, and the existing
        # public owner pin verifies this precise signature.
        if type(signature) is not bytes or len(signature) != 64 or not plan.issued_at <= clock() < plan.expires_at:
            raise _deny()
        Ed25519PublicKey.from_public_bytes(plan.deployment_owner).verify(signature, canonical(expected))
        current()
        return canonical(dict(payload=expected, signature=signature.hex()))
    except Exception:
        raise _deny() from None
