"""Worker-only refresh transaction for a bound portable Development target."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass

from scripts.devcontainer.portable_docker import (
    AUTOMATION_WORKER_REFERENCE,
    PROJECT,
    console_authority_available,
    console_authority_fragment,
    pinned_worker_operation,
    worker_review_attachment_available,
    worker_review_attachment_fragment,
)

_ID = re.compile(r'[a-f0-9]{64}')
_IMAGE = re.compile(r'sha256:[a-f0-9]{64}')
_SERVICE = 'automation-worker'


@dataclass(frozen=True, slots=True)
class RunningService:
    container: str
    image: str
    started: str
    parser_enabled: bool = False
    console_mounted: bool = False
    worker_authority_mounted: bool = False
    remote_source_mounted: bool = False


def _fixed_mount_current(record: dict, host: dict, *, fragment: dict, service: str, index: int = 0) -> bool:
    """Match realized and planned read-only named volume metadata."""
    expected = fragment['services'][service]['volumes'][index]
    destination = expected['target']
    volume = fragment['volumes'][expected['source']]['name']
    mounted, configured = record.get('Mounts'), host.get('Mounts')
    if configured is None:
        configured = []

    def select(items: object, *, target_key: str, source_key: str) -> list[dict]:
        if not isinstance(items, list):
            raise ValueError('Protected volume mount inspection unavailable.')
        candidates = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get(target_key), str):
                raise ValueError('Protected volume mount inspection unavailable.')
            target = posixpath.normpath(item[target_key])
            if (
                item.get(source_key) == volume
                or target == destination
                or target.startswith(destination.rstrip('/') + '/')
                or destination.startswith(target.rstrip('/') + '/')
            ):
                candidates.append(item)
        return candidates

    actual = select(mounted, target_key='Destination', source_key='Name')
    planned = select(configured, target_key='Target', source_key='Source')
    if not actual and not planned:
        return False
    if len(actual) != 1 or len(planned) != 1:
        raise ValueError('Conflicting or incomplete protected volume mounts.')
    actual_mount, planned_mount = actual[0], planned[0]
    options = planned_mount.get('VolumeOptions')
    if (
        actual_mount.get('Type') != 'volume'
        or actual_mount.get('Name') != volume
        or actual_mount.get('Destination') != destination
        or actual_mount.get('Driver') != 'local'
        or actual_mount.get('RW') is not False
        or planned_mount.get('Type') != 'volume'
        or planned_mount.get('Source') != volume
        or planned_mount.get('Target') != destination
        or planned_mount.get('ReadOnly') is not True
        or not isinstance(options, dict)
        or set(options) != {'NoCopy'}
        or options.get('NoCopy') is not True
    ):
        raise ValueError('Protected mount is not the exact qualified read-only nocopy volume.')
    return True


def inspect_running(meta: object, *, project: str, service: str) -> RunningService:
    """Observe identity and running state without returning env or secret material."""
    if type(meta) is not list or len(meta) != 1 or type(meta[0]) is not dict:
        raise ValueError('Expected exactly one qualified running service.')
    record = meta[0]
    state, config, host = (record.get(key) for key in ('State', 'Config', 'HostConfig'))
    if type(state) is not dict or type(config) is not dict or type(host) is not dict:
        raise ValueError('Service inspection unavailable.')
    labels = config.get('Labels')
    cid, image, started = record.get('Id'), record.get('Image'), state.get('StartedAt')
    if (
        PROJECT.fullmatch(project) is None
        or service not in ('workspace', _SERVICE)
        or type(labels) is not dict
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != service
        or type(cid) is not str
        or _ID.fullmatch(cid) is None
        or type(image) is not str
        or _IMAGE.fullmatch(image) is None
        or type(started) is not str
        or not started
        or started.startswith('0001-')
        or state.get('Running') is not True
        or state.get('Restarting') is not False
        or host.get('Privileged') is not False
    ):
        raise ValueError('Service qualification failed.')
    if service == _SERVICE:
        env = config.get('Env')
        mounts = record.get('Mounts')
        if (
            config.get('User') != '1000:1000'
            or host.get('PortBindings')
            or type(env) is not list
            or any(type(item) is not str for item in env)
            or [item for item in env if item.startswith('AUTOMATION_EXECUTION_ENABLED=')]
            != ['AUTOMATION_EXECUTION_ENABLED=false']
            or type(mounts) is not list
            or not mounts
            or any(type(m) is not dict or m.get('Type') != 'volume' or m.get('RW') is not False for m in mounts)
        ):
            raise ValueError('Automation worker is not in the protected review-only profile.')
    parser_enabled = service == _SERVICE and [
        item for item in env if item.startswith('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=')
    ] == ['KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1']
    console_mounted = _fixed_mount_current(record, host, fragment=console_authority_fragment(project), service=service)
    worker_fragment = worker_review_attachment_fragment(project)
    authority_mounted = _fixed_mount_current(record, host, fragment=worker_fragment, service=service)
    source_mounted = _fixed_mount_current(record, host, fragment=worker_fragment, service=_SERVICE, index=1)
    if service == 'workspace' and source_mounted:
        raise ValueError('Remote review source must not be mounted in workspace.')
    if (
        service == _SERVICE
        and source_mounted
        and [item for item in env if item.startswith('KAORI_LOCAL_REMOTE_REVIEW_SOURCE=')]
        != ['KAORI_LOCAL_REMOTE_REVIEW_SOURCE=/run/kaori/remote-preflight-source']
    ):
        raise ValueError('Remote review source selector does not match the canonical mount.')
    return RunningService(cid, image, started, parser_enabled, console_mounted, authority_mounted, source_mounted)


def refresh_worker_only(
    *,
    project: str,
    pin: str,
    expected_image: str,
    inspect: Callable[[str], object],
    check_cache: Callable[[str], None],
    compose_call: Callable[[list[str]], int],
    confirmed_idle: Callable[[RunningService], bool],
    require_parser: bool = False,
) -> bool:
    """Use the canonical Compose adapter under installer locks, never the web lifecycle."""
    if PROJECT.fullmatch(project) is None or AUTOMATION_WORKER_REFERENCE.fullmatch(pin) is None:
        raise ValueError('Exact portable target and committed worker digest required.')
    if _IMAGE.fullmatch(expected_image) is None:
        raise ValueError('Cached worker image identity is required.')
    console_expected = console_authority_available(project)
    attachment_expected = worker_review_attachment_available(project)
    web = inspect_running(inspect('workspace'), project=project, service='workspace')
    before = inspect_running(inspect(_SERVICE), project=project, service=_SERVICE)
    if not console_expected and (web.console_mounted or before.console_mounted):
        raise ValueError('Existing console authority mount has no qualified volume.')
    if web.worker_authority_mounted != attachment_expected:
        raise ValueError('Canonical workspace authority attachment must be qualified before worker refresh.')
    if not attachment_expected and (before.worker_authority_mounted or before.remote_source_mounted):
        raise ValueError('Existing worker review attachment is not qualified.')
    if (
        before.image == expected_image
        and (not require_parser or before.parser_enabled)
        and before.console_mounted == console_expected
        and before.worker_authority_mounted == attachment_expected
        and before.remote_source_mounted == attachment_expected
    ):
        if (
            console_authority_available(project) != console_expected
            or worker_review_attachment_available(project) != attachment_expected
        ):
            raise ValueError('Protected volume availability changed; inspect before retrying.')
        return False
    if confirmed_idle(before) is not True:
        raise ValueError('Drain the automation worker before its scoped refresh.')
    operation = pinned_worker_operation(
        ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', _SERVICE],
        pin,
        check_cache,
    )
    if (
        inspect_running(inspect(_SERVICE), project=project, service=_SERVICE) != before
        or inspect_running(inspect('workspace'), project=project, service='workspace') != web
        or confirmed_idle(before) is not True
        or console_authority_available(project) != console_expected
        or worker_review_attachment_available(project) != attachment_expected
    ):
        raise ValueError('Target changed or worker is no longer idle; preserve the running services.')
    if operation is None or compose_call(operation) != 0:
        raise ValueError('Worker recreation did not complete; inspect the exact target before retrying.')
    after = inspect_running(inspect(_SERVICE), project=project, service=_SERVICE)
    if inspect_running(inspect('workspace'), project=project, service='workspace') != web:
        raise ValueError('Workspace runtime changed during worker refresh; inspect before retrying.')
    if (
        after.container == before.container
        or after.image != expected_image
        or (require_parser and not after.parser_enabled)
    ):
        raise ValueError('Updated worker image was not confirmed.')
    if console_authority_available(project) != console_expected or after.console_mounted != console_expected:
        raise ValueError('Updated worker console authority mount was not confirmed; inspect before retrying.')
    if (
        worker_review_attachment_available(project) != attachment_expected
        or after.worker_authority_mounted != attachment_expected
        or after.remote_source_mounted != attachment_expected
    ):
        raise ValueError('Updated worker review attachment was not confirmed; inspect before retrying.')
    return True


def main(project: str) -> int:
    """Operator entrypoint: observe only scoped Docker/Celery state and use reviewed Compose."""
    import json
    import os
    import subprocess
    from pathlib import Path
    from time import monotonic, sleep

    from scripts.devcontainer.portable_docker import require_cached_automation_worker

    if PROJECT.fullmatch(project) is None or os.environ.get('KAORI_PORTABLE_PROJECT') != project:
        raise ValueError('Bound portable operator required.')
    state = Path.home() / '.kaori-dev/fresh' / project
    for number, lock in ((8, state.parent / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        if os.readlink(f'/proc/self/fd/{number}') != str(lock):
            raise ValueError('Use the worker-only entrypoint with the lifecycle locks.')
    pin = subprocess.check_output(
        ['git', 'show', 'HEAD:.devcontainer/automation-worker-image'],
        text=True,
        timeout=5,
    ).strip()
    if AUTOMATION_WORKER_REFERENCE.fullmatch(pin) is None:
        raise ValueError('Committed automation worker pin not qualified.')
    new_image = subprocess.check_output(
        ['docker', 'image', 'inspect', '--format', '{{.Id}}', pin],
        text=True,
        timeout=10,
    ).strip()

    def inspect(service: str) -> object:
        deadline = monotonic() + 10
        while True:
            observed = subprocess.run(
                ['docker', 'inspect', '--type', 'container', f'{project}-{service}-1'],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            data = json.loads(observed.stdout)
            if service != _SERVICE or not data[0]['State']['Restarting'] or monotonic() >= deadline:
                return data
            sleep(0.25)

    def idle(service: RunningService) -> bool:
        host = inspect(_SERVICE)[0]['Config']['Hostname']
        if not isinstance(host, str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}', host):
            return False
        address = f'automation@{host}'
        for query in ('active', 'reserved', 'scheduled'):
            observed = subprocess.run(
                [
                    'docker',
                    'exec',
                    service.container,
                    'celery',
                    '--app',
                    'celery_worker:celery_app',
                    'inspect',
                    '--timeout=3',
                    '--json',
                    '--destination',
                    address,
                    query,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            if observed.returncode or json.loads(observed.stdout) != {address: []}:
                return False
        return True

    def apply(operation: list[str]) -> int:
        return subprocess.call(['bash', 'scripts/devcontainer/fresh-compose.sh', project, *operation])

    updated = refresh_worker_only(
        project=project,
        pin=pin,
        expected_image=new_image,
        inspect=inspect,
        check_cache=require_cached_automation_worker,
        compose_call=apply,
        confirmed_idle=idle,
        require_parser=True,
    )
    print('AUTOMATION_WORKER_REFRESH=' + ('PASS' if updated else 'ALREADY_CURRENT'))
    return 0


if __name__ == '__main__':
    import subprocess
    import sys

    try:
        if len(sys.argv) != 2:
            raise ValueError('Use the bound installer worker-only action.')
        raise SystemExit(main(sys.argv[1]))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        # Never print child output or inspection details.
        note = str(exc) if type(exc) in (RuntimeError, ValueError) else 'inspect the exact worker before retrying'
        raise SystemExit(f'Automation worker refresh refused: {note}') from None
