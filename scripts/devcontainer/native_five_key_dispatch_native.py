"""Native side of the fixed public five-key host bridge.

Only canonical review, typed public intent, exact batch approval, and fixed
phase signatures cross the bridge. The native credential is an argument only
to the protected local native executor and is never in a public request.
This module does not launch or qualify the actual private root lifecycle.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from contextlib import redirect_stdout
from dataclasses import asdict
from hashlib import sha256
from io import StringIO

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_review as cohort
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


def _deny():
    return ValueError('Protected native five-key public channel refused; preserve attempt')


class ProtectedNativeLifecycle:
    """The exact signed private context for a socketless native process.

    The host channel is owned by the authenticated outer operator; its
    live ref is separately checked on every local boundary. The signed
    attestation binds the actual current committed actor pair and packet,
    not a caller-supplied true/false lease. No native mutation occurs here.
    """

    def __init__(self, client):
        if type(client) is not NativeFiveKeyPublicClient:
            raise _deny()
        self._client = client
        self._expected = protocol.lifecycle_payload(client._decoded)
        self._wire = self._read()
        self.current()

    def _read(self):
        raw = protocol._decode_hex(self._client._request('lifecycle-proof', self._client._lifecycle), limit=4096)
        if _verify_envelope(raw, self._client._pin) != self._expected:
            raise _deny()
        return raw

    def local(self):
        # Frequent local boundary checks are deliberately cheap; current()
        # performs the complete signed host read and packet requalification.
        client = self._client
        plan = client._decoded.prepared.intent.authority_plan
        if (
            client._read_lifecycle() != self._expected['lifecycle_ref']
            or client._lifecycle != self._expected['lifecycle_ref']
            or sha256(client._packet).hexdigest() != self._expected['packet_fingerprint']
            or client._pin.hex() != self._expected['owner_pin']
            or not plan.issued_at <= client._clock() < plan.expires_at
        ):
            raise _deny()
        return client._lifecycle

    def current(self):
        self.local()
        if self._read() != self._wire:
            raise _deny()
        return self.local()

    def require_exact(self, *, intent, scope, offer_wire):
        client = self._client
        if (
            asdict(client._scope) != scope
            or client._decoded.prepared.intent != intent
            or client._decoded.prepared.offer_wire != offer_wire
        ):
            raise _deny()
        return self.current()


class NativeFiveKeyPublicClient:
    def __init__(
        self,
        *,
        packet,
        scope,
        owner_pin,
        offer_fingerprint,
        lifecycle_ref,
        read_owner,
        read_lifecycle_ref,
        clock,
    ):
        self._scope, self._pin, self._ref = scope, owner_pin, offer_fingerprint
        self._lifecycle, self._read_lifecycle, self._clock = lifecycle_ref, read_lifecycle_ref, clock
        self._read_owner = read_owner
        self._packet = packet
        self._native_root_reader = None
        self._decoded = self._decode(packet)
        self._current()

    def _decode(self, packet):
        return protocol.qualify_dispatch_packet(
            packet,
            scope=self._scope,
            owner_pin=self._pin,
            offer_fingerprint=self._ref,
            lifecycle_ref=self._lifecycle,
            now=self._clock(),
        )

    def _current(self):
        if self._read_lifecycle() != self._lifecycle or self._decode(self._packet) != self._decoded:
            raise _deny()

    def _request(self, op, argument):
        self._current()
        value = self._read_owner({'op': op, 'argument': argument})
        self._current()
        return value

    def read_current_review(self, ref):
        if ref != self._ref:
            raise _deny()
        value = self._request('review', ref)
        if type(value) is not dict or set(value) != {'offer_wire', 'approval'}:
            raise _deny()
        raw = protocol._decode_hex(value['offer_wire'], limit=offer.LIMIT)
        public = offer.parse_key_offer(raw, now=self._clock())
        decision_wire = protocol._approval(public, value['approval'], ref=ref, now=self._clock())
        if raw != self._decoded.prepared.offer_wire or decision_wire != self._decoded.approval_wire:
            raise _deny()
        return raw, value['approval']

    def read_current_intent(self):
        packet = protocol._decode_hex(self._request('intent', None), limit=protocol.LIMIT)
        decoded = self._decode(packet)
        if decoded != self._decoded:
            raise _deny()
        return decoded.prepared.intent

    def read_approval_wire(self):
        raw = protocol._decode_hex(self._request('batch-approval', None), limit=4096)
        if _verify_envelope(raw, self._pin) != cohort.five_key_approval_payload(self._decoded.prepared.intent):
            raise _deny()
        return raw

    def sign_owner_phase(self, payload):
        if type(payload) is not bytes or not 0 < len(payload) <= 4096:
            raise _deny()
        body = json.loads(payload)
        if type(body) is not dict or canonical(body) != payload:
            raise _deny()
        phase = {
            'kaori.automation.native_vmware_authority_key_approval.v1': 'authority',
            'kaori.automation.native_provider_key_bootstrap_approval.v1': 'provider',
        }.get(body.get('schema'))
        if phase is None:
            raise _deny()
        signature = protocol._decode_hex(
            self._request('sign-phase', dict(phase=phase, payload=payload.hex())), limit=64
        )
        Ed25519PublicKey.from_public_bytes(self._pin).verify(signature, payload)
        return signature

    def read_native_authority_frame(self, frame):
        """Nested read while awaiting a fixed host signature; no generic query."""
        self._current()
        if frame != {'op': 'network-authority', 'lifecycle_ref': self._lifecycle} or self._native_root_reader is None:
            raise _deny()
        result = self._native_root_reader()
        self._current()
        return None if result is None else result.public_payload()

    def bind_private_lifecycle(self):
        return ProtectedNativeLifecycle(self)

    def execute_private_root(self, *, directory, transport, root):
        """Run only inside the private native root process, without Docker."""
        from scripts.devcontainer.native_vmware_authority_key import read_native_authority_public

        if self._native_root_reader is not None:
            raise _deny()
        proof = self.bind_private_lifecycle()
        prepared = self._decoded.prepared

        def forbidden(*args):
            raise _deny()

        self._native_root_reader = lambda: read_native_authority_public(
            transport=transport, root=root, plan=prepared.intent.authority_plan
        )
        try:
            return cohort.execute_approved_five_key_batch(
                intent=prepared.intent,
                directory=directory,
                checkout=None,
                offer_wire=prepared.offer_wire,
                read_current_offer=forbidden,
                read_dual_approval=forbidden,
                read_current_review=self.read_current_review,
                transport=transport,
                root=root,
                read_current_intent=self.read_current_intent,
                read_approval_wire=self.read_approval_wire,
                read_owner_pin=lambda: self._pin,
                read_independent_owner_ref=lambda: prepared.intent.authority_plan.independent_owner_ref,
                require_native_lifecycle=proof.local,
                sign_owner_phase=self.sign_owner_phase,
                clock=self._clock,
                protected_lifecycle=proof,
            )
        finally:
            self._native_root_reader = None

    def execute(self, *, directory, checkout, transport, root, require_native_lifecycle):
        """Root stays inside the already protected native execution boundary.

        The lower executor still owns actual lifecycle locks, native target,
        one-shot journal, exact physical writes, and current approval checks.
        A caller must separately retire native authority before publication.
        """
        self._current()
        prepared = self._decoded.prepared

        def forbidden(*args):
            raise _deny()

        def lifecycle():
            self._current()
            require_native_lifecycle()
            self._current()

        return cohort.execute_approved_five_key_batch(
            intent=prepared.intent,
            directory=directory,
            checkout=checkout,
            offer_wire=prepared.offer_wire,
            read_current_offer=forbidden,
            read_dual_approval=forbidden,
            read_current_review=self.read_current_review,
            transport=transport,
            root=root,
            read_current_intent=self.read_current_intent,
            read_approval_wire=self.read_approval_wire,
            read_owner_pin=lambda: self._pin,
            read_independent_owner_ref=lambda: prepared.intent.authority_plan.independent_owner_ref,
            require_native_lifecycle=lifecycle,
            sign_owner_phase=self.sign_owner_phase,
            clock=self._clock,
        )


class NativeFiveKeyRecovery:
    """One private recovery attempt; no root is ever part of its public wire."""

    def __init__(self, client, directory):
        if type(client) is not NativeFiveKeyPublicClient:
            raise _deny()
        self.client, self.directory = client, directory
        self.cluster = client._scope.cluster
        self.proof = client.bind_private_lifecycle()
        self.result = None
        name = 'native-five-key-' + sha256(canonical(asdict(client._scope))).hexdigest()
        self._claim_name, self._retired_name = name + '.recovery.pending', name + '.recovery.retired'
        self._execution_name, self._result_name = name + '.pending', name + '.json'
        self._claim = canonical(protocol.lifecycle_payload(client._decoded))
        self._execution_claim = canonical(
            dict(
                schema=cohort.SCHEMA,
                scope=asdict(client._scope),
                intent_fingerprint=client._decoded.prepared.intent.fingerprint,
            )
        )

    def _fd(self):
        from scripts.devcontainer import managed_issuer_host_controller as issuer

        fd = issuer._directory_fd(self.directory)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if issuer._pin(fd) != self.client._pin:
                raise _deny()
            return fd
        except Exception:
            os.close(fd)
            raise

    def reserve(self):
        from scripts.devcontainer import managed_native_owner_review_journal as journal

        self.proof.current()
        fd = self._fd()
        try:
            if any(
                journal._optional(fd, name) is not None
                for name in (self._claim_name, self._retired_name, self._execution_name, self._result_name)
            ):
                raise _deny()
            journal._create(fd, self._claim_name, self._claim)
        finally:
            os.close(fd)
        self.validate()

    def validate(self):
        from scripts.devcontainer import managed_native_owner_review_journal as journal

        self.proof.current()
        fd = self._fd()
        try:
            if (
                journal._optional(fd, self._claim_name) != self._claim
                or journal._optional(fd, self._retired_name) is not None
            ):
                raise _deny()
            recorded = (journal._optional(fd, self._execution_name), journal._optional(fd, self._result_name))
            if self.result is None:
                if recorded != (None, None):
                    raise _deny()
            elif recorded != (self._execution_claim, self.result):
                raise _deny()
        finally:
            os.close(fd)

    def enroll(self, transport, root):
        if self.result is not None:
            raise _deny()
        self.validate()
        self.result = self.client.execute_private_root(directory=self.directory, transport=transport, root=root)
        self.validate()

    def _release_retired(self):
        """Call only after successful native quorum/root and operator revocation."""
        from scripts.devcontainer import managed_native_owner_review_journal as journal

        self.validate()
        if type(self.result) is not bytes or not 0 < len(self.result) <= 16384:
            raise _deny()
        receipt = dict(
            schema='kaori.automation.native_five_key_recovery_retirement.v1',
            lifecycle_ref=self.client._lifecycle,
            intent_fingerprint=self.client._decoded.prepared.intent.fingerprint,
            result=self.result.hex(),
            temporary_authority='retired',
            operator_authority='retired',
        )
        fd = self._fd()
        try:
            if (
                journal._optional(fd, self._claim_name) != self._claim
                or journal._optional(fd, self._retired_name) is not None
                or journal._optional(fd, self._execution_name) != self._execution_claim
                or journal._optional(fd, self._result_name) != self.result
            ):
                raise _deny()
            journal._create(fd, self._retired_name, canonical(receipt))
        finally:
            os.close(fd)
        self.proof.current()
        return receipt


def run_private_recovery(*, client, directory, transport, password, prepared_shares):
    """Fixed private native ceremony. Private inputs never cross signer frames.

    The canonical recovery dispatcher owns generated root retirement and
    verifies lookup denial. The enclosing private process then retires the
    operator token. Only a successful pair of native retirements can release
    the public result; any uncertain attempt remains durably held.
    """
    from scripts import openbao_native_recovery as recovery

    try:
        if (
            type(password) is not str
            or re.fullmatch(r'[!-~]{32,64}', password) is None
            or type(prepared_shares) is not tuple
            or len(prepared_shares) != 3
            or len(set(prepared_shares)) != 3
            or any(
                type(v) is not bytes
                or not recovery._MIN_RECOVERY_SHARE_BYTES <= len(v) <= recovery._MAX_RECOVERY_SHARE_BYTES
                for v in prepared_shares
            )
        ):
            raise _deny()
        admission = NativeFiveKeyRecovery(client, directory)
        admission.reserve()
        recovery._require_current_cluster(transport, cluster_id=admission.cluster)
        admission.validate()
        token = recovery.operator_login(transport, password)
        del password
        try:
            # The proof's fixed progress labels must not enter the private
            # public-frame stream. The channel owns its separate output.
            with redirect_stdout(StringIO()):
                recovery.prove_quorum(
                    transport,
                    admission.cluster,
                    token,
                    recovery._refuse_installer_prompt,
                    prepared_shares=prepared_shares,
                    verify_identity=True,
                    five_key_recovery=admission,
                )
        finally:
            del prepared_shares
            recovery.revoke(transport, token)
            del token
        recovery._require_current_cluster(transport, cluster_id=admission.cluster)
        return admission._release_retired()
    except Exception:
        raise _deny() from None
