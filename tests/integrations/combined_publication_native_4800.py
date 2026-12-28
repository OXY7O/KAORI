"""Native root writer/readback readiness with fixture-only volume remapping.

Both actual publication roles execute their own mountinfo, pinned public
appointment and local capability checks, then finish without a publication.
The only command difference is the isolated test entrypoint that substitutes
the uniquely generated fixture volume name for the production constant.
No installed volume or signed authority is read or written.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_prepared_group_native_4800 import LABEL
from tests.integrations.combined_prepared_roles_native_4800 import (
    checked,
    docker,
    isolated_contract,
    parse_mount,
    require,
)

MODULE = 'tests.integrations.combined_publication_native_4800'
_REMAP = """
import sys,re
from scripts.devcontainer import portable_docker
from scripts.devcontainer import worker_combined_technical_writer as writer
from scripts.devcontainer.worker_combined_technical_publication_role import main
assert len(sys.argv)==6 and re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',sys.argv[2])
volume='kaori-qa-prepared-'+sys.argv[2].rsplit('-',1)[-1]
portable_docker.VOLUME=volume
writer.VOLUME=volume
main()
"""


def controller():
    from dataclasses import replace

    from scripts.devcontainer.worker_authority_principals import parse_appointment
    from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role
    from scripts.devcontainer.worker_combined_technical_publication_group import PreparedPublicationGroup

    q = json.load(sys.stdin)
    b, reservation, _ = isolated_contract(q, 'owner')
    p = parse_appointment(bytes.fromhex(q['appointment']))
    require(p.project == b.project and p.cluster == b.cluster and p.connection_id == b.connection_id)
    b = replace(b, appointment=bytes.fromhex(q['appointment']))
    label = LABEL + '=' + b.project

    class FixtureGroup(PreparedPublicationGroup):
        def _role_args(self, role):
            args = super()._role_args(role)
            pos = args.index(self.bound.image)
            require(
                args[pos + 1 : pos + 4]
                == ['-B', '-m', 'scripts.devcontainer.worker_combined_technical_publication_role']
            )
            return [*args[: pos + 2], '-c', _REMAP, *args[pos + 4 :]]

        def _qualified(self, role, row, phase):
            return _qualify_fixed_role(
                self.bound.image,
                self._role_args(role),
                self.ids[role],
                self.image_env,
                row,
                phase=phase,
                publication_writer=role == 'writer',
            )

    group = FixtureGroup(
        b,
        reservation,
        q['request_fp'],
        docker=lambda *a: docker(a[0], '--label', label, *a[1:]) if a[0] == 'create' else docker(*a),
    )
    try:
        deadline = datetime.now(UTC) + timedelta(seconds=90)
        started = time.monotonic()
        group.create(deadline)
        group.start(deadline)
        require(group.binding_current())
        print('ACTUAL_NATIVE_PUBLICATION_READY=PASS; seconds=%.3f' % (time.monotonic() - started), flush=True)
    finally:
        require(group.close(datetime.now(UTC) + timedelta(seconds=45)))
        print('ACTUAL_NATIVE_PUBLICATION_ROLE_CLEANUP=PASS', flush=True)


def host(image, controller_image):
    require(all(re.fullmatch(r'sha256:[a-f0-9]{64}', x) for x in (image, controller_image)))
    root = Path(__file__).resolve().parents[2]
    require(str(root).startswith('/tmp/kaori-combined-app-'))
    key = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + key
    volume = 'kaori-qa-prepared-' + key
    label = LABEL + '=' + project
    q = {
        'project': project,
        'volume': volume,
        'image': image,
        'checkout': str(root),
        'cluster': str(uuid4()),
        'task_id': str(uuid4()),
        'nonce': uuid4().hex * 2,
        'request_fp': uuid4().hex * 2,
        'include_decisions': False,
        'include_publication': True,
    }

    def payload():
        return json.dumps(q).encode()

    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--log-driver',
        'none',
        '--mount',
        f'type=bind,source={root},target=/workspace/kaori,readonly',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
        '-i',
    ]
    argv = json.loads(
        checked(
            [
                *common,
                image,
                '-B',
                '-m',
                'tests.integrations.combined_prepared_group_native_4800',
                'derive-publication',
            ],
            data=payload(),
        )
    )
    require(set(argv) == {'writer', 'readback'})
    volumes = set()
    for command in argv.values():
        for i, arg in enumerate(command):
            if arg == '--mount':
                m = parse_mount(command[i + 1])
                if m['type'] == 'volume':
                    require(m['source'] == volume or m['source'].startswith(project + '-'))
                    volumes.add(m['source'])
    require(volumes == {volume, project + '-automation-worker-authority'})
    made = []
    try:
        require(not (volumes & set(docker('volume', 'ls', '--format', '{{.Name}}').splitlines())))
        for name in sorted(volumes):
            require(docker('volume', 'create', '--label', label, name) == name)
            made.append(name)
        seed = [
            *common,
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/fixture-authority,volume-nocopy',
            image,
            '-B',
            '-m',
            'tests.integrations.combined_prepared_group_native_4800',
            'seed',
        ]
        generated = json.loads(checked(seed, data=payload(), timeout=60))
        require(set(generated) == {'appointment', 'broker_pin'})
        q.update(generated)
        command = [
            *common,
            '--user',
            '0:0',
            '--mount',
            'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=64m',
            controller_image,
            '-B',
            '-m',
            MODULE,
            'controller',
        ]
        result = subprocess.run(command, input=payload(), capture_output=True, timeout=140)
        for line in result.stdout.decode().splitlines():
            if re.fullmatch(r'ACTUAL_NATIVE_PUBLICATION_[A-Z_]+=PASS(?:; seconds=[0-9.]+)?', line):
                print(line, flush=True)
        if result.returncode:
            for line in result.stderr.decode().splitlines():
                if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                    print(line, flush=True)
        require(result.returncode == 0 and b'ACTUAL_NATIVE_PUBLICATION_READY=PASS' in result.stdout)
        check = checked(
            [
                *common,
                '--user',
                '0:0',
                '--mount',
                f'type=volume,source={volume},target=/fixture-state,volume-nocopy,readonly',
                image,
                '-B',
                '-c',
                "from pathlib import Path;import sys; p=Path('/fixture-state')/sys.argv[1]/'worker-combined-technical/attempts'; assert p.is_dir() and not list(p.iterdir());print('EMPTY')",
                project,
            ]
        )
        require(check.strip() == b'EMPTY')
        print('ACTUAL_NATIVE_PUBLICATION_NO_WRITE=PASS', flush=True)
    finally:
        require(not docker('ps', '-aq', '--no-trunc', '--filter', 'label=' + label))
        for name in reversed(made):
            row = json.loads(docker('volume', 'inspect', name))[0]
            require(row['Labels'][LABEL] == project and not docker('ps', '-aq', '--filter', 'volume=' + name))
            require(docker('volume', 'rm', name) == name)
        print('ACTUAL_NATIVE_PUBLICATION_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'host' and len(sys.argv) == 4:
            host(*sys.argv[2:])
        elif sys.argv[1] == 'controller':
            controller()
        else:
            raise ValueError()
    except Exception as exc:
        import traceback

        print(
            'FIXTURE_REFUSED_AT='
            + ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(exc.__traceback__)),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
