"""Single-use worker-local result key and fixed facts collection boundary.

No key export, provider read, job registration or broker publish. The caller
must independently isolate and attest the worker process, deliver exact
credential material only after start, and verify local teardown.
"""

from __future__ import annotations

import os
from dataclasses import asdict, replace
from datetime import datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.result_key_operator import ResultKeyContext, context_wire, valid_result_context
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.ephemeral_ssh import SSHMaterialTarget, prepare_ephemeral_ssh
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsReview
from app.infrastructure_automation.remote_preflight_source import prepare_remote_source_candidate
from app.infrastructure_automation.remote_result_handoff import build_remote_result_handoff
from app.infrastructure_automation.remote_result_key import _read_receipt
from app.infrastructure_automation.remote_runner_execution import _collect_supervised_native_facts
from app.infrastructure_automation.remote_runner_inputs import prepare_remote_runner_inputs
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, RoleProof, verify_role_proof
from scripts.devcontainer.worker_result_key_delivery import ResultKeyOffer, offer_statement


class ResultWorkerSession:
    """Private key originates in this exact process, never a mount or pipe."""

    def __init__(self, context: ResultKeyContext):
        self._context = context
        self._key: Ed25519PrivateKey | None = Ed25519PrivateKey.generate()
        public = self._key.public_key().public_bytes_raw()
        self._offer = ResultKeyOffer(public, self._key.sign(offer_statement(context, public)))
        self._receipt = None
        self._start: ResultKeyContext | None = None
        self._proof_sent = False

    def offer(self) -> ResultKeyOffer:
        return self._offer

    def start_proof(self, *, now: datetime) -> bytes | None:
        try:
            if (
                self._key is None
                or self._proof_sent
                or self._context.started_at is not None
                or now >= self._context.expires_at
            ):
                return None
            receipt = _read_receipt(
                self._context.binding,
                self._context.measurement,
                now=now,
                _attempt_authority=self._context.attempt_authority,
            )
            if receipt.result_key != self._offer.public_key or receipt.expires_at != self._context.expires_at:
                return None
            self._receipt = receipt
            self._proof_sent = True
            return self._key.sign(
                canonical_statement(
                    {
                        'schema': 'kaori.automation.remote_facts_start.v1',
                        'binding': asdict(self._context.binding),
                        'task_id': self._context.scope['task_id'],
                        'result_key_receipt_fingerprint': receipt.fingerprint,
                    }
                )
            )
        except Exception:
            return None

    def accept_start(
        self, p: PrincipalAppointment, context: ResultKeyContext, proof: RoleProof | None, *, now: datetime
    ) -> bool:
        try:
            if (
                self._key is None
                or not self._proof_sent
                or self._start is not None
                or proof is None
                or replace(context, started_at=None, start_fingerprint=None) != self._context
                or context.started_at is None
                or not valid_result_context(p, context, now=now)
                or proof.nonce != context.scope['launch_nonce']
                or not verify_role_proof(
                    p,
                    proof.statement,
                    proof.signature,
                    role='reviewer',
                    operation='confirm-result-start',
                    content_ref=sha256(context_wire(context)).hexdigest(),
                    nonce=proof.nonce,
                    now=now,
                )
                or _read_receipt(
                    context.binding, context.measurement, now=now, _attempt_authority=context.attempt_authority
                )
                != self._receipt
            ):
                return False
            self._start = context
            return True
        except Exception:
            return False

    def finish(self, facts: RemoteFactsReview, *, now: datetime) -> bytes | None:
        key = self._key
        self._key = None
        try:
            start = self._start
            if (
                key is None
                or start is None
                or start.started_at is None
                or not start.started_at <= now < start.expires_at
            ):
                return None
            receipt = _read_receipt(
                start.binding, start.measurement, now=now, _attempt_authority=start.attempt_authority
            )
            if receipt != self._receipt:
                return None
            wire = build_remote_result_handoff(
                facts,
                binding=start.binding,
                targets=start.targets,
                sign=key.sign,
                verification_key=key.public_key(),
                issued_at=now,
                expires_at=start.expires_at,
            )
            return (
                wire
                if _read_receipt(start.binding, start.measurement, now=now, _attempt_authority=start.attempt_authority)
                == receipt
                else None
            )
        except Exception:
            return None

    def collect(self, *, source_path: str, material: tuple[SSHMaterialTarget, ...], clock) -> bytes | None:
        """Only an independently admitted disposable worker may call this.

        Fixed source and strict SSH material are staged in private contexts.
        The outer owner must enforce PID namespace teardown even on failure.
        """
        try:
            start = self._start
            if (
                self._key is None
                or start is None
                or clock() >= start.expires_at
                or os.geteuid() == 0
                or os.getppid() != 1
                or os.getpid() == 1
            ):
                return None
            if {m.alias for m in material} != {t.alias for t in start.targets}:
                return None
            with prepare_remote_source_candidate(source_path) as source:
                if source.review.fingerprint != start.binding.source_review_fingerprint:
                    return None
                with (
                    prepare_ephemeral_ssh(material) as ssh,
                    prepare_remote_runner_inputs(source, ssh, start.targets) as inputs,
                ):
                    # Only a dedicated disposable worker may replace its ENV.
                    os.environ.clear()
                    os.environ.update(dict(inputs.replacement_environment))
                    if (
                        _read_receipt(
                            start.binding, start.measurement, now=clock(), _attempt_authority=start.attempt_authority
                        )
                        != self._receipt
                    ):
                        return None
                    facts = _collect_supervised_native_facts(
                        root=inputs.private_data_dir,
                        project=inputs.project_dir,
                        inventory=inputs.inventory,
                        targets=start.targets,
                    )
                    return self.finish(facts, now=clock())
        except Exception:
            return None
        finally:
            self._key = None

    def started_context(self) -> ResultKeyContext | None:
        """Read only the independently confirmed context; no key or token."""
        return self._start

    def collect_with_material_broker(
        self, *, appointment, plan, receipt, expected_broker_public_sha256, current_authorization, source_path, clock
    ) -> bytes | None:
        """Use only exact committed material authorization in the isolated worker."""
        try:
            if self._start is None or self._key is None or clock() >= self._start.expires_at:
                return None
            from scripts.devcontainer.worker_ssh_material import collect_worker_material

            material = collect_worker_material(
                appointment,
                self._start,
                plan,
                receipt,
                expected_broker_public_sha256=expected_broker_public_sha256,
                current_authorization=current_authorization,
                clock=clock,
            )
            if material is None:
                return None
            return self.collect(source_path=source_path, material=material, clock=clock)
        finally:
            self._key = None
