"""Prepare and run one DEV SSH import after its actual, current UI approval."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import portable_ssh_commission as commission
import portable_ssh_job as job

CONNECTION = 2
LOGIN = 'kaori-automation'
CUSTODY_PURPOSE = b'kaori.ssh.native_enrollment.custodian.v1\n'
_WORKSPACE_BRIDGE = """
import base64, io, json, os, sys, tempfile
from pathlib import Path
from scripts.devcontainer import ssh_import_handoff
bundle = json.loads(sys.stdin.buffer.read(32769))
with tempfile.TemporaryDirectory(prefix='kaori-public-handoff-') as work:
    public = base64.b64decode(bundle['public'], validate=True)
    authority = Path(work) / 'authority.json'
    authority.write_text(json.dumps(bundle['authority']), encoding='ascii')
    authority.chmod(0o600)
    sys.argv = ['ssh_import_handoff', '--connection', str(bundle['connection']), '--authority',
                str(authority), '--username', bundle['username']]
    if bundle['packet'] is not None:
        packet = Path(work) / 'packet.json'
        packet.write_bytes(base64.b64decode(bundle['packet'], validate=True))
        packet.chmod(0o600)
        sys.argv.extend(['--packet', str(packet)])
    class Input:
        buffer = io.BytesIO(public)
    sys.stdin = Input()
    ssh_import_handoff.main()
