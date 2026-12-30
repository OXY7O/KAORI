"""Fixed read-only owner approval receipt for managed technical custody.

Trust starts with the independently pinned deployment-owner key, never a key
from the receipt or KAORI user input. This is an installer-only verifier;
no signing endpoint, approval writer, or recovery secret transport is added.
"""

from __future__ import annotations

import os
import posixpath
import stat
from dataclasses import asdict
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.security.authority_files import read_authority_file
from scripts.devcontainer.combined_native_installation_package import _window
from scripts.devcontainer.combined_native_witness_producer import _envelope, _scope_valid, _valid_signature
from scripts.devcontainer.managed_technical_custody_once import (
    ManagedCustodyIntent,
    ManagedCustodyReadPorts,
    run_approved_custody_once,
)
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES

SCHEMA = 'kaori.technical_witness.managed_setup_approval.v1'
READER = Path('/run/kaori/managed-technical-custody-approval')
FILE = 'approval.json'
LIMIT = 4096


def _deny():
    return AutomationPilotDenied('Protected technical custody owner approval unavailable or unqualified')


def _subpath(intent):
    if (
        type(intent) is not ManagedCustodyIntent
        or not _scope_valid(intent.scope)
        or not _digest(intent.fingerprint)
        or not _digest(intent.prior_fingerprint)
        or not _digest(intent.checkout_fingerprint)
        or intent.purposes != TECHNICAL_PURPOSES
    ):
        raise _deny()
    return private_subpath(intent.scope.project, 'combined-independent-witness/custody-approval/' + intent.fingerprint)


def managed_custody_approval_mount(intent):
    """Exact read-only receipt mount for the independently admitted owner installer."""
    return f'type=volume,source={VOLUME},volume-subpath={_subpath(intent)},volume-nocopy,target={READER},readonly'


def _require_mount(intent):
    target = READER
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(intent)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    info = target.lstat()
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or 'ro' not in rows[0][5].split(',')
        or 'rw' in rows[0][5].split(',')
        or target.resolve(strict=True) != target
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or not os.statvfs(target).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    return target


def _qualify_wire(wire, intent, owner_key, now):
    payload, signature = _envelope(wire, LIMIT)
    if (
        set(payload)
        != {
            'schema',
            'scope',
            'intent_fingerprint',
            'prior_fingerprint',
            'purposes',
            'operation',
            'decision',
            'issued_at',
            'expires_at',
            'execution_authorized',
            'mutation_authorized',
            'provider_registration_authorized',
        }
        or payload['schema'] != SCHEMA
        or canonical_statement({'scope': payload['scope']}) != canonical_statement({'scope': asdict(intent.scope)})
        or payload['intent_fingerprint'] != intent.fingerprint
        or payload['prior_fingerprint'] != intent.prior_fingerprint
        or payload['purposes'] != list(intent.purposes)
        or payload['operation'] != 'prepare_technical_custody'
        or payload['decision'] != 'approve'
        or any(
            payload[field] is not False
            for field in ('execution_authorized', 'mutation_authorized', 'provider_registration_authorized')
        )
    ):
        raise _deny()
    issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
    if not intent.issued_at <= issued <= now < expires <= intent.expires_at or not _valid_signature(
        payload, signature, owner_key, now
    ):
        raise _deny()


def bind_managed_custody_approval_reader(*, intent, read_scope, read_owner_key, clock):
    """Bind a fixed signed receipt to the existing independently authenticated owner pin.

    The installer supplies the trusted current owner pin and scope; the
    receipt cannot appoint a signer. The approval port returns only the
    exact approved intent fingerprint, never a raw signature or key.
    """
    try:
        _subpath(intent)
        if not all(callable(port) for port in (read_scope, read_owner_key, clock)):
            raise _deny()

        def read():
            try:
                if read_scope() != intent.scope or not _window(intent.issued_at, intent.expires_at, clock()):
                    raise _deny()
                key = read_owner_key()
                if type(key) is not bytes or len(key) != 32:
                    raise _deny()
                folder = _require_mount(intent)
                if os.listdir(folder) != [FILE]:
                    raise _deny()
                wire = read_authority_file(folder, FILE, max_bytes=LIMIT)
                _qualify_wire(wire, intent, key, clock())
                _require_mount(intent)
                if (
                    os.listdir(folder) != [FILE]
                    or read_authority_file(folder, FILE, max_bytes=LIMIT) != wire
                    or read_owner_key() != key
                    or read_scope() != intent.scope
                    or not _window(intent.issued_at, intent.expires_at, clock())
                ):
                    raise _deny()
                _qualify_wire(wire, intent, key, clock())
                _require_mount(intent)
                return intent.fingerprint
            except Exception:
                raise _deny() from None

        return read
    except Exception:
        raise _deny() from None


def run_protected_managed_custody(intent, *, ports, read_owner_key, provision_exact, qualify_origin):
    """Protected owner entry point: a signed pinned approval, not a caller-supplied digest.

    The native owner/provisioning ports must come from separately admitted
    installer authority. It has no registered application route or public
    credential input. Existing custody, lifecycle locks, one-time reservation,
    and independent readback are enforced by the canonical supervisor.
    """
    try:
        if type(ports) is not ManagedCustodyReadPorts:
            raise _deny()
        read_approval = bind_managed_custody_approval_reader(
            intent=intent, read_scope=ports.read_scope, read_owner_key=read_owner_key, clock=ports.clock
        )
        return run_approved_custody_once(
            intent,
            ports=ports,
            read_approval=read_approval,
            provision_exact=provision_exact,
            qualify_origin=qualify_origin,
        )
    except Exception:
        raise _deny() from None
