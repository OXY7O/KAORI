"""Read-only installer diagnostics for an existing local inventory publisher."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from typing import Any

LOCAL_PROJECT = re.compile(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}')
WORKER = re.compile(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}')
SOCKET = '/run/kaori/inventory-publication'
WEB_MOUNTS = {'/run/kaori/inventory-publication-authority', SOCKET}
WRITER_SERVICE = 'native-inventory-publisher'
WRITER_PRIVATE_MOUNTS = {
    '/run/kaori/inventory-publication-identity/publisher.pem',
    '/run/kaori/inventory-database/postgresql-runtime.json',
}
WRITER_READ_ONLY = (
    (WEB_MOUNTS - {SOCKET})
    | WRITER_PRIVATE_MOUNTS
    | {
        '/run/kaori/inventory-provider-ca.crt',
        '/run/kaori/postgres-ca.crt',
    }
)
SERVICES = {'workspace', 'automation-worker', 'secret-store', WRITER_SERVICE}
# Never fetch Config.Env, host mount sources, or runtime logs.
INSPECT_FORMAT = (
    '{"Config":{"Labels":{{json .Config.Labels}},"Image":{{json .Config.Image}}},'
    '"ImageID":{{json .Image}},'
    '"WriterSecurity":{"User":{{json .Config.User}},"ReadOnlyRootfs":{{json .HostConfig.ReadonlyRootfs}},'
    '"Privileged":{{json .HostConfig.Privileged}},"CapAdd":{{json .HostConfig.CapAdd}},'
    '"CapDrop":{{json .HostConfig.CapDrop}},"SecurityOpt":{{json .HostConfig.SecurityOpt}}},'
    '"State":{"Running":{{json .State.Running}}},"Mounts":['
    '{{range $i,$m := .Mounts}}{{if $i}},{{end}}'
    '{"Destination":{{json $m.Destination}},"Type":{{json $m.Type}},"RW":{{json $m.RW}}}{{end}}]}'
)


def _writer_process_isolated(writer: dict[str, Any]) -> bool:
    security = writer.get('WriterSecurity', {})
    identity = re.fullmatch(r'([1-9][0-9]{0,8}):[1-9][0-9]{0,8}', security.get('User', ''))
    return (
        identity is not None
        and identity[1] != '1000'
        and security.get('ReadOnlyRootfs') is True
        and security.get('Privileged') is False
        and security.get('CapAdd') in (None, [])
        and security.get('CapDrop') == ['ALL']
        and security.get('SecurityOpt') in (['no-new-privileges:true'], ['no-new-privileges'])
    )


def review_project(project: str, documents: list[dict[str, Any]]) -> dict[str, str | bool]:
    if not LOCAL_PROJECT.fullmatch(project):
        raise ValueError('Existing local DevContainer project required')
    services: dict[str, dict[str, Any]] = {}
    for doc in documents:
        labels = doc['Config']['Labels']
        if labels.get('com.docker.compose.project') != project:
            raise ValueError('Docker project identity changed')
        service = labels.get('com.docker.compose.service')
        if service not in SERVICES:
            continue
        if service in services:
            raise ValueError('Ambiguous Docker service identity')
        services[service] = doc
    worker = services.get('automation-worker', {})
    store = services.get('secret-store', {})
    web = services.get('workspace', {})
    worker_running = worker.get('State', {}).get('Running') is True
    worker_pinned = WORKER.fullmatch(worker.get('Config', {}).get('Image', '')) is not None
    store_running = store.get('State', {}).get('Running') is True
    mounts = [m for m in web.get('Mounts', ()) if m['Destination'] in WEB_MOUNTS]
    writer = services.get(WRITER_SERVICE, {})
    private_dirs = {path.rsplit('/', 1)[0] for path in WRITER_PRIVATE_MOUNTS}
    misplaced_material = any(
        any(m['Destination'] == path or m['Destination'].startswith(path + '/') for path in private_dirs)
        for name, service in services.items()
        if name != WRITER_SERVICE
        for m in service.get('Mounts', ())
    )
    writer_mounts = [m for m in writer.get('Mounts', ()) if m.get('Type') != 'tmpfs']
    writer_by_target = {m['Destination']: m for m in writer_mounts}
    if web.get('State', {}).get('Running') is not True or not store_running or not worker_running or not worker_pinned:
        status = 'runtime_not_ready'
    elif (
        misplaced_material
        or any(m.get('RW') is not False or m.get('Type') != 'bind' for m in mounts)
        or len(mounts) > len({m['Destination'] for m in mounts})
    ):
        status = 'publisher_mount_unsafe'
    elif {m['Destination'] for m in mounts} != WEB_MOUNTS:
        status = 'publisher_not_configured'
    elif writer.get('State', {}).get('Running') is not True:
        status = 'publisher_not_running'
    elif (
        set(writer_by_target) != WRITER_READ_ONLY | {SOCKET}
        or len(writer_by_target) != len(writer_mounts)
        or any(m.get('Type') != 'bind' or m.get('RW') is not (path == SOCKET) for path, m in writer_by_target.items())
    ):
        status = 'publisher_mount_unsafe'
    elif not re.fullmatch(r'sha256:[a-f0-9]{64}', web.get('ImageID', '')) or writer.get('ImageID') != web['ImageID']:
        status = 'publisher_image_mismatch'
    elif not _writer_process_isolated(writer):
        status = 'publisher_process_unsafe'
    else:
        status = 'verify_native_enrollment'
    return {
        'status': status,
        'worker_pinned': worker_pinned,
        'openbao_container_running': store_running,
        'target_changed': False,
        'publish_authorized': False,
        'reinstall_initiated': False,
    }


def inspect_project(project: str) -> list[dict[str, Any]]:
    if not LOCAL_PROJECT.fullmatch(project):
        raise ValueError('Existing local DevContainer project required')
    ids = subprocess.run(
        ['docker', 'ps', '--all', '--no-trunc', '--quiet', '--filter', 'label=com.docker.compose.project=' + project],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.splitlines()
    if (
        not ids
        or len(ids) > 40
        or len(set(ids)) != len(ids)
        or any(not re.fullmatch(r'[a-f0-9]{64}', cid) for cid in ids)
    ):
        raise ValueError('Existing project not found or ambiguous')
    result = subprocess.run(
        ['docker', 'inspect', '--type', 'container', '--format', INSPECT_FORMAT, *ids],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return [json.loads(line) for line in result.stdout.splitlines()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    args = parser.parse_args()
    try:
        result = review_project(args.project, inspect_project(args.project))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, KeyError):
        raise SystemExit('Installer could not verify the named local project; no changes were made.') from None
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
