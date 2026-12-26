import argparse
import hashlib
import json
import pathlib
import re
import secrets
import subprocess
import sys
import tempfile

D = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(D))
from scripts.devcontainer.portable_worker_attachment_setup import source_clone_command, source_readback_command  # noqa: E402

P = 'kaori-dev-fresh-vscode-' + secrets.token_hex(8)
C = '11111111-1111-4111-8111-111111111111'
S = 'b' * 40
parser = argparse.ArgumentParser(
    description='Disposable public attachment installer and exact public source fetch fixture.'
)
parser.add_argument('--tool-image', required=True)
parser.add_argument('--worker-ref', required=True)
args = parser.parse_args()
TOOL_IMAGE, WORKER_REF = args.tool_image, args.worker_ref
if not re.fullmatch(r'sha256:[a-f0-9]{64}', TOOL_IMAGE) or not re.fullmatch(
    r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', WORKER_REF
):
    parser.error('Exact cached image identities required.')
A = P + '-automation-worker-authority'
V = P + '-remote-review-source'


def d(*args):
    result = subprocess.run(['docker', *args], capture_output=True, text=True)
    if result.returncode:
        print('DISPOSABLE_OPERATION_REFUSED:', result.stderr[-650:], flush=True)
        raise RuntimeError('fixture failed')
    return result.stdout.strip()


with tempfile.TemporaryDirectory(prefix='kaori-public-attachment-fixture-') as td:
    root = pathlib.Path(td)
    root.chmod(0o755)
    for name in ('review', 'measurement'):
        pem = root / (name + '.pem')
        pub = root / (name + '.pub')
        subprocess.run(
            ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072', '-out', str(pem)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            ['openssl', 'pkey', '-in', str(pem), '-pubout', '-out', str(pub)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pub.chmod(0o600)
        pem.unlink()
    args = [
        'run',
        '--rm',
        '--network',
        'none',
        '--read-only',
        '--user',
        '1000:1000',
        '--mount',
        f'type=bind,src={D},dst=/qa,readonly',
        '-w',
        '/qa',
        '--entrypoint',
        'python',
    ]
    for name in ('review', 'measurement'):
        args += [
            '--mount',
            f'type=bind,src={root / (name + ".pub")},dst=/run/kaori/worker-custody-provision/{name}.pub,readonly',
        ]
    raw = d(*args, TOOL_IMAGE, '-B', '-m', 'scripts.worker_custody_recovery', '--plan', P, C, S, TOOL_IMAGE).encode()
    intake = json.loads(raw)
    p = root / 'intake.json'
    p.write_bytes(raw)
    p.chmod(0o600)
    handoff = {
        'schema': 'kaori.worker_custody.local_provision.readback.v1',
        'project': P,
        'cluster': C,
        'source': S,
        'image': TOOL_IMAGE,
        'plan_fingerprint': intake['plan_fingerprint'],
        'intake_sha256': hashlib.sha256(raw).hexdigest(),
        'pins': {'review': secrets.token_hex(32), 'measurement': secrets.token_hex(32)},
    }
    h = root / 'public-pins.json'
    h.write_text(json.dumps(handoff, sort_keys=True, separators=(',', ':')))
    h.chmod(0o600)
    made = []
    try:
        for name in (A, V):
            assert name not in d('volume', 'ls', '--format', '{{.Name}}').splitlines()
            assert d('volume', 'create', name) == name
            made.append(name)

        def root_job(action, uid, ro):
            base = [
                'run',
                '--rm',
                '--network',
                'none',
                '--read-only',
                '--user',
                uid,
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
            ]
            if uid == '0:0':
                base += ['--cap-add', 'DAC_OVERRIDE']
            base += ['--mount', f'type=bind,src={D},dst=/qa,readonly', '-w', '/qa', '--entrypoint', 'python']
            for f in ('intake.json', 'public-pins.json'):
                base += ['--mount', f'type=bind,src={root / f},dst=/run/kaori/worker-attachment-input/{f},readonly']
            base += [
                '--mount',
                f'type=volume,source={A},target=/run/kaori/automation-worker-authority,volume-nocopy'
                + (',readonly' if ro else ''),
            ]
            return d(
                *base,
                TOOL_IMAGE,
                '-B',
                '-m',
                'scripts.devcontainer.worker_attachment_install',
                action,
                P,
                C,
                S,
                TOOL_IMAGE,
            )

        print(root_job('install-roots', '0:0', False), flush=True)
        print(root_job('readback', '1000:1000', True), flush=True)
        d(
            'run',
            '--rm',
            '--network',
            'none',
            '--read-only',
            '--user',
            '0:0',
            '--cap-drop',
            'ALL',
            '--cap-add',
            'CHOWN',
            '--mount',
            f'type=volume,source={V},target=/run/kaori/remote-preflight-source,volume-nocopy',
            '--entrypoint',
            'sh',
            TOOL_IMAGE,
            '-ec',
            'test -z "$(ls -A /run/kaori/remote-preflight-source)"; chmod 755 /run/kaori/remote-preflight-source; chown 1000:1000 /run/kaori/remote-preflight-source',
        )
        d(*source_clone_command(project=P, worker=WORKER_REF))
        print(d(*source_readback_command(project=P, worker=WORKER_REF)), flush=True)
        print('ACTUAL_PUBLIC_ATTACHMENT_FIXTURE=PASS; synthetic handoff and exact public source only', flush=True)
    finally:
        for name in made:
            d('volume', 'rm', name)
        print('FIXTURE_CLEANUP=PASS', flush=True)
