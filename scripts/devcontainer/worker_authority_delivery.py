"""Pure review of proposed independent worker authority mount metadata (#6460).

This deliberately has no Docker calls, volume creation, Compose renderer or
caller in the deployment lifecycle. Metadata comparison is not trusted custody,
proof authenticity, authority delivery permission or runtime admission.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import Literal

from scripts.devcontainer.portable_docker import PROJECT

_VOLUME_SUFFIX = '-automation-worker-authority'
_DESTINATION = '/run/kaori/automation-worker-authority'
_SERVICES = ('workspace', 'automation-worker')
_ID = re.compile(r'[a-f0-9]{64}')
_LABEL = 'org.kaori.automation-worker-authority'


@dataclass(frozen=True, slots=True)
class WorkerAuthorityDeliveryReview:
    """Non-authorizing observation of the two fixed candidate consumer mounts."""

    status: Literal['absent', 'mount_metadata_matched']
    volume_name: str
    services: tuple[str, ...] = _SERVICES
    delivery_authorized: bool = field(default=False, init=False)
    authority_verified: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


def _deny() -> ValueError:
    return ValueError('Independent worker authority mount metadata is unqualified.')


def _matching_mounts(items: object, *, target_key: str, name_key: str, volume: str) -> list[dict]:
    if type(items) is not list:
        raise _deny()
    matches = []
    for item in items:
        if type(item) is not dict:
            raise _deny()
        target = item.get(target_key)
        if type(target) is not str or not target.startswith('/'):
            raise _deny()
        normalized = posixpath.normpath('/' + target.lstrip('/'))
        if (
            item.get(name_key) == volume
            or normalized == _DESTINATION
            or normalized.startswith(_DESTINATION + '/')
            or _DESTINATION.startswith(normalized.rstrip('/') + '/')
        ):
            matches.append(item)
    return matches


def _volume_present(project: str, volume: str, inspected: object) -> bool:
    if type(inspected) is not list or len(inspected) > 1:
        raise _deny()
    if not inspected:
        return False
    record = inspected[0]
    if type(record) is not dict:
        raise _deny()
    labels = record.get('Labels')
    if (
        record.get('Name') != volume
        or record.get('Driver') != 'local'
        or record.get('Scope') != 'local'
        or record.get('Options') not in (None, {})
        or type(labels) is not dict
        or labels.get(_LABEL + '.project') != project
        or labels.get(_LABEL + '.purpose') != 'independent-review'
    ):
        raise _deny()
    return True


def _service_mount(record: object, *, project: str, service: str, volume: str, present: bool) -> str:
    if type(record) is not dict:
        raise _deny()
    state, config, host = (record.get(key) for key in ('State', 'Config', 'HostConfig'))
    cid = record.get('Id')
    if any(type(value) is not dict for value in (state, config, host)) or (
        type(cid) is not str or _ID.fullmatch(cid) is None
    ):
        raise _deny()
    labels = config.get('Labels')
    if (
        type(labels) is not dict
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != service
        or state.get('Running') is not True
        or state.get('Paused') is not False
        or state.get('Restarting', False) is not False
        or host.get('Privileged') is not False
    ):
        raise _deny()
    configured = host.get('Mounts')
    if configured is None:
        configured = []
    actual = _matching_mounts(record.get('Mounts'), target_key='Destination', name_key='Name', volume=volume)
    planned = _matching_mounts(configured, target_key='Target', name_key='Source', volume=volume)
    if not present:
        if actual or planned:
            raise _deny()
        return cid
    if len(actual) != 1 or len(planned) != 1:
        raise _deny()
    mounted, wanted = actual[0], planned[0]
    options = wanted.get('VolumeOptions')
    if (
        mounted.get('Type') != 'volume'
        or mounted.get('Name') != volume
        or mounted.get('Destination') != _DESTINATION
        or mounted.get('Driver') != 'local'
        or mounted.get('RW') is not False
        or wanted.get('Type') != 'volume'
        or wanted.get('Source') != volume
        or wanted.get('Target') != _DESTINATION
        or wanted.get('ReadOnly') is not True
        or type(options) is not dict
        or set(options) != {'NoCopy'}
        or options.get('NoCopy') is not True
    ):
        raise _deny()
    return cid


def review_worker_authority_delivery(
    project: str, inspected_volume: object, consumer_records: object
) -> WorkerAuthorityDeliveryReview:
    """Compare caller-supplied, fixed-scope Docker observations; do not use as permission.

    Callers must independently establish the trusted observer, exact current
    deployment and external custodian. A label is not custody evidence. Existing
    app.security.authority_files still verifies actual root ownership, readonly
    filesystem and fixed filenames in the consumer. Nothing is mounted here.
    """
    if type(project) is not str or PROJECT.fullmatch(project) is None:
        raise _deny()
    if type(consumer_records) is not dict or set(consumer_records) != set(_SERVICES):
        raise _deny()
    volume = project + _VOLUME_SUFFIX
    present = _volume_present(project, volume, inspected_volume)
    identities = {
        _service_mount(consumer_records[service], project=project, service=service, volume=volume, present=present)
        for service in _SERVICES
    }
    if len(identities) != len(_SERVICES):
        raise _deny()
    return WorkerAuthorityDeliveryReview('mount_metadata_matched' if present else 'absent', volume)
