"""Protected installer preparation; source-only, no registered entry point.

Bind the canonical portable host custody readback to the deployment-owner
source inventory and native pin read ports. Only the separately approved
package-composition entry point can invoke the existing two signing ports.
Never enroll, recover, publish, apply Compose, capture providers or activate
workers. No live signing or registered installer route is supplied here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields, replace

from app.infrastructure_automation.remote_combined_setup_status import PURPOSE_LABELS
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_package import (
    NativeInstallationIntent,
    NativeProviderSource,
    NativeSetupPreparation,
    _prepare_protected_setup,
    _qualify_setup_preflight,
    _window,
    compose_installation_package,
    qualify_completed_custody,
    qualify_public_package,
)
from scripts.devcontainer.combined_native_source_identity import (
    bind_native_provider_source_reader,
    bind_native_source_expectation_catalog,
)
from scripts.devcontainer.combined_native_witness_producer import _pin_valid, _scope_valid
from scripts.devcontainer.portable_docker import PARENT, source_path
from scripts.devcontainer.portable_technical_witness_install import (
    read_technical_custody_preflight,
    recheck_qualified_technical_custody,
)


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedNativeSetupPorts:
    """Installed owner read ports, not selectable from UI or public CLI.

    read_checkout is the independently verified portable operator daemon
    bind, not a user-supplied mount selector. The owner/source/pin ports must
    implement the existing authenticated native readback contracts.
    """

    read_scope: Callable
    read_checkout: Callable
    qualify_custody_origin: Callable
    read_owner_authorities: Callable
    read_native_pin: Callable
    read_source_expectation: Callable
    read_policy_generation: Callable
    clock: Callable
    read_source_catalog_fingerprint: Callable | None = None


def _deny():
    return AutomationPilotDenied('Protected native setup preparation unavailable or unqualified')


def bind_catalog_native_setup_ports(*, scope, ports, read_catalog, read_catalog_fingerprint):
    """Bind the installer to one independently selected signed generation.

    The host installer supplies protected catalog and independently approved
    digest readbacks. A generic caller expectation cannot replace this reader.
    Bind lazily after qualified custody, then refuse any cross-purpose or
    review/approval generation drift rather than mix valid generations.
    """
    if (
        not _scope_valid(scope)
        or type(ports) is not ProtectedNativeSetupPorts
        or not callable(read_catalog)
        or not callable(read_catalog_fingerprint)
    ):
        raise _deny()
    pinned = None

    def read_current():
        if ports.read_scope() != scope:
            raise _deny()
        owner = ports.read_owner_authorities()
        digest = read_catalog_fingerprint()
        wire = read_catalog()
        if ports.read_scope() != scope:
            raise _deny()
        return owner, digest, wire

    def current():
        if pinned is None or read_current() != pinned:
            raise _deny()
        return pinned

    def read(purpose):
        nonlocal pinned
        try:
            if pinned is None:
                pinned = read_current()
            owner, _, _ = current()
            if type(owner) is not tuple or len(owner) != 2:
                raise _deny()
            root, excluded = owner

            def scope_read():
                current()
                return scope

            catalog = bind_native_source_expectation_catalog(
                scope=scope,
                read_scope=scope_read,
                read_owner_key=lambda: current()[0][0],
                read_catalog=lambda: current()[2],
                read_expected_fingerprint=lambda: current()[1],
                clock=ports.clock,
                excluded_keys=excluded,
            )
            value = catalog(purpose)
            current()
            if value.catalog_fingerprint != pinned[1]:
                raise _deny()
            return value
        except Exception:
            raise _deny() from None

    def generation():
        return read(sorted(PURPOSES)[0]).catalog_fingerprint

    return replace(ports, read_source_expectation=read, read_source_catalog_fingerprint=generation)


def _prepare_native_setup_from_host(*, scope, issued_at, expires_at, ports):
    """Read-only exact prequalification using canonical scope and custody.

    Missing custody does not ask for a provider, native owner or DNS policy.
    A qualified intent is only a review candidate; no authority is granted.
    """
    try:
        if (
            not _scope_valid(scope)
            or type(ports) is not ProtectedNativeSetupPorts
            or any(
                not callable(getattr(ports, field.name))
                for field in fields(ports)
                if field.name != 'read_source_catalog_fingerprint'
            )
            or (
                ports.read_source_catalog_fingerprint is not None
                and not callable(ports.read_source_catalog_fingerprint)
            )
            or ports.read_scope() != scope
            or not _window(issued_at, expires_at, ports.clock())
        ):
            raise _deny()
        checkout = ports.read_checkout()
        if type(checkout) is not str:
            raise _deny()
        source_path(checkout, 'app')
        source_path(checkout, 'scripts')

        def bind():
            if (
                ports.read_scope() != scope
                or ports.read_checkout() != checkout
                or not _window(issued_at, expires_at, ports.clock())
            ):
                raise _deny()
            return scope

        def native_preflight():
            bind()
            result = read_technical_custody_preflight(
                scope.project, scope.cluster, scope.source, scope.image, checkout, PARENT / scope.project
            )
            _qualify_setup_preflight(result)
            bind()
            return result

        baseline = native_preflight()
        first = True

        def read_preflight():
            nonlocal first
            if first:
                # The baseline was just obtained from the protected supervisor.
                # The canonical composition re-reads independently before return.
                first = False
                bind()
                return baseline
            # Within this phase the actual six-purpose reader has already
            # qualified the baseline. Every package derivation separately
            # checks current native pins; recheck the exact immutable public
            # custody rather than launch six Docker readers for each callback.
            bind()
            result = recheck_qualified_technical_custody(
                scope.project, scope.cluster, scope.source, scope.image, checkout, PARENT / scope.project, baseline
            )
            _qualify_setup_preflight(result)
            bind()
            return result

        def blocked_source(_purpose):
            raise _deny()

        # No invented owner or provider pin for missing technical custody.
        owner_root, excluded = None, ()
        read_provider_source = blocked_source
        if baseline.completed is not None:

            def read_owner():
                bind()
                owner = ports.read_owner_authorities()
                if (
                    type(owner) is not tuple
                    or len(owner) != 2
                    or type(owner[0]) is not bytes
                    or len(owner[0]) != 32
                    or type(owner[1]) is not tuple
                    or any(type(key) is not bytes or len(key) != 32 for key in owner[1])
                    or len(set(owner[1])) != len(owner[1])
                    or owner[0] in owner[1]
                ):
                    raise _deny()
                bind()
                return owner[0], tuple(sorted(owner[1]))

            owner_root, excluded = read_owner()
            custody = qualify_completed_custody(scope, baseline.completed, qualify_origin=ports.qualify_custody_origin)
            if not set(custody.prior_roots) <= set(excluded):
                raise _deny()

            def current_owner():
                if read_owner() != (owner_root, excluded):
                    raise _deny()
                return owner_root, excluded

            def read_expectation(purpose):
                current_owner()
                result = ports.read_source_expectation(purpose)
                current_owner()
                return result

            read_provider_source = bind_native_provider_source_reader(
                scope=scope,
                read_scope=bind,
                read_expectation=read_expectation,
                read_native_pin=ports.read_native_pin,
                clock=ports.clock,
                excluded_keys=(owner_root, *excluded, *(pin.public_key for _, pin in custody.pins)),
            )
        else:

            def current_owner():
                raise _deny()

        result = _prepare_protected_setup(
            scope=scope,
            issued_at=issued_at,
            expires_at=expires_at,
            deployment_root=owner_root,
            excluded_keys=excluded,
            read_preflight=read_preflight,
            read_scope=bind,
            qualify_custody_origin=ports.qualify_custody_origin,
            read_owner_authorities=current_owner,
            read_native_pin=ports.read_native_pin,
            read_provider_source=read_provider_source,
            read_policy_generation=ports.read_policy_generation,
            clock=ports.clock,
            read_source_catalog_fingerprint=ports.read_source_catalog_fingerprint,
        )
        bind()
        return result
    except Exception:
        raise _deny() from None


def prepare_native_setup_from_host(*, scope, issued_at, expires_at, ports):
    """Read-only review; never expose private bound continuation ports."""
    preparation, _ = _prepare_native_setup_from_host(
        scope=scope, issued_at=issued_at, expires_at=expires_at, ports=ports
    )
    return preparation


@dataclass(frozen=True, slots=True, repr=False)
class NativeSetupReview:
    """Protected owner handoff with separate, redacted installer presentation.

    No field from this uninstalled review is written to the application's
    installed-status mount. The approval fingerprint stays private to the
    existing independent deployment-owner approval port.
    """

    preparation: NativeSetupPreparation | None

    @property
    def approval_fingerprint(self):
        self.presentation()
        if self.preparation is None or self.preparation.intent is None:
            return None
        return self.preparation.intent.fingerprint

    def presentation(self):
        flags = {
            'installation_recorded': False,
            'execution_authorized': False,
            'mutation_authorized': False,
            'full_preflight_verified': False,
        }
        if self.preparation is None:
            return dict(
                state='unqualified',
                label='Setup Needs Review',
                tone='attention',
                message='The current installer inputs could not be verified.',
                qualified_custody_count=None,
                qualified_source_count=None,
                remaining=(),
                **flags,
            )
        prep = self.preparation
        if (
            type(prep) is not NativeSetupPreparation
            or prep.execution_authorized is not False
            or prep.mutation_authorized is not False
            or type(prep.unavailable) is not tuple
            or tuple(sorted(set(prep.unavailable))) != prep.unavailable
            or not set(prep.unavailable) <= PURPOSES
        ):
            raise _deny()
        if prep.state == 'custody_required':
            if prep.intent is not None or set(prep.unavailable) != PURPOSES:
                raise _deny()
            return dict(
                state=prep.state,
                label='Custody Setup Required',
                tone='attention',
                message='Prepare the protected technical identities before checking independent sources.',
                qualified_custody_count=0,
                qualified_source_count=None,
                remaining=(),
                **flags,
            )
        intent = prep.intent
        if (
            type(intent) is not NativeInstallationIntent
            or not _scope_valid(intent.scope)
            or not _digest(intent.fingerprint)
            or (intent.source_catalog_fingerprint is not None and not _digest(intent.source_catalog_fingerprint))
            or type(intent.sources) is not tuple
            or any(
                type(source) is not NativeProviderSource
                or source.purpose not in PURPOSES
                or not _pin_valid(source.pin)
                or not _digest(source.source_fingerprint)
                for source in intent.sources
            )
            or len({source.purpose for source in intent.sources}) != len(intent.sources)
            or len({source.source_fingerprint for source in intent.sources}) != len(intent.sources)
            or {source.purpose for source in intent.sources} != PURPOSES - set(prep.unavailable)
            or prep.state != ('sources_required' if prep.unavailable else 'approval_required')
        ):
            raise _deny()
        remaining = tuple(label for purpose, label in PURPOSE_LABELS.items() if purpose in prep.unavailable)
        return dict(
            state=prep.state,
            label='Independent Sources Required' if remaining else 'Owner Approval Required',
            tone='attention',
            message=(
                'Additional independent sources need verification before a complete installation.'
                if remaining
                else 'The exact installation needs independent owner approval.'
            ),
            qualified_custody_count=6,
            qualified_source_count=len(intent.sources),
            remaining=remaining,
            **flags,
        )


def prepare_native_setup_review(*, scope, issued_at, expires_at, ports):
    """Current protected review, not installed status and not an action."""
    try:
        result = NativeSetupReview(
            prepare_native_setup_from_host(scope=scope, issued_at=issued_at, expires_at=expires_at, ports=ports)
        )
        result.presentation()
        return result
    except AutomationPilotDenied:
        return NativeSetupReview(None)


def _approved_native_setup(*, review, ports, read_approval):
    """Re-derive the exact current review plus its private canonical read ports."""
    if type(review) is not NativeSetupReview or not callable(read_approval):
        raise _deny()
    fingerprint = review.approval_fingerprint
    if fingerprint is None or read_approval() != fingerprint:
        raise _deny()
    intent = review.preparation.intent
    current, read_ports = _prepare_native_setup_from_host(
        scope=intent.scope,
        issued_at=intent.issued_at,
        expires_at=intent.expires_at,
        ports=ports,
    )
    qualified = NativeSetupReview(current)
    if (
        read_ports is None
        or qualified != review
        or qualified.approval_fingerprint != fingerprint
        or read_approval() != fingerprint
    ):
        raise _deny()
    return current.intent, read_ports


def qualify_native_setup_review_approval(*, review, ports, read_approval):
    """Read existing exact independent owner approval and rederive intent.

    Partial configuration may itself be approved, but it cannot mark Full
    Preflight ready. This performs no signing, publishing or application
    attachment. The canonical package composer still requalifies approval
    and live read ports before any separate permitted signature.
    """
    try:
        intent, _ = _approved_native_setup(review=review, ports=ports, read_approval=read_approval)
        return intent
    except Exception:
        raise _deny() from None


def compose_reviewed_native_setup(*, review, ports, read_approval, sign_installation, sign_registry):
    """Protected owner's existing two exact signing ports; no registered route.

    The independently approved intent is re-derived with the canonical
    custody/source readbacks and the same ports are consumed by the existing
    package composer. The composer checks between signatures and on final
    readback. Do not retry an uncertain signature. This returns only a
    package candidate, never publishes, mounts, activates or runs anything.
    """
    try:
        if not callable(sign_installation) or not callable(sign_registry):
            raise _deny()
        intent, read_ports = _approved_native_setup(review=review, ports=ports, read_approval=read_approval)
        return compose_installation_package(
            intent,
            read_approval=read_approval,
            sign_installation=sign_installation,
            sign_registry=sign_registry,
            **read_ports,
        )
    except Exception:
        raise _deny() from None


def qualify_reviewed_native_setup_package(wire, *, expected_fingerprint, review, ports, read_approval):
    """Independent owner readback, no sign port and no requested mutation.

    The expected package fingerprint must come from the independent owner,
    not from the untrusted transport being verified.
    """
    try:
        intent, read_ports = _approved_native_setup(review=review, ports=ports, read_approval=read_approval)
        return qualify_public_package(
            wire,
            expected_fingerprint=expected_fingerprint,
            intent=intent,
            read_approval=read_approval,
            **read_ports,
        )
    except Exception:
        raise _deny() from None


def reviewed_native_setup_package_read_ports(*, expected_fingerprint, review, ports, read_approval):
    """Recreate exact owner-approved installer ports for the isolated job phase.

    The expected digest must be the independently returned host package
    fingerprint. Do not infer it from the bytes arriving at the writer.
    """
    try:
        if not _digest(expected_fingerprint):
            raise _deny()
        intent, read_ports = _approved_native_setup(review=review, ports=ports, read_approval=read_approval)
        return dict(intent=intent, expected_fingerprint=expected_fingerprint, read_approval=read_approval, **read_ports)
    except Exception:
        raise _deny() from None


def publish_reviewed_native_setup_package(wire, *, expected_fingerprint, review, ports, read_approval):
    """Protected package writer phase; no signing, status publication or activation."""
    from scripts.devcontainer.combined_native_installation_delivery import install_public_package

    args = reviewed_native_setup_package_read_ports(
        expected_fingerprint=expected_fingerprint,
        review=review,
        ports=ports,
        read_approval=read_approval,
    )
    return install_public_package(wire, **args)
