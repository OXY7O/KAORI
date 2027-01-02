"""Fixed protected host signer half of a five-key native installer dispatch.

The caller is the installed private lifecycle coordinator, not a web route.
It must supply independently authenticated current native source/dual-review
and native lifecycle read ports. This module has no root credential input,
general signing endpoint, native provisioning call, or operator launch.
The existing deployment key remains in host custody.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import threading
import weakref
from contextlib import contextmanager
from dataclasses import asdict
from datetime import timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_review as cohort
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _utc

SCHEMA = 'kaori.automation.native_five_key_host_dispatch_claim.v1'


def _deny():
    return ValueError('Protected five-key host dispatch unavailable or uncertain; preserve attempt')


class NativeCeremonyBudgetUnavailable(ValueError):
    """Insufficient current time before any irreversible host claim."""


def require_ceremony_budget(expires_at, *, clock):
    if expires_at - clock() < timedelta(minutes=5):
        raise NativeCeremonyBudgetUnavailable(
            'Insufficient protected ceremony time; any reserved operation remains held'
        )


# Object identity is registered only after the exclusive durable reservation.
# A deserialized, copied, newly constructed, or inherited object is not a lease.
_OPERATION_LEASES = weakref.WeakKeyDictionary()
_OPERATION_LEASES_LOCK = threading.Lock()


class TimedOperationLease:
    """Process-local one-use capability, backed by immutable protected custody journal."""

    __slots__ = ('_wire', '__weakref__')

    def __init__(self, wire):
        self._wire = wire

    @property
    def wire(self):
        return self._wire

    @property
    def started(self):
        with _OPERATION_LEASES_LOCK:
            return _registered_lease(self)[2]

    def start(self):
        with _OPERATION_LEASES_LOCK:
            pid, raw, started = _registered_lease(self)
            if started:
                raise _deny()
            _OPERATION_LEASES[self] = (pid, raw, True)


def _registered_lease(lease):
    # Caller holds the registry lock. PID binding rejects fork inheritance.
    if type(lease) is not TimedOperationLease:
        raise _deny()
    value = _OPERATION_LEASES.get(lease)
    if value is None or value[:2] != (os.getpid(), lease.wire):
        raise _deny()
    return value


def _register_lease(raw):
    lease = TimedOperationLease(raw)
    with _OPERATION_LEASES_LOCK:
        _OPERATION_LEASES[lease] = (os.getpid(), raw, False)
    return lease


def _operation_prefix(scope):
    return 'native-five-key-host-' + sha256(canonical(asdict(scope))).hexdigest()


def _operation_body(host, scope, offer_wire, decision, *, now):
    data = offer.parse_key_offer(offer_wire, now=now)
    permit = host.permit
    ref = sha256(offer_wire).hexdigest()
    if (
        'approval_expires_at' not in data
        or data['scope'] != asdict(scope)
        or (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
        != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
        or data['deployment_ref'] != permit.deployment_ref
        or (data['source_owner_id'], data['checker_id']) != (permit.source_owner_id, permit.checker_id)
        or data['legacy_custody_binding']['permit_ref'] != permit.evidence_ref
        or _utc(data['expires_at']) > permit.expires_at
    ):
        raise _deny()
    protocol._approval(data, decision, ref=ref, now=now)
    expires = offer.qualify_operation_window(data, decision, now=now)
    return dict(
        schema='kaori.automation.native_five_key_operation_lease.v1',
        scope=asdict(scope), offer_fingerprint=ref,
        approval_fingerprint=sha256(canonical(decision)).hexdigest(),
        permit_ref=permit.evidence_ref, owner_pin=host.pin.hex(),
        approval_expires_at=data['approval_expires_at'],
        checker_approved_at=decision['checker_approved_at'],
        operation_expires_at=expires.isoformat(),
    ), data, expires


def _lease_host_current(host, scope, fd, *, clock):
    info, path = os.fstat(fd), host.directory.lstat()
    if (
        (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
        or issuer._pin(fd) != host.pin
        or issuer.read_controller_permit(host.directory, project=scope.project, source=scope.source, now=clock())
        != host.permit
        or not issuer.controller_activation_ready(host.directory, host.permit)
    ):
        raise _deny()


def reserve_timed_operation(host, *, scope, offer_wire, decision, read_current_review, clock):
    """A new scope lease is committed only while both actual decisions remain actionable."""
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prefix = _operation_prefix(scope)
        body, public, expires = _operation_body(host, scope, offer_wire, decision, now=clock())
        _lease_host_current(host, scope, fd, clock=clock)
        if (not offer.decision_open(public, now=clock())
                or read_current_review(body['offer_fingerprint']) != (offer_wire, decision)
                or any(name.startswith(prefix + '.') for name in os.listdir(fd))):
            raise _deny()
        require_ceremony_budget(expires, clock=clock)
        claimed = clock()
        if not offer.decision_open(public, now=claimed):
            raise _deny()
        raw = canonical(dict(body, claimed_at=claimed.isoformat(), nonce=secrets.token_hex(32)))
        journal._create(fd, prefix + '.lease', raw)
        return _register_lease(raw)
    finally:
        os.close(fd)


def require_timed_operation(host, lease, *, scope, offer_wire, decision, clock):
    with _OPERATION_LEASES_LOCK:
        _registered_lease(lease)
    body, public, expires = _operation_body(host, scope, offer_wire, decision, now=clock())
    row = json.loads(lease.wire)
    if (set(row) != set(body) | {'claimed_at', 'nonce'}
            or canonical(row) != lease.wire
            or any(row[k] != v for k, v in body.items())
            or not offer._hex(row['nonce'])
            or not offer.decision_open(public, now=_utc(row['claimed_at']))
            or not _utc(row['checker_approved_at']) <= _utc(row['claimed_at']) <= clock()):
        raise _deny()
    fd = issuer._directory_fd(host.directory)
    try:
        _lease_host_current(host, scope, fd, clock=clock)
        if journal._optional(fd, _operation_prefix(scope) + '.lease') != lease.wire:
            raise _deny()
    finally:
        os.close(fd)
    return expires


class _FixedPhaseChannel:
    def __init__(self, fd, prefix, pin, approval_wire, *, guard, deep, pair, ref, qualify, sign, lifecycle):
        self._fd, self._prefix, self._pin = fd, prefix, pin
        self.approval_wire = approval_wire
        self._guard, self._deep, self._qualify, self._sign = guard, deep, qualify, sign
        self._pair, self._ref = pair, ref
        self._lifecycle, self._lifecycle_wire = lifecycle, None
        self._next = 0
        self._failed = False
        self._previous = ()

    def close(self):
        self._failed = True

    def _current(self):
        self._guard()
        if (
            journal._optional(self._fd, self._prefix + '.batch.approval') != self.approval_wire
            or journal._optional(self._fd, self._prefix + '.batch.verified')
            != sha256(self.approval_wire).hexdigest().encode('ascii')
            or any(journal._optional(self._fd, name) != value for name, value in self._previous)
        ):
            raise _deny()

    def read_public_frame(self, frame):
        """Fixed public-only host RPC. No root, arbitrary signer or native operation."""
        try:
            if self._failed or type(frame) is not dict or set(frame) != {'op', 'argument'}:
                raise _deny()
            self._current()
            op, argument = frame['op'], frame['argument']
            if op == 'review' and argument == self._ref:
                raw, approval = self._pair(self._ref)
                result = dict(offer_wire=raw.hex(), approval=approval)
            elif op == 'intent' and argument is None:
                result = self._deep().packet.hex()
            elif op == 'batch-approval' and argument is None:
                result = self.approval_wire.hex()
            elif op == 'lifecycle-proof' and argument == self._lifecycle['lifecycle_ref']:
                result = self.lifecycle_proof().hex()
            elif op == 'sign-phase' and type(argument) is dict and set(argument) == {'phase', 'payload'}:
                payload = protocol._decode_hex(argument['payload'], limit=4096)
                result = self.sign_phase(argument['phase'], payload).hex()
            else:
                raise _deny()
            self._current()
            return result
        except Exception:
            raise _deny() from None

    def lifecycle_proof(self):
        """Sign one exact private session context and commit before release."""
        try:
            self._current()
            if self._lifecycle_wire is not None:
                return self._lifecycle_wire
            prefix = self._prefix + '.lifecycle'
            if any(
                journal._optional(self._fd, prefix + suffix) is not None
                for suffix in ('.pending', '.approval', '.verified')
            ):
                raise _deny()
            body = canonical(self._lifecycle)
            journal._create(self._fd, prefix + '.pending', body)
            self._deep()
            self._current()
            if journal._optional(self._fd, prefix + '.pending') != body:
                raise _deny()
            signature = self._sign(body)
            Ed25519PublicKey.from_public_bytes(self._pin).verify(signature, body)
            wire = canonical(dict(payload=self._lifecycle, signature=signature.hex()))
            journal._create(self._fd, prefix + '.approval', wire)
            self._deep()
            self._current()
            if (
                journal._optional(self._fd, prefix + '.pending') != body
                or journal._optional(self._fd, prefix + '.approval') != wire
            ):
                raise _deny()
            marker = sha256(wire).hexdigest().encode('ascii')
            journal._create(self._fd, prefix + '.verified', marker)
            self._previous += (
                (prefix + '.pending', body),
                (prefix + '.approval', wire),
                (prefix + '.verified', marker),
            )
            self._current()
            self._lifecycle_wire = wire
            return wire
        except Exception:
            self._failed = True
            raise _deny() from None

    def sign_phase(self, phase, payload):
        try:
            if self._failed or self._next >= 2 or phase != ('authority', 'provider')[self._next]:
                raise _deny()
            self._current()
            exact = self._qualify(phase, payload)
            prefix = self._prefix + '.' + phase
            pending = canonical(dict(schema=SCHEMA, phase=phase, payload_sha256=sha256(exact).hexdigest()))
            if any(
                journal._optional(self._fd, prefix + suffix) is not None
                for suffix in ('.pending', '.signature', '.verified')
            ):
                raise _deny()
            journal._create(self._fd, prefix + '.pending', pending)
            # Re-read current actor/lifecycle and actual selected native
            # authority after the durable reservation and before host signing.
            self._current()
            self._deep()
            if self._qualify(phase, exact) != exact or journal._optional(self._fd, prefix + '.pending') != pending:
                raise _deny()
            signature = self._sign(exact)
            Ed25519PublicKey.from_public_bytes(self._pin).verify(signature, exact)
            self._current()
            if self._qualify(phase, exact) != exact:
                raise _deny()
            marker = sha256(signature).hexdigest().encode('ascii')
            journal._create(self._fd, prefix + '.signature', signature)
            # A signature receipt is not committed/released until the actual
            # independent cohort has been freshly rederived after writing it.
            self._deep()
            self._current()
            if (
                self._qualify(phase, exact) != exact
                or journal._optional(self._fd, prefix + '.signature') != signature
                or journal._optional(self._fd, prefix + '.pending') != pending
            ):
                raise _deny()
            journal._create(self._fd, prefix + '.verified', marker)
            self._previous += (
                (prefix + '.pending', pending),
                (prefix + '.signature', signature),
                (prefix + '.verified', marker),
            )
            self._current()
            self._next += 1
            return signature
        except Exception:
            self._failed = True
            raise _deny() from None


@contextmanager
def open_managed_five_key_dispatch(
    host,
    *,
    packet,
    scope,
    offer_fingerprint,
    lifecycle_ref,
    read_current_dispatch,
    read_current_review,
    read_native_authority,
    read_lifecycle_ref,
    clock,
    read_existing_custody_audit=None,
    expected_legacy_selection_ref=None,
    operation_lease=None,
):
    """Reserve one exact protected native dispatch; no recovery or keys here.

    Source/offer/decision data is re-read through the installed native owner.
    The private native lifecycle independently supplies its exact current
    session ref and public authority observations, never root material. A
    scope claim remains after close, partial output, or any uncertainty.
    """
    fd = None
    channel = None
    claim_started = False
    try:
        pin, permit, directory = host.pin, host.permit, host.directory
        decoded = protocol.qualify_dispatch_packet(
            packet,
            scope=scope,
            owner_pin=pin,
            offer_fingerprint=offer_fingerprint,
            lifecycle_ref=lifecycle_ref,
            now=clock(),
        )
        intent = decoded.prepared.intent
        public = offer.parse_key_offer(decoded.prepared.offer_wire, now=clock())
        if (
            (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
            != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            or public['deployment_ref'] != permit.deployment_ref
            or (public['source_owner_id'], public['checker_id']) != (permit.source_owner_id, permit.checker_id)
            or _utc(public['expires_at']) > permit.expires_at
        ):
            raise _deny()
        decision = json.loads(decoded.approval_wire)
        timed = 'approval_expires_at' in public
        if timed != (operation_lease is not None) or (timed and not operation_lease.started):
            raise _deny()
        def check_operation():
            if timed:
                return require_timed_operation(host, operation_lease, scope=scope,
                                               offer_wire=decoded.prepared.offer_wire, decision=decision, clock=clock)
            return intent.authority_plan.expires_at
        check_operation()
        runtime = host.runtime()
        fd = issuer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prefix = 'native-five-key-host-' + sha256(canonical(asdict(scope))).hexdigest()

        if (read_existing_custody_audit is None) != (expected_legacy_selection_ref is None):
            raise _deny()
        if expected_legacy_selection_ref is not None and not offer._hex(expected_legacy_selection_ref):
            raise _deny()

        def read_custody():
            if read_existing_custody_audit is None:
                return None
            from scripts.devcontainer.native_existing_development_custody import qualify_custody_audit

            return qualify_custody_audit(
                read_existing_custody_audit(),
                scope=asdict(scope),
                offer_fingerprint=offer_fingerprint,
                lifecycle_ref=lifecycle_ref,
                owner_pin=pin.hex(),
                permit_ref=permit.evidence_ref,
                legacy_selection_ref=expected_legacy_selection_ref,
            )

        custody = read_custody()
        claim = canonical(
            dict(
                schema=SCHEMA,
                scope=asdict(scope),
                packet_fingerprint=decoded.fingerprint,
                offer_fingerprint=offer_fingerprint,
                intent_fingerprint=intent.fingerprint,
                approval_fingerprint=sha256(decoded.approval_wire).hexdigest(),
                lifecycle_ref=lifecycle_ref,
                expires_at=check_operation().isoformat(),
                **({'operation_lease_ref': sha256(operation_lease.wire).hexdigest()} if timed else {}),
                **({'existing_development_custody': custody} if custody is not None else {}),
            )
        )

        def light():
            check_operation()
            info, path = os.fstat(fd), directory.lstat()
            if (
                host.pin != pin
                or host.permit != permit
                or host.directory != directory
                or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
                or issuer._pin(fd) != pin
                or read_lifecycle_ref() != lifecycle_ref
                or issuer.read_controller_permit(directory, project=scope.project, source=scope.source, now=clock())
                != permit
                or not issuer.controller_activation_ready(directory, permit)
                or read_current_review(offer_fingerprint) != (decoded.prepared.offer_wire, decision)
                or not intent.authority_plan.issued_at
                <= clock()
                < intent.authority_plan.expires_at
                <= permit.expires_at
            ):
                raise _deny()
            return packet

        def deep():
            light()
            value = read_current_dispatch()
            if (
                value != packet
                or protocol.qualify_dispatch_packet(
                    value,
                    scope=scope,
                    owner_pin=pin,
                    offer_fingerprint=offer_fingerprint,
                    lifecycle_ref=lifecycle_ref,
                    now=clock(),
                )
                != decoded
            ):
                raise _deny()
            light()
            return decoded

        def guard():
            light()
            if journal._optional(fd, prefix + '.pending') != claim or host.runtime() != runtime:
                raise _deny()
            light()

        def actual_sign(statement):
            guard()
            if not 0 < len(statement) <= 4096:
                raise _deny()
            signature = issuer.sign_with_existing_host_key(directory, statement, pin)
            guard()
            return signature

        def pair(ref):
            if ref != offer_fingerprint:
                raise _deny()
            guard()
            return decoded.prepared.offer_wire, decision

        def forbidden(*args):
            raise _deny()

        # Check actual dual approval before claiming. No automatic retry even
        # with a new offer for the same exact scope after a partial ceremony.
        deep()
        if read_custody() != custody:
            raise _deny()
        if any(name.startswith(prefix + '.') and not (timed and name == prefix + '.lease') for name in os.listdir(fd)):
            raise _deny()
        # Never burn the one-shot scope on a ceremony with insufficient time
        # left for private input and the fixed native operation. Recheck after
        # the expensive live qualification and immediately before the write.
        if public['expires_at'] != intent.authority_plan.expires_at.isoformat():
            raise _deny()
        require_ceremony_budget(check_operation(), clock=clock)
        claim_started = True  # A failed journal write is potentially durable.
        journal._create(fd, prefix + '.pending', claim)
        guard()
        approval_wire = cohort.sign_current_five_key_approval(
            intent,
            offer_wire=decoded.prepared.offer_wire,
            read_current_intent=lambda: deep().prepared.intent,
            read_current_offer=forbidden,
            read_dual_approval=forbidden,
            read_current_review=pair,
            read_owner_pin=lambda: (guard(), pin)[1],
            sign_owner=actual_sign,
            clock=clock,
        )
        guard()
        journal._create(fd, prefix + '.batch.approval', approval_wire)
        journal._create(fd, prefix + '.batch.verified', sha256(approval_wire).hexdigest().encode('ascii'))

        def qualify(phase, payload):
            return protocol.qualify_dispatch_phase(
                packet=packet,
                phase=phase,
                payload=payload,
                scope=scope,
                owner_pin=pin,
                offer_fingerprint=offer_fingerprint,
                lifecycle_ref=lifecycle_ref,
                read_current_dispatch=light,
                read_native_authority=read_native_authority,
                read_lifecycle_ref=read_lifecycle_ref,
                clock=clock,
            )

        channel = _FixedPhaseChannel(
            fd,
            prefix,
            pin,
            approval_wire,
            guard=guard,
            deep=deep,
            pair=pair,
            ref=offer_fingerprint,
            qualify=qualify,
            sign=actual_sign,
            lifecycle=protocol.lifecycle_payload(decoded),
        )
        yield channel
    except NativeCeremonyBudgetUnavailable:
        if claim_started:
            raise _deny() from None
        raise
    except Exception:
        raise _deny() from None
    finally:
        if channel is not None:
            channel.close()
        if fd is not None:
            os.close(fd)
