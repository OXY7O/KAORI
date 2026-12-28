"""One attempt-owned public release projection, separate from the worker volume.

No credential, provider material, or path aliases. Reuse the existing exact
create-only public volume writer and independent readonly readback. The
registry owns this volume and closes it after the measurement consumers.
"""

from __future__ import annotations

import json
import os
import stat
from hashlib import sha256
from pathlib import Path

from app.infrastructure_automation.remote_combined_technical_lifecycle import valid_reservation
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_result_identity import (
    RELEASE_FILES,
    identity_volume_name,
    prepare_release_volume,
    public_release_hashes,
    read_identity_volume,
    remove_identity_volume,
)
from scripts.devcontainer.worker_result_network import _docker

_ROOT = Path('/workspace/kaori')


def _deny():
    return ValueError('Protected combined public release projection refused')


def release_nonce(nonce):
    if not _digest(nonce):
        raise _deny()
    return sha256(b'kaori.combined.public-release.v1\0' + nonce.encode('ascii')).hexdigest()


def release_volume_name(project, nonce):
    return identity_volume_name(project, release_nonce(nonce))


def release_mounts(project, nonce):
    volume = release_volume_name(project, nonce)
    args = []
    for name in RELEASE_FILES:
        args += [
            '--mount',
            f'type=volume,source={volume},target=/workspace/kaori/.devcontainer/{name},'
            f'volume-subpath={name},volume-nocopy,readonly',
        ]
    return args


def release_digest(root):
    hashes = public_release_hashes(root)
    return sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode('ascii')).hexdigest()


def mounted_release_matches(expected, root=_ROOT):
    try:
        if not _digest(expected):
            return False
        for name in RELEASE_FILES:
            path = root / '.devcontainer' / name
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o444
                or not os.statvfs(path).f_flag & os.ST_RDONLY
            ):
                return False
        return release_digest(root) == expected
    except Exception:
        return False


class CombinedPublicRelease:
    def __init__(self, bound, reservation):
        if type(bound) is not BoundLedger or not valid_reservation(reservation):
            raise _deny()
        self.bound = bound
        self.reservation = reservation
        self.nonce = release_nonce(reservation.nonce)
        self.name = release_volume_name(bound.project, reservation.nonce)
        self.digest = None
        self.attempted = self.prepared = self.closed = False

    def prepare(self):
        if self.attempted or self.closed:
            raise _deny()
        self.attempted = True
        self.bound.require_current()
        self.digest = release_digest(_ROOT)
        if prepare_release_volume(self.bound.project, self.nonce, self.bound.image, _ROOT) != self.name:
            raise _deny()
        # Creation and independent readonly byte readback completed. This is
        # the only state that qualifies retirement of our exact volume.
        self.prepared = True
        if not self.current():
            raise _deny()

    def current(self):
        try:
            if not self.prepared or self.closed:
                return False
            self.bound.require_current()
            return (
                read_identity_volume(self.bound.project, self.nonce)['Name'] == self.name
                and release_digest(_ROOT) == self.digest
            )
        except Exception:
            return False

    def close(self):
        if self.closed:
            return False
        self.closed = True
        try:
            if self.prepared:
                remove_identity_volume(self.bound.project, self.nonce)
            elif self.name in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines():
                # Unknown creation response or pre-existing object: never
                # infer ownership from a derived name.
                return False
            return True
        except Exception:
            return False
