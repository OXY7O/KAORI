"""Protected managed technical custody preparation and one-time reservation.

A native installer may reserve a separately approved six-purpose setup before
invoking its existing private recovery/bootstrap authority. The reservation
cannot sign, enroll, register providers or authorize execution. The fixed
project claim survives uncertainty and must never be automatically deleted
or replayed. The ordinary application receives presentation only.
"""

from __future__ import annotations

import fcntl
import os
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_package import (
    _qualify_setup_preflight,
    _window,
    qualify_completed_custody,
)
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope, _scope_valid
from scripts.devcontainer.portable_docker import PARENT, source_path
from scripts.devcontainer.portable_technical_witness_install import read_technical_custody_preflight
from scripts.devcontainer.portable_worker_custody_setup import MANAGED_TECHNICAL_CLAIM, _read_private
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES

CLAIM = MANAGED_TECHNICAL_CLAIM
SCHEMA = 'kaori.technical_witness.managed_setup_intent.v1'


def _deny():
    return AutomationPilotDenied('Protected technical custody setup unavailable or uncertain; do not retry')


@dataclass(frozen=True, slots=True, repr=False)
class ManagedCustodyReadPorts:
    """Already authenticated native installer read ports, never browser data."""

    read_scope: Callable
    read_checkout: Callable
    clock: Callable


@dataclass(frozen=True, slots=True, repr=False)
class ManagedCustodyIntent:
    scope: NativeWitnessScope
    prior_fingerprint: str
    checkout_fingerprint: str
    purposes: tuple[str, ...]
    issued_at: datetime
    expires_at: datetime
    fingerprint: str

    def presentation(self):
        return {
            'state': 'approval_required',
            'label': 'Technical Custody Setup Required',
            'message': 'The installer needs independent approval for six technical identities.',
            'required_count': len(self.purposes),
            'qualified_count': 0,
            'enrollment_authorized': False,
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
            'full_preflight_verified': False,
        }


def _checkout_fingerprint(scope, checkout):
    return sha256(canonical_statement({'project': scope.project, 'checkout': checkout})).hexdigest()


def _state(scope):
    path = PARENT / scope.project
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 1000
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise _deny()
    return path


