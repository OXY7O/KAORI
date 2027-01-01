"""Native phase consumer for the stock protected installer host session.

The child has only fixed public receipt mounts and a private bounded readback
pipe to its independently authorized host. It never receives role keys,
tokens, Docker socket, network access, generic signing or execution authority.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256

from app.infrastructure_automation.remote_combined_setup_status import parse_setup_status
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_installation_delivery as delivery
from scripts.devcontainer import combined_native_installation_package as package
from scripts.devcontainer import combined_native_setup_status_delivery as status
from scripts.devcontainer import combined_native_source_active_selection as active
from scripts.devcontainer import combined_native_source_identity as identity
from scripts.devcontainer import combined_native_source_owner_job as owner_job
from scripts.devcontainer.combined_native_setup_launch import (
    CATALOG_PHASES,
    ENROLLMENT_PHASES,
    FULL_SELECTION_PHASES,
    MAX_FRAME,
    RENEWAL_PHASES,
    canonical,
    validate_native_setup_request,
)
from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope
from scripts.devcontainer.portable_technical_witness_install import (
    CompletedTechnicalCustody,
    PriorCustody,
    TechnicalCustodyPreflight,
)


def _deny():
    return AutomationPilotDenied('Protected native setup job refused; preserve current state')


def _custody(value):
    if type(value) is not dict or set(value) != {'state', 'prior', 'completed'}:
        raise _deny()
    prior = value['prior']
    if type(prior) is not dict or set(prior) != {'workloads', 'roots'}:
        raise _deny()
    prior = PriorCustody(tuple(prior['workloads']), tuple(prior['roots']))
    completed = value['completed']
    if completed is not None:
        if type(completed) is not dict or set(completed) != {'origin', 'intake', 'proof', 'pins'}:
            raise _deny()
        completed = CompletedTechnicalCustody(
            completed['origin'],
            bytes.fromhex(completed['intake']),
            bytes.fromhex(completed['proof']),
            prior,
            tuple(tuple(row) for row in completed['pins']),
        )
    result = TechnicalCustodyPreflight(value['state'], prior, completed)
    return package._qualify_setup_preflight(result)


def run_native_setup_phase(request, *, read_host, read_context=None, clock=lambda: datetime.now(UTC)):
    """Run one fixed mount-isolated phase using live protected host readbacks."""
    try:
        validate_native_setup_request(request)
        phase = request['phase']
        scope = NativeWitnessScope(**request['scope'])
        catalog = bytes.fromhex(request['catalog_wire'])
        catalog_digest = request['catalog_fingerprint']
        issued, expires = datetime.fromisoformat(request['issued_at']), datetime.fromisoformat(request['expires_at'])

        def current_context():
            # Fixed stock child requests the independently verified exact
            # context in one read. Do not reuse the snapshot across calls.
            value = read_context()
            expected = dict(
                scope=asdict(scope),
                catalog_fingerprint=catalog_digest,
                catalog_approval=catalog_digest,
                intent_approval=None if phase in CATALOG_PHASES else request['intent_fingerprint'],
                package_fingerprint=None if phase in CATALOG_PHASES else request['package_fingerprint'],
            )
            if type(value) is not dict or canonical(value) != canonical(expected) or not issued <= clock() < expires:
                raise _deny()

        def read_scope():
            if read_context is not None:
                current_context()
            elif read_host('scope') != asdict(scope):
                raise _deny()
            return scope

        def read_preflight():
            read_scope()
            result = _custody(read_host('custody'))
            read_scope()
            return result

        def read_owner():
            value = read_host('owner')
            if (
                type(value) is not list
                or len(value) != 2
                or type(value[1]) is not list
                or any(type(key) is not str for key in value[1])
            ):
                raise _deny()
            root, excluded = bytes.fromhex(value[0]), tuple(sorted(bytes.fromhex(k) for k in value[1]))
            if (
                len(root) != 32
                or any(len(k) != 32 for k in excluded)
                or root in excluded
                or len(set(excluded)) != len(excluded)
            ):
                raise _deny()
            return root, excluded

        root, excluded = read_owner()

        def current_owner():
            if read_scope() != scope or read_owner() != (root, excluded):
                raise _deny()
            return root, excluded

        def catalog_ref():
            if read_context is not None:
                current_context()
            elif (
                read_scope() != scope
                or read_host('catalog_fingerprint') != catalog_digest
                or read_host('catalog_approval') != catalog_digest
            ):
                raise _deny()
            return catalog_digest

        def read_catalog():
            catalog_ref()
            return catalog

        def read_pin(role):
            value = read_host('pin', role)
            if value is None:
                return None
            if type(value) is not dict or set(value) != {'public_key', 'authority_ref'}:
                raise _deny()
            return NativePublicPin(bytes.fromhex(value['public_key']), value['authority_ref'])

        def qualify_origin(origin, current):
            return current == scope and read_host('origin', origin) is True

        if phase == 'publish-source-identity':
            if not issued <= clock() < expires:
                raise _deny()
            expectation = identity.bind_native_source_expectation_catalog(
                scope=scope,
                read_scope=read_scope,
                read_owner_key=lambda: current_owner()[0],
                read_catalog=read_catalog,
                read_expected_fingerprint=catalog_ref,
                clock=clock,
                excluded_keys=excluded,
            )
            purpose = request['source_purpose']
            receipt = bytes.fromhex(request['source_receipt_wire'])

            def current_expectation(value):
                if value != purpose or not issued <= clock() < expires:
                    raise _deny()
                catalog_ref()
                return expectation(value)

            result = identity.publish_native_source_identity(
                receipt,
                purpose=purpose,
                scope=scope,
                read_scope=read_scope,
                read_expectation=current_expectation,
                read_native_pin=read_pin,
                clock=clock,
                excluded_keys=(root, *excluded),
            )
            catalog_ref()
            if not issued <= clock() < expires:
                raise _deny()
            return dict(
                state=result,
                purpose=purpose,
                receipt_fingerprint=sha256(receipt).hexdigest(),
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )

        if phase in RENEWAL_PHASES:
            predecessor = request['predecessor_fingerprint']
            prior = bytes.fromhex(request['predecessor_wire'])

            def exact_successor():
                if not issued <= clock() < expires:
                    raise _deny()
                return catalog_ref()

            def active_fingerprint():
                value = active.read_active_source_selection(scope=scope, read_scope=read_scope)
                return None if value is None else value.catalog_fingerprint

            def previous_wire():
                exact_successor()
                return prior

            def previous_ref():
                exact_successor()
                return predecessor

            # The already signed current catalog is independently bound to
            # the host journal. Prior generation receipts are the only
            # mounted source proofs; a future receipt cannot authorize its
            # own predecessor or enable activation.
            candidate, _ = owner_job._envelope(catalog, 16384)
            adopt = (
                owner_job.adopt_signed_managed_source_renewal
                if phase == 'prepare-renewal'
                else owner_job.read_adopted_managed_source_renewal
            )
            renewal = adopt(
                scope=scope,
                read_scope=read_scope,
                read_owner_key=lambda: current_owner()[0],
                read_catalog=previous_wire,
                read_expected_fingerprint=previous_ref,
                read_native_pin=read_pin,
                clock=clock,
                expires_at=datetime.fromisoformat(candidate['expires_at']),
                excluded_keys=excluded,
                read_renewal_approval=lambda: read_host('renewal_approval'),
                successor_wire=catalog,
                read_successor_approval=exact_successor,
                read_active_fingerprint=active_fingerprint,
            )
            if (
                renewal.predecessor_fingerprint != predecessor
                or renewal.successor_fingerprint != exact_successor()
                or renewal.wire != catalog
                or renewal.execution_authorized
                or renewal.mutation_authorized
            ):
                raise _deny()
            count = sum(row['state'] == 'registered' for row in candidate['sources'].values())
            return dict(
                state='renewal_prepared' if phase == 'prepare-renewal' else 'renewal_recorded',
                registered_count=count,
                unavailable_count=4 - count,
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )

        if phase in ENROLLMENT_PHASES:
            if not issued <= clock() < expires:
                raise _deny()
            catalog_ports = dict(
                scope=scope,
                read_scope=read_scope,
                read_owner_key=lambda: current_owner()[0],
                read_catalog=read_catalog,
                read_expected_fingerprint=catalog_ref,
                clock=clock,
                excluded_keys=excluded,
            )
            expectation = identity.bind_native_source_expectation_catalog(**catalog_ports)
            reader = identity.bind_native_provider_source_reader(
                scope=scope,
                read_scope=read_scope,
                read_expectation=expectation,
                read_native_pin=read_pin,
                clock=clock,
                excluded_keys=(root, *excluded),
            )

            def qualified_sources():
                if not issued <= clock() < expires:
                    raise _deny()
                catalog_ref()
                sources = tuple(reader(purpose) for purpose in sorted(identity.PURPOSES))
                if not any(source is not None for source in sources):
                    raise _deny()
                return sources

            initial_sources = qualified_sources()

            def enrollment_approval():
                if qualified_sources() != initial_sources:
                    raise _deny()
                return catalog_ref()

            def active_fingerprint():
                value = active.read_active_source_selection(scope=scope, read_scope=read_scope)
                return None if value is None else value.catalog_fingerprint

            enroll = (
                owner_job.prepare_managed_source_enrollment
                if phase == 'prepare-enrollment'
                else owner_job.read_prepared_managed_source_enrollment
            )
            enrolled = enroll(
                **catalog_ports,
                read_enrollment_approval=enrollment_approval,
                read_active_catalog_fingerprint=active_fingerprint,
            )
            if (
                enrolled.catalog_fingerprint != catalog_ref()
                or enrolled.execution_authorized
                or enrolled.mutation_authorized
            ):
                raise _deny()
            enrollment_approval()
            count = sum(source is not None for source in initial_sources)
            return dict(
                state='enrollment_prepared' if phase == 'prepare-enrollment' else 'enrollment_recorded',
                registered_count=count,
                unavailable_count=4 - count,
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )

        baseline = read_preflight()
        if baseline.completed is None:
            raise _deny()
        completed = package.qualify_completed_custody(scope, baseline.completed, qualify_origin=qualify_origin)
        if not set(completed.prior_roots) <= set(excluded):
            raise _deny()
        expectation = identity.bind_native_source_expectation_catalog(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=lambda: current_owner()[0],
            read_catalog=read_catalog,
            read_expected_fingerprint=catalog_ref,
            clock=clock,
            excluded_keys=excluded,
        )
        provider_read = identity.bind_native_provider_source_reader(
            scope=scope,
            read_scope=read_scope,
            read_expectation=expectation,
            read_native_pin=read_pin,
            clock=clock,
            excluded_keys=(root, *excluded, *(pin.public_key for _, pin in completed.pins)),
        )

        def current_preflight():
            result = read_preflight()
            if result != baseline:
                raise _deny()
            return result

        result, ports = package._prepare_protected_setup(
            scope=scope,
            issued_at=issued,
            expires_at=expires,
            deployment_root=root,
            excluded_keys=excluded,
            read_preflight=current_preflight,
            read_scope=read_scope,
            qualify_custody_origin=qualify_origin,
            read_owner_authorities=current_owner,
            read_native_pin=read_pin,
            read_provider_source=provider_read,
            read_policy_generation=lambda: read_host('policy'),
            clock=clock,
            read_source_catalog_fingerprint=catalog_ref,
        )
        intent = result.intent
        if intent is None or ports is None or intent.source_catalog_fingerprint != catalog_ref():
            raise _deny()

        def output(state, **extra):
            return dict(
                state=state,
                registered_count=len(intent.sources),
                unavailable_count=len(result.unavailable),
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
                **extra,
            )

        if phase == 'prepare-package':
            return output(
                'approval_required',
                intent_fingerprint=intent.fingerprint,
                intent_wire=package.public_installation_intent_wire(intent).hex(),
            )
        expected = request['package_fingerprint']
        if request['intent_fingerprint'] != intent.fingerprint:
            raise _deny()

        def approval():
            if read_context is not None:
                current_context()
            else:
                if read_host('intent_approval') != intent.fingerprint or read_host('package_fingerprint') != expected:
                    raise _deny()
                catalog_ref()
            return intent.fingerprint

        approval()
        package_ports = dict(intent=intent, expected_fingerprint=expected, read_approval=approval, **ports)
        if phase == 'publish-package':
            return output(delivery.install_public_package(bytes.fromhex(request['package_wire']), **package_ports))

        def role_mounts():
            value = read_host('roles')
            if type(value) is not dict or any(
                type(v) is not list or any(type(m) is not str for m in v) for v in value.values()
            ):
                raise _deny()
            return {role: tuple(mounts) for role, mounts in value.items()}

        if phase == 'read-package':
            installed = delivery.read_public_package(**package_ports)
            return output('package_recorded', roles={r: list(m) for r, m in installed.topology.roles})
        if phase == 'publish-status':
            return output(
                status.install_native_setup_status(package_read_ports=package_ports, read_role_mounts=role_mounts)
            )
        if phase in FULL_SELECTION_PHASES:
            from scripts.devcontainer.combined_native_setup_full_selection import run_stock_full_selection

            current_ports = active.bind_active_source_package_read_ports(package_ports)
            return run_stock_full_selection(
                phase,
                deployment_fingerprint=request['deployment_fingerprint'],
                read_deployment_wire=lambda: read_host('deployment'),
                read_full_base_context=lambda: read_host('full_base_context'),
                policy_generation=request.get('policy_generation'),
                package_read_ports=current_ports,
                read_role_mounts=role_mounts,
            )
        predecessor = request['predecessor_fingerprint']
        initial = predecessor is None
        if phase in ('activate-package', 'select-package'):

            def active_ref():
                selection = active.read_active_source_selection(scope=scope, read_scope=read_scope)
                return None if selection is None else selection.catalog_fingerprint

            prior_wire = catalog if initial else bytes.fromhex(request['predecessor_wire'])
            activation_ports = dict(
                scope=scope,
                read_scope=read_scope,
                read_owner_key=lambda: current_owner()[0],
                read_catalog=lambda: prior_wire,
                read_expected_fingerprint=lambda: catalog_digest if initial else predecessor,
                read_native_pin=read_pin,
                clock=clock,
                excluded_keys=excluded,
                package_read_ports=package_ports,
                read_role_mounts=role_mounts,
            )
            if initial:
                activation_ports.update(
                    read_enrollment_approval=catalog_ref, read_active_catalog_fingerprint=active_ref
                )
            else:
                activation_ports.update(
                    read_renewal_approval=lambda: read_host('renewal_approval'), read_successor_approval=catalog_ref
                )
            if phase == 'activate-package':
                if active_ref() != predecessor:
                    raise _deny()
                marker = (
                    owner_job.commit_managed_source_enrollment_activation
                    if initial
                    else owner_job.commit_managed_source_activation
                )(**activation_ports)
                if marker.successor_fingerprint != catalog_digest:
                    raise _deny()
                return output('activation_recorded')
            selected = active.select_managed_source_generation(
                scope=scope,
                read_scope=read_scope,
                activation_ports=activation_ports,
                initial=initial,
            )
            if selected.catalog_fingerprint != catalog_digest:
                raise _deny()
            return output('active')
        if phase == 'read-installed-package':
            installed = delivery.read_public_package(**package_ports)
            current_ports = active.bind_active_source_package_read_ports(package_ports)
            if delivery.read_public_package(**current_ports) != installed:
                raise _deny()
            raw = status.read_installed_setup_status(package_read_ports=current_ports, read_role_mounts=role_mounts)
            recorded = parse_setup_status(raw)
            if set(recorded['registered']) != {row.purpose for row in intent.sources}:
                raise _deny()
            if recorded['unavailable']:
                from scripts.devcontainer.combined_native_workspace_attachment import (
                    prepare_native_workspace_attachment,
                )

                # Actual partial setup can attach only public status. Full
                # preparation still requires the separately approved target.
                attachment = prepare_native_workspace_attachment(
                    expected_deployment=None,
                    read_deployment=lambda: None,
                    read_target=lambda: None,
                    package_read_ports=current_ports,
                    read_role_mounts=role_mounts,
                )
                if attachment.mode != 'setup_required' or attachment.controller_public_mounts:
                    raise _deny()
            return output('setup_required' if recorded['unavailable'] else 'setup_recorded')
        raise _deny()
    except Exception:
        raise _deny() from None


def main():
    def read_frame():
        raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
        if not raw.endswith(b'\n') or len(raw) > MAX_FRAME:
            raise _deny()
        value = json.loads(raw)
        if canonical(value) + b'\n' != raw:
            raise _deny()
        return value

    def send(value):
        raw = canonical(value) + b'\n'
        if len(raw) > MAX_FRAME:
            raise _deny()
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()

    def read_host(op, argument=None):
        send({'op': op, 'argument': argument})
        response = read_frame()
        if type(response) is not dict or set(response) != {'value'}:
            raise _deny()
        return response['value']

    try:
        request = read_frame()
        send(
            {
                'result': run_native_setup_phase(
                    request, read_host=read_host, read_context=lambda: read_host('current_context')
                )
            }
        )
    except Exception:
        raise SystemExit('Managed native setup phase refused; no execution') from None


if __name__ == '__main__':
    main()
