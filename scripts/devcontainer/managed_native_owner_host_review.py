"""Existing installed host service, warm read-only owner review workspace port.

One bounded workspace job reads the independently signed current deployment
and the exact committed owner decision. It never asks the App to approve
anything or exposes provider pins, tokens, signing keys or Docker authority.
The separately prepared catalog/native source ports remain prerequisites.
"""

from __future__ import annotations

import os
import subprocess
import time
from hashlib import sha256

from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer import combined_native_setup_owner_service as owner
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.combined_native_owner_review_workspace_job import SCHEMA, qualify_request
from scripts.devcontainer.combined_native_setup_host_job import _Frames
from scripts.devcontainer.managed_issuer_host_controller import (
    controller_activation_ready,
    read_controller_permit,
    read_existing_host_pin,
)
from scripts.devcontainer.managed_issuer_host_service import HostService


def _deny():
    return ValueError('Installed managed native owner review unavailable; preserve attempt')


class ManagedNativeOwnerWorkspaceRead:
    """Open one exact installed workspace read process, never a generic job."""

    def __init__(self, host, *, scope, clock):
        self.host, self.scope, self.clock = host, scope, clock
        self.process = None
        if type(host) is not HostService or os.name != 'posix':
            raise _deny()
        self._current()

    def _current(self):
        permit = self.host.permit
        if (
            not controller_activation_ready(self.host.directory, permit)
            or read_existing_host_pin(self.host.directory) != self.host.pin
            or read_controller_permit(
                self.host.directory, project=permit.project, source=permit.source_sha, now=self.clock()
            )
            != permit
            or (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            != (
                self.scope['project'],
                self.scope['cluster'],
                self.scope['source'],
                self.scope['image'],
                self.scope['connection_id'],
            )
        ):
            raise _deny()

    def __enter__(self):
        self._current()
        self.binding = self.host.runtime()
        command = [
            'docker',
            '--context',
            self.host.context,
            'exec',
            '-i',
            '--user',
            '1000:1000',
            '--workdir',
            '/workspace/kaori',
            '-e',
            'APP_ENV=development',
            '-e',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
            '-e',
            'KAORI_MANAGED_NATIVE_OWNER_REVIEW_JOB=1',
            self.binding.workspace,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.combined_native_owner_review_workspace_job',
        ]
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        try:
            self.frames = _Frames(self.process, time.monotonic() + 1200)
            self._current()
            return self
        except Exception as exc:
            self.__exit__(type(exc), exc, exc.__traceback__)
            raise _deny() from None

    def _read(self, operation, fingerprint=None):
        self._current()
        if self.process is None or self.process.poll() is not None:
            raise _deny()
        request = qualify_request(
            dict(schema=SCHEMA, operation=operation, scope=self.scope, offer_fingerprint=fingerprint)
        )
        self.frames.send(request)
        row = self.frames.receive()
        if type(row) is not dict or set(row) != {'value'}:
            raise _deny()
        self._current()
        return row['value']

    def read_deployment(self):
        value = offer.qualify_deployment_context(self._read('deployment'), scope=self.scope, now=self.clock())
        permit = self.host.permit
        if (
            value['deployment_ref'] != permit.deployment_ref
            or value['source_owner_id'] != permit.source_owner_id
            or value['checker_id'] != permit.checker_id
        ):
            raise _deny()
        return value

    def read_approval(self, fingerprint):
        value = self._read('approval', fingerprint)
        if value is None:
            return None
        permit = self.host.permit
        if (
            type(value) is not dict
            or value.get('scope') != self.scope
            or value.get('offer_fingerprint') != fingerprint
            or value.get('actor_id') != permit.source_owner_id
            or value.get('deployment_ref') != permit.deployment_ref
            or value.get('state') != 'approved'
            or any(value.get(k) is not False for k in offer.FLAGS)
        ):
            raise _deny()
        return value

    def read_key_approval(self, fingerprint):
        from scripts.devcontainer import native_five_key_offer as key_offer

        value = self._read('key-approval', fingerprint)
        if value is None:
            return None
        if (
            type(value) is not dict
            or value.get('scope') != self.scope
            or value.get('offer_fingerprint') != fingerprint
            or any(value.get(k) is not False for k in key_offer.FLAGS)
            or not all(
                key_offer._hex(value.get(k))
                for k in ('intent_fingerprint', 'independent_owner_ref', 'owner_decision', 'checker_decision')
            )
            or value['owner_decision'] == value['checker_decision']
        ):
            raise _deny()
        return value

    def __exit__(self, exc_type, exc, tb):
        process = self.process
        self.process = None
        if process is not None:
            try:
                process.stdin.close()
                if process.wait(timeout=15) != 0 and exc is None:
                    raise _deny()
            except subprocess.TimeoutExpired:
                # Do not stop or recreate the user's workspace. Only retire
                # this invocation; EOF ends the read-only child.
                process.terminate()
                process.wait(timeout=10)
                if exc is None:
                    raise _deny()
            finally:
                process.stdout.close()
        if exc is None:
            self._current()
            if self.host.runtime() != self.binding:
                raise _deny()
        return False


def prepare_managed_owner_review(host, request, *, ports, read_catalog, clock):
    """Publish one exact independently prepared owner UI offer."""
    with ManagedNativeOwnerWorkspaceRead(host, scope=request['scope'], clock=clock) as workspace:
        review = owner.prepare_owner_package_review(
            request,
            ports=ports,
            read_catalog=read_catalog,
            clock=clock,
            read_deployment=workspace.read_deployment,
        )
        journal.persist_owner_review(host.directory, review, now=clock())
        return review


def install_managed_owner_review(host, review, *, ports, read_catalog, clock):
    """No installation without the independently recorded current owner offer."""
    if type(review) is not owner.NativeSetupOwnerPackageReview or review.offer_wire is None:
        raise _deny()
    data = offer.parse_review_offer(review.offer_wire, now=clock())
    with ManagedNativeOwnerWorkspaceRead(host, scope=data['scope'], clock=clock) as workspace:
        deployment = workspace.read_deployment()
        if any(
            data[k] != deployment[k]
            for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
        ):
            raise _deny()
        fingerprint = sha256(review.offer_wire).hexdigest()
        if journal.read_owner_review(host.directory, fingerprint, now=clock()) != review:
            raise _deny()
        approval = workspace.read_approval(fingerprint)
        journal.claim_owner_installation(host.directory, review, approval, now=clock())
        result = owner.install_owner_approved_package(
            review,
            ports=ports,
            read_catalog=read_catalog,
            clock=clock,
            read_owner_approval=workspace.read_approval,
        )
        if workspace.read_approval(fingerprint) != approval:
            raise _deny()
        journal.record_owner_installation(host.directory, review, approval, result, now=clock())
        return result


def advance_managed_owner_review(host, request, *, ports, read_catalog, clock):
    """Advance one already selected catalog, with no background renewal or retry.

    The installed owner selection and current native metadata remain the
    protected prerequisites. The App contributes only its exact committed
    owner approval and independently verified deployment context.
    """
    owner._current_catalog(request, ports, read_catalog, clock)
    state, review = journal.read_owner_preparation(host.directory, request, now=clock())
    if state in ('attempt_uncertain', 'completed'):
        return state
    if state == 'not_prepared':
        journal.claim_owner_preparation(host.directory, request)
        review = prepare_managed_owner_review(host, request, ports=ports, read_catalog=read_catalog, clock=clock)
        journal.link_owner_preparation(host.directory, request, review, now=clock())
        return 'approval_required'
    if state != 'approval_required' or review is None:
        raise _deny()
    if review.registered_count == 0:
        return 'approval_required'  # User UI never offers approval for an empty catalog.
    data = offer.parse_review_offer(review.offer_wire, now=clock())
    with ManagedNativeOwnerWorkspaceRead(host, scope=data['scope'], clock=clock) as workspace:
        deployment = workspace.read_deployment()
        if any(
            data[k] != deployment[k]
            for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
        ):
            raise _deny()
        if workspace.read_approval(sha256(review.offer_wire).hexdigest()) is None:
            return 'approval_required'
    owner._current_catalog(request, ports, read_catalog, clock)
    install_managed_owner_review(host, review, ports=ports, read_catalog=read_catalog, clock=clock)
    state, _ = journal.read_owner_preparation(host.directory, request, now=clock())
    if state != 'completed':
        raise _deny()
    return state


def prepare_managed_five_key_mailbox(host, *, scope, read_scope, clock, issued_at, expires_at):
    """Prepare the redacted mailbox on an existing authenticated deployment."""
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer.portable_native_setup_display import _utc

    with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:
        deployment = workspace.read_deployment()
        request = dict(
            operation=pipe.PREPARE,
            scope=scope,
            issued_at=issued_at.isoformat(),
            expires_at=min(expires_at, _utc(deployment['expires_at'])).isoformat(),
            intent_wire=None,
        )
        return pipe.invoke_mailbox_operator(
            request, read_scope=read_scope, read_deployment=workspace.read_deployment, read_prepared=None, clock=clock
        )


def publish_managed_five_key_review(
    host, *, scope, read_scope, read_source, read_assets, read_binding, clock, issued_at, expires_at
):
    """Read current authenticated native inputs, publish only the public dual-review offer."""
    from dataclasses import asdict

    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer import native_five_key_offer as key_offer
    from scripts.devcontainer import native_five_key_review as cohort

    scope_wire = asdict(scope)
    with ManagedNativeOwnerWorkspaceRead(host, scope=scope_wire, clock=clock) as workspace:

        def read_owner_pin():
            workspace._current()
            return host.pin

        def read_prepared():
            return cohort.prepare_current_five_key_offer(
                scope=scope,
                read_scope=read_scope,
                read_source=read_source,
                read_deployment=workspace.read_deployment,
                read_deployment_owner=read_owner_pin,
                read_assets=read_assets,
                read_binding=read_binding,
                clock=clock,
                issued_at=issued_at,
                expires_at=expires_at,
            )

        prepared = read_prepared()
        public = key_offer.parse_key_offer(prepared.offer_wire, now=clock())
        request = dict(
            operation=pipe.PUBLISH,
            scope=scope_wire,
            issued_at=public['issued_at'],
            expires_at=public['expires_at'],
            intent_wire=cohort.public_intent_wire(prepared.intent).hex(),
        )
        return pipe.invoke_mailbox_operator(
            request,
            read_scope=lambda: asdict(read_scope()),
            read_deployment=workspace.read_deployment,
            read_prepared=read_prepared,
            clock=clock,
        )


FIVE_KEY_SELECTION_SCHEMA = 'kaori.automation.native_five_key_source_selection.v1'


def prepare_selected_five_key_review(host, *, read_selection, read_scope, read_assets, read_binding, clock):
    """One installer selection, one authenticated workspace, two fixed public operations.

    A signed selection is a pin to actual independent source readers, not a
    grant or provisioning approval. Re-read it at every boundary. VMware is
    observed through the fixed native implementation; neither a supplied
    observation nor arbitrary App data may stand in for that read.
    """
    from dataclasses import asdict
    from datetime import timedelta

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer import native_five_key_offer as key_offer
    from scripts.devcontainer import native_five_key_review as cohort
    from scripts.devcontainer.combined_linux_native_sources import PURPOSES
    from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope, _scope_valid
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.portable_native_setup_display import _hex, _utc

    try:
        selection_wire = read_selection()
        payload = _verify_envelope(selection_wire, host.pin)
        if (
            set(payload)
            != {
                'schema',
                'scope',
                'permit_evidence_ref',
                'members',
                'vmware_implementation',
                'powershell_sha256',
                'network_source_fingerprint',
                'source_fingerprints',
                'issued_at',
                'expires_at',
                *key_offer.FLAGS,
            }
            or payload['schema'] != FIVE_KEY_SELECTION_SCHEMA
            or any(payload[f] is not False for f in key_offer.FLAGS)
            or not all(
                _hex(payload[k])
                for k in (
                    'permit_evidence_ref',
                    'vmware_implementation',
                    'powershell_sha256',
                    'network_source_fingerprint',
                )
            )
            or type(payload['source_fingerprints']) is not dict
            or set(payload['source_fingerprints']) != set(PURPOSES)
            or not all(_hex(v) for v in payload['source_fingerprints'].values())
            or type(payload['members']) is not list
        ):
            raise _deny()
        scope = NativeWitnessScope(**payload['scope'])
        if not _scope_valid(scope):
            raise _deny()
        members = vmware._members(tuple(vmware.VMwareMember(**m) for m in payload['members']))
        if payload['members'] != [asdict(m) for m in members]:
            raise _deny()
        issued, expires = _utc(payload['issued_at']), _utc(payload['expires_at'])
        permit = host.permit
        pin = host.pin

        def current_scope():
            if (
                host.permit != permit
                or host.pin != pin
                or read_selection() != selection_wire
                or read_scope() != scope
                or payload['permit_evidence_ref'] != permit.evidence_ref
                or (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
                != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
                or not issued <= clock() < expires <= min(permit.expires_at, issued + timedelta(minutes=15))
            ):
                raise _deny()
            return scope

        def current_assets():
            current_scope()
            assets = tuple(sorted(read_assets()))
            if assets != tuple(m.asset_id for m in members):
                raise _deny()
            return assets

        def current_source():
            current_scope()
            observed = vmware.read_vmware_source(
                members,
                expected_implementation=payload['vmware_implementation'],
                expected_powershell_sha256=payload['powershell_sha256'],
            )
            if (
                type(observed) is not vmware.VMwareSource
                or observed.members != members
                or observed.source_fingerprint != payload['network_source_fingerprint']
                or observed.forwarding != 'unknown'
                or observed.complete_enforcement is not False
            ):
                raise _deny()
            current_scope()
            return observed

        current_scope()
        with ManagedNativeOwnerWorkspaceRead(host, scope=asdict(scope), clock=clock) as workspace:
            deployment = workspace.read_deployment()

            def current_deployment():
                current_scope()
                observed = workspace.read_deployment()
                if observed != deployment:
                    raise _deny()
                return observed

            def owner_pin():
                workspace._current()
                current_scope()
                return pin

            def read_prepared():
                prepared = cohort.prepare_current_five_key_offer(
                    scope=scope,
                    read_scope=current_scope,
                    read_source=current_source,
                    read_deployment=current_deployment,
                    read_deployment_owner=owner_pin,
                    read_assets=current_assets,
                    read_binding=read_binding,
                    clock=clock,
                    issued_at=issued,
                    expires_at=expires,
                )
                if dict(prepared.intent.source_fingerprints) != payload['source_fingerprints']:
                    raise _deny()
                return prepared

            prepared = read_prepared()
            public = key_offer.parse_key_offer(prepared.offer_wire, now=clock())
            request = dict(
                scope=asdict(scope),
                issued_at=public['issued_at'],
                expires_at=public['expires_at'],
                operation=pipe.PREPARE,
                intent_wire=None,
            )

            def read_wire_scope():
                return asdict(current_scope())

            prepared_mailbox = pipe.invoke_mailbox_operator(
                request,
                read_scope=read_wire_scope,
                read_deployment=current_deployment,
                read_prepared=None,
                clock=clock,
            )
            if prepared_mailbox != pipe.expected_result(request, None) or read_prepared() != prepared:
                raise _deny()
            publish_request = dict(
                request,
                operation=pipe.PUBLISH,
                intent_wire=cohort.public_intent_wire(prepared.intent).hex(),
            )
            result = pipe.invoke_mailbox_operator(
                publish_request,
                read_scope=read_wire_scope,
                read_deployment=current_deployment,
                read_prepared=read_prepared,
                clock=clock,
            )
            if result != pipe.expected_result(publish_request, prepared.offer_wire) or read_prepared() != prepared:
                raise _deny()
            return result
    except Exception:
        raise _deny() from None
