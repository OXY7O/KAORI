"""Read fixed, mount-isolated public native provider receipts.

Only an installed read-only provider mount can establish genuine absence.
A missing, writable, incomplete or changed mount is not absent evidence.
The producer separately validates the actual provider signature and contents.
"""

from __future__ import annotations

import json
import posixpath
from hashlib import sha256
from pathlib import Path

from app.bootstrap.combined_technical_witness_readback import _mount_present
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.security.authority_files import list_authority_files, read_authority_file
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessInstallation
from scripts.devcontainer.portable_docker import PROJECT, VOLUME, private_subpath

PROVIDER_PATHS = {
    purpose: Path('/run/kaori/combined-native-provider-observation') / purpose for purpose in sorted(PURPOSES)
}
RECEIPT_SCHEMA = 'kaori.automation.combined_native_provider_readback.v1'
_PART_BYTES = 16384
_MAX_BYTES = 32768


def _deny():
    return AutomationPilotDenied('Protected native provider receipt refused')


def provider_subpath(project: str, purpose: str) -> str:
    if type(project) is not str or PROJECT.fullmatch(project) is None or purpose not in PROVIDER_PATHS:
        raise _deny()
    return private_subpath(project, f'combined-independent-witness/providers/{purpose}')


def provider_reader_mounts(project: str) -> tuple[str, ...]:
    return tuple(
        f'type=volume,source={VOLUME},volume-subpath={provider_subpath(project, purpose)},volume-nocopy,target={path},readonly'
        for purpose, path in sorted(PROVIDER_PATHS.items())
    )


def provider_writer_path(purpose: str) -> Path:
    if purpose not in PROVIDER_PATHS:
        raise _deny()
    return Path('/run/kaori/combined-native-provider-writer') / purpose


def provider_writer_mount(project: str, purpose: str) -> str:
    return f'type=volume,source={VOLUME},volume-subpath={provider_subpath(project, purpose)},volume-nocopy,target={provider_writer_path(purpose)}'


def _require_mount(project, purpose):
    directory = PROVIDER_PATHS[purpose]
    source = provider_subpath(project, purpose)
    suffix = '/volumes/' + VOLUME + '/_data/' + source
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and row[4] == str(directory)
    ]
    if (
        len(rows) != 1
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or 'ro' not in rows[0][5].split(',')
        or 'rw' in rows[0][5].split(',')
        or not _mount_present(directory)
    ):
        raise _deny()


def require_native_provider_mounts(project: str) -> None:
    """An admitted producer must have all four independent read-only inputs before signing."""
    try:
        for purpose in sorted(PROVIDER_PATHS):
            _require_mount(project, purpose)
    except Exception:
        raise _deny() from None


def read_native_provider_receipt(
    *,
    installation: NativeWitnessInstallation,
    purpose: str,
    binding: CombinedTechnicalResultBinding,
    context_fingerprint: str,
    result_fingerprint: str,
) -> bytes | None:
    try:
        if (
            type(installation) is not NativeWitnessInstallation
            or type(binding) is not CombinedTechnicalResultBinding
            or purpose not in PROVIDER_PATHS
            or not _digest(binding.attempt_nonce)
            or not _digest(result_fingerprint)
            or context_fingerprint != binding.target_review_fingerprint
            or (binding.connection_id, binding.source_review_fingerprint, binding.ee_digest)
            != (
                installation.scope.connection_id,
                installation.scope.source_review_fingerprint,
                installation.scope.ee_digest,
            )
        ):
            raise _deny()
        project = installation.scope.project
        pin = dict(installation.pins).get('provider:' + purpose)
        directory = PROVIDER_PATHS[purpose]
        prefix = 'attempt-' + binding.attempt_nonce
        manifest_name = prefix + '.json'
        _require_mount(project, purpose)
        names = list_authority_files(directory, prefix, max_matches=3)
        if names is None:
            raise _deny()
        if not names:
            _require_mount(project, purpose)
            if list_authority_files(directory, prefix, max_matches=3) != names:
                raise _deny()
            return None
        if pin is None:
            raise _deny()
        manifest_wire = read_authority_file(directory, manifest_name)
        if type(manifest_wire) is not bytes:
            raise _deny()
        manifest = json.loads(manifest_wire)
        if (
            type(manifest) is not dict
            or canonical_statement(manifest) != manifest_wire
            or set(manifest)
            != {
                'schema',
                'purpose',
                'binding',
                'context_fingerprint',
                'result_fingerprint',
                'provider_authority_ref',
                'receipt_fingerprint',
                'receipt_bytes',
            }
            or manifest['schema'] != RECEIPT_SCHEMA
            or manifest['purpose'] != purpose
            or canonical_statement({'binding': manifest['binding']})
            != canonical_statement({'binding': binding.statement()})
            or manifest['context_fingerprint'] != context_fingerprint
            or manifest['result_fingerprint'] != result_fingerprint
            or manifest['provider_authority_ref'] != pin.authority_ref
            or not _digest(manifest['receipt_fingerprint'])
            or type(manifest['receipt_bytes']) is not int
            or not 0 < manifest['receipt_bytes'] <= _MAX_BYTES
        ):
            raise _deny()
        size = manifest['receipt_bytes']
        expected = tuple(f'{prefix}-part-{i:02d}.bin' for i in range((size + _PART_BYTES - 1) // _PART_BYTES))
        if names != tuple(sorted((manifest_name, *expected))):
            raise _deny()
        parts = []
        for i, name in enumerate(expected):
            count = min(_PART_BYTES, size - i * _PART_BYTES)
            part = read_authority_file(directory, name, max_bytes=count)
            if type(part) is not bytes or len(part) != count:
                raise _deny()
            parts.append(part)
        wire = b''.join(parts)
        if len(wire) != size or sha256(wire).hexdigest() != manifest['receipt_fingerprint']:
            raise _deny()
        _require_mount(project, purpose)
        if (
            read_authority_file(directory, manifest_name) != manifest_wire
            or list_authority_files(directory, prefix, max_matches=3) != names
            or any(
                read_authority_file(directory, name, max_bytes=len(part)) != part
                for name, part in zip(expected, parts, strict=True)
            )
        ):
            raise _deny()
        return wire
    except Exception:
        raise _deny() from None
