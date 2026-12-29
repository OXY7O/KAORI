"""Create-only public receipt writer for one independently admitted source.

The writer has no signing key, native credential or observation endpoint.
An independent owner supplies a current, requalified publication, never a
free-form filesystem path. No live provider or writer is registered here.
"""

from __future__ import annotations

import fcntl
import json
import os
import posixpath
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    PURPOSES,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_provider_readback import (
    _MAX_BYTES,
    _PART_BYTES,
    RECEIPT_SCHEMA,
    provider_subpath,
    provider_writer_path,
)
from scripts.devcontainer.combined_native_witness_installer import _write_batch
from scripts.devcontainer.combined_native_witness_producer import _current, _provider_observations
from scripts.devcontainer.portable_docker import VOLUME


def _deny():
    return AutomationPilotDenied('Native provider receipt publication refused')


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderPublication:
    project: str
    purpose: str
    attempt_nonce: str
    installation_fingerprint: str
    files: tuple[tuple[str, bytes], ...]


def prepare_native_provider_publication(
    *,
    installation,
    appointment,
    purpose,
    context,
    binding,
    targets,
    result_wire,
    root_key,
    receipt_wire,
    provider_wire,
    not_before,
    not_after,
    clock,
    read_current,
    excluded_keys,
):
    try:
        now = clock()
        if purpose not in PURPOSES or context.fingerprint(targets) != binding.target_review_fingerprint:
            raise _deny()
        signed = verify_combined_technical_handoff(
            result_wire,
            binding=binding,
            targets=targets,
            root_key=root_key,
            receipt_wire=receipt_wire,
            not_before=not_before,
            not_after=not_after,
            now=now,
        )
        receipt = verify_combined_technical_key_receipt(
            receipt_wire, binding=binding, root_key=root_key, not_before=not_before, not_after=not_after, now=now
        )
        excluded = tuple(set((*excluded_keys, root_key.public_bytes_raw(), receipt.result_key)))
        pins = _current(installation, binding, now, read_current, excluded)
        if appointment.root_public_key != pins['appointment'].public_key:
            raise _deny()
        appointed = qualify_combined_witness_appointment(
            appointment, binding=binding, not_before=not_before, not_after=not_after, now=now, excluded_keys=excluded
        )
        if appointed.expires_at > installation.expires_at or any(
            (appointed.pins[p].public_key, appointed.pins[p].authority_ref)
            != (pins['witness:' + p].public_key, pins['witness:' + p].authority_ref)
            for p in PURPOSES
        ):
            raise _deny()
        review = RemoteTechnicalReview(tuple(item.technical for item in signed.review.hosts))
        _provider_observations(
            provider_wire,
            purpose,
            pins['provider:' + purpose],
            binding=binding,
            context=context,
            targets=targets,
            review=review,
            result=signed.fingerprint,
            appointment=appointed,
            appointment_fingerprint=appointment.expected_fingerprint,
            now=now,
        )
        _current(installation, binding, clock(), read_current, excluded)
        prefix = 'attempt-' + binding.attempt_nonce
        manifest = canonical_statement(
            {
                'schema': RECEIPT_SCHEMA,
                'purpose': purpose,
                'binding': binding.statement(),
                'context_fingerprint': context.fingerprint(targets),
                'result_fingerprint': signed.fingerprint,
                'provider_authority_ref': pins['provider:' + purpose].authority_ref,
                'receipt_fingerprint': sha256(provider_wire).hexdigest(),
                'receipt_bytes': len(provider_wire),
            }
        )
        parts = tuple(
            (f'{prefix}-part-{i:02d}.bin', provider_wire[offset : offset + _PART_BYTES])
            for i, offset in enumerate(range(0, len(provider_wire), _PART_BYTES))
        )
        return NativeProviderPublication(
            installation.scope.project,
            purpose,
            binding.attempt_nonce,
            installation.fingerprint,
            (*parts, (prefix + '.json', manifest)),
        )
    except Exception:
        raise _deny() from None


def _open_provider_writer(project, purpose):
    if os.geteuid() != 0:
        raise _deny()
    source = provider_subpath(project, purpose)
    destination = provider_writer_path(purpose)
    suffix = '/volumes/' + VOLUME + '/_data/' + source
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and row[4] == str(destination)
    ]
    if (
        len(rows) != 1
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or 'rw' not in rows[0][5].split(',')
        or 'ro' in rows[0][5].split(',')
        or destination.resolve(strict=True) != destination
    ):
        raise _deny()
    fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or os.fstatvfs(fd).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _validate(project, purpose, p, read_current):
    if (
        type(p) is not NativeProviderPublication
        or p.project != project
        or p.purpose != purpose
        or purpose not in PURPOSES
        or not _digest(p.attempt_nonce)
        or not _digest(p.installation_fingerprint)
        or read_current() != p
        or not 2 <= len(p.files) <= 3
    ):
        raise _deny()
    prefix = 'attempt-' + p.attempt_nonce
    if (
        tuple(name for name, _ in p.files)
        != tuple(f'{prefix}-part-{i:02d}.bin' for i in range(len(p.files) - 1)) + (prefix + '.json',)
        or any(type(raw) is not bytes or not 0 < len(raw) <= _PART_BYTES for _, raw in p.files)
        or any(len(raw) != _PART_BYTES for _, raw in p.files[:-2])
    ):
        raise _deny()
    manifest = json.loads(p.files[-1][1])
    raw = b''.join(raw for _, raw in p.files[:-1])
    if (
        canonical_statement(manifest) != p.files[-1][1]
        or manifest['schema'] != RECEIPT_SCHEMA
        or manifest['purpose'] != purpose
        or manifest['binding']['attempt_nonce'] != p.attempt_nonce
        or not 0 < len(raw) <= _MAX_BYTES
        or len(raw) != manifest['receipt_bytes']
        or sha256(raw).hexdigest() != manifest['receipt_fingerprint']
    ):
        raise _deny()
    return prefix


def publish_native_provider_receipt(project, purpose, publication, *, read_current):
    """One exact create-only parts-then-manifest write. No partial recovery."""
    fd = None
    try:
        prefix = _validate(project, purpose, publication, read_current)
        fd = _open_provider_writer(project, purpose)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _write_batch(
            fd, prefix, publication.files, lambda: _validate(project, purpose, publication, read_current)
        )
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
