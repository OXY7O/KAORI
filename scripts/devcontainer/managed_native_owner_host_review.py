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
