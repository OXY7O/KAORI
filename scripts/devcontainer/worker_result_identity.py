"""Attempt-owned public NSS account files for the pinned isolated selected EE.

Docker Desktop may translate single-file WSL binds into opaque daemon aliases.
Do not accept an unverified path alias. Put the exact, nonsecret reviewed
account files in a create-only, labeled one-attempt local volume, use immutable
read-only subpath mounts, and independently verify the bytes before launch.
No identity credential, provider access, image change or deployment admission.
"""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.portable_docker import PROJECT
from scripts.devcontainer.worker_result_network import _docker

IDENTITY_DIGESTS = {
    'passwd': '0cb05fa8923a158fce3f979a93a541b6abfb951cda68d614d5afcb11efab8397',
    'group': '8ae8601ac5cb6e4dd2debf2aeb2cd93c95a18c6d618738be10b795743be3515b',
}
_NONCE = re.compile(r'[a-f0-9]{64}')
_LABEL = 'kaori.result.identity-nonce'
_PROJECT = 'kaori.result.identity-project'


def _deny() -> ValueError:
    return ValueError('Protected public worker account volume refused')


def identity_volume_name(project: str, nonce: str) -> str:
    if PROJECT.fullmatch(project) is None or _NONCE.fullmatch(nonce) is None:
        raise _deny()
    return project + '-result-identity-' + nonce


def qualified_identity_volume(project: str, nonce: str, row: dict) -> bool:
    try:
        return (
            row['Name'] == identity_volume_name(project, nonce)
            and row['Driver'] == 'local'
            and row['Scope'] == 'local'
            and row['Labels'] == {_LABEL: nonce, _PROJECT: project}
            and not row['Options']
        )
    except Exception:
        return False


def read_identity_volume(project: str, nonce: str) -> dict:
    name = identity_volume_name(project, nonce)
    rows = json.loads(_docker('volume', 'inspect', name))
    if len(rows) != 1 or not qualified_identity_volume(project, nonce, rows[0]):
        raise _deny()
    return rows[0]


def remove_identity_volume(project: str, nonce: str) -> None:
    name = identity_volume_name(project, nonce)
    read_identity_volume(project, nonce)
    if _docker('volume', 'rm', name) != name or name in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines():
        raise _deny()


def identity_source_bytes(source: Path) -> dict[str, bytes]:
    result = {}
    for name, digest in IDENTITY_DIGESTS.items():
        path = source / '.devcontainer' / ('result-worker-identity.' + name)
        body = path.read_bytes()
        if not 0 < len(body) <= 4096 or sha256(body).hexdigest() != digest:
            raise _deny()
        result[name] = body
    return result


RELEASE_FILES = ('automation-worker-image', 'automation-worker-release.json')


def public_release_bytes(source: Path) -> dict[str, bytes]:
    """Only the two existing validated public immutable worker release pins."""
    from scripts.devcontainer.worker_authority_observation import read_worker_release

    read_worker_release(source)
    result = {}
    for name in RELEASE_FILES:
        path = source / '.devcontainer' / name
        if path.is_symlink() or not path.is_file():
            raise _deny()
        raw = path.read_bytes()
        if not 0 < len(raw) <= 4096:
            raise _deny()
        result[name] = raw
    return result


def public_release_hashes(source: Path) -> dict[str, str]:
    return {name: sha256(raw).hexdigest() for name, raw in public_release_bytes(source).items()}


def prepare_identity_volume(project: str, nonce: str, image: str, source: Path) -> str:
    """One new public volume only. The pinned worker image writes no private state."""
    bodies = {**identity_source_bytes(source), **public_release_bytes(source)}
    return _prepare_public_volume(project, nonce, image, bodies)


def prepare_release_volume(project: str, nonce: str, image: str, source: Path) -> str:
    """Same proven create/readback transport, limited to two public release files."""
    return _prepare_public_volume(project, nonce, image, public_release_bytes(source))


def _prepare_public_volume(project: str, nonce: str, image: str, bodies: dict[str, bytes]) -> str:
    name = identity_volume_name(project, nonce)
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise _deny()
    if set(bodies) not in (set(RELEASE_FILES), set(RELEASE_FILES) | set(IDENTITY_DIGESTS)):
        raise _deny()
    if name in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines():
        raise _deny()
    if _docker('volume', 'create', '--label', _LABEL + '=' + nonce, '--label', _PROJECT + '=' + project, name) != name:
        raise _deny()
    try:
        read_identity_volume(project, nonce)
        common = [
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
        writer = """import json,os,stat,sys
from pathlib import Path
from hashlib import sha256
root=Path('/identity')
expected=json.loads(sys.argv[1])
data=json.load(sys.stdin)
assert set(data)==set(expected) and not list(root.iterdir())
for name,digest in expected.items():
 body=bytes.fromhex(data[name])
 assert sha256(body).hexdigest()==digest
 fd=os.open(root/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444)
 with os.fdopen(fd,'wb') as stream:
  stream.write(body);stream.flush();os.fsync(stream.fileno())
print('PUBLIC_IDENTITY_WRITTEN')
"""
        mount = f'type=volume,source={name},target=/identity,volume-nocopy'
        pins = json.dumps(
            {name: sha256(body).hexdigest() for name, body in bodies.items()}, sort_keys=True, separators=(',', ':')
        )
        if (
            _docker(
                *common,
                '--user',
                '0:0',
                '-i',
                '--mount',
                mount,
                image,
                '-B',
                '-c',
                writer,
                pins,
                stdin=json.dumps({k: v.hex() for k, v in bodies.items()}),
            )
            != 'PUBLIC_IDENTITY_WRITTEN'
        ):
            raise _deny()
        reader = """import json,os,stat,sys
from pathlib import Path
from hashlib import sha256
root=Path('/identity')
expected=json.loads(sys.argv[1])
assert os.statvfs(root).f_flag & os.ST_RDONLY and set(p.name for p in root.iterdir())==set(expected)
for name,digest in expected.items():
 path=root/name
 info=path.lstat()
 assert stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o444
 assert sha256(path.read_bytes()).hexdigest()==digest
print('PUBLIC_IDENTITY_READBACK')
"""
        if (
            _docker(*common, '--user', '1000:1000', '--mount', mount + ',readonly', image, '-B', '-c', reader, pins)
            != 'PUBLIC_IDENTITY_READBACK'
        ):
            raise _deny()
        read_identity_volume(project, nonce)
        return name
    except Exception:
        remove_identity_volume(project, nonce)
        raise
