"""One private Development operator ceremony for existing SSH v1 typed evidence.

Uses the already verified enrollment, current exact drafts, native provider
recovery and independent existing signer. No new credential, SSH connection,
grant approval, worker or cluster action is performed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import runpy
import select
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

import portable_ssh_job as job
import portable_ssh_metadata as metadata
from portable_ssh_evidence_checkpoint import Checkpoint, CheckpointStore, bundle_id, checkpoint_id

ROOT = job.ROOT
BASE = '/run/kaori/ssh-evidence'
MAX = 16384


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def encode(value: bytes) -> str:
    return base64.b64encode(value).decode('ascii')


def exact_source(source: str) -> None:
    job.require(re.fullmatch(r'[a-f0-9]{40}', source) is not None, 'Exact source required')
    job.require(
        subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, timeout=10).decode().strip() == source
        and not subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, timeout=10),
        'Clean unchanged exact checkout required',
    )


def workspace(target: job.Target, source: str, connection: int, mode: str, packet: dict | None = None) -> bytes:
    exact_source(source)
    command = metadata.workspace_args(target)
    position = command.index('python')
    # Verify the single installed workspace and exact source at every boundary.
    cid = command[position - 1]
    current = (
        subprocess.check_output(
            ['docker', 'exec', '--user', '1000:1000', '-w', '/workspace/kaori', cid, 'git', 'rev-parse', 'HEAD'],
            cwd=ROOT,
            timeout=10,
        )
        .decode()
        .strip()
    )
    job.require(current == source, 'Workspace source changed')
    command[command.index(cid) : command.index(cid)] = ['-e', 'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1']
    result = subprocess.run(
        [*command, '-m', 'scripts.ssh_evidence_workspace', mode, '--connection', str(connection)],
        input=canonical(packet or {}),
        capture_output=True,
        cwd=ROOT,
        timeout=90,
    )
    if result.returncode != 0 and mode == 'finalize':
        for line in result.stderr.decode('utf-8', errors='replace').splitlines():
            if re.fullmatch(r'SSH_WORKSPACE_STOPPED; mode=finalize; stage=(current-cohort|signed-artifact|cohort-recheck)', line):
                print(line, file=sys.stderr, flush=True)
    job.require(result.returncode == 0 and 0 < len(result.stdout) <= 65536, 'Current workspace operation refused')
    return result.stdout


def authority_volume(target: job.Target) -> str:
    volume = target.project + '-issuer-authority'
    job.require(
        job._docker(
            'volume',
            'inspect',
            '--format',
            '{{.Driver}}|{{index .Labels "org.kaori.issuer-authority.project"}}',
            volume,
        )
        == 'local|' + target.project,
        'Existing signed issuer authority volume required',
    )
    return volume


def source_mounts(source_dir: Path) -> list[str]:
    result = []
    for directory in ('app', 'scripts'):
        result += ['--mount', f'type=bind,source={source_dir / directory},target=/workspace/kaori/{directory},readonly']
    return result


def recovery_args(target: job.Target, source_dir: Path, intake: Path, receipt: Path, handoff: Path) -> list[str]:
    volume = authority_volume(target)
    args = [
        *job._job(target.project + '_default'),
        '--interactive',
        '--tty',
        '--workdir',
        '/workspace/kaori',
        '--mount',
        job._state_mount(target.project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
        '--mount',
        f'type=volume,source={volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
        '--mount',
        f'type=bind,source={intake},target={BASE}/intake.json,readonly',
        '--mount',
        f'type=bind,source={receipt},target={BASE}/{receipt.name},readonly',
        '--mount',
        f'type=bind,source={handoff},target={BASE}/tokens',
        *source_mounts(source_dir),
    ]
    for name, value in {
        'APP_ENV': 'production',
        'KAORI_LOCAL_RECOVERY_TARGET': target.project,
        'KAORI_NATIVE_SSH_RECOVERY': '1',
        'KAORI_LOCAL_SSH_RECOVERY': '1',
        'KAORI_LOCAL_SSH_EVIDENCE_RECOVERY': '1',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE': '/run/kaori/operator-ca.crt',
    }.items():
        args += ['-e', name + '=' + value]
    return [
        *args,
        target.image,
        '-B',
        '-m',
        'scripts.openbao_native_recovery',
        'delegate-ssh-evidence',
        target.cluster,
        receipt.name,
    ]


def offline_args(target: job.Target, source_dir: Path, mode: str) -> list[str]:
    volume = authority_volume(target)
    args = [
        'run',
        '--rm',
        '-i',
        '--pull',
        'never',
        '--network',
        'none',
        # Docker run inherits the Development image's Compose workspace label.
        # The disconnected verifier/installer must not impersonate that service.
        '--label',
        'com.docker.compose.service=ssh-evidence-isolated',
        '--read-only',
        '--user',
        '0:0',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
        '--mount',
        f'type=volume,source={volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
        *source_mounts(source_dir),
    ]
    if mode == 'install':
        args += ['--mount', f'type=volume,source={volume},target=/issuer-install,volume-nocopy']
    return [*args, target.image, '-B', '-m', 'scripts.ssh_evidence_installer', mode]


def read_handoff(path: Path) -> tuple[str, str]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        job.require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 8194,
            'Private handoff not qualified',
        )
        raw = stream.read(8195)
    job.require(re.fullmatch(rb'[!-~]{1,4096}\n[!-~]{1,4096}\n', raw) is not None, 'Malformed private handoff')
    one, two = raw.decode('ascii').splitlines()
    job.require(one != two, 'Distinct delegation required')
    path.unlink()
    return one, two


class InstallerBoundaryError(ValueError):
    def __init__(self, stage: str):
        super().__init__('Isolated installer boundary refused.')
        self.stage = stage


def install(target: job.Target, source_dir: Path, source: str, connection: int, packet: dict) -> str:
    args = ['docker', *offline_args(target, source_dir, 'install')]
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=ROOT
    ) as proc:
        boundary = 'installer-intake'
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(canonical(packet) + b'\n')
            proc.stdin.flush()
            for _ in range(8):
                boundary = 'installer-protocol'
                job.require(bool(select.select([proc.stdout], [], [], 90)[0]), 'Installer validation did not respond')
                line = proc.stdout.readline(128).decode('ascii').strip()
                if re.fullmatch(r'INSTALLED=[a-f0-9]{64}', line):
                    job.require(proc.wait(timeout=10) == 0, 'Installer exited unsuccessfully')
                    return line.split('=', 1)[1]
                job.require(re.fullmatch(r'VALIDATE=[a-f0-9]{32}', line) is not None, 'Unexpected installer response')
                boundary = 'installer-live-validator'
                verified = json.loads(workspace(target, source, connection, 'finalize', packet))
                job.require(set(verified) == {'name', 'artifact'}, 'Invalid exact live validation')
                boundary = 'installer-validation-response'
                proc.stdin.write(canonical({'nonce': line.split('=', 1)[1], **verified}) + b'\n')
                proc.stdin.flush()
            raise ValueError('Excess installer validation requests')
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise InstallerBoundaryError(boundary) from None
        finally:
            if proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=5)


def existing_signer_pin(custody: Path) -> bytes:
    """No new signer, permission changes, private-key export or root-pin replacement."""
    directory = custody.lstat()
    job.require(
        stat.S_ISDIR(directory.st_mode) and directory.st_uid == 1000 and stat.S_IMODE(directory.st_mode) == 0o700,
        'Existing private custody required',
    )
    for filename in ('root.key', 'root.pub'):
        info = (custody / filename).lstat()
        job.require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 4096,
            'Unsafe independent signer custody',
        )
    openssl = shutil.which('openssl')
    job.require(openssl is not None, 'OpenSSL required')
    result = subprocess.run(
        [openssl, 'pkey', '-in', str(custody / 'root.key'), '-pubout', '-outform', 'DER'],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )
    prefix = bytes.fromhex('302a300506032b6570032100')
    job.require(
        result.returncode == 0 and result.stdout.startswith(prefix) and len(result.stdout) == len(prefix) + 32,
        'Existing signer is not Ed25519',
    )
    pin = result.stdout[len(prefix) :].hex().encode('ascii')
    job.require((custody / 'root.pub').read_bytes().strip() == pin, 'Existing signer pin differs')
    return pin


def require_installed_pin(target: job.Target, source_dir: Path, pin: bytes) -> None:
    args = offline_args(target, source_dir, 'qualify')
    result = subprocess.run(
        [
            'docker',
            *args[:-3],
            '-c',
            'from app.secrets_pki.issuer_authority import _read_authority_file; import sys; data=_read_authority_file("root.pub"); sys.stdout.buffer.write(data or b"")',
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=ROOT,
        timeout=20,
    )
    job.require(result.returncode == 0 and result.stdout.strip() == pin, 'Installed independent pin differs')


def base_packet(packet: dict) -> dict:
    return {k: v for k, v in packet.items() if k not in ('payload', 'signature')}


def validate_rebound_packet(old: dict, new: dict, *, connection: int, now: datetime) -> str:
    """Never carry a different proof, signature, version, issuer or receipt into a replacement cohort."""
    prior_id = checkpoint_id(old, connection=connection, now=now)
    next_id = checkpoint_id(new, connection=connection, now=now)
    if prior_id == next_id or 'signature' not in old or 'signature' not in new:
        raise ValueError('Exact signed replacement refused')
    if {k: v for k, v in old.items() if k != 'bundle'} != {k: v for k, v in new.items() if k != 'bundle'}:
        raise ValueError('Signed proof changed')
    a = json.loads(base64.b64decode(old['bundle'], validate=True))
    b = json.loads(base64.b64decode(new['bundle'], validate=True))
    if {k: v for k, v in a.items() if k != 'cohort_ref'} != {k: v for k, v in b.items() if k != 'cohort_ref'}:
        raise ValueError('Original proof context changed')
    return next_id


def qualify_offline(target: job.Target, source_dir: Path, packet: dict) -> None:
    payload = base64.b64decode(packet['payload'], validate=True)
    attested = 'signature' in packet
    mode = 'qualify-attested' if attested else 'qualify'
    expected = ('ATTESTED=' if attested else 'QUALIFIED=') + hashlib.sha256(payload).hexdigest()
    result = subprocess.run(
        ['docker', *offline_args(target, source_dir, mode)],
        input=canonical(packet) + b'\n', stdout=subprocess.PIPE, cwd=ROOT, timeout=30,
    )
    job.require(result.returncode == 0 and result.stdout.decode().strip() == expected, 'Public proof not qualified')


def sign_public_proof(custody: Path, directory: Path, payload: bytes) -> str:
    openssl = shutil.which('openssl')
    job.require(openssl is not None, 'OpenSSL required')
    payload_file = directory / 'public-proof'
    payload_file.write_bytes(payload)
    signature = subprocess.run(
        [openssl, 'pkeyutl', '-sign', '-rawin', '-inkey', str(custody / 'root.key'), '-in', str(payload_file)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, check=False, timeout=15,
    )
    job.require(signature.returncode == 0 and len(signature.stdout) == 64, 'Independent signer refused')
    return signature.stdout.hex()


def finish_publication(
    *, checkpoint: Checkpoint, target: job.Target, source_dir: Path, source: str,
    connection: int, store: CheckpointStore, custody: Path, pin: bytes, directory: Path, mark,
) -> None:
    """Only public checkpoint material enters this stage. Never invoke recovery here."""
    packet = dict(checkpoint.packet)
    identity = checkpoint_id(packet, connection=connection, now=datetime.now(UTC))
    mark('checkpoint-requalification')
    job.require(workspace(target, source, connection, 'qualify', base_packet(packet)) == b'QUALIFIED',
                'Exact cohort changed')
    qualify_offline(target, source_dir, packet)
    mark('independent-confirmation')
    if 'signature' in packet:
        job.require(input('Type RESUME SSH V1 to install the independently attested proof: ') == 'RESUME SSH V1',
                    'Resume refused')
    else:
        job.require(input('Type PUBLISH SSH V1 to independently attest the verified proof: ') == 'PUBLISH SSH V1',
                    'Independent custody refused')
    mark('post-confirmation-requalification')
    job.require(workspace(target, source, connection, 'qualify', base_packet(packet)) == b'QUALIFIED',
                'Current cohort changed')
    qualify_offline(target, source_dir, packet)
    job.require(existing_signer_pin(custody) == pin, 'Independent signer changed')
    require_installed_pin(target, source_dir, pin)
    if 'signature' not in packet:
        mark('independent-signature')
        packet['signature'] = sign_public_proof(custody, directory, base64.b64decode(packet['payload'], validate=True))
        mark('attested-checkpoint-qualification')
        qualify_offline(target, source_dir, packet)
        store.save(packet, checkpoint.source, now=datetime.now(UTC))
        print('SSH_ATTESTED_CHECKPOINT=' + identity, flush=True)
    mark('pre-install-live-validator')
    verified = json.loads(workspace(target, source, connection, 'finalize', packet))
    job.require(set(verified) == {'name', 'artifact'}, 'Invalid exact live validation')
    mark('immutable-installation')
    digest = install(target, source_dir, source, connection, packet)
    mark('canonical-readback')
    job.require(workspace(target, source, connection, 'readback', {**base_packet(packet), 'digest': digest})
                == b'VERIFIED=6/6', 'Canonical proof readback refused; preserve evidence')
    try:
        store.complete(identity)
    except (OSError, ValueError):
        print('SSH_CHECKPOINT_CLEANUP=DEFERRED', file=sys.stderr)
    print('SSH_TYPED_EVIDENCE=VERIFIED; 6/6; no grant, trust, worker or execution change.', flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--connection', type=int, required=True)
    parser.add_argument('--prepare-only', action='store_true')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--resume', metavar='CHECKPOINT_ID', help='Resume only an existing qualified public proof')
    mode.add_argument('--rebind', metavar='CHECKPOINT_ID', help='Requalify a signed proof against equivalent shorter replacement drafts')
    args = parser.parse_args()
    stage = 'target-qualification'
    retained = None

    def mark(label: str) -> None:
        nonlocal stage
        stage = label

    try:
        job.require(
            os.getuid() == os.getgid() == 1000
            and not os.environ.get('DOCKER_HOST')
            and job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
            == 'unix:///var/run/docker.sock',
            'Expected local Development operator',
        )
        source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()
        exact_source(source)
        target = job.resolve_target(args.project)
        receipt, record, created = metadata._verified_receipt(target)
        bootstrap = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        _, _, identity, authorized_source = bootstrap['preflight']()
        job.require(
            authorized_source == source and target.project == 'kaori-dev-fresh-vscode-' + identity[:16],
            'Target identity differs',
        )
        custody = Path.home() / '.kaori-deployment-signers' / identity
        job.require(
            (custody / 'root.key').is_file() and (custody / 'root.pub').is_file(),
            'Existing independent custody required',
        )
        pin = existing_signer_pin(custody)
        if not args.prepare_only:
            job.require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                        'Private operator terminal required')
        runtime = Path('/run/user/1000')
        job.require(
            runtime.resolve(strict=True) == runtime
            and runtime.stat().st_uid == os.getuid()
            and stat.S_IMODE(runtime.stat().st_mode) == 0o700
            and subprocess.check_output(['stat', '-f', '-c', '%T', str(runtime)], text=True, timeout=5).strip()
            == 'tmpfs',
            'Private RAM directory required',
        )
        store = CheckpointStore(runtime, target.project, args.connection)
        mark('checkpoint-lock')
        with (nullcontext() if args.prepare_only else store.lock()):
            mark('cohort-qualification')
            if args.resume or args.rebind:
                mark('checkpoint-load')
                checkpoint = store.load(args.resume or args.rebind, now=datetime.now(UTC))
                packet = checkpoint.packet
                retained = args.resume or args.rebind
                job.require(
                    packet['cluster'] == target.cluster and packet['record'] == record and packet['created'] == created,
                    'Checkpoint receipt differs',
                )
                mark('checkpoint-source-lineage')
                subprocess.run(['git', 'merge-base', '--is-ancestor', checkpoint.source, source],
                               cwd=ROOT, check=True, timeout=10)
            else:
                bundle = workspace(target, source, args.connection, 'prepare')
                packet = {'bundle': encode(bundle), 'cluster': target.cluster, 'record': record, 'created': created}
                identifier = bundle_id(packet['bundle'], connection=args.connection, now=datetime.now(UTC))
                if store.exists(identifier):
                    retained = identifier
                    raise RuntimeError('Existing checkpoint; explicit resume required')
            if not args.rebind:
                mark('current-cohort-qualification')
                job.require(workspace(target, source, args.connection, 'qualify', base_packet(packet)) == b'QUALIFIED',
                            'Exact cohort changed')
            with tempfile.TemporaryDirectory(dir=runtime, prefix='kaori-ssh-evidence-') as temp:
                directory = Path(temp)
                source_dir = directory / 'source'
                source_dir.mkdir(mode=0o700)
                archive = subprocess.check_output(['git', 'archive', source, 'app', 'scripts'], cwd=ROOT, timeout=30)
                job.require(0 < len(archive) < 80 * 1024 * 1024, 'Exact source unavailable')
                subprocess.run(['tar', 'xf', '-', '-C', str(source_dir)], input=archive, check=True, timeout=30)
                require_installed_pin(target, source_dir, pin)
                if args.resume or args.rebind:
                    mark('checkpoint-public-qualification')
                    qualify_offline(target, source_dir, packet)
                    if args.rebind:
                        mark('equivalent-replacement-qualification')
                        rebound = json.loads(workspace(target, source, args.connection, 'rebind', packet))
                        new_id = validate_rebound_packet(packet, rebound, connection=args.connection, now=datetime.now(UTC))
                        packet = rebound
                        qualify_offline(target, source_dir, packet)
                        job.require(workspace(target, source, args.connection, 'qualify', base_packet(packet)) == b'QUALIFIED',
                                    'Replacement cohort changed')
                        if not args.prepare_only:
                            mark('replacement-checkpoint')
                            store.save({k: v for k, v in packet.items() if k != 'signature'}, source, now=datetime.now(UTC))
                            retained = store.save(packet, source, now=datetime.now(UTC))
                            job.require(retained == new_id, 'Replacement identifier changed')
                            print('SSH_REBOUND_ATTESTED_CHECKPOINT=' + retained, flush=True)
                            checkpoint = store.load(retained, now=datetime.now(UTC))
                    if args.prepare_only:
                        print('SSH_CHECKPOINT_RESUME_QUALIFIED; no token, signature or publication issued.', flush=True)
                        return 0
                else:
                    intake = directory / 'intake.json'
                    intake.write_bytes(bundle)
                    intake.chmod(0o400)
                    handoff = directory / 'tokens'
                    with os.fdopen(os.open(handoff, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb'):
                        pass
                    recovery = recovery_args(target, source_dir, intake, receipt, handoff)
                    if args.prepare_only:
                        recovery[recovery.index('--network') + 1] = 'none'
                        recovery.remove('--interactive')
                        recovery.remove('--tty')
                        subprocess.run(
                            ['docker', *recovery[:-5], '-c',
                             'from scripts.ssh_evidence_delegation import read_intake; import sys; read_intake(sys.argv[1],sys.argv[2])',
                             target.cluster, receipt.name],
                            cwd=ROOT, check=True, timeout=30,
                        )
                        print('SSH_EVIDENCE_PREPARATION=PASS; no token or signature issued.')
                        return 0
                    mark('private-native-delegation')
                    print('Prepare one existing SSH v1 evidence artifact. No credential grant, host access, or execution.')
                    subprocess.run(['docker', *recovery], cwd=ROOT, check=True)
                    tokens = read_handoff(handoff)
                    mark('native-proof-and-retirement')
                    try:
                        payload = workspace(target, source, args.connection, 'native', {**packet, 'tokens': list(tokens)})
                    except BaseException:
                        job.require(workspace(target, source, args.connection, 'retire', {'tokens': list(tokens)}) == b'RETIRED',
                                    'Delegation retirement not confirmed')
                        raise
                    finally:
                        del tokens
                    packet['payload'] = encode(payload)
                    mark('public-proof-qualification')
                    qualify_offline(target, source_dir, packet)
                    mark('public-proof-checkpoint')
                    retained = store.save(packet, source, now=datetime.now(UTC))
                    print('SSH_PUBLIC_PROOF_CHECKPOINT=' + retained, flush=True)
                    checkpoint = store.load(retained, now=datetime.now(UTC))
                finish_publication(checkpoint=checkpoint, target=target, source_dir=source_dir, source=source,
                                   connection=args.connection, store=store, custody=custody, pin=pin,
                                   directory=directory, mark=mark)
                return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        if isinstance(exc, InstallerBoundaryError):
            stage = exc.stage
        print('SSH_EVIDENCE_STOPPED; stage=' + stage + '; preserve target and custody. No automatic retry.',
              file=sys.stderr)
        if retained is not None:
            print('SSH_CHECKPOINT_RETAINED=' + retained + '; use --resume with this identifier.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
