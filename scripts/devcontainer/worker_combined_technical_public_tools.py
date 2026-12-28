"""Fixed, executable public verifier bytes in one attempt-owned readonly volume.

Only already pinned gh/cosign binaries are accepted. A verified parent
readonly mount is read by the controller, not re-bound through opaque
Docker Desktop aliases. No socket, home directory, or private credentials
are mounted into the recipient role.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from hashlib import sha256
from pathlib import Path

from app.infrastructure_automation.remote_combined_technical_lifecycle import valid_reservation
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_public_evidence_host import _COSIGN_HASH, _GH_HASH
from scripts.devcontainer.worker_result_identity import (
    identity_volume_name,
    read_identity_volume,
    remove_identity_volume,
)
from scripts.devcontainer.worker_result_network import _docker

_TOOLS = Path('/run/kaori/evidence-tools')
PINS = {'gh': _GH_HASH, 'cosign': _COSIGN_HASH}
# Exact byte sizes of the existing digest-pinned public binaries, not an
# open-ended transport limit. The cached cosign is larger than 128 MiB.
SIZES = {'gh': 41722016, 'cosign': 141178082}


def _deny():
    return ValueError('Protected combined public verifier tools refused')


def tools_nonce(nonce):
    if not _digest(nonce):
        raise _deny()
    return sha256(b'kaori.combined.public-tools.v1\0' + nonce.encode('ascii')).hexdigest()


def tools_volume_name(project, nonce):
    return identity_volume_name(project, tools_nonce(nonce))


def tools_mount(project, nonce):
    return f'type=volume,source={tools_volume_name(project, nonce)},target={_TOOLS},volume-nocopy,readonly'


def _tool_bytes(path):
    if not os.statvfs(path).f_flag & os.ST_RDONLY or set(p.name for p in path.iterdir()) != set(PINS):
        raise _deny()
    result = {}
    for name, pin in PINS.items():
        entry = path / name
        info = entry.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size != SIZES[name]
            or not info.st_mode & stat.S_IXUSR
            or info.st_mode & 0o222
        ):
            raise _deny()
        with entry.open('rb') as f:
            raw = f.read(SIZES[name] + 1)
        if len(raw) != info.st_size or sha256(raw).hexdigest() != pin:
            raise _deny()
        result[name] = raw
    return result


_WRITER = """
import json,os,sys
from pathlib import Path
from hashlib import sha256
root=Path('/tools')
expected=json.loads(sys.argv[1])
assert set(expected)=={'gh','cosign'} and not list(root.iterdir())
for name,(length,digest) in expected.items():
 assert length=={'gh':41722016,'cosign':141178082}[name]
 fd=os.open(root/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o555)
 h=sha256()
 with os.fdopen(fd,'wb') as f:
  os.fchmod(f.fileno(),0o555)
  while length:
   raw=sys.stdin.buffer.read(min(length,1024*1024))
   assert raw
   h.update(raw);f.write(raw);length-=len(raw)
  f.flush();os.fsync(f.fileno())
 assert h.hexdigest()==digest
assert not sys.stdin.buffer.read(1)
print('PUBLIC_TOOLS_WRITTEN')
"""

_READER = """
import json,os,stat,sys
from pathlib import Path
from hashlib import sha256
root=Path('/tools')
expected=json.loads(sys.argv[1])
assert os.statvfs(root).f_flag & os.ST_RDONLY and set(p.name for p in root.iterdir())==set(expected)
for name,(length,digest) in expected.items():
 path=root/name
 i=path.lstat()
 assert stat.S_ISREG(i.st_mode) and i.st_uid==0 and i.st_nlink==1 and stat.S_IMODE(i.st_mode)==0o555 and i.st_size==length
 with path.open('rb') as f:
  assert length=={'gh':41722016,'cosign':141178082}[name]
  assert sha256(f.read(length+1)).hexdigest()==digest
print('PUBLIC_TOOLS_READBACK')
"""


def _transfer(image, volume, bodies):
    pins = json.dumps({k: [len(v), PINS[k]] for k, v in bodies.items()}, separators=(',', ':'))
    # JSON order is retained on both sides. Only fixed named raw public
    # binaries are streamed; no tar paths, shell, or executable input.
    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--entrypoint',
        'python',
    ]
    mount = f'type=volume,source={volume},target=/tools,volume-nocopy'
    for user, ro, script, data, marker in (
        ('0:0', '', _WRITER, b''.join(bodies.values()), b'PUBLIC_TOOLS_WRITTEN'),
        ('1000:1000', ',readonly', _READER, None, b'PUBLIC_TOOLS_READBACK'),
    ):
        result = subprocess.run(
            [
                *common,
                '--user',
                user,
                *(['-i'] if data is not None else []),
                '--mount',
                mount + ro,
                image,
                '-B',
                '-c',
                script,
                pins,
            ],
            input=data,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0 or result.stdout.strip() != marker:
            raise _deny()


class CombinedPublicTools:
    def __init__(self, bound, reservation):
        if (
            type(bound) is not BoundLedger
            or not valid_reservation(reservation)
            or not isinstance(bound.image, str)
            or not bound.image.startswith('sha256:')
            or not _digest(bound.image[7:])
        ):
            raise _deny()
        self.bound = bound
        self.reservation = reservation
        self.nonce = tools_nonce(reservation.nonce)
        self.name = tools_volume_name(bound.project, reservation.nonce)
        self.attempted = self.created = self.prepared = self.closed = False

    def prepare(self):
        if self.attempted or self.closed:
            raise _deny()
        self.attempted = True
        self.bound.require_current()
        bodies = _tool_bytes(_TOOLS)
        if self.name in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines():
            raise _deny()
        if (
            _docker(
                'volume',
                'create',
                '--label',
                'kaori.result.identity-nonce=' + self.nonce,
                '--label',
                'kaori.result.identity-project=' + self.bound.project,
                self.name,
            )
            != self.name
        ):
            raise _deny()
        read_identity_volume(self.bound.project, self.nonce)
        self.created = True
        _transfer(self.bound.image, self.name, bodies)
        self.prepared = True
        if not self.current():
            raise _deny()

    def current(self):
        try:
            if not self.prepared or self.closed:
                return False
            self.bound.require_current()
            return read_identity_volume(self.bound.project, self.nonce)['Name'] == self.name
        except Exception:
            return False

    def close(self):
        if self.closed:
            return False
        self.closed = True
        try:
            if self.created:
                remove_identity_volume(self.bound.project, self.nonce)
            elif self.name in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines():
                return False
            return True
        except Exception:
            return False
