"""Stdlib-only portable editor projection of already selected public setup status.

The native owner has separately qualified and selected a signed package.
This projection only exposes its current immutable status bytes, never the
catalog, package, owner journal, provider keys, policy or controller. A missing,
expired or stale deployment record does not authorize or trigger anything.
"""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.portable_docker import PROJECT, VOLUME, VOLUME_KEY, private_subpath

TARGET = '/run/kaori/combined-native-setup-status'
PURPOSES = {'dns_resolution', 'independent_clock_reference', 'network_path_policy', 'privileged_identity'}
FLAGS = {'execution_authorized', 'mutation_authorized', 'full_preflight_verified'}
SCOPE = {'project', 'cluster', 'source', 'image', 'connection_id', 'source_review_fingerprint', 'ee_digest'}
SELECTION = {
    'schema',
    'scope',
    'catalog_fingerprint',
    'predecessor_fingerprint',
    'job_fingerprint',
    'intent_fingerprint',
    'package_fingerprint',
    'status_fingerprint',
    *FLAGS,
}
STATUS = {
    'schema',
    'scope',
    'intent_fingerprint',
    'package_fingerprint',
    'installation_fingerprint',
    'registry_fingerprint',
    'policy_generation',
    'registered',
    'unavailable',
    'issued_at',
    'expires_at',
    *FLAGS,
}


def _deny():
    return ValueError('Native setup display projection unavailable or unqualified')


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{' + str(size) + '}', value) is not None


def _digest(value):
    return type(value) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', value) is not None


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _dir(path):
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in (0, 1000)
        or info.st_mode & 0o022
    ):
        raise _deny()
    return info


def _read(path):
    parent = _dir(path.parent)
    fd = os.open(path.parent, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        observed = os.fstat(fd)
        if (observed.st_dev, observed.st_ino) != (parent.st_dev, parent.st_ino):
            raise _deny()
        filefd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(filefd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o444
                or info.st_nlink != 1
                or info.st_dev != parent.st_dev
                or not 0 < info.st_size <= 4096
            ):
                raise _deny()
            raw = stream.read(4097)
            if (
                len(raw) != info.st_size
                or _identity(os.fstat(stream.fileno())) != _identity(info)
                or _identity(os.stat(path.name, dir_fd=fd, follow_symlinks=False)) != _identity(info)
            ):
                raise _deny()
        if _identity(_dir(path.parent)) != _identity(parent):
            raise _deny()
        value = json.loads(raw)
        if type(value) is not dict or _canonical(value) != raw:
            raise _deny()
        return raw, value
    finally:
        os.close(fd)


def _scope(value):
    if (
        type(value) is not dict
        or set(value) != SCOPE
        or type(value['project']) is not str
        or PROJECT.fullmatch(value['project']) is None
        or str(UUID(value['cluster'])) != value['cluster']
        or not _hex(value['source'], 40)
        or not _digest(value['image'])
        or not _digest(value['ee_digest'])
        or type(value['connection_id']) is not int
        or not 0 < value['connection_id'] <= 2147483647
        or not _hex(value['source_review_fingerprint'])
    ):
        raise _deny()


def _selection(record, ref):
    if (
        set(record) != SELECTION
        or record['schema'] != 'kaori.automation.native_source_active_selection.v1'
        or any(record[k] is not False for k in FLAGS)
        or not all(
            _hex(record[k])
            for k in (
                'catalog_fingerprint',
                'job_fingerprint',
                'intent_fingerprint',
                'package_fingerprint',
                'status_fingerprint',
            )
        )
        or (
            record['predecessor_fingerprint'] is not None
            and (
                not _hex(record['predecessor_fingerprint'])
                or record['predecessor_fingerprint'] == record['catalog_fingerprint']
            )
        )
    ):
        raise _deny()
    scope = record['scope']
    _scope(scope)
    if sha256(_canonical(scope)).hexdigest() != ref:
        raise _deny()
    expected = (
        record['predecessor_fingerprint']
        or sha256(
            _canonical(
                dict(
                    schema='kaori.automation.native_source_owner_renewal_job.v1',
                    operation='initial_enrollment',
                    scope=scope,
                    catalog_fingerprint=record['catalog_fingerprint'],
                )
            )
        ).hexdigest()
    )
    if record['job_fingerprint'] != expected:
        raise _deny()


def _utc(value):
    if type(value) is not str:
        raise _deny()
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0) or result.isoformat() != value:
        raise _deny()
    return result


