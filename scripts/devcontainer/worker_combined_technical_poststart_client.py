"""Source-only exact post-start ports for the single combined parent.

Calls use protected owner/reviewer transports, never direct grants or material.
Uncertain commits are propagated; every successful stage is independently read.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome
from app.bootstrap.combined_technical_poststart_operator import (
    CombinedMaterialOwnerReadback,
    CombinedTerminalReadback,
    poststart_request_wire,
)
from scripts.devcontainer.worker_combined_technical_parent import CombinedCommittedResult, CombinedOwnerReply
from scripts.devcontainer.worker_combined_technical_poststart_transport import (
    invoke_combined_poststart_owner,
    invoke_replacement_reviewer,
)


class CombinedPostStartClient:
    """Deployment-owned adapter, bound to one exact observed start.

    The supervisor supplies the existing locked role binding and independently
    read installed pins. Cold dispatch is source fallback for qualification
    only; a live supervisor must prewarm the same bounded fixed roles.
    """

    def __init__(
        self,
        bound,
        basis,
        started,
        *,
        read_pins,
        exchange=None,
        clock=lambda: datetime.now(UTC),
        capture_terminal=False,
    ):
        if (
            type(capture_terminal) is not bool
            or basis.operation != 'read-start'
            or basis.attempt != started.attempt
            or basis.start.started_at != started.started_at
        ):
            raise ValueError('Exact current combined start required')
        self.bound, self.basis, self.started = bound, basis, started
        self.read_pins, self.exchange, self.clock = read_pins, exchange, clock
        self.replacement = None
        self._material = None
        self.result = None
        self.result_wire = None
        self.removed = None
        self.closed = False
        self.phase = 'replacement'
        self.material_nonces = set()
        self.capture_terminal = capture_terminal
        self.terminal_review_request = None

    def _request(self, operation, **kw):
        return poststart_request_wire(operation, self.basis, self.started, **kw)

    def _owner(self, raw, **kw):
        return invoke_combined_poststart_owner(
            self.bound, raw, read_pins=self.read_pins, clock=self.clock, exchange=self.exchange, **kw
        )

    def _stop(self, outcome):
        self.closed = True
        return CombinedOwnerReply(outcome.status, None)

    def _opened(self, opened):
        return opened.start == self.basis.start and opened.observation == self.basis.start.observation

    def read_started(self, opened):
        if self.closed or self.phase != 'replacement' or not self._opened(opened):
            return None
        result = self._owner(self._request('read-confirmed-start'))
        if result.status != 'current' or result.value != self.started:
            self.closed = True
            return None
        return result.value

    def replace(self, opened, started):
        if self.closed or self.phase != 'replacement' or started != self.started or not self._opened(opened):
            return CombinedOwnerReply('refused', None)
        raw = self._request('review-replacement')
        owner_replies = []
        reviewed = self._owner(raw, capture_current=lambda nonce, wire: owner_replies.append((nonce, wire)))
        if reviewed.status != 'current' or len(owner_replies) != 1:
            return self._stop(reviewed)
        approved = invoke_replacement_reviewer(
            self.bound, raw, *owner_replies[0], read_pins=self.read_pins, clock=self.clock, exchange=self.exchange
        )
        if approved is None:
            return self._stop(VerifiedOwnerOutcome('refused'))
        result = self._owner(approved)
        if result.status != 'committed' or result.value is None:
            return self._stop(result)
        self.replacement = result.value
        self.phase = 'material'
        return CombinedOwnerReply('committed', self.replacement)

    def read_replacement(self, opened):
        if self.closed or self.replacement is None or not self._opened(opened):
            return None
        result = self._owner(self._request('read-replacement', replacement_proof=self.replacement))
        if result.status != 'current' or result.value != self.replacement:
            self.closed = True
            return None
        return result.value

    def material(self, opened, replacement):
        if self.closed or self.phase != 'material' or replacement != self.replacement or not self._opened(opened):
            return CombinedOwnerReply('refused', None)
        result = self._owner(self._request('material', replacement_proof=replacement))
        if result.status != 'committed' or type(result.value) is not CombinedMaterialOwnerReadback:
            return self._stop(result)
        self._material = result.value
        self.phase = 'result'
        return CombinedOwnerReply('committed', self._material.receipt)

    def read_material(self, opened):
        if self.closed or self._material is None or not self._opened(opened):
            return None
        current = self._owner(self._request('read-material', replacement_proof=self.replacement))
        if current.status != 'current' or current.value != self._material:
            self.closed = True
            return None
        return current.value.plan, current.value.receipt

    def material_current_proof(self, opened, plan, receipt, replacement, *, broker_pin, nonce):
        from app.infrastructure_automation.remote_combined_technical_broker import verify_combined_material_read_proof
        from app.infrastructure_automation.remote_runtime_measurement import _digest
        from scripts.devcontainer.worker_combined_technical_material_transport import (
            decode_proof,
            material_review_input,
        )

        if (
            self.closed
            or self.exchange is None
            or self.phase != 'result'
            or self._material is None
            or not self._opened(opened)
            or (plan, receipt) != (self._material.plan, self._material.receipt)
            or replacement != self.replacement
            or not _digest(nonce)
            or nonce in self.material_nonces
            or len(self.material_nonces) >= 64
        ):
            return None
        self.material_nonces.add(nonce)
        try:
            body = self._request('read-material', replacement_proof=replacement)
            replies = []
            result = self._owner(body, capture_current=lambda n, w: replies.append((n, w)))
            if result.status != 'current' or result.value != self._material or len(replies) != 1:
                raise ValueError()
            n, wire = replies[0]
            raw = self.exchange(
                'combined-material-current-review',
                material_review_input(body, n, wire, broker_pin=broker_pin, nonce=nonce),
                20,
                nonce,
            )
            proof = decode_proof(raw)
            if proof is None or not verify_combined_material_read_proof(
                proof,
                binding=self.basis.admission.binding,
                targets=self.basis.admission.targets,
                plan=plan,
                receipt=receipt,
                replacement=replacement,
                reviewer_key=self.basis.admission.authority.reviewer_key,
                project=self.bound.project,
                broker_public_sha256=broker_pin,
                nonce=nonce,
                now=self.clock(),
            ):
                raise ValueError()
            return proof
        except Exception:
            self.closed = True
            return None

    def current_authority(self):
        if self.closed:
            return None
        authority = self.basis.admission.authority
        if self.replacement is None:
            return authority
        current = self._owner(self._request('read-replacement', replacement_proof=self.replacement))
        if current.status != 'current' or current.value != self.replacement:
            self.closed = True
            return None
        return replace(authority, replacement_evidence=self.replacement)

    def commit_result(self, opened, receipt, wire, removal):
        if (
            self.closed
            or self.phase != 'result'
            or self._material is None
            or receipt != self._material.receipt
            or not self._opened(opened)
        ):
            return CombinedOwnerReply('refused', None)
        result = self._owner(
            self._request(
                'result', replacement_proof=self.replacement, receipt=receipt, result_wire=wire, removed=removal
            )
        )
        if result.status != 'committed' or type(result.value) is not CombinedTerminalReadback:
            return self._stop(result)
        self.phase = 'terminal'
        self.result = result.value
        self.result_wire = wire
        self.removed = removal
        return CombinedOwnerReply('committed', self.result.result_fingerprint)

    def read_result(self, fingerprint):
        if (
            self.closed
            or self.phase != 'terminal'
            or self.result is None
            or fingerprint != self.result.result_fingerprint
        ):
            return None
        raw = self._request(
            'read-result',
            replacement_proof=self.replacement,
            receipt=self._material.receipt,
            result_wire=self.result_wire,
            removed=self.removed,
        )
        result = self._owner(raw)
        self.closed = True
        if result.status != 'current' or result.value != self.result:
            return None
        if self.capture_terminal:
            # Retain only the already verified strict read-result request, not
            # the native transport proof or the material plan. No new read,
            # signer, expiry extension, or change to the commit outcome.
            self.terminal_review_request = raw
        return CombinedCommittedResult(self.result.job_public_id, self.result.result_fingerprint)
