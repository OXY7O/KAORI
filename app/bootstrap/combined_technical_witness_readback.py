"""Protected native evidence readback candidate.

Two separately admitted read-only mounts are required. The trusted owner pins
the exact appointment, bundle identity and result; the producer mount can
carry only bounded public evidence parts. Neither this reader nor the
post-start owner creates a key, admission, mount, or provider observation.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_witness_authority import CombinedWitnessAppointment
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.security.authority_files import list_authority_files, read_authority_file

# These are installation-owned public read-only mounts, absent in the
# current passive development configuration. No installation is registered.
_AUTHORITY = Path('/run/kaori/combined-independent-witness-authority')
_EVIDENCE = Path('/run/kaori/combined-independent-witness-evidence')
_SCHEMA = 'kaori.automation.combined_technical_witness_readback.v1'
_PART_BYTES = 16384
_MAX_BYTES = 262144
_MAX_PARTS = _MAX_BYTES // _PART_BYTES


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedCombinedWitnessReadback:
    appointment: CombinedWitnessAppointment
    bundle_wire: bytes


def _deny():
    return AutomationPilotDenied('Protected independent technical witness readback refused')


def _mount_present(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        # Only a genuinely absent path is optional; a dangling symlink or
        # accessible but invalid mount must never look like absence.
        return False
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or path.resolve(strict=True) != path
        or not os.statvfs(path).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    return True


def read_protected_combined_witnesses(
    *,
    binding: CombinedTechnicalResultBinding,
    result_fingerprint: str,
) -> ProtectedCombinedWitnessReadback | None:
    """Resolve an exact current result from immutable public owner readback.

    Fully uninstalled or exact attempt absent => partial Unknown. The presence
    of only one mount, orphaned parts, malformed/foreign pin, truncation,
    mismatched digest, or ambiguous readback => fail closed, not fallback.
    The canonical summary independently verifies signatures and time windows.
    """
    try:
        if type(binding) is not CombinedTechnicalResultBinding or not _digest(result_fingerprint):
            raise _deny()
        statement = binding.statement()
        if not _digest(binding.attempt_nonce):
            raise _deny()
        authority, evidence = _mount_present(_AUTHORITY), _mount_present(_EVIDENCE)
        if not authority and not evidence:
            return None
        if not authority or not evidence:
            raise _deny()
        prefix = 'attempt-' + binding.attempt_nonce
        pin_name, appointment_name = prefix + '.json', prefix + '.appointment'
        trusted_names = list_authority_files(_AUTHORITY, prefix, max_matches=2)
        source_names = list_authority_files(_EVIDENCE, prefix, max_matches=_MAX_PARTS)
        if trusted_names is None or source_names is None:
            raise _deny()
        if not trusted_names and not source_names:
            return None
        if set(trusted_names) != {pin_name, appointment_name} or not source_names:
            raise _deny()
        pin_wire = read_authority_file(_AUTHORITY, pin_name)
        appointment_wire = read_authority_file(_AUTHORITY, appointment_name)
        root = read_authority_file(_AUTHORITY, 'root.pub', max_bytes=32)
        if (
            type(pin_wire) is not bytes
            or type(appointment_wire) is not bytes
            or type(root) is not bytes
            or len(root) != 32
        ):
            raise _deny()
        pin = json.loads(pin_wire)
        if (
            type(pin) is not dict
            or canonical_statement(pin) != pin_wire
            or set(pin)
            != {
                'schema',
                'binding',
                'result_fingerprint',
                'appointment_fingerprint',
                'bundle_fingerprint',
                'bundle_bytes',
                'execution_authorized',
                'mutation_authorized',
            }
            or pin['schema'] != _SCHEMA
            or canonical_statement({'binding': pin['binding']}) != canonical_statement({'binding': statement})
            or pin['result_fingerprint'] != result_fingerprint
            or not _digest(pin['appointment_fingerprint'])
            or not _digest(pin['bundle_fingerprint'])
            or pin['appointment_fingerprint'] != sha256(appointment_wire).hexdigest()
            or type(pin['bundle_bytes']) is not int
            or not 0 < pin['bundle_bytes'] <= _MAX_BYTES
            or pin['execution_authorized'] is not False
            or pin['mutation_authorized'] is not False
        ):
            raise _deny()
        count = (pin['bundle_bytes'] + _PART_BYTES - 1) // _PART_BYTES
        expected = tuple(f'{prefix}-part-{i:02d}.bin' for i in range(count))
        if source_names != expected:
            raise _deny()
        parts = []
        for i, name in enumerate(expected):
            size = min(_PART_BYTES, pin['bundle_bytes'] - i * _PART_BYTES)
            part = read_authority_file(_EVIDENCE, name, max_bytes=size)
            if type(part) is not bytes or len(part) != size:
                raise _deny()
            parts.append(part)
        wire = b''.join(parts)
        if len(wire) != pin['bundle_bytes'] or sha256(wire).hexdigest() != pin['bundle_fingerprint']:
            raise _deny()
        # Do not accept a replaced root/manifest or new orphaned files during the read.
        if (
            read_authority_file(_AUTHORITY, 'root.pub', max_bytes=32) != root
            or read_authority_file(_AUTHORITY, pin_name) != pin_wire
            or read_authority_file(_AUTHORITY, appointment_name) != appointment_wire
            or list_authority_files(_AUTHORITY, prefix, max_matches=2) != trusted_names
            or list_authority_files(_EVIDENCE, prefix, max_matches=_MAX_PARTS) != source_names
            or not _mount_present(_AUTHORITY)
            or not _mount_present(_EVIDENCE)
        ):
            raise _deny()
        return ProtectedCombinedWitnessReadback(
            CombinedWitnessAppointment(appointment_wire, pin['appointment_fingerprint'], root), wire
        )
    except Exception:
        raise _deny() from None
