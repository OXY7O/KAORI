"""Selected encrypted quorum wizard orchestration, not stock activation.

No plaintext form, generic terminal, synthetic completion or provider
mutation here. Each stage must return an independently committed native
sink and quorum observation before another recipient may be requested.
"""
from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_recipient as recipient
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer.fresh_installer_consumer import ClusterObservation


def _deny():
    return ValueError('Encrypted installer quorum launcher unqualified; preserve target without retry')


@dataclass(frozen=True,slots=True)
class RecipientStep:
    slot: int
    scope_sha256: str
    deliver: object
    qualify_handoff: object


@dataclass(frozen=True,slots=True)
class SlotCompletion:
    scope_sha256: str
    slot: int
    handoff: recipient.RecipientHandoff
    sink_receipt_sha256: str
    quorum_receipt_sha256: str
    observation: quorum.SealObservation


def serve_recipient_handoff(ui,secure,gate,step,*,deadline,live):
    """Drive the existing in-KAORI HTTPS prompt; return only handoff receipt."""
    live()
    secure.prepare_encrypted_recipient(step.slot,gate,deliver=step.deliver,qualify_handoff=step.qualify_handoff)
    ui.await_protected_input(secure)
    while time.monotonic()<deadline:
        live()
        with secure.lock:
            if not secure.current():
                raise _deny()
            if secure.phase=='encrypted-handed-off':
                value=secure.take_encrypted_handoff(step.slot)
                ui.finish_protected_input(secure)
                return value
        ui.server.handle_request()
        secure.server.handle_request()
    raise _deny()


def service_encrypted_quorum(ui,secure,gate,scope,*,qualify_scope,step_for,wait_native,qualify_native,observe_cluster,
                             refresh_trust,live,deadline):
    try:
        if (
            type(gate) is not recipient.RecipientGate or type(scope) is not quorum.UnsealScope
            or scope.binding!=gate.dispatch.binding or scope.readiness!=gate.target.readiness
            or scope.dispatch_sha256!=gate.saved.dispatch_sha256
            or scope.roster_sha256!=gate.roster.fingerprint or scope.quorum!=gate.roster.quorum
        ):
            raise _deny()
        digest=sha256(public.canonical(asdict(scope))).hexdigest()
        nonce=None
        seen=set()
        completed=[]
        def current():
            live()
            if (qualify_scope()!=scope or gate.custody_completion()!=scope.custody_complete_sha256
                    or time.monotonic()>=deadline):
                raise _deny()
            for previous in completed:
                if qualify_native(previous.slot,previous.handoff)!=previous:
                    raise _deny()
            if time.monotonic()>=deadline:
                raise _deny()
        for index,slot in enumerate(scope.quorum):
            current()
            try:
                secure.require_browser_trust(scope.readiness.session_nonce)
            except ValueError:
                refresh_trust()
                secure.require_browser_trust(scope.readiness.session_nonce)
            step=step_for(slot)
            if (
                type(step) is not RecipientStep or step.slot!=slot or step.scope_sha256!=digest
                or not callable(step.deliver) or not callable(step.qualify_handoff)
            ):
                raise _deny()
            handoff=serve_recipient_handoff(ui,secure,gate,step,deadline=deadline,live=current)
            if (
                type(handoff) is not recipient.RecipientHandoff
                or handoff.ciphertext_sha256!=gate.saved.ciphertext_sha256[slot-1]
                or not re.fullmatch(r'[a-f0-9]{64}',handoff.challenge_sha256)
                or handoff.challenge_sha256 in seen
            ):
                raise _deny()
            current()
            value=wait_native(slot,handoff,deadline)
            if (
                type(value) is not SlotCompletion or value.scope_sha256!=digest or value.slot!=slot or value.handoff!=handoff
                or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (value.sink_receipt_sha256,value.quorum_receipt_sha256))
                or len({handoff.challenge_sha256,value.sink_receipt_sha256,value.quorum_receipt_sha256})!=3
                or {value.sink_receipt_sha256,value.quorum_receipt_sha256}.intersection(seen)
                or qualify_native(slot,handoff)!=value
            ):
                raise _deny()
            observed=quorum._valid_observation(value.observation,scope.binding)
            if index<2:
                if not observed.sealed or observed.progress!=index+1 or (index and nonce!=observed.nonce):
                    raise _deny()
                nonce=observed.nonce
            elif observed.sealed:
                raise _deny()
            current()
            seen.update((handoff.challenge_sha256,value.sink_receipt_sha256,value.quorum_receipt_sha256))
            completed.append(value)
        # Independent native cluster binding AFTER all three exact progress receipts.
        cluster=observe_cluster()
        expected=ClusterObservation(scope.binding,observed.cluster_id,True,False)
        if cluster!=expected or observe_cluster()!=expected:
            raise _deny()
        current()
        return expected
    except Exception:
        secure.abort()
        if type(gate) is recipient.RecipientGate:
            gate.abort()
        ui.phase='failed'
        raise _deny() from None
