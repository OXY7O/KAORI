"""Independent Development custody binding for expiry collection (#5604).

Run on the trusted operator host, not in a runtime container. Docker access
is already an operator privilege. No Docker socket is mounted in a worker.
The caller supplies admitted deployment selectors, private receipt metadata
and lifecycle writer exclusion; this module never admits those prerequisites.
"""

from __future__ import annotations

import hmac
import json
import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import protected_secret_id
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import _REF, _printable
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import CurrentDelivery

_MOUNTS = {
    'report-workspace': ('workspace', '/run/kaori/report-openbao/secret-id'),
    'report-maintenance': ('maintenance-worker', '/run/kaori/report-openbao/secret-id'),
    'report-worker': ('reports-worker', '/run/kaori/report-openbao/secret-id'),
    'archive-workspace': ('workspace', '/run/kaori/archive-openbao/secret-id'),
    'archive-maintenance': ('maintenance-worker', '/run/kaori/archive-openbao/secret-id'),
    'ldap-workspace': ('workspace', '/run/kaori/identity-openbao/1/secret-id'),
}


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedDelivery:
    consumer: str
    path: Path
    docker_source: str
    delivery_ref: str
    accessor: str
    uid: int


def _deny() -> ValueError:
    return ValueError('Development runtime delivery custody is unqualified.')


def _docker(*args: str) -> bytes:
    return subprocess.run(
        ['docker', *args],
        check=True,
        capture_output=True,
        timeout=10,
    ).stdout


def _inspect(project: str, service: str, target: str, source: str) -> str:
    name = f'{project}-{service}-1'
    data = json.loads(_docker('inspect', '--type', 'container', name))
    if not isinstance(data, list) or len(data) != 1:
        raise _deny()
    row = data[0]
    labels = row['Config']['Labels']
    if (
        row['Name'] != '/' + name
        or row['State']['Running'] is not True
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != service
        or labels.get('com.docker.compose.container-number') != '1'
        or not _REF.fullmatch(row['Id'])
    ):
        raise _deny()
    mounts = [item for item in row['Mounts'] if item['Destination'] == target]
    if len(mounts) != 1:
        raise _deny()
    mount = mounts[0]
    if mount['Type'] != 'bind' or mount['RW'] is not False or mount['Source'] != source:
        raise _deny()
    return row['Id']


def read_file_delivery(
    *,
    project: str,
    expected_ref: str,
    expected_path: Path,
    expected_docker_source: str,
    delivery: ProtectedDelivery,
) -> CurrentDelivery:
    """Compare actual mounted bytes with an exact independent protected delivery.

    docker_source must be the exact daemon-native path admitted for expected_path,
    not a suffix or a value copied from current inspect output. The trusted host
    must own the admitted deployment and receipt; no caller-controlled web input.
    """
    try:
        if (
            project != 'kaori-dev'
            or delivery.consumer not in _MOUNTS
            or not _REF.fullmatch(expected_ref)
            or delivery.delivery_ref != expected_ref
            or not _printable(delivery.accessor)
            or not expected_path.is_absolute()
            or delivery.path != expected_path
            or not expected_docker_source
            or delivery.docker_source != expected_docker_source
            or type(delivery.uid) is not int
            or delivery.uid != os.geteuid()
        ):
            raise _deny()
        service, target = _MOUNTS[delivery.consumer]
        before = expected_path.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_uid != delivery.uid
            or before.st_nlink != 1
        ):
            raise _deny()
        container = _inspect(project, service, target, delivery.docker_source)
        value = protected_secret_id(str(expected_path))
        mounted = _docker('exec', '--user', str(delivery.uid), container, 'cat', target)
        if not hmac.compare_digest(value.encode('ascii'), mounted.removesuffix(b'\n')):
            raise _deny()
        after = expected_path.lstat()
        if (
            (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns)
            or _inspect(project, service, target, delivery.docker_source) != container
            or not hmac.compare_digest(value, protected_secret_id(str(expected_path)))
        ):
            raise _deny()
        return CurrentDelivery(expected_ref, value, delivery.accessor)
    except Exception:
        raise _deny() from None
