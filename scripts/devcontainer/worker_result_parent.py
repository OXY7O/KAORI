"""Fixed parent protocol for one already committed, closed remote-facts launch.

The deployment adapter owns Docker identity, independent observation, bounded
pipe I/O and isolated role transport. This module owns the ordering and
currentness of their exact evidence, not native enrollment or live dispatch.
No arbitrary command, extension of authority, grant restore or retry.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.bootstrap.remote_ssh_material_operator import MaterialHost, MaterialUseReceipt, decode_material_plan
from app.bootstrap.result_failure_operator import ResultClosure
from app.bootstrap.result_key_operator import (
    ResultKeyContext,
    context_wire,
    decode_result_context,
    valid_result_context,
)
from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerOutcome, OwnerRequest, _valid_launch
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest, _time
from scripts.devcontainer.preflight_refusal_stage import RefusalStage, refusal_stage, report_refusal, timing_stage
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, RoleProof, verify_role_proof
from scripts.devcontainer.worker_result_key_delivery import ResultKeyOffer, offer_statement
from scripts.devcontainer.worker_ssh_material import _material_ref


class ParentPorts(Protocol):
    """Only protected deployment-owned adapters; never take ports from a request."""

    def open(self, context: ResultKeyContext, deadline: datetime) -> None: ...
    def receive(self, deadline: datetime) -> dict: ...
    def send(self, frame: dict, deadline: datetime) -> None: ...
    def deliver(self, context: ResultKeyContext, observed_offer: ResultKeyOffer) -> bool: ...
    def owner(self, request: OwnerRequest) -> OwnerOutcome: ...
    def start_proof(self, context: ResultKeyContext) -> RoleProof | None: ...
    def material_proof(self, context: ResultKeyContext, wire: bytes, challenge_nonce: str) -> RoleProof | None: ...
    def activate(self, hosts: tuple[MaterialHost, ...], *, deadline: datetime) -> bool: ...
    def verify_active(self, hosts: tuple[MaterialHost, ...]) -> bool: ...
    def finish(self, deadline: datetime) -> bool: ...
    def remove(self, reason: str) -> ResultClosure | None: ...
    def failure(self, context: ResultKeyContext, closure: ResultClosure) -> OwnerOutcome: ...


_AMBIGUOUS = ('commit-unknown', 'committed-unverified')


def _deny() -> ValueError:
    return ValueError('Protected result parent refused')


def _proof_packet(proof: RoleProof) -> dict:
    return {'statement': proof.statement.hex(), 'signature': proof.signature.hex(), 'nonce': proof.nonce}


def _hex(raw: str, *, size: int | None = None) -> bytes:
    if type(raw) is not str or not 0 < len(raw) <= 32768:
        raise _deny()
    data = bytes.fromhex(raw)
    if data.hex() != raw or (size is not None and len(data) != size):
        raise _deny()
    return data


def run_committed_attempt(
    p: PrincipalAppointment,
    queued: ResultKeyContext,
    launch: LaunchIdentity,
    ports: ParentPorts,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    trace: bool = False,
) -> OwnerOutcome:
    """Use only the known queued context returned by the committed activation.

    Every write is one attempt. Unknown commit outcome forbids further owner
    writes, including failure closure. Exact local removal is mandatory even
    after expiry. It does not assert remote SSH cessation.
    """
    context = queued
    deadline = queued.expires_at
    uncertainty: OwnerOutcome | None = None
    closure: ResultClosure | None = None
    removal_attempted = False
    reason = 'denied'

    def timed_operation(stage, method, *args, **kwargs):
        with timing_stage(stage, deadline=deadline, enabled=trace, clock=clock):
            return method(*args, **kwargs)

    def current() -> None:
        if not valid_result_context(p, context, now=clock()) or context.expires_at != deadline:
            raise _deny()

    def receive(kind: str, fields: set[str]) -> dict:
        current()
        frame = ports.receive(deadline)
        current()
        if type(frame) is not dict or set(frame) != fields | {'kind'} or frame['kind'] != kind:
            raise _deny()
        return frame

    def send(frame: dict) -> None:
        current()
        ports.send(frame, deadline)
        current()

    def owner(operation: str, payload: bytes = b'') -> OwnerOutcome:
        nonlocal uncertainty
        current()
        request = OwnerRequest(operation, launch, context.scope, context_wire(context), payload)
        try:
            stage = {
                'start': RefusalStage.RESULT_START,
                'material': RefusalStage.MATERIAL_STAGE,
                'read-material': RefusalStage.MATERIAL_READ,
                'result': RefusalStage.RESULT_COMMIT,
            }[operation]
            outcome = timed_operation(stage, ports.owner, request)
        except Exception:
            if operation != 'read-material':
                uncertainty = OwnerOutcome('commit-unknown')
            raise _deny() from None
        if outcome.status in _AMBIGUOUS:
            uncertainty = OwnerOutcome(outcome.status, outcome.fingerprint)
            raise _deny()
        expected = 'current' if operation == 'read-material' else 'committed'
        if outcome.status != expected:
            if trace:
                report_refusal(stage)
            if outcome.status != 'refused' and operation != 'read-material':
                uncertainty = OwnerOutcome('commit-unknown')
            raise _deny()
        if not _digest(outcome.fingerprint) or type(outcome.private_wire) is not bytes:
            if operation != 'read-material':
                uncertainty = OwnerOutcome('committed-unverified', outcome.fingerprint)
            raise _deny()
        return outcome

    def remove() -> ResultClosure | None:
        nonlocal removal_attempted
        if removal_attempted:
            return closure
        removal_attempted = True
        try:
            value = timed_operation(RefusalStage.RESULT_REMOVE, ports.remove, reason)
            if (
                type(value) is ResultClosure
                and value.container_id == launch.container_id
                and value.launch_nonce == launch.launch_nonce
                and value.reason == reason
                and value.local_removed is True
                and value.remote_cessation_verified is False
            ):
                return value
        except Exception:
            pass
        return None

    if (
        not _valid_launch(launch)
        or not valid_result_context(p, queued, now=clock())
        or queued.started_at is not None
        or (launch.task_id, launch.launch_nonce) != (queued.scope['task_id'], queued.scope['launch_nonce'])
    ):
        return OwnerOutcome('refused')

    try:
        timed_operation(RefusalStage.RESULT_OPEN, ports.open, context, deadline)
        frame = receive('result-key-offer', {'public_key', 'proof'})
        offer = ResultKeyOffer(_hex(frame['public_key'], size=32), _hex(frame['proof'], size=64))
        if offer.public_key in (p.runtime_root, p.review_root, p.reviewer_key, p.observer_key, p.provenance_key):
            raise _deny()
        Ed25519PublicKey.from_public_bytes(offer.public_key).verify(
            offer.proof, offer_statement(queued, offer.public_key)
        )
        if not timed_operation(RefusalStage.RESULT_KEY, ports.deliver, context, offer):
            raise _deny()
        send({'kind': 'receipt-ready'})
        frame = receive('worker-start-proof', {'proof'})
        started = owner('start', _hex(frame['proof'], size=64))
        observed = decode_result_context(started.private_wire or b'', p, queued.scope, now=clock())
        if (
            observed is None
            or observed.started_at is None
            or observed.start_fingerprint != started.fingerprint
            or replace(observed, started_at=None, start_fingerprint=None) != queued
        ):
            uncertainty = OwnerOutcome('committed-unverified', started.fingerprint)
            raise _deny()
        context = observed
        proof = timed_operation(RefusalStage.RESULT_START_PROOF, ports.start_proof, context)
        if (
            proof is None
            or proof.nonce != launch.launch_nonce
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='confirm-result-start',
                content_ref=sha256(context_wire(context)).hexdigest(),
                nonce=proof.nonce,
                now=clock(),
            )
        ):
            raise _deny()
        send({'kind': 'start-confirmed', 'context': context_wire(context).hex(), 'proof': _proof_packet(proof)})
        staged = owner('material')
        material = owner('read-material')
        with (
            refusal_stage(RefusalStage.MATERIAL_PLAN_VALIDATION, enabled=trace),
            timing_stage(RefusalStage.MATERIAL_PLAN_VALIDATION, deadline=deadline, enabled=trace, clock=clock),
        ):
            if (material.fingerprint, material.private_wire) != (staged.fingerprint, staged.private_wire):
                raise _deny()
            raw = material.private_wire
            assert raw is not None
            body = json.loads(raw)
            plan = decode_material_plan(_hex(body['plan']), context, now=clock())
            item = body['receipt']
            expiry = _time(item['expires_at'])
            if (
                plan is None
                or expiry != plan.expires_at
                or item['fingerprint'] != material.fingerprint
                or item['plan_fingerprint'] != sha256(_hex(body['plan'])).hexdigest()
                or item['job_public_id'] != context.binding.job_public_id
                or set(item) != {'fingerprint', 'plan_fingerprint', 'job_public_id', 'expires_at'}
                or set(body) != {'schema', 'receipt', 'plan'}
                or body['schema'] != 'kaori.automation.committed_material_use.v1'
                or canonical_statement(body) != raw
            ):
                raise _deny()
            receipt = MaterialUseReceipt(
                item['fingerprint'], item['plan_fingerprint'], item['job_public_id'], plan.expires_at
            )
        current()
        if not timed_operation(
            RefusalStage.MATERIAL_GATE, ports.activate, plan.hosts, deadline=plan.expires_at
        ) or not ports.verify_active(plan.hosts):
            raise _deny()
        send({'kind': 'material-plan', 'plan': body['plan'], 'receipt': item})
        seen: set[str] = set()
        while True:
            current()
            frame = timed_operation(RefusalStage.FACTS_RECEIVE, ports.receive, deadline)
            current()
            if type(frame) is not dict or not ports.verify_active(plan.hosts):
                raise _deny()
            if set(frame) == {'kind', 'wire'} and frame['kind'] == 'signed-partial-result':
                wire = _hex(frame['wire'])
                # Never accept a result before any actual material check.
                if not seen:
                    raise _deny()
                break
            if (
                set(frame) != {'kind', 'nonce', 'use_fingerprint'}
                or frame['kind'] != 'material-currentness-request'
                or frame['use_fingerprint'] != receipt.fingerprint
                or not _digest(frame['nonce'])
                or frame['nonce'] in seen
                or len(seen) >= 16
            ):
                raise _deny()
            nonce = frame['nonce']
            seen.add(nonce)
            fresh = owner('read-material')
            if (fresh.fingerprint, fresh.private_wire) != (receipt.fingerprint, raw):
                raise _deny()
            proof = timed_operation(RefusalStage.MATERIAL_PROOF, ports.material_proof, context, raw, nonce)
            if (
                proof is None
                or proof.nonce != nonce
                or not verify_role_proof(
                    p,
                    proof.statement,
                    proof.signature,
                    role='reviewer',
                    operation='authorize-material-read',
                    content_ref=_material_ref(context, plan, receipt),
                    nonce=nonce,
                    now=clock(),
                )
            ):
                raise _deny()
            send({'kind': 'material-currentness-proof', **_proof_packet(proof)})
        reason = 'abnormal_exit'
        if not timed_operation(RefusalStage.RESULT_FINISH, ports.finish, deadline):
            raise _deny()
        reason = 'invalid_result'
        closure = remove()
        if closure is None:
            return OwnerOutcome('teardown-unverified')
        result = owner('result', wire)
        if result.private_wire != b'':
            return OwnerOutcome('committed-unverified', result.fingerprint)
        return OwnerOutcome('committed', result.fingerprint)
    except Exception:
        if clock() >= deadline and not removal_attempted:
            reason = 'timeout'
        closure = remove()
        if closure is None:
            return OwnerOutcome('teardown-unverified', uncertainty.fingerprint if uncertainty is not None else None)
        if uncertainty is not None:
            return uncertainty
        try:
            failed = timed_operation(RefusalStage.RESULT_FAILURE, ports.failure, context, closure)
            if failed.status == 'committed' and _digest(failed.fingerprint):
                return OwnerOutcome('failed-closed', failed.fingerprint)
            if failed.status in _AMBIGUOUS:
                return OwnerOutcome(failed.status, failed.fingerprint)
            return OwnerOutcome('failure-unverified')
        except Exception:
            return OwnerOutcome('commit-unknown')
