"""Write/read an exact public one-time upgrade completion receipt.

Only the trusted portable installer calls 'record' after the independent native
recovery process reports successful temporary authority retirement. No keys,
tokens, generic file write, or UI enablement.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer.managed_issuer_protocol import canonical_statement  # noqa: E402

NAME = 'managed-issuer-upgrade-verified.json'


def require(condition):
    if not condition:
        raise ValueError('Managed issuer upgrade receipt refused; preserve installation.')


def exact_state(state, project, source, cluster):
    require(
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is not None
        and re.fullmatch(r'[a-f0-9]{40}', source) is not None
        and re.fullmatch(r'[a-f0-9-]{36}', cluster) is not None
    )
    info = state.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022)

    def read(name):
        fd = os.open(state / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            meta = os.fstat(stream.fileno())
            require(
                stat.S_ISREG(meta.st_mode)
                and meta.st_uid == os.geteuid()
                and stat.S_IMODE(meta.st_mode) == 0o600
                and meta.st_nlink == 1
                and 0 < meta.st_size < 128
            )
            return stream.read(128).decode('ascii')

    installed = read('installed-source').strip()
    require(re.fullmatch(r'[a-f0-9]{40}', installed) is not None)
    require(read('cluster-id').strip() == cluster)
    require(read('native-local-recovery-verified') == f'{installed} {cluster}\n')
    return installed


def record(state, project, source, cluster, raw, pin, now):
    from app.secrets_pki.issuer_authority import inspect_signed_authority

    installed = exact_state(state, project, source, cluster)
    verified = inspect_signed_authority(raw, pin, schema='kaori.secrets.managed_issuer_upgrade.v1', now=now)
    require(verified is not None)
    payload = verified[0]
    require(
        (payload['project'], payload['source_sha'], payload['installed_source_sha'], payload['cluster_id'])
        == (project, source, installed, cluster)
    )
    receipt = canonical_statement(
        {
            'schema': 'kaori.issuer.upgrade_readback.v1',
            'project': project,
            'source': source,
            'installed_source': installed,
            'cluster': cluster,
            'plan_ref': sha256(raw).hexdigest(),
            'deployment_ref': payload['scope']['deployment_ref'],
            'key_sha256': payload['key_sha256'],
        }
    )
    path = state / NAME
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(receipt)
            output.flush()
            os.fsync(output.fileno())
    except FileExistsError:
        require(verify(state, project, source, cluster) == receipt)
    require(verify(state, project, source, cluster) == receipt)


def verify(state, project, source, cluster):
    installed = exact_state(state, project, source, cluster)
    fd = os.open(state / NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        stat_info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(stat_info.st_mode)
            and stat_info.st_uid == os.geteuid()
            and stat.S_IMODE(stat_info.st_mode) == 0o600
            and 0 < stat_info.st_size < 4096
        )
        raw = stream.read(4097)
    value = json.loads(raw)
    require(
        canonical_statement(value) == raw
        and set(value)
        == {'schema', 'project', 'source', 'installed_source', 'cluster', 'plan_ref', 'deployment_ref', 'key_sha256'}
        and value['schema'] == 'kaori.issuer.upgrade_readback.v1'
        and (value['project'], value['source'], value['installed_source'], value['cluster'])
        == (project, source, installed, cluster)
        and all(re.fullmatch(r'[a-f0-9]{64}', value[k]) for k in ('plan_ref', 'deployment_ref', 'key_sha256'))
    )
    return raw


def main():
    try:
        require(len(sys.argv) == 6 and sys.argv[1] in ('record', 'verify') and os.geteuid() == 1000)
        action, state, project, source, cluster = sys.argv[1:]
        if action == 'record':
            raw = sys.stdin.buffer.read(16385)
            pin = Path('/run/kaori/issuer-authority/root.pub').read_bytes()
            record(Path(state), project, source, cluster, raw, pin, datetime.now(UTC))
        else:
            verify(Path(state), project, source, cluster)
        print('MANAGED_ISSUER_UPGRADE_RECEIPT=PASS')
        return 0
    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
        print('MANAGED_ISSUER_UPGRADE_RECEIPT=REFUSED', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
