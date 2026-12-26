"""Collect only public signed bundles and pinned public verifier binaries."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from scripts.devcontainer import worker_authority_observation as obs

_GH_HASH = '2b97bfda7384af0f6015b4dbe90e5179e85d875e0f074d83b29a38c62ac11bba'
_COSIGN_HASH = 'a57926e24b07f02b5baf3be81f9a5988e9e45d8a1ca8ca500cdf56d10e69f887'


def qualify_producers(
    host: dict, connection: str, *, measurement: bool = False, delivery: bool = False, decisions: bool = False
) -> int:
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

    bundles = collect(release)
    if measurement:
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
        args = host['operator_args'](
            socket_source,
            identity,
            operator,
            'worker-runtime-evidence-deliver'
            if decisions
            else 'worker-measurement-deliver'
            if delivery
            else 'worker-measurement-qualify'
            if measurement
            else 'worker-producer-qualify',
            connection,
        )
        index = args.index(operator)
        args[index:index] = ['--mount', f'type=bind,source={folder},target=/run/kaori/evidence-tools,readonly']
        reply = subprocess.run(
            [*dkr, *args], input=json.dumps(bundles, sort_keys=True, separators=(',', ':')).encode('ascii'), check=False
        )
        return reply.returncode
