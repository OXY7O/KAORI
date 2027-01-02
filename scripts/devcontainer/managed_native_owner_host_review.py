"""Existing installed host service, warm read-only owner review workspace port.

One bounded workspace job reads the independently signed current deployment
and the exact committed owner decision. It never asks the App to approve
anything or exposes provider pins, tokens, signing keys or Docker authority.
The separately prepared catalog/native source ports remain prerequisites.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from scripts.devcontainer.native_five_key_review import PreparedFiveKeyOffer


def _deny():
    return ValueError('Installed managed native owner review unavailable; preserve attempt')


def _qualify_approved_key_context(value, *, scope, fingerprint, now):
    from scripts.devcontainer import native_five_key_offer as key_offer

    try:
        if (
            type(value) is not dict
            or set(value) != {'offer_wire', 'approval'}
            or not key_offer._hex(fingerprint)
            or type(value['offer_wire']) is not str
            or not 0 < len(value['offer_wire']) <= key_offer.LIMIT * 2
        ):
            raise _deny()
        raw = bytes.fromhex(value['offer_wire'])
        data = key_offer.parse_key_offer(raw, now=now)
        decision = value['approval']
        if (
            raw.hex() != value['offer_wire']
            or sha256(raw).hexdigest() != fingerprint
            or data['scope'] != scope
            or type(decision) is not dict
            or set(decision)
            != {
                'scope',
                'offer_fingerprint',
                'intent_fingerprint',
                'independent_owner_ref',
                'owner_decision',
                'checker_decision',
                *key_offer.FLAGS,
                *key_offer.decision_fields(data),
            }
            or decision['scope'] != scope
            or decision['offer_fingerprint'] != fingerprint
            or decision['intent_fingerprint'] != data['intent_fingerprint']
            or decision['independent_owner_ref'] != data['independent_owner_ref']
            or not all(key_offer._hex(decision[k]) for k in ('owner_decision', 'checker_decision'))
            or decision['owner_decision'] == decision['checker_decision']
            or any(decision[k] is not False for k in key_offer.FLAGS)
        ):
            raise _deny()
        key_offer.qualify_operation_window(data, decision, now=now)
        return raw, decision
    except Exception:
        raise _deny() from None


def _qualify_approved_dns_context(value, *, scope, fingerprint, source_owner_id, checker_id, deployment_ref, now):
    from scripts.devcontainer import native_dns_policy_input_offer as dns
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

    try:
        if (
            type(value) is not dict
            or set(value) != {'offer_wire', 'declaration_wire', 'approval'}
            or not dns._hex(fingerprint)
            or any(
                type(value[k]) is not str or not 0 < len(value[k]) <= 8192 for k in ('offer_wire', 'declaration_wire')
            )
        ):
            raise _deny()
        raw = bytes.fromhex(value['offer_wire'])
        wire = bytes.fromhex(value['declaration_wire'])
        data = dns.parse_input_offer(raw, now=now)
        declaration = json.loads(wire)
        decision = value['approval']
        if (
            raw.hex() != value['offer_wire']
            or wire.hex() != value['declaration_wire']
            or sha256(raw).hexdigest() != fingerprint
            or data['scope'] != scope
            or data['deployment_ref'] != deployment_ref
            or data['source_owner_id'] != source_owner_id
            or data['checker_id'] != checker_id
            or type(declaration) is not dict
            or set(declaration)
            != {
                'schema',
                'offer_fingerprint',
                'provider_policy_ref',
                'provider_policy_reference',
                'review_fingerprint',
                'review_statement',
                'requirements',
                *dns.FLAGS,
            }
            or canonical(declaration) != wire
            or declaration['schema'] != 'kaori.automation.native_dns_policy_declaration.v1'
            or declaration['offer_fingerprint'] != fingerprint
            or any(declaration[k] is not False for k in dns.FLAGS)
            or not all(dns._hex(declaration[k]) for k in ('provider_policy_ref', 'review_fingerprint'))
            or sha256(bytes.fromhex(declaration['review_statement'])).hexdigest() != declaration['review_fingerprint']
            or type(decision) is not dict
            or set(decision)
            != {
                'schema',
                'scope',
                'offer_fingerprint',
                'declaration_fingerprint',
                'policy_review_fingerprint',
                'provider_policy_ref',
                'registration_fingerprint',
                'catalog_fingerprint',
                'owner_decision',
                'checker_decision',
                'source_owner_id',
                'checker_id',
                'expires_at',
                'policy_sign_publish_adopt_authorized',
                *dns.FLAGS,
            }
            or decision['schema'] != 'kaori.automation.native_dns_policy_dual_approval.v1'
            or decision['scope'] != scope
            or decision['offer_fingerprint'] != fingerprint
            or decision['declaration_fingerprint'] != sha256(wire).hexdigest()
            or decision['policy_review_fingerprint'] != declaration['review_fingerprint']
            or decision['provider_policy_ref'] != declaration['provider_policy_ref']
            or any(
                decision[k] != data[k]
                for k in (
                    'registration_fingerprint',
                    'catalog_fingerprint',
                    'source_owner_id',
                    'checker_id',
                    'expires_at',
                )
            )
            or not all(dns._hex(decision[k]) for k in ('owner_decision', 'checker_decision'))
            or decision['owner_decision'] == decision['checker_decision']
            or decision['policy_sign_publish_adopt_authorized'] is not True
            or any(decision[k] is not False for k in dns.FLAGS)
        ):
            raise _deny()
        return raw, wire, decision
    except Exception:
        raise _deny() from None


class ManagedNativeOwnerWorkspaceRead:
    """Open one exact installed workspace read process, never a generic job."""

    def __init__(self, host, *, scope, clock, timed_operation=False):
        if type(timed_operation) is not bool:
            raise _deny()
        self.timed_operation = timed_operation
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
            *(['-e', 'KAORI_MANAGED_NATIVE_OWNER_REVIEW_TIMED=1'] if self.timed_operation else []),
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
            self.frames = _Frames(self.process, time.monotonic() + (1800 if self.timed_operation else 1200))
            self._current()
            return self
        except Exception as exc:
            self.__exit__(type(exc), exc, exc.__traceback__)
            raise _deny() from None

    def _read(self, operation, fingerprint=None):
        self._current()
        if self.timed_operation and operation not in ('legacy-approved-context', 'key-deployment'):
            raise _deny()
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
        return self._read_deployment('deployment')

    def read_key_deployment(self):
        return self._read_deployment('key-deployment')

    def _read_deployment(self, operation):
        value = offer.qualify_deployment_context(self._read(operation), scope=self.scope, now=self.clock())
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

    def read_key_approved_context(self, fingerprint):
        value = self._read('key-approved-context', fingerprint)
        if value is None:
            return None
        return _qualify_approved_key_context(value, scope=self.scope, fingerprint=fingerprint, now=self.clock())

    def read_dns_offer_for_registration(self, fingerprint):
        from scripts.devcontainer import native_dns_policy_input_offer as dns

        value = self._read('dns-registration-offer', fingerprint)
        if value is None:
            return None
        raw = bytes.fromhex(value)
        data = dns.parse_input_offer(raw, now=self.clock())
        if (
            raw.hex() != value
            or data['scope'] != self.scope
            or data['registration_fingerprint'] != fingerprint
            or data['source_owner_id'] != self.host.permit.source_owner_id
            or data['checker_id'] != self.host.permit.checker_id
            or data['deployment_ref'] != self.host.permit.deployment_ref
        ):
            raise _deny()
        return raw

    def read_dns_refresh_request(self, fingerprint, *, prior):
        from scripts.devcontainer.native_dns_review_refresh import qualify_refresh_request

        value = self._read('dns-refresh-request', fingerprint)
        if value is None:
            return None
        permit = self.host.permit
        current = qualify_refresh_request(
            value, scope=self.scope, prior=prior, old_fingerprint=fingerprint, now=self.clock()
        )
        if (
            current['source_owner_id'] != permit.source_owner_id
            or current['checker_id'] != permit.checker_id
            or current['deployment_ref'] != permit.deployment_ref
        ):
            raise _deny()
        return current

    def read_dns_input_offer(self, fingerprint):
        from scripts.devcontainer import native_dns_policy_input_offer as dns

        value = self._read('dns-input-offer', fingerprint)
        if value is None:
            return None
        raw = bytes.fromhex(value)
        data = dns.parse_input_offer(raw, now=self.clock())
        permit = self.host.permit
        if (
            raw.hex() != value
            or sha256(raw).hexdigest() != fingerprint
            or data['scope'] != self.scope
            or data['source_owner_id'] != permit.source_owner_id
            or data['checker_id'] != permit.checker_id
            or data['deployment_ref'] != permit.deployment_ref
        ):
            raise _deny()
        return raw

    def read_full_artifact_status(self):
        from scripts.devcontainer.native_full_artifact_admission import qualify_setup

        value = self._read('full-artifact-status')
        if value is None:
            return None
        raw = bytes.fromhex(value)
        if raw.hex() != value or qualify_setup(raw, now=self.clock())['scope'] != self.scope:
            raise _deny()
        return raw

    def read_full_artifact_offer(self):
        from scripts.devcontainer.native_full_artifact_admission import parse_offer

        value = self._read('full-artifact-offer')
        if value is None:
            return None
        raw = bytes.fromhex(value)
        data = parse_offer(raw, now=self.clock())
        deployment = self.read_key_deployment()
        if (
            raw.hex() != value
            or data['scope'] != self.scope
            or any(
                data[k] != deployment[k]
                for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
            )
        ):
            raise _deny()
        return raw

    def read_full_artifact_approval(self, fingerprint):
        from scripts.devcontainer.native_full_artifact_admission import qualify_approval

        value = self._read('full-artifact-approval', fingerprint)
        if value is None:
            return None
        if type(value) is not dict or set(value) != {'offer_wire', 'approval'}:
            raise _deny()
        raw = bytes.fromhex(value['offer_wire'])
        if (
            raw.hex() != value['offer_wire']
            or sha256(raw).hexdigest() != fingerprint
            or self.read_full_artifact_offer() != raw
        ):
            raise _deny()
        return qualify_approval(raw, value['approval'], now=self.clock())

    def read_full_attachment_base_context(self):
        from scripts.devcontainer.native_full_base_context import qualify_full_base

        value = self._read('full-attachment-base-context')
        if value is None:
            return None
        return qualify_full_base(value, scope=self.scope, deployment=self.read_key_deployment(), now=self.clock())

    def read_dns_base_context(self):
        from scripts.devcontainer.native_dns_base_context import qualify_base_context

        value = self._read('dns-base-context')
        if value is None:
            return None
        deployment = self.read_key_deployment()
        return qualify_base_context(value, scope=self.scope, deployment=deployment, now=self.clock())

    def read_dns_approved_context(self, fingerprint):
        value = self._read('dns-approved-context', fingerprint)
        if value is None:
            return None
        permit = self.host.permit
        return _qualify_approved_dns_context(
            value,
            scope=self.scope,
            fingerprint=fingerprint,
            source_owner_id=permit.source_owner_id,
            checker_id=permit.checker_id,
            deployment_ref=permit.deployment_ref,
            now=self.clock(),
        )

    def read_existing_development_custody_approval(self, fingerprint):
        from scripts.devcontainer import native_existing_custody_selection as legacy

        value = self._read('legacy-approved-context', fingerprint)
        if value is None:
            return None
        if type(value) is not dict or set(value) != {'offer_wire', 'approval', 'legacy_selection_wire'}:
            raise _deny()
        raw, decision = _qualify_approved_key_context(
            {key: value[key] for key in ('offer_wire', 'approval')},
            scope=self.scope,
            fingerprint=fingerprint,
            now=self.clock(),
        )
        wire = bytes.fromhex(value['legacy_selection_wire'])
        if wire.hex() != value['legacy_selection_wire']:
            raise _deny()
        legacy.verify_selection(
            wire, raw, owner_pin=self.host.pin, permit_ref=self.host.permit.evidence_ref, now=self.clock()
        )
        return raw, decision, wire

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


def bind_managed_full_artifact_inputs(workspace, *, scope, review, read_fingerprint, generation, clock):
    """Exact already installed package identity + current App scope + actual artifact readback."""
    from scripts.devcontainer import native_full_artifact_admission as artifact
    from scripts.devcontainer.combined_native_setup_owner_transport import ROOT
    from scripts.devcontainer.native_full_artifact_candidate import bind_existing_full_artifact_candidate

    package_digest = read_fingerprint()

    def read_setup():
        raw = workspace.read_full_artifact_status()
        status = artifact.qualify_setup(raw, now=clock())
        if (
            status['scope'] != scope
            or status['intent_fingerprint'] != review.intent_fingerprint
            or status['package_fingerprint'] != package_digest
            or status['policy_generation'] != generation
            or read_fingerprint() != package_digest
        ):
            raise _deny()
        return raw

    def read_base():
        return workspace.read_full_attachment_base_context()

    read_setup()
    read_artifacts = bind_existing_full_artifact_candidate(scope, checkout=ROOT)
    return read_artifacts, read_setup, read_base


def prepare_managed_full_artifact_review(host, request, *, ports, read_catalog, clock):
    """Publish fixed public artifact candidate from existing completed owner package.

    Does not build an image, create an approval, attach anything or run a worker.
    """
    from datetime import timedelta

    from scripts.devcontainer import native_full_artifact_admission as artifact
    from scripts.devcontainer.combined_native_host_package_signer import (
        bind_verified_native_package_fingerprint,
        read_verified_native_installation_package,
    )
    from scripts.devcontainer.native_full_artifact_offer_transport import invoke_full_artifact_offer_operator
    from scripts.devcontainer.portable_native_setup_display import _utc

    owner._current_catalog(request, ports, read_catalog, clock)
    scope = request['scope']
    with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:
        review, current_approval = journal.bind_completed_owner_review(
            host.directory, request, read_approval=workspace.read_approval, clock=clock
        )
        if review.registered_count != 4 or review.unavailable_count != 0:
            raise _deny()

        def approval():
            current_approval()
            return review.intent_fingerprint

        signer_ports = dict(
            read_scope=ports.read_scope,
            read_owner_key=lambda: ports.read_owner_authorities()[0],
            read_intent=lambda: review.intent_wire,
            read_approval=approval,
            read_catalog=read_catalog,
            read_catalog_fingerprint=ports.read_catalog_fingerprint,
            clock=clock,
        )
        package = read_verified_native_installation_package(**signer_ports)
        read_fingerprint = bind_verified_native_package_fingerprint(package, **signer_ports)
        generation = ports.read_policy_generation()
        existing = workspace.read_full_artifact_offer()
        read_artifacts, read_setup, read_base = bind_managed_full_artifact_inputs(
            workspace,
            scope=scope,
            review=review,
            read_fingerprint=read_fingerprint,
            generation=generation,
            clock=clock,
        )
        if existing is not None:
            previous = artifact.parse_offer(existing, now=clock())
            expected = artifact.build_offer(
                plan=read_artifacts(),
                setup_wire=read_setup(),
                base=read_base(),
                issued_at=_utc(previous['issued_at']),
                expires_at=_utc(previous['expires_at']),
                now=clock(),
            )
            if existing == expected:
                return dict(
                    state='artifact_review_required',
                    offer_fingerprint=sha256(existing).hexdigest(),
                    **{f: False for f in artifact.FLAGS},
                )
            raise _deny()
        status = artifact.qualify_setup(read_setup(), now=clock())
        base = read_base()
        issued = clock()
        expires = min(_utc(status['expires_at']), _utc(base['base']['expires_at']), issued + timedelta(minutes=15))

        def current():
            if ports.read_policy_generation() != generation:
                raise _deny()
            plan = read_artifacts()
            raw = artifact.build_offer(
                plan=plan,
                setup_wire=read_setup(),
                base=read_base(),
                issued_at=issued,
                expires_at=expires,
                now=clock(),
            )
            if read_artifacts() != plan or ports.read_policy_generation() != generation:
                raise _deny()
            artifact.parse_offer(raw, now=clock())
            return raw

        raw = current()
        result = invoke_full_artifact_offer_operator(raw, read_current_offer=current, clock=clock)
        if workspace.read_full_artifact_offer() != raw or current() != raw:
            raise _deny()
        return result


def prepare_managed_full_attachment(host, request, *, ports, read_catalog, read_admitted_plan=None, clock):
    """Explicit read-only full preparation from the already completed owner package.

    A separate trusted artifact-admission reader is mandatory; this does not
    create/reuse a partial plan, sign a package, or perform any workspace rebind.
    """
    from dataclasses import replace

    from scripts.devcontainer.combined_native_host_package_signer import (
        bind_verified_native_package_fingerprint,
        read_verified_native_installation_package,
    )
    from scripts.devcontainer.combined_native_setup_host_job import bind_current_full_base
    from scripts.devcontainer.combined_result_deployment import decode_combined_plan
    from scripts.devcontainer.native_full_preparation_transport import invoke_full_native_preparation_operator
    from scripts.devcontainer.portable_native_setup_display import _hex

    try:
        owner._current_catalog(request, ports, read_catalog, clock)
        if read_admitted_plan is not None and not callable(read_admitted_plan):
            raise _deny()
        scope = request['scope']
        raw_plan = None if read_admitted_plan is None else read_admitted_plan()

        def qualify_plan(raw):
            plan = decode_combined_plan(raw)
            if (plan.artifact.project, plan.artifact.source, plan.artifact.connection_id) != (
                scope['project'],
                scope['source'],
                scope['connection_id'],
            ):
                raise _deny()
            return plan

        plan = None if read_admitted_plan is None else qualify_plan(raw_plan)
        with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:
            review, current_approval = journal.bind_completed_owner_review(
                host.directory, request, read_approval=workspace.read_approval, clock=clock
            )
            if review.registered_count != 4 or review.unavailable_count != 0:
                raise _deny()
            data = offer.parse_review_offer(review.offer_wire, now=clock())
            deployment = workspace.read_deployment()
            if any(
                data[k] != deployment[k]
                for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
            ):
                raise _deny()

            def approval():
                current_approval()
                return review.intent_fingerprint

            def admitted_plan():
                selected = read_admitted_plan()
                if selected != raw_plan or decode_combined_plan(selected) != plan:
                    raise _deny()
                return selected

            signer_ports = dict(
                read_scope=ports.read_scope,
                read_owner_key=lambda: ports.read_owner_authorities()[0],
                read_intent=lambda: review.intent_wire,
                read_approval=approval,
                read_catalog=read_catalog,
                read_catalog_fingerprint=ports.read_catalog_fingerprint,
                clock=clock,
            )
            package = read_verified_native_installation_package(**signer_ports)
            read_fingerprint = bind_verified_native_package_fingerprint(package, **signer_ports)
            digest = sha256(package).hexdigest()
            generation = ports.read_policy_generation()
            if read_fingerprint() != digest or not _hex(generation):
                raise _deny()
            if read_admitted_plan is None:
                from scripts.devcontainer.native_full_artifact_admission import bind_admitted_full_plan

                read_artifacts, read_setup, read_base = bind_managed_full_artifact_inputs(
                    workspace,
                    scope=scope,
                    review=review,
                    read_fingerprint=read_fingerprint,
                    generation=generation,
                    clock=clock,
                )
                offered = workspace.read_full_artifact_offer()
                read_admitted_plan = bind_admitted_full_plan(
                    offered,
                    read_offer=workspace.read_full_artifact_offer,
                    read_artifacts=read_artifacts,
                    read_setup=read_setup,
                    read_base=read_base,
                    read_approval=workspace.read_full_artifact_approval,
                    clock=clock,
                )
                raw_plan = read_admitted_plan()
                plan = qualify_plan(raw_plan)
            exact = dict(
                request,
                phase='read-full-attachment',
                intent_fingerprint=review.intent_fingerprint,
                package_fingerprint=digest,
                package_wire=None,
                deployment_fingerprint=plan.fingerprint,
                policy_generation=generation,
            )
            read_base = bind_current_full_base(exact, workspace.read_full_attachment_base_context, clock=clock)
            read_base()
            active = replace(
                ports,
                read_intent_approval=approval,
                read_package_fingerprint=read_fingerprint,
                read_deployment=admitted_plan,
                read_full_base_context=read_base,
            )
            result = invoke_full_native_preparation_operator(exact, ports=active, clock=clock)
            if (
                read_fingerprint() != digest
                or ports.read_policy_generation() != generation
                or workspace.read_deployment() != deployment
            ):
                raise _deny()
            approval()
            read_base()
            admitted_plan()
            return result
    except Exception:
        raise _deny() from None


def prepare_managed_five_key_mailbox(host, *, scope, read_scope, clock, issued_at, expires_at):
    """Prepare the redacted mailbox on an existing authenticated deployment."""
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer.portable_native_setup_display import _utc

    with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:
        deployment = workspace.read_key_deployment()
        request = dict(
            operation=pipe.PREPARE,
            scope=scope,
            issued_at=issued_at.isoformat(),
            expires_at=min(expires_at, _utc(deployment['expires_at'])).isoformat(),
            intent_wire=None,
        )
        return pipe.invoke_mailbox_operator(
            request,
            read_scope=read_scope,
            read_deployment=workspace.read_key_deployment,
            read_prepared=None,
            clock=clock,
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
                read_deployment=workspace.read_key_deployment,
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
            read_deployment=workspace.read_key_deployment,
            read_prepared=read_prepared,
            clock=clock,
        )


FIVE_KEY_SELECTION_SCHEMA = 'kaori.automation.native_five_key_source_selection.v1'


@dataclass(frozen=True, slots=True, repr=False)
class PublicFiveKeySourceSelection:
    statement: bytes
    fingerprint: str
    offer: bytes

    def presentation(self):
        return {
            'state': 'source_selection_prepared',
            'key_count': 5,
            'provider_count': 4,
            'authority_count': 1,
            'key_creation_authorized': False,
            'provider_registration_authorized': False,
            'execution_authorized': False,
            'mutation_authorized': False,
            'full_preflight_verified': False,
        }


def prepare_public_five_key_source_selection(
    host,
    *,
    read_scope,
    read_members,
    read_vmware_pins,
    read_assets,
    read_binding,
    clock,
    issued_at,
    expires_at,
    parallel_bindings=False,
):
    """Derive (never sign or publish) the exact public source selection.

    All input readers belong to the independently authenticated installer.
    The current committed deployment, fixed VMware observation, exact native
    bindings and the installed permit are re-read before returning. Unlike
    the previous consumer, the caller supplies no self-asserted fingerprints.
    An unsigned selection is never a valid mailbox or key authorization.
    """
    from dataclasses import asdict
    from datetime import timedelta

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import native_five_key_offer as key_offer
    from scripts.devcontainer import native_five_key_review as cohort
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
    from scripts.devcontainer.native_public_review_primitives import _scope_valid
    from scripts.devcontainer.portable_native_setup_display import _hex

    try:
        scope, permit, pin = read_scope(), host.permit, host.pin
        if (
            not _scope_valid(scope)
            or type(pin) is not bytes
            or len(pin) != 32
            or not _hex(permit.evidence_ref)
            or (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
            != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            or not issued_at <= clock() < expires_at <= min(permit.expires_at, issued_at + timedelta(minutes=15))
        ):
            raise _deny()
        members = vmware._members(read_members())
        pins = read_vmware_pins()
        if type(pins) is not tuple or len(pins) != 2 or not all(_hex(p) for p in pins):
            raise _deny()

        def current_scope():
            if (
                host.permit != permit
                or host.pin != pin
                or read_scope() != scope
                or vmware._members(read_members()) != members
                or read_vmware_pins() != pins
                or not issued_at <= clock() < expires_at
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
                members, expected_implementation=pins[0], expected_powershell_sha256=pins[1]
            )
            if (
                type(observed) is not vmware.VMwareSource
                or observed.members != members
                or observed.forwarding != 'unknown'
                or observed.complete_enforcement is not False
            ):
                raise _deny()
            current_scope()
            return observed

        with ManagedNativeOwnerWorkspaceRead(host, scope=asdict(scope), clock=clock) as workspace:
            deployment = workspace.read_key_deployment()

            def current_deployment():
                current_scope()
                refreshed = workspace.read_key_deployment()
                if refreshed != deployment:
                    raise _deny()
                return refreshed

            def current_owner():
                workspace._current()
                current_scope()
                return pin

            prepared = cohort.prepare_current_five_key_offer(
                scope=scope,
                read_scope=current_scope,
                read_source=current_source,
                read_deployment=current_deployment,
                read_deployment_owner=current_owner,
                read_assets=current_assets,
                read_binding=read_binding,
                clock=clock,
                issued_at=issued_at,
                expires_at=expires_at,
                parallel_bindings=parallel_bindings,
            )
            plan = prepared.intent.authority_plan
            statement = canonical(
                dict(
                    schema=FIVE_KEY_SELECTION_SCHEMA,
                    scope=asdict(scope),
                    permit_evidence_ref=permit.evidence_ref,
                    members=[asdict(m) for m in members],
                    vmware_implementation=pins[0],
                    powershell_sha256=pins[1],
                    network_source_fingerprint=plan.source.source_fingerprint,
                    source_fingerprints=dict(prepared.intent.source_fingerprints),
                    issued_at=plan.issued_at.isoformat(),
                    expires_at=plan.expires_at.isoformat(),
                    **{flag: False for flag in key_offer.FLAGS},
                )
            )
            if len(statement) > 3500 or current_source() != plan.source:
                raise _deny()
            current_deployment()
            current_scope()
            return PublicFiveKeySourceSelection(statement, sha256(statement).hexdigest(), prepared.offer_wire)
    except Exception:
        raise _deny() from None


def issue_public_five_key_source_selection(host, review, *, read_approval, **ports):
    """Fixed-schema public evidence signature after exact native owner consent.

    This does not create/authorize any key or grant. The installer retains
    signed public selection only within existing deployment owner custody.
    An uncertain partial signing attempt holds; exact complete readback is
    idempotent until the original selection expires.
    """
    import fcntl
    import json

    from scripts.devcontainer import managed_issuer_host_controller as signer
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

    fd = None
    try:
        if (
            type(review) is not PublicFiveKeySourceSelection
            or sha256(review.statement).hexdigest() != review.fingerprint
            or read_approval() != review.fingerprint
        ):
            raise _deny()
        pin, directory, permit = host.pin, host.directory, host.permit
        body = json.loads(review.statement)
        if body.get('schema') != FIVE_KEY_SELECTION_SCHEMA or canonical(body) != review.statement:
            raise _deny()
        from scripts.devcontainer.portable_native_setup_display import _utc

        def fresh():
            if (
                host.pin != pin
                or host.permit != permit
                or host.directory != directory
                or body['permit_evidence_ref'] != permit.evidence_ref
                or read_approval() != review.fingerprint
                or not _utc(body['issued_at']) <= ports['clock']() < _utc(body['expires_at']) <= permit.expires_at
            ):
                raise _deny()

        fd = signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def bound(*, full=False):
            info, path = os.fstat(fd), directory.lstat()
            if (
                host.pin != pin
                or host.directory != directory
                or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
                or signer._pin(fd) != pin
                or read_approval() != review.fingerprint
                or (full and prepare_public_five_key_source_selection(host, **ports) != review)
            ):
                raise _deny()
            fresh()

        # The first complete cohort qualification must be under this exact
        # signer lock. An additional unlocked full read is redundant.
        bound(full=True)
        prefix = 'native-five-key-selection-' + review.fingerprint
        pending, receipt, verified = prefix + '.pending', prefix + '.json', prefix + '.verified'
        claim = canonical(
            dict(
                schema='kaori.automation.native_five_key_selection_attempt.v1',
                selection_fingerprint=review.fingerprint,
                owner_public_key=pin.hex(),
            )
        )

        def read_completed():
            raw = signer._read(fd, receipt, 4096)
            if (
                signer._read(fd, pending, 4096) != claim
                or signer._read(fd, verified, 64) != sha256(raw).hexdigest().encode('ascii')
                or canonical(_verify_envelope(raw, pin)) != review.statement
            ):
                raise _deny()
            bound(full=True)
            return raw

        existing = set(os.listdir(fd)) & {pending, receipt, verified}
        if existing:
            if existing != {pending, receipt, verified}:
                raise _deny()
            return read_completed()
        journal._create(fd, pending, claim)
        bound(full=True)
        if signer._read(fd, pending, 4096) != claim:
            raise _deny()
        fresh()
        signature = signer.sign_with_existing_host_key(directory, review.statement, pin)
        raw = canonical(dict(payload=body, signature=signature.hex()))
        if canonical(_verify_envelope(raw, pin)) != review.statement:
            raise _deny()
        bound(full=True)
        journal._create(fd, receipt, raw)
        bound(full=True)
        if signer._read(fd, pending, 4096) != claim or signer._read(fd, receipt, 4096) != raw:
            raise _deny()
        fresh()
        journal._create(fd, verified, sha256(raw).hexdigest().encode('ascii'))
        return read_completed()
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_committed_five_key_source_selection(host, review, *, read_approval, clock):
    """Read exactly one completed public selection; absence never invokes signing."""
    import fcntl
    import json

    from scripts.devcontainer import managed_issuer_host_controller as signer
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
    from scripts.devcontainer.portable_native_setup_display import _utc

    fd = None
    try:
        if (
            type(review) is not PublicFiveKeySourceSelection
            or sha256(review.statement).hexdigest() != review.fingerprint
        ):
            raise _deny()
        body = json.loads(review.statement)
        pin, permit, directory = host.pin, host.permit, host.directory

        def current():
            if (
                host.pin != pin
                or host.permit != permit
                or host.directory != directory
                or body.get('schema') != FIVE_KEY_SELECTION_SCHEMA
                or body['permit_evidence_ref'] != permit.evidence_ref
                or (
                    body['scope']['project'],
                    body['scope']['cluster'],
                    body['scope']['source'],
                    body['scope']['image'],
                    body['scope']['connection_id'],
                )
                != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
                or read_approval() != review.fingerprint
                or not _utc(body['issued_at']) <= clock() < _utc(body['expires_at']) <= permit.expires_at
            ):
                raise _deny()

        current()
        fd = signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        prefix = 'native-five-key-selection-' + review.fingerprint
        claim = canonical(
            dict(
                schema='kaori.automation.native_five_key_selection_attempt.v1',
                selection_fingerprint=review.fingerprint,
                owner_public_key=pin.hex(),
            )
        )
        raw = signer._read(fd, prefix + '.json', 4096)
        info, path = os.fstat(fd), directory.lstat()
        if (
            signer._pin(fd) != pin
            or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
            or signer._read(fd, prefix + '.pending', 4096) != claim
            or signer._read(fd, prefix + '.verified', 64) != sha256(raw).hexdigest().encode('ascii')
            or canonical(_verify_envelope(raw, pin)) != review.statement
        ):
            raise _deny()
        current()
        return raw
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def prepare_selected_five_key_review(
    host,
    *,
    read_selection,
    read_scope,
    read_assets,
    read_binding,
    clock,
    parallel_bindings=False,
    legacy_subject_ref=None,
    read_legacy_subject_approval=None,
):
    """One installer selection, one authenticated workspace, two fixed public operations.

    A signed selection is a pin to actual independent source readers, not a
    grant or provisioning approval. Re-read it at every boundary. VMware is
    observed through the fixed native implementation; neither a supplied
    observation nor arbitrary App data may stand in for that read.
    """
    from dataclasses import asdict, replace
    from datetime import timedelta

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import native_five_key_mailbox_transport as pipe
    from scripts.devcontainer import native_five_key_offer as key_offer
    from scripts.devcontainer import native_five_key_review as cohort
    from scripts.devcontainer.combined_linux_native_sources import PURPOSES
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.native_public_review_primitives import NativeWitnessScope, _scope_valid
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
            deployment = workspace.read_key_deployment()

            def current_deployment():
                current_scope()
                observed = workspace.read_key_deployment()
                if observed != deployment:
                    raise _deny()
                return observed

            def owner_pin():
                workspace._current()
                current_scope()
                return pin

            legacy_binding = None
            if (legacy_subject_ref is None) != (read_legacy_subject_approval is None):
                raise _deny()
            if legacy_subject_ref is not None:
                from scripts.devcontainer import native_existing_custody_selection as legacy

                approval_ref = legacy.subject_approval_ref(
                    scope=asdict(scope),
                    permit_ref=permit.evidence_ref,
                    source_selection_wire=selection_wire,
                    subject_ref=legacy_subject_ref,
                )
                legacy_binding = key_offer.qualify_legacy_binding(
                    dict(
                        mode=key_offer.LEGACY_MODE,
                        operator_subject_ref=legacy_subject_ref,
                        permit_ref=permit.evidence_ref,
                        subject_approval_ref=approval_ref,
                    )
                )

            def prepare_for(review_issued, review_expires, approval_expires_at=None):
                prepared = cohort.prepare_current_five_key_offer(
                    scope=scope,
                    read_scope=current_scope,
                    read_source=current_source,
                    read_deployment=current_deployment,
                    read_deployment_owner=owner_pin,
                    read_assets=current_assets,
                    read_binding=read_binding,
                    clock=clock,
                    issued_at=review_issued,
                    expires_at=review_expires,
                    approval_expires_at=approval_expires_at,
                    parallel_bindings=parallel_bindings,
                    **({'legacy_binding': legacy_binding} if legacy_binding is not None else {}),
                )
                current_scope()  # The signed selection is still required through publication.
                if dict(prepared.intent.source_fingerprints) != payload['source_fingerprints']:
                    raise _deny()
                return prepared

            prepared = prepare_for(issued, expires)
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
            if prepared_mailbox != pipe.expected_result(request, None):
                raise _deny()

            # Native selection/signing and mailbox preparation do not consume
            # the human decision window. Mint one distinct, fixed review intent
            # only now, without extending the signed selection's own deadline.
            current_scope()
            review_issued = clock()
            review_expires = min(
                review_issued + timedelta(minutes=15), permit.expires_at, _utc(deployment['expires_at'])
            )

            approval_expires = None
            if legacy_binding is not None:
                upper = min(review_expires + timedelta(minutes=30), permit.expires_at, _utc(deployment['expires_at']))
                if upper > review_expires:
                    approval_expires, review_expires = review_expires, upper
                else:
                    raise _deny()

            def read_prepared():
                return prepare_for(review_issued, review_expires, approval_expires)

            # The fresh independently derived timed review also performs the
            # post-mailbox qualification. Compare every original untimed
            # cohort field instead of repeating a full read just to recreate
            # the obsolete preparation clock.
            refreshed = read_prepared()
            before, after = prepared.intent, refreshed.intent
            if (
                replace(
                    before.authority_plan,
                    issued_at=after.authority_plan.issued_at,
                    expires_at=after.authority_plan.expires_at,
                    fingerprint=after.authority_plan.fingerprint,
                    approval_expires_at=after.authority_plan.approval_expires_at,
                )
                != after.authority_plan
                or replace(before, authority_plan=after.authority_plan, fingerprint=after.fingerprint) != after
            ):
                raise _deny()
            prepared = refreshed
            public = key_offer.parse_key_offer(prepared.offer_wire, now=clock())
            publish_request = dict(
                request,
                issued_at=public['issued_at'],
                expires_at=public['expires_at'],
                operation=pipe.PUBLISH,
                intent_wire=cohort.public_intent_wire(prepared.intent).hex(),
            )
            legacy_ports = {}
            if (legacy_subject_ref is None) != (read_legacy_subject_approval is None):
                raise _deny()
            if legacy_subject_ref is not None:
                from scripts.devcontainer import native_existing_custody_selection as legacy
                from scripts.devcontainer import native_existing_custody_windows as windows
                from scripts.devcontainer.managed_issuer_host_controller import sign_with_existing_host_key
                from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

                approval_ref = legacy.subject_approval_ref(
                    scope=asdict(scope),
                    permit_ref=permit.evidence_ref,
                    source_selection_wire=selection_wire,
                    subject_ref=legacy_subject_ref,
                )

                def approved_subject():
                    current_scope()
                    if (
                        not callable(read_legacy_subject_approval)
                        or read_legacy_subject_approval() != approval_ref
                        or windows.current_windows_subject_ref() != legacy_subject_ref
                    ):
                        raise _deny()

                approved_subject()

                def sign_selection(body):
                    approved_subject()
                    if body != canonical(
                        legacy.payload(
                            prepared.offer_wire,
                            permit_ref=permit.evidence_ref,
                            owner_pin=pin,
                            subject_ref=legacy_subject_ref,
                            now=clock(),
                        )
                    ):
                        raise _deny()
                    return sign_with_existing_host_key(host.directory, body, pin)

                legacy_wire = legacy.signed_selection(
                    prepared.offer_wire,
                    permit_ref=permit.evidence_ref,
                    owner_pin=pin,
                    subject_ref=legacy_subject_ref,
                    now=clock(),
                    sign=sign_selection,
                )

                def read_legacy():
                    approved_subject()
                    legacy.verify_selection(
                        legacy_wire, prepared.offer_wire, owner_pin=pin, permit_ref=permit.evidence_ref, now=clock()
                    )
                    return legacy_wire

                publish_request['operation'] = pipe.PUBLISH_LEGACY
                publish_request['legacy_selection_wire'] = read_legacy().hex()
                publish_request['legacy_binding'] = legacy_binding
                legacy_ports = dict(read_legacy_selection=read_legacy)
            result = pipe.invoke_mailbox_operator(
                publish_request,
                read_scope=read_wire_scope,
                read_deployment=current_deployment,
                read_prepared=read_prepared,
                clock=clock,
                **legacy_ports,
            )
            if result != pipe.expected_result(publish_request, prepared.offer_wire) or read_prepared() != prepared:
                raise _deny()
            return result
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class ManagedApprovedFiveKeyReview:
    prepared: PreparedFiveKeyOffer
    approval_wire: bytes


def prepare_managed_approved_five_key_review(
    host,
    *,
    scope,
    offer_fingerprint,
    read_scope,
    read_members,
    read_vmware_pins,
    read_assets,
    read_binding,
    clock,
    parallel_bindings=False,
    legacy_selection_wire=None,
):
    """Read-only bridge from committed dual review to exact current native intent.

    The old public source selection is not an approval and is not replayed.
    A fixed protected workspace read returns the actual canonical offer and
    exact two committed actor decisions, or nothing. Re-derive the native
    cohort with that offer's fixed clock. No signing, key creation, or dispatch.
    """
    from dataclasses import asdict

    from scripts.devcontainer import combined_vmware_network_source as vmware
    from scripts.devcontainer import native_five_key_offer as key_offer
    from scripts.devcontainer import native_five_key_review as cohort
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
    from scripts.devcontainer.native_public_review_primitives import _scope_valid
    from scripts.devcontainer.portable_native_setup_display import _utc

    try:
        permit, pin = host.permit, host.pin
        if (
            not _scope_valid(scope)
            or not key_offer._hex(offer_fingerprint)
            or type(pin) is not bytes
            or len(pin) != 32
            or (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
            != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            or not clock() < permit.expires_at
            or read_scope() != scope
        ):
            raise _deny()
        scope_wire = asdict(scope)
        with ManagedNativeOwnerWorkspaceRead(host, scope=scope_wire, clock=clock) as workspace:

            def approved_context():
                if legacy_selection_wire is None:
                    return workspace.read_key_approved_context(offer_fingerprint)
                value = workspace.read_existing_development_custody_approval(offer_fingerprint)
                if value is None or value[2] != legacy_selection_wire:
                    raise _deny()
                return value[:2]

            approved = approved_context()
            if approved is None:
                return None
            raw, decision = _qualify_approved_key_context(
                dict(offer_wire=approved[0].hex(), approval=approved[1]),
                scope=scope_wire,
                fingerprint=offer_fingerprint,
                now=clock(),
            )
            decision_wire = canonical(decision)
            data = key_offer.parse_key_offer(raw, now=clock())
            issued, expires = _utc(data['issued_at']), _utc(data['expires_at'])
            members = vmware._members(read_members())
            pins = read_vmware_pins()
            if (
                data['deployment_ref'] != permit.deployment_ref
                or data['source_owner_id'] != permit.source_owner_id
                or data['checker_id'] != permit.checker_id
                or expires > permit.expires_at
                or type(pins) is not tuple
                or len(pins) != 2
                or not all(key_offer._hex(v) for v in pins)
            ):
                raise _deny()

            def current_scope():
                if (
                    host.permit != permit
                    or host.pin != pin
                    or read_scope() != scope
                    or vmware._members(read_members()) != members
                    or read_vmware_pins() != pins
                    or not issued <= clock() < expires <= permit.expires_at
                ):
                    raise _deny()
                return scope

            deployment = workspace.read_key_deployment()
            if any(
                data[k] != deployment[k]
                for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
            ) or expires > _utc(deployment['expires_at']):
                raise _deny()

            def current_deployment():
                current_scope()
                value = workspace.read_key_deployment()
                if value != deployment:
                    raise _deny()
                return value

            def owner_pin():
                workspace._current()
                current_scope()
                return pin

            def current_assets():
                current_scope()
                assets = tuple(sorted(read_assets()))
                if assets != tuple(m.asset_id for m in members):
                    raise _deny()
                return assets

            def current_source():
                current_scope()
                source = vmware.read_vmware_source(
                    members, expected_implementation=pins[0], expected_powershell_sha256=pins[1]
                )
                if (
                    type(source) is not vmware.VMwareSource
                    or source.members != members
                    or source.source_fingerprint != data['network_source_fingerprint']
                    or source.forwarding != 'unknown'
                    or source.complete_enforcement is not False
                ):
                    raise _deny()
                current_scope()
                return source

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
                approval_expires_at=_utc(data['approval_expires_at']) if 'approval_expires_at' in data else None,
                parallel_bindings=parallel_bindings,
                **({'legacy_binding': data['legacy_custody_binding']} if legacy_selection_wire is not None else {}),
            )
            latest = approved_context()
            if (
                prepared.offer_wire != raw
                or prepared.intent.fingerprint != data['intent_fingerprint']
                or latest is None
                or latest[0] != raw
                or canonical(latest[1]) != decision_wire
                or current_deployment() != deployment
                or current_scope() != scope
            ):
                raise _deny()
            return ManagedApprovedFiveKeyReview(prepared, decision_wire)
    except Exception:
        raise _deny() from None
