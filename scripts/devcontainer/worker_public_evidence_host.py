"""Collect only public signed bundles and pinned public verifier binaries."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path

from scripts.devcontainer import worker_authority_observation as obs

_GH_HASH = '2b97bfda7384af0f6015b4dbe90e5179e85d875e0f074d83b29a38c62ac11bba'
_COSIGN_HASH = 'a57926e24b07f02b5baf3be81f9a5988e9e45d8a1ca8ca500cdf56d10e69f887'


COMBINED_PLAN_TARGET = '/run/kaori/combined-deployment'
COMBINED_TOOLS_TARGET = '/run/kaori/evidence-tools'

_PLAN_WRITE = """import os,sys,hashlib,stat
from pathlib import Path
root=Path('/plan'); info=root.lstat()
assert info.st_uid==0 and stat.S_ISDIR(info.st_mode) and not info.st_mode&0o022 and not list(root.iterdir())
raw=sys.stdin.buffer.read(4097)
assert 0<len(raw)<=4096 and hashlib.sha256(raw).hexdigest()==sys.argv[1]
fd=os.open(root/'combined-deployment.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444)
with os.fdopen(fd,'wb') as f:
 os.fchmod(f.fileno(),0o444);f.write(raw);f.flush();os.fsync(f.fileno())
print('COMBINED_PLAN_WRITTEN')
"""
_PLAN_READ = """import os,sys,hashlib,stat
from pathlib import Path
root=Path('/plan');path=root/'combined-deployment.json';d=root.lstat();i=path.lstat()
assert os.statvfs(root).f_flag&os.ST_RDONLY and d.st_uid==0 and not d.st_mode&0o022
assert {p.name for p in root.iterdir()}=={'combined-deployment.json'}
assert i.st_uid==0 and stat.S_ISREG(i.st_mode) and stat.S_IMODE(i.st_mode)==0o444 and i.st_nlink==1 and 0<i.st_size<=4096
with path.open('rb') as f: assert hashlib.sha256(f.read(4097)).hexdigest()==sys.argv[1]
print('COMBINED_PLAN_READBACK')
"""


@contextmanager
def combined_plan_mount(dkr, image, plan):
    """One create-only, root-owned public volume; separate from pinned tool bytes."""
    from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan

    if type(plan) is not CombinedDeploymentPlan or image != plan.artifact.controller_image:
        raise ValueError('Exact combined deployment required.')
    project = plan.artifact.project
    name = project + '-combined-plan-' + uuid.uuid4().hex[:16]
    labels = {
        'org.kaori.temporary': 'combined-deployment-plan',
        'org.kaori.project': project,
        'org.kaori.plan': plan.fingerprint,
    }
    create = [*dkr, 'volume', 'create']
    for key, value in labels.items():
        create += ['--label', key + '=' + value]
    created = False

    def inspect():
        row = json.loads(subprocess.check_output([*dkr, 'volume', 'inspect', name], text=True, timeout=20))
        if (
            type(row) is not list
            or len(row) != 1
            or row[0].get('Name') != name
            or row[0].get('Driver') != 'local'
            or row[0].get('Scope') != 'local'
            or row[0].get('Options') not in (None, {})
            or row[0].get('Labels') != labels
        ):
            raise ValueError('Combined plan volume identity refused.')

    try:
        if subprocess.check_output([*create, name], text=True, timeout=20).strip() != name:
            raise ValueError('Combined plan volume creation refused.')
        created = True
        inspect()
        for user, readonly, script, raw, marker in (
            ('0:0', '', _PLAN_WRITE, plan.encode(), b'COMBINED_PLAN_WRITTEN'),
            ('1000:1000', ',readonly', _PLAN_READ, None, b'COMBINED_PLAN_READBACK'),
        ):
            result = subprocess.run(
                [
                    *dkr,
                    'run',
                    '--rm',
                    '--pull=never',
                    '--network',
                    'none',
                    '--read-only',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--user',
                    user,
                    *(['-i'] if raw is not None else []),
                    '--mount',
                    f'type=volume,source={name},target=/plan,volume-nocopy' + readonly,
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    '-c',
                    script,
                    plan.fingerprint,
                ],
                input=raw,
                capture_output=True,
                timeout=60,
                check=False,
            )
            if result.returncode != 0 or result.stdout.strip() != marker:
                raise ValueError('Combined plan public readback refused.')
        inspect()
        yield f'type=volume,source={name},target={COMBINED_PLAN_TARGET},volume-nocopy,readonly'
    finally:
        if created:
            inspect()
            if subprocess.check_output([*dkr, 'volume', 'rm', name], text=True, timeout=20).strip() != name:
                raise ValueError('Combined plan volume cleanup unverified; no retry.')


def qualify_producers(
    host: dict,
    connection: str,
    *,
    measurement: bool = False,
    delivery: bool = False,
    decisions: bool = False,
    live_result: bool = False,
    combined_request: str | None = None,
) -> int:
    combined = combined_request is not None
    if combined and (not live_result or re.fullmatch(r'[a-f0-9]{64}', combined_request) is None):
        raise ValueError('Exact committed combined request required.')
    if live_result and not (
        measurement and delivery and decisions and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))
    ):
        raise ValueError('Explicit private Development result deployment confirmation required.')
    if decisions and not delivery:
        raise ValueError('Runtime decision delivery requires measurement delivery.')
    if delivery and not measurement:
        raise ValueError('Exact measurement delivery requires measurement mode.')
    root = host['ROOT']
    context, socket_source, identity, head = host['preflight'](worker_refresh=True)
    dkr = ['docker', '--context', context]
    release = obs.read_worker_release(root)
    if subprocess.check_output(
        ['git', '-C', str(root), 'status', '--porcelain', '--untracked-files=all'], text=True
    ).strip():
        raise ValueError('Clean source required.')
    existing = subprocess.check_output(
        [*dkr, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', host['STATE_VOLUME']], text=True
    ).strip()
    if existing != host['VOLUME_LABEL'].split('=', 1)[1]:
        raise ValueError('Existing portable state required.')

    if live_result:
        from scripts.devcontainer.result_live_launcher import qualify_public_issuer_volume

        project = 'kaori-dev-fresh-vscode-' + identity[:16]
        authority = json.loads(
            subprocess.check_output([*dkr, 'volume', 'inspect', project + '-issuer-authority'], text=True)
        )
        if not qualify_public_issuer_volume(project, authority):
            raise ValueError('Existing exact public issuer authority required.')

    # Fetch signed bundles from the existing authorized CLI. Only the public
    # bundle is passed; the isolated role re-verifies everything anonymously.
    def collect(release):
        bundles = {}
        for predicate in (obs._PROVENANCE, obs._SPXD):
            result = subprocess.run(
                obs._attestation_command(release, predicate), capture_output=True, timeout=90, check=False
            )
            if result.returncode or not 0 < len(result.stdout) <= obs._MAX_OUTPUT:
                raise ValueError('Public signed bundle unavailable.')
            verified = json.loads(result.stdout)
            obs._verified_statement(result.stdout, release, predicate)
            bundles[predicate] = verified[0]['attestation']['bundle']
        return bundles

    bundles = {} if combined else collect(release)
    if measurement and not combined:
        bundles = {'worker_bundles': bundles, 'ee_bundles': collect(obs.selected_ee_release())}
    cid = None
    with tempfile.TemporaryDirectory(prefix='kaori-public-evidence-tools-') as d:
        folder = Path(d)
        gh = Path(shutil.which('gh') or '').resolve(strict=True)
        if not gh.is_file() or hashlib.sha256(gh.read_bytes()).hexdigest() != _GH_HASH:
            raise ValueError('Pinned installed public GitHub CLI differs.')
        shutil.copyfile(gh, folder / 'gh')
        name = 'kaori-public-cosign-' + uuid.uuid4().hex[:12]
        image = subprocess.check_output(
            [*dkr, 'image', 'inspect', '--format', '{{.Id}}', obs._COSIGN], text=True
        ).strip()
        try:
            cid = subprocess.check_output(
                [
                    *dkr,
                    'create',
                    '--pull=never',
                    '--network',
                    'none',
                    '--name',
                    name,
                    '--label',
                    'org.kaori.temporary=public-provenance-tool',
                    obs._COSIGN,
                ],
                text=True,
            ).strip()
            if subprocess.check_output([*dkr, 'inspect', '--format', '{{.Image}}', cid], text=True).strip() != image:
                raise ValueError('Exact cached Cosign image differs.')
            subprocess.run(
                [*dkr, 'cp', cid + ':/ko-app/cosign', str(folder / 'cosign')], check=True, capture_output=True
            )
            if hashlib.sha256((folder / 'cosign').read_bytes()).hexdigest() != _COSIGN_HASH:
                raise ValueError('Pinned Cosign public binary differs.')
        finally:
            if cid:
                if (
                    subprocess.check_output(
                        [*dkr, 'inspect', '--format', '{{index .Config.Labels "org.kaori.temporary"}}', cid], text=True
                    ).strip()
                    != 'public-provenance-tool'
                ):
                    raise ValueError('Temporary tool identity changed.')
                subprocess.run([*dkr, 'rm', cid], check=True, stdout=subprocess.DEVNULL)
        for f in folder.iterdir():
            f.chmod(0o555)
        # Only public binaries, never a home/config/credential location.
        folder.chmod(0o755)
        operator = host['prepare_operator'](context, head)
        deployment = None
        combined_plan = None
        if live_result:
            from scripts.devcontainer.result_controller_tooling import ControllerToolingPlan, prepare_exact_tooling
            from scripts.devcontainer.result_gate_artifact import GateArtifactPlan, prepare_exact_gate_candidate
            from scripts.devcontainer.result_live_launcher import LiveResultDeployment

            if subprocess.check_output(['docker', 'context', 'show'], text=True).strip() != context:
                raise ValueError('Exact active Docker context required.')
            project = 'kaori-dev-fresh-vscode-' + identity[:16]
            workspace_ref = project + '-workspace:latest'
            portable_ref = 'kaori-dev-portable-operator:' + head

            def candidate_image_id(ref):
                return subprocess.check_output(
                    [*dkr, 'image', 'inspect', '--format', '{{.Id}}', ref], text=True
                ).strip()

            gate = prepare_exact_gate_candidate(GateArtifactPlan(head), root)
            operator = prepare_exact_tooling(
                ControllerToolingPlan(
                    head,
                    workspace_ref,
                    candidate_image_id(workspace_ref),
                    portable_ref,
                    candidate_image_id(portable_ref),
                ),
                root,
            )
            deployment = LiveResultDeployment(
                project, int(connection), head, gate.image, gate.package_inventory_sha256, operator
            )
            if combined:
                from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan

                combined_plan = CombinedDeploymentPlan(deployment)
            fingerprint = combined_plan.fingerprint if combined else deployment.fingerprint
            print(
                'Development read-only Combined Partial Preflight only; no Full Preflight, Plan, Apply or official admission.'
                if combined
                else 'Development read-only Remote Preflight only; no Kubespray Apply or official admission.',
                flush=True,
            )
            print(
                'Exact source:',
                head,
                'Gate:',
                gate.image,
                'Controller:',
                operator,
                'Plan:',
                fingerprint,
                flush=True,
            )
            if (
                input(
                    'Type '
                    + ('RUN COMBINED PARTIAL ' if combined else 'RUN REMOTE PREFLIGHT ')
                    + fingerprint
                    + ' to continue: '
                )
                != ('RUN COMBINED PARTIAL ' if combined else 'RUN REMOTE PREFLIGHT ') + fingerprint
            ):
                raise ValueError('Exact deployment was not confirmed.')
            if not combined:
                folder.chmod(0o700)
                (folder / 'deployment.json').write_bytes(deployment.encode())
                (folder / 'deployment.json').chmod(0o444)
                folder.chmod(0o755)

        args = host['operator_args'](
            socket_source,
            identity,
            operator,
            'worker-combined-partial-preflight'
            if combined
            else 'worker-remote-preflight'
            if live_result
            else 'worker-runtime-evidence-deliver'
            if decisions
            else 'worker-measurement-deliver'
            if delivery
            else 'worker-measurement-qualify'
            if measurement
            else 'worker-producer-qualify',
            connection,
            **({'combined_request_fingerprint': combined_request} if combined else {}),
        )
        index = args.index(operator)
        if deployment is not None:
            args[index:index] = [
                '--user',
                '0:0',
                '--entrypoint',
                '/usr/local/bin/kaori-portable-operator',
                '-e',
                (
                    'KAORI_COMBINED_RESULT_DEPLOYMENT_CONFIRMATION=' + combined_plan.fingerprint
                    if combined
                    else 'KAORI_RESULT_DEPLOYMENT_CONFIRMATION=' + deployment.fingerprint
                ),
            ]
            index = args.index(operator)
        args[index:index] = ['--mount', f'type=bind,source={folder},target={COMBINED_TOOLS_TARGET},readonly']
        with combined_plan_mount(dkr, operator, combined_plan) if combined else nullcontext() as plan_mount:
            if combined:
                index = args.index(operator)
                args[index:index] = ['--mount', plan_mount]
            reply = subprocess.run(
                [*dkr, *args],
                input=b'' if combined else json.dumps(bundles, sort_keys=True, separators=(',', ':')).encode('ascii'),
                check=False,
            )
            return reply.returncode
