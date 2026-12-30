"""One-time authorized Development installer; normal renewal is browser-only.

No invocation from a web route. Run only for the separately approved exact
Development deployment after its source is installed. Native independent
recovery is needed once to create the three existing-key workload identities;
the user never copies inspection tokens, possession signatures or receipts.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import portable_ssh_job as job  # noqa: E402
from portable_issuer_recovery import workspace_bundle  # noqa: E402

from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    read_existing_host_pin,
    sign_with_existing_host_key,
    verify_install_permit,
)
from scripts.devcontainer.managed_issuer_protocol import canonical_statement  # noqa: E402
from scripts.devcontainer.managed_issuer_upgrade_plan import prepare_plan, sign_approved_plan  # noqa: E402

PROVIDER = 'docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'
PURPOSES = ('owner', 'checker', 'possession')


def refuse():
    return ValueError('Managed issuer deployment not qualified; preserve target. No automatic retry.')


def controller_payload(project, source, cluster, connection, current, workspace_image, job_image, provider_image, now):
    for image in (workspace_image, job_image, provider_image):
        if re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None:
            raise refuse()
    scope = current['scope']
    if (
        current['cluster_id'] != cluster
        or current['key_version'] != 1
        or not all(
            type(n) is int and n > 0
            for n in (connection, current['source_owner_id'], current['checker_id'], scope['instance_id'])
        )
        or current['source_owner_id'] == current['checker_id']
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or (scope['provider_key'], scope['provider_namespace'], scope['mount']) != ('openbao', '', 'kaori-automation')
        or not all(re.fullmatch(r'[a-f0-9]{64}', v) for v in (scope['deployment_ref'], current['key_sha256']))
    ):
        raise refuse()
    return {
        'schema': 'kaori.issuer.managed_controller.v1',
        'purpose': 'publish-issuer-evidence',
        'project': project,
        'source_sha': source,
        'workspace_image': workspace_image,
        'job_image': job_image,
        'provider_image': provider_image,
        'cluster_id': cluster,
        'connection_id': connection,
        'issuer_instance_id': scope['instance_id'],
        'key_version': 1,
        'deployment_ref': scope['deployment_ref'],
        'key_sha256': current['key_sha256'],
        'source_owner_id': current['source_owner_id'],
        'checker_id': current['checker_id'],
        'authority_volume': project + '-issuer-authority',
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(days=14)).isoformat(),
    }


def leaf_job(project, image):
    # Mount only the pre-existing CA, public trust and purpose-specific
    # directory. No Docker socket or unrelated installation data.
    state = '/home/vscode/.kaori-dev/fresh/' + project

    def mount(item, dst, ro):
        return f'type=volume,source={job.STATE},volume-nocopy,volume-subpath={project}/{item},target={dst}' + (
            ',readonly' if ro else ''
        )

    return [
        *job._job('none'),
        '--tmpfs',
        f'{state}:rw,noexec,nosuid,nodev,mode=0700,uid=1000,gid=1000',
        '--mount',
        mount('ca', state + '/ca', True),
        '--mount',
        mount('public-ca.crt', state + '/public-ca.crt', True),
        '--mount',
        mount('proxy-identities', state + '/proxy-identities', False),
        '--workdir',
        '/workspace/kaori',
        '--env',
        'KAORI_PORTABLE_PROJECT=' + project,
        '--env',
        'PYTHONDONTWRITEBYTECODE=1',
        image,
        '-B',
        '-m',
        'scripts.devcontainer.managed_issuer_leaf_prepare',
        project,
    ]


def prepare_provider_permissions(project, provider_image):
    args = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--user',
        '0:0',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--cap-add',
        'CHOWN',
        '--cap-add',
        'DAC_OVERRIDE',
        '--security-opt',
        'no-new-privileges:true',
        '--entrypoint',
        'sh',
    ]
    for purpose in PURPOSES:
        args += [
            '--mount',
            f'type=volume,source={job.STATE},volume-nocopy,volume-subpath={project}/proxy-identities/issuer-{purpose},target=/material/{purpose}',
        ]
    args += [
        provider_image,
        '-ec',
        'for purpose in owner checker possession; do chown -R "$(id -u openbao):$(id -g openbao)" "/material/$purpose"; done',
    ]
    subprocess.run(args, cwd=ROOT, check=True, timeout=30)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--approved-source', required=True)
    parser.add_argument('--approved-project', required=True)
    parser.add_argument('--connection', type=int, required=True)
    args = parser.parse_args()
    try:
        if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
            raise refuse()
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        context, socket, identity, source = portable['preflight']()
        project = 'kaori-dev-fresh-vscode-' + identity[:16]
        if (
            (source, project) != (args.approved_source, args.approved_project)
            or args.connection <= 0
            or os.getuid() != 1000
        ):
            raise refuse()
        target = job.resolve_target(project)
        # The installed native recovery receipt and reviewed editor source
        # are distinct authorities. resolve_target verifies their ancestry.
        image = portable['prepare_publisher_tooling_image'](context, source)
        if re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None:
            raise refuse()
        custody = Path.home() / '.kaori-deployment-signers' / identity

        def current():
            if job.resolve_target(project) != target:
                raise refuse()
            return json.loads(workspace_bundle(target, source, args.connection, 'managed-upgrade'))

        def leaves():
            raw = subprocess.check_output(['docker', *leaf_job(project, image)], cwd=ROOT, timeout=90)
            if not 0 < len(raw) <= 16384:
                raise refuse()
            return json.loads(raw)

        issued = datetime.now(UTC)
        plan = prepare_plan(
            project=project,
            source=source,
            installed_source=target.source,
            cluster=target.cluster,
            current=current(),
            leaves=leaves(),
            now=issued,
        )
        fingerprint = sha256(canonical_statement(plan)).hexdigest()
        signed = sign_approved_plan(
            custody,
            project=project,
            source=source,
            installed_source=target.source,
            cluster=target.cluster,
            read_current=current,
            read_leaves=leaves,
            approved_sha256=fingerprint,
            issued_at=issued,
            now=datetime.now(UTC),
        )
        print('MANAGED_ISSUER_UPGRADE_PLAN=QUALIFIED; existing issuer key preserved.', flush=True)
        runtime = Path('/run/user/1000')
        if (
            runtime.resolve(strict=True) != runtime
            or subprocess.check_output(['stat', '-f', '-c', '%T', str(runtime)], text=True).strip() != 'tmpfs'
        ):
            raise refuse()
        with tempfile.TemporaryDirectory(prefix='kaori-managed-issuer-install-', dir=runtime) as folder:
            planfile = Path(folder) / 'plan.json'
            planfile.write_bytes(signed)
            planfile.chmod(0o600)
            # Existing independent recovery handles the private quorum once.
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / 'scripts/devcontainer/portable_issuer_recovery.py'),
                    '--project',
                    project,
                    '--connection',
                    str(args.connection),
                    '--mode',
                    'managed-install',
                    '--managed-plan',
                    str(planfile),
                ],
                cwd=ROOT,
                check=True,
            )
        provider = job._docker(
            'ps',
            '--no-trunc',
            '-q',
            '--filter',
            f'label=com.docker.compose.project={project}',
            '--filter',
            'label=com.docker.compose.service=secret-store',
        )
        if re.fullmatch(r'[a-f0-9]{64}', provider) is None:
            raise refuse()
        provider_image = job._docker('inspect', '--format', '{{.Image}}', provider)
        if (
            job._docker('inspect', '--format', '{{.Config.Image}}', provider) != PROVIDER
            or job._docker('image', 'inspect', '--format', '{{.Id}}', PROVIDER) != provider_image
        ):
            raise refuse()
        prepare_provider_permissions(project, provider_image)
        operator = portable['prepare_operator'](context, source)
        command = portable['operator_args'](socket, identity, operator, 'managed-issuer-runtime', workspace_image=image)
        if portable['docker'](context, command).returncode:
            raise refuse()
        now = datetime.now(UTC)
        payload = controller_payload(
            project, source, target.cluster, args.connection, current(), target.image, image, provider_image, now
        )
        pin = read_existing_host_pin(custody)
        proof = sign_with_existing_host_key(custody, canonical_statement(payload), pin)
        permit = canonical_statement({'payload': payload, 'signature': proof.hex()})
        verify_install_permit(permit, pin, project=project, source=source, now=now)
        subprocess.run(
            [sys.executable, '-I', '-B', str(ROOT / 'scripts/devcontainer/managed_issuer_installer.py'), '--prepare'],
            cwd=ROOT,
            input=permit,
            check=True,
            timeout=180,
        )
        from scripts.devcontainer.managed_issuer_transition_phases import activate_issuer_only, rebind_existing_ssh

        activate_issuer_only(ROOT)
        print('MANAGED_ISSUER_DEV_INSTALLATION=PASS; no renewal request, host access or execution', flush=True)
        try:
            rebind_existing_ssh(ROOT)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            print(
                'MANAGED_SSH_SOURCE_REBIND=REFUSED; issuer active; preserve prepared custody; no automatic retry.',
                file=sys.stderr,
                flush=True,
            )
            return 1
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, KeyError):
        print('MANAGED_ISSUER_DEV_INSTALLATION=REFUSED; preserve target; no automatic retry', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
