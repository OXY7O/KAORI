"""Read-only installer diagnostics for an existing local inventory publisher."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from typing import Any

LOCAL_PROJECT = re.compile(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}')
WORKER = re.compile(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}')
WEB_MOUNTS = {'/run/kaori/inventory-publication-authority', '/run/kaori/inventory-publication'}
SERVICES = {'workspace', 'automation-worker', 'secret-store'}
# Never fetch Config.Env, host mount sources, or runtime logs.
INSPECT_FORMAT = (
    '{"Config":{"Labels":{{json .Config.Labels}},"Image":{{json .Config.Image}}},'
    '"State":{"Running":{{json .State.Running}}},"Mounts":['
    '{{range $i,$m := .Mounts}}{{if $i}},{{end}}'
    '{"Destination":{{json $m.Destination}},"Type":{{json $m.Type}},"RW":{{json $m.RW}}}{{end}}]}'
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
    if web.get('State', {}).get('Running') is not True or not store_running or not worker_running or not worker_pinned:
        status = 'runtime_not_ready'
    elif any(m.get('RW') is not False or m.get('Type') != 'bind' for m in mounts) or len(mounts) > len(
        {m['Destination'] for m in mounts}
    ):
        status = 'publisher_mount_unsafe'
    elif {m['Destination'] for m in mounts} != WEB_MOUNTS:
        status = 'publisher_not_configured'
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