"""


def _role_custody(target: job.Target) -> Path:
    suffix = target.project.removeprefix('kaori-dev-fresh-vscode-')
    parent = Path.home() / '.kaori-deployment-signers'
    candidates = [p / 'ssh-role-signing' for p in parent.glob(suffix + '*') if len(p.name) == 64]
    job.require(len(candidates) == 1, 'Expected one commissioned signing authority')
    path = candidates[0]
    info = path.lstat()
    job.require(path.resolve() == path and stat.S_ISDIR(info.st_mode) and info.st_uid == 1000
                and stat.S_IMODE(info.st_mode) == 0o700, 'Signing custody is not qualified')
    return path


def _workspace_review(
    target: job.Target, public: bytes, authority: dict, packet: bytes | None = None,
) -> bytes:
    workspace = job._docker(
        'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={target.project}',
        '--filter', 'label=com.docker.compose.service=workspace',
    )
    job.require(len(workspace) == 64 and workspace.isascii()
                and all(c in '0123456789abcdef' for c in workspace), 'Expected one portable workspace')
    job.require(job._docker('inspect', '--format', '{{.Image}}', workspace) == target.image,
                'Workspace image changed during approval')
    data = commission._canonical({
        'public': base64.b64encode(public).decode(), 'authority': authority, 'connection': CONNECTION,
        'username': LOGIN, 'packet': base64.b64encode(packet).decode() if packet is not None else None,
    })
    result = subprocess.run([
        'docker', 'exec', '-i', '-u', '1000:1000', '-w', '/workspace/kaori',
        '-e', 'APP_ENV=development', '-e', 'FLASK_SKIP_DOTENV=1', workspace, 'python', '-B', '-c', _WORKSPACE_BRIDGE,
    ], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=30)
    job.require(0 < len(result.stdout) <= 8192 and result.stdout.isascii(), 'No current SSH approval')
    return result.stdout


def _signature(key: Path, role: str, data: bytes) -> bytes:
    commission._private_file(key)
    password = getpass.getpass(f'Buka signer {role} (passphrase signing): ').encode()
    job.require(0 < len(password) <= 512, 'Signing passphrase unavailable')
    reader, writer = os.pipe()
    try:
        os.write(writer, password + b'\n')
        os.close(writer)
        writer = -1
        with tempfile.NamedTemporaryFile(prefix='kaori-public-ssh-statement-') as statement:
            statement.write(data)
            statement.flush()
            signature = commission._openssl(
                'pkeyutl', '-sign', '-rawin', '-inkey', str(key), '-passin', f'fd:{reader}',
                '-in', statement.name, pass_fds=(reader,),
            )
        job.require(len(signature) == 64, 'Signing failed')
        return signature
    finally:
        if writer >= 0:
            os.close(writer)
        os.close(reader)


def _stage_packet(target: job.Target, packet: bytes) -> None:
    volume = target.project + '-issuer-authority'
    args = [
        *job._job('none'), '--interactive', '--workdir', '/workspace/kaori',
        '--mount', f'type=volume,source={volume},volume-nocopy,volume-subpath=root.pub,'
                   'target=/run/kaori/ssh-authority/root.pub,readonly',
        '--mount', f'type=volume,source={job.STATE},volume-nocopy,volume-subpath={target.project},target=/stage',
    ]
    for directory in ('app', 'scripts'):
        args.extend(['--mount', f'type=bind,source={job.ROOT / directory},target=/workspace/kaori/{directory},readonly'])
    subprocess.run(
        ['docker', *args, target.image, '-B', '-m', 'scripts.devcontainer.portable_ssh_authority',
         'stage-packet', target.project, target.source, target.image, target.cluster],
        input=packet, cwd=job.ROOT, check=True, timeout=30,
    )


def _intake_directory(target: job.Target) -> Path:
    runtime = Path('/run/user/1000')
    job.require(runtime.resolve(strict=True) == runtime and subprocess.check_output(
        ['stat', '-f', '-c', '%T', str(runtime)], text=True, timeout=5).strip() == 'tmpfs',
        'Only private RAM intake is allowed')
    path = runtime
    for name in ('kaori', target.project, 'ssh-enrollment-intake'):
        path = path / name
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        job.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o700,
                    'Private intake directory not qualified')
    return path


def run(target: job.Target) -> Path:
    job.check_authority(target)
    custody = _role_custody(target)
    manifest = json.loads((custody / 'authority.json').read_bytes())
    assigned = json.loads(base64.b64decode(manifest['authority'], validate=True))
    job.require((assigned['target'], assigned['cluster'], assigned['requester'], assigned['checker'])
                == (target.project, target.cluster, 'lethisa', 'super'), 'Wrong signer assignment')
    authority = {k: assigned[k] for k in ('requester', 'checker', 'custodian_pin', 'reviewer_pin')}
    authority.update(target=target.project, source=target.source, image=target.image, cluster=target.cluster)
    ssh_key = Path.home() / '.ssh' / 'kaori' / 'kubespray-x300' / 'id_ed25519'
    public = ssh_key.with_suffix('.pub').read_bytes()
    payload = _workspace_review(target, public, authority)
    owner = _signature(custody / 'lethisa.key', 'lethisa', CUSTODY_PURPOSE + payload)
    checker = _signature(custody / 'super.key', 'super', payload)
    packet = commission._canonical({
        'admission': base64.b64encode(payload).decode(), 'signature': base64.b64encode(checker).decode(),
        'custodian_signature': base64.b64encode(owner).decode(),
    })
    verified = json.loads(_workspace_review(target, public, authority, packet))
    digest = hashlib.sha256(packet).hexdigest()
    job.require(verified.get('packet_sha256') == digest and verified.get('provider_write') is False,
                'Approval changed before staging')
    commission._private_file(ssh_key)
    path = _intake_directory(target) / 'credential'
    commission._save(path, ssh_key.read_bytes())
    try:
        _stage_packet(target, packet)
        return job.run_recovery(target, digest)
    finally:
        path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    args = parser.parse_args()
    try:
        job.require(os.getuid() == os.getgid() == 1000 and
                    all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'Use the X300 deployment operator terminal')
        job.require(not os.environ.get('DOCKER_HOST') and
                    job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
                    == 'unix:///var/run/docker.sock', 'Expected the local Docker socket')
        print(run(job.resolve_target(args.project)))
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, KeyError):
        print('Import stopped: current approval, signer custody, or OpenBao readback was not qualified.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