def native_setup_display_fragment(state, *, project, cluster, source, image, now):
    """Return a single exact workspace-only status mount or no mount.

    The current deployment identity is independently read by the portable
    lifecycle caller. Multiple eligible scopes, drift and incomplete selection
    are refused; historical scope data is never attached.
    """
    try:
        state = Path(state)
        if (
            state.name != project
            or type(project) is not str
            or PROJECT.fullmatch(project) is None
            or str(UUID(cluster)) != cluster
            or not _hex(source, 40)
            or not _digest(image)
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
        ):
            raise _deny()
        _dir(state)
        base = state / 'combined-independent-witness'
        active = base / 'source-active-selection'
        if not os.path.lexists(base):
            return None
        _dir(base)
        if not os.path.lexists(active):
            return None
        active_directory = _dir(active)
        children = sorted(os.listdir(active))
        if len(children) > 64 or not all(_hex(ref) for ref in children):
            raise _deny()
        results = []
        for ref in children:
            folder = active / ref
            _dir(folder)
            if not os.path.lexists(folder / 'active.json'):
                if os.listdir(folder):
                    raise _deny()
                continue
            raw, selected = _read(folder / 'active.json')
            _selection(selected, ref)
            scope = selected['scope']
            if (scope['project'], scope['cluster'], scope['source'], scope['image']) != (
                project,
                cluster,
                source,
                image,
            ):
                continue
            record = folder / ('record-' + selected['catalog_fingerprint'] + '.json')
            if _read(record)[0] != raw:
                raise _deny()
            public = base / 'setup-status' / selected['intent_fingerprint']
            _dir(public.parent)
            status_raw, status = _read(public / 'status.json')
            if (
                os.listdir(public) != ['status.json']
                or set(status) != STATUS
                or status['schema'] != 'kaori.automation.combined_native_setup_status.v1'
                or sha256(status_raw).hexdigest() != selected['status_fingerprint']
                or any(status[k] is not False for k in FLAGS)
                or any(status[k] != selected[k] for k in ('scope', 'intent_fingerprint', 'package_fingerprint'))
                or not all(_hex(status[k]) for k in ('installation_fingerprint', 'registry_fingerprint'))
            ):
                raise _deny()
            registered, unavailable = status['registered'], status['unavailable']
            if (
                type(registered) is not list
                or type(unavailable) is not list
                or any(type(p) is not str or p not in PURPOSES for p in registered + unavailable)
                or registered != sorted(set(registered))
                or unavailable != sorted(set(unavailable))
                or set(registered) & set(unavailable)
                or set(registered) | set(unavailable) != PURPOSES
                or ('dns_resolution' in registered and not _hex(status['policy_generation']))
                or ('dns_resolution' not in registered and status['policy_generation'] is not None)
            ):
                raise _deny()
            issued, expires = _utc(status['issued_at']), _utc(status['expires_at'])
            if not issued < expires <= issued + timedelta(hours=24):
                raise _deny()
            if (
                _read(folder / 'active.json')[0] != raw
                or _read(record)[0] != raw
                or _read(public / 'status.json')[0] != status_raw
            ):
                raise _deny()
            if issued <= now < expires:
                results.append(selected['intent_fingerprint'])
        if (
            len(results) > 1
            or sorted(os.listdir(active)) != children
            or _identity(_dir(active)) != _identity(active_directory)
        ):
            raise _deny()
        if not results:
            return None
        return {
            'services': {
                'workspace': {
                    'volumes': [
                        {
                            'type': 'volume',
                            'source': VOLUME_KEY,
                            'target': TARGET,
                            'read_only': True,
                            'volume': {
                                'nocopy': True,
                                'subpath': private_subpath(
                                    project, 'combined-independent-witness/setup-status/' + results[0]
                                ),
                            },
                        }
                    ]
                }
            },
            'volumes': {VOLUME_KEY: {'external': True, 'name': VOLUME}},
        }
    except Exception:
        raise _deny() from None