def _require_lifecycle_locks(path):
    # Reuse the canonical portable operator descriptors. The native owner
    # must already be in this protected lifecycle, not an App request.
    for fd, lock in ((8, PARENT / 'lifecycle.lock'), (9, path / 'lifecycle.lock')):
        info = os.fstat(fd)
        observed = lock.lstat()
        if (
            os.readlink(f'/proc/self/fd/{fd}') != str(lock)
            or lock.resolve(strict=True) != lock
            or not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (observed.st_dev, observed.st_ino)
        ):
            raise _deny()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _read_current(*, scope, issued_at, expires_at, ports):
    if (
        not _scope_valid(scope)
        or type(ports) is not ManagedCustodyReadPorts
        or not all(callable(port) for port in (ports.read_scope, ports.read_checkout, ports.clock))
        or ports.read_scope() != scope
        or not _window(issued_at, expires_at, ports.clock())
        or expires_at > issued_at + timedelta(minutes=15)
    ):
        raise _deny()
    checkout = ports.read_checkout()
    if type(checkout) is not str:
        raise _deny()
    source_path(checkout, 'app')
    source_path(checkout, 'scripts')
    state = _state(scope)

    def read():
        if (
            ports.read_scope() != scope
            or ports.read_checkout() != checkout
            or _state(scope) != state
            or not _window(issued_at, expires_at, ports.clock())
        ):
            raise _deny()
        return _qualify_setup_preflight(
            read_technical_custody_preflight(scope.project, scope.cluster, scope.source, scope.image, checkout, state)
        )

    first = read()
    if first.state != 'custody_required' or first.completed is not None or read() != first:
        raise _deny()
    prior = sha256(
        canonical_statement({'workloads': sorted(first.prior.workloads), 'roots': sorted(first.prior.roots)})
    ).hexdigest()
    checkout_ref = _checkout_fingerprint(scope, checkout)
    body = {
        'schema': SCHEMA,
        'scope': asdict(scope),
        'prior_fingerprint': prior,
        'checkout_fingerprint': checkout_ref,
        'purposes': list(TECHNICAL_PURPOSES),
        'issued_at': issued_at.isoformat(),
        'expires_at': expires_at.isoformat(),
        'enrollment_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    fingerprint = sha256(canonical_statement(body)).hexdigest()
    return ManagedCustodyIntent(scope, prior, checkout_ref, TECHNICAL_PURPOSES, issued_at, expires_at, fingerprint)


def prepare_managed_custody(*, scope, issued_at, expires_at, ports):
    """Read-only exact six-role setup review, never a recovery attempt."""
    try:
        result = _read_current(scope=scope, issued_at=issued_at, expires_at=expires_at, ports=ports)
        if os.path.lexists(_state(scope) / CLAIM):
            raise _deny()
        return result
    except Exception:
        raise _deny() from None


def reserve_approved_custody(intent, *, ports, read_approval):
    """Atomically consume one independently approved enrollment attempt.

    The claim is not an enrollment credential. A future installed owner must
    invoke only the canonical independently authenticated native provisioning
    operation within this reservation; it must independently approve the
    generated public intake. No recovery, native role creation, or secret
    transport is performed by this function. No automatic retry after any
    uncertain claim or post-claim approval change.
    """
    try:
        if type(intent) is not ManagedCustodyIntent or not callable(read_approval):
            raise _deny()

        def current():
            value = _read_current(
                scope=intent.scope, issued_at=intent.issued_at, expires_at=intent.expires_at, ports=ports
            )
            if value != intent or read_approval() != intent.fingerprint:
                raise _deny()

        current()
        if os.path.lexists(_state(intent.scope) / CLAIM):
            raise _deny()
        current()
        path = _state(intent.scope)
        _require_lifecycle_locks(path)
        reserved_at = ports.clock()
        if not _window(intent.issued_at, intent.expires_at, reserved_at):
            raise _deny()
        raw = canonical_statement(
            {
                'schema': 'kaori.technical_witness.managed_setup_claim.v1',
                'project': intent.scope.project,
                'scope': asdict(intent.scope),
                'intent_fingerprint': intent.fingerprint,
                'prior_fingerprint': intent.prior_fingerprint,
                'checkout_fingerprint': intent.checkout_fingerprint,
                'purposes': list(intent.purposes),
                'reserved_at': reserved_at.isoformat(),
                'expires_at': intent.expires_at.isoformat(),
                'enrollment_authorized': False,
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            observed = path.lstat()
            if (
                (info.st_dev, info.st_ino) != (observed.st_dev, observed.st_ino)
                or info.st_uid != 1000
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise _deny()
            handle = os.open(CLAIM, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(handle, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
            with os.fdopen(os.open(CLAIM, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
                observed = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(observed.st_mode)
                    or observed.st_uid != 1000
                    or observed.st_nlink != 1
                    or stat.S_IMODE(observed.st_mode) != 0o600
                    or stream.read(len(raw) + 1) != raw
                ):
                    raise _deny()
            current()
            _require_lifecycle_locks(path)
            observed = _state(intent.scope).lstat()
            if (info.st_dev, info.st_ino) != (observed.st_dev, observed.st_ino):
                raise _deny()
            return raw
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None


def run_approved_custody_once(intent, *, ports, read_approval, provision_exact, qualify_origin):
    """Use only an installed owner's exact native provisioning adapter.

    The port must implement existing independent native auth, confirmation of
    the generated six-purpose public intake, temporary authority retirement,
    and protected output publication. It is not supplied by KAORI requests.
    The same invocation must reserve and run; there is no resume-from-claim
    endpoint. Native completion is independently reread, never inferred from
    a callback result. No actual owner transport or recovery route is added.
    """
    try:
        if not callable(provision_exact) or not callable(qualify_origin):
            raise _deny()
        claim = reserve_approved_custody(intent, ports=ports, read_approval=read_approval)
        checkout = ports.read_checkout()
        if type(checkout) is not str:
            raise _deny()
        source_path(checkout, 'app')
        source_path(checkout, 'scripts')
        path = _state(intent.scope)
        initial = path.lstat()

        def guard():
            _require_lifecycle_locks(path)
            info = _state(intent.scope).lstat()
            if (
                (initial.st_dev, initial.st_ino) != (info.st_dev, info.st_ino)
                or ports.read_scope() != intent.scope
                or ports.read_checkout() != checkout
                or _checkout_fingerprint(intent.scope, checkout) != intent.checkout_fingerprint
                or not _window(intent.issued_at, intent.expires_at, ports.clock())
                or read_approval() != intent.fingerprint
                or _read_private(path / CLAIM, 4096) != claim
            ):
                raise _deny()

        # Recheck the authenticated approval and absence after the durable
        # claim. The claim remains consumed even if this check fails.
        guard()
        if (
            _read_current(scope=intent.scope, issued_at=intent.issued_at, expires_at=intent.expires_at, ports=ports)
            != intent
        ):
            raise _deny()
        guard()
        provision_exact(intent)

        def qualified():
            guard()
            result = _qualify_setup_preflight(
                read_technical_custody_preflight(
                    intent.scope.project, intent.scope.cluster, intent.scope.source, intent.scope.image, checkout, path
                )
            )
            if result.state != 'qualified' or result.completed.origin != intent.scope.source:
                raise _deny()
            value = qualify_completed_custody(intent.scope, result.completed, qualify_origin=qualify_origin)
            if value.prior_fingerprint != intent.prior_fingerprint:
                raise _deny()
            guard()
            return value

        first = qualified()
        if qualified() != first:
            raise _deny()
        return {
            'state': 'qualified',
            'label': 'Technical Custody Recorded',
            'message': 'Six technical identities verified. Independent sources still require setup.',
            'qualified_count': len(intent.purposes),
            'enrollment_authorized': False,
            'provider_registration_authorized': False,
            'execution_authorized': False,
            'mutation_authorized': False,
            'full_preflight_verified': False,
        }
    except Exception:
        raise _deny() from None
