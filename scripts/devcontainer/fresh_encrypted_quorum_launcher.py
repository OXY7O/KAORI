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


def service_encrypted_root(ui,secure,gate,scope,channel,directory,*,qualify_scope,step,wait_prefix,qualify_prefix,
                           wait_complete,qualify_complete,observe_cluster,refresh_trust,live,deadline,
                           custodian_gate,qualify,authenticate,wait_for):
    """Join owner encrypted handoff, existing credential wizard and independent retirement readback."""
    import json
    import os

    from scripts.devcontainer import fresh_credential_announcement as mailbox
    from scripts.devcontainer import fresh_credential_launcher as credentials
    from scripts.devcontainer import fresh_custodian_identity as identity
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
    from scripts.devcontainer import fresh_native_root_sink as root

    selected=False
    try:
        if (
            type(gate) is not recipient.RecipientGate or type(scope) is not root.RootScope
            or type(custodian_gate) is not identity.CustodianGate or custodian_gate._roster!=gate.roster
            or scope.owner!=gate.roster.principals[0] or scope.unseal.binding!=gate.dispatch.binding
            or scope.unseal.readiness!=gate.target.readiness or scope.unseal.dispatch_sha256!=gate.saved.dispatch_sha256
            or scope.unseal.roster_sha256!=gate.roster.fingerprint or scope.unseal.quorum!=gate.roster.quorum
            or scope.root_fingerprint!=gate.target.recipient_fingerprints[5]
            or scope.root_ciphertext_sha256!=gate.saved.ciphertext_sha256[5]
            or type(step) is not RecipientStep or step.slot!=6
            or not callable(step.deliver) or not callable(step.qualify_handoff)
        ):
            raise _deny()
        digest=sha256(public.canonical(asdict(scope))).hexdigest()
        if step.scope_sha256!=digest:
            raise _deny()
        expected=ClusterObservation(scope.unseal.binding,scope.cluster_id,True,False)
        def current():
            live()
            if (
                qualify_scope()!=scope or gate.custody_completion()!=scope.unseal.custody_complete_sha256
                or observe_cluster()!=expected or time.monotonic()>=deadline
            ):
                raise _deny()
            with delivery._locked(gate.state) as fd:
                if (root.REFUSED in os.listdir(fd) or root.verify_bootstrap_records(fd,scope)!=expected
                        or (selected and delivery._read(fd,root.LAUNCH)!=root.launcher_wire(scope))):
                    raise _deny()
        current()
        with delivery._locked(gate.state) as fd:
            if {root.PENDING,root.ACCEPTED,root.COMPLETE,root.REFUSED,root.LAUNCH}.intersection(os.listdir(fd)):
                raise _deny()
            delivery._create(fd,root.LAUNCH,root.launcher_wire(scope))
            if delivery._read(fd,root.LAUNCH)!=root.launcher_wire(scope):
                raise _deny()
        selected=True
        try:
            secure.require_browser_trust(scope.unseal.readiness.session_nonce)
        except ValueError:
            refresh_trust()
            secure.require_browser_trust(scope.unseal.readiness.session_nonce)
        handoff=serve_recipient_handoff(ui,secure,gate,step,deadline=deadline,live=current)
        if (
            type(handoff) is not recipient.RecipientHandoff or handoff.ciphertext_sha256!=scope.root_ciphertext_sha256
            or not re.fullmatch(r'[a-f0-9]{64}',handoff.challenge_sha256)
        ):
            raise _deny()
        current()
        prefix=wait_prefix(deadline)
        mailbox.prefix_wire(prefix)
        if (
            (prefix.project,prefix.source,prefix.session_nonce,prefix.cluster_id,prefix.scope_sha256,
             prefix.custody_complete_sha256,prefix.quorum_complete_sha256)!=(
                scope.unseal.binding.project,scope.unseal.binding.source,scope.unseal.readiness.session_nonce,
                scope.cluster_id,digest,scope.unseal.custody_complete_sha256,scope.quorum_complete_sha256)
        ):
            raise _deny()

        def active_prefix():
            current()
            with delivery._locked(gate.state) as fd:
                raw=delivery._read(fd,root.PENDING)
                accepted=delivery._read(fd,root.ACCEPTED)
                data=json.loads(raw)
                value=json.loads(accepted)
                if (
                    sha256(raw).hexdigest()!=prefix.root_pending_sha256
                    or sha256(accepted).hexdigest()!=prefix.root_accepted_sha256
                    or public.canonical(data)!=raw or public.canonical(value)!=accepted
                    or data.get('schema')!='kaori.native_root.pending.v1' or data.get('scope_sha256')!=digest
                    or data.get('owner_enrollment_sha256')!=scope.owner.enrollment_sha256
                    or data.get('delivery',{}).get('slot')!=6
                    or data.get('delivery',{}).get('challenge_sha256')!=handoff.challenge_sha256
                    or value.get('schema')!='kaori.native_root.accepted.v1'
                    or value.get('pending_sha256')!=prefix.root_pending_sha256
                    or any(row.get(key) is not flag for row in (data,value) for key,flag in public.FLAGS.items())
                ):
                    raise _deny()
            if qualify_prefix()!=prefix or time.monotonic()>=deadline:
                raise _deny()
            return prefix

        active_prefix()
        credentials.service_sequence(ui,secure,channel,directory,project=prefix.project,source=prefix.source,
            session_nonce=prefix.session_nonce,custodian_gate=custodian_gate,qualify=qualify,
            live=active_prefix,authenticate=authenticate,deadline=deadline,wait_for=wait_for,
            refresh_trust=refresh_trust,prefix=prefix,qualify_prefix=active_prefix)
        # Acknowledged browser inputs do not imply any native phase succeeded.
        if not mailbox.verify_encrypted_delivery_records(directory,prefix):
            raise _deny()
        result=wait_complete(deadline)
        if (
            type(result) is not root.RootCompletion or result.cluster_id!=scope.cluster_id
            or len(set(asdict(result).values()))!=7
            or any(not re.fullmatch(r'[a-f0-9]{64}',value) for key,value in asdict(result).items() if key!='cluster_id')
            or qualify_complete()!=result
        ):
            raise _deny()
        current()
        with delivery._locked(gate.state) as fd:
            if (
                root.PENDING in os.listdir(fd)
                or sha256(delivery._read(fd,root.ACCEPTED)).hexdigest()!=prefix.root_accepted_sha256
                or delivery._read(fd,root.COMPLETE)!=public.canonical({'schema':'kaori.native_root.complete.v1',
                    'accepted_sha256':prefix.root_accepted_sha256,'scope_sha256':digest,
                    'retirement':asdict(result),**public.FLAGS})
            ):
                raise _deny()
        if qualify_complete()!=result or not mailbox.verify_encrypted_delivery_records(directory,prefix):
            raise _deny()
        current()
        return result
    except BaseException as exc:
        refusal_verified=not selected
        if selected:
            # Preserve all accepted/pending/complete evidence. A dispatched
            # native command may still be uncertain; never claim cancellation.
            try:
                issued=root.refuse_continuation(gate.state,scope)
                refusal_verified=root.read_refusal(gate.state,scope)==issued
            except Exception:
                refusal_verified=False
        secure.abort()
        if type(custodian_gate) is identity.CustodianGate:
            custodian_gate.abort()
        if type(gate) is recipient.RecipientGate:
            gate.abort()
        ui.phase='failed'
        if not isinstance(exc,Exception):
            raise
        if not refusal_verified:
            raise ValueError('Native continuation refusal unverified; preserve target for independent reconciliation') from None
        raise _deny() from None
