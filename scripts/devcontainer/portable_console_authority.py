"""Independent console-only publication for an existing Development target.

No OpenBao recovery or tokens. No SSH connection, fingerprint discovery over
network, credential approval, host trust write, worker admission or Apply.
The operator supplies freshly observed console fingerprints and confirms
the bounded batch. The runtime receives only immutable signed public evidence.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import portable_ssh_evidence as evidence
import portable_ssh_job as job
import portable_ssh_metadata as metadata

ROOT = job.ROOT


def targets(target: job.Target, source: str, connection: int, checker: int) -> bytes:
    evidence.exact_source(source)
    args = metadata.workspace_args(target)
    cid = args[args.index('python') - 1]
    current = job._docker('exec', '--user', '1000:1000', '-w', '/workspace/kaori', cid, 'git', 'rev-parse', 'HEAD')
    job.require(current == source, 'Workspace source differs')
    args[args.index(cid):args.index(cid)] = ['-e', 'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1']
    result = subprocess.run([*args, '-m', 'scripts.ssh_console_workspace',
                             '--connection', str(connection), '--checker', str(checker)],
                            capture_output=True, cwd=ROOT, timeout=90)
    job.require(result.returncode == 0 and 0 < len(result.stdout) <= 65536, 'Console target preparation refused')
    packet = json.loads(result.stdout)
    job.require(evidence.canonical(packet) == result.stdout and packet['connection_id'] == connection
                and 0 < len(packet['targets']) <= 32, 'Invalid exact console preparation')
    return result.stdout


def public_pin(row: dict, known_hosts: Path) -> tuple[str, str]:
    target = row['target']
    address = target['address']
    lookup = address if target['ssh_port'] == 22 else f"[{address}]:{target['ssh_port']}"
    result = subprocess.run(['ssh-keygen', '-F', lookup, '-f', str(known_hosts)],
                            capture_output=True, text=True, timeout=5)
    keys = {line.split()[2] for line in result.stdout.splitlines()
            if len(line.split()) >= 3 and line.split()[1] == 'ssh-ed25519'}
    job.require(result.returncode == 0 and len(keys) == 1, 'Exactly one retained public pin required')
    key = keys.pop()
    digest = hashlib.sha256(base64.b64decode(key, validate=True)).digest()
    job.require('sha256:' + digest.hex() == target['host_key_digest'], 'Retained public pin differs from bound expectation')
    return 'ssh-ed25519 ' + key, 'SHA256:' + base64.b64encode(digest).decode('ascii').rstrip('=')


def verify_observation(row: dict, pubkey: str, expected: str, observed: str, *, now: datetime) -> dict:
    job.require(observed == expected and re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', observed) is not None,
                'Console fingerprint differs')
    bound = datetime.fromisoformat(row['binding_recorded_at'])
    job.require(bound.utcoffset() is not None and bound <= now, 'Console observation predates current host binding')
    observation = {'host': row['host'], 'target': row['target'], 'fingerprint': observed,
                   'source': 'independent_console', 'observed_at': now.isoformat()}
    return {'schema': 'kaori.automation.ssh_console_evidence.v1', 'state': 'active',
            'target': row['target'], 'source_kind': 'independent_console',
            'console_asset_ref': hashlib.sha256(evidence.canonical(observation)).hexdigest(),
            'public_key': pubkey, 'verified_at': now.isoformat(),
            'expires_at': (now + timedelta(hours=1)).isoformat()}


def volume(target: job.Target, *, create: bool) -> str:
    name = target.project + '-ssh-trust-authority'
    label = 'org.kaori.ssh-trust-authority.project'
    present = job._docker('volume', 'ls', '--filter', 'name=' + name, '--format', '{{.Name}}').splitlines()
    if name not in present:
        job.require(create, 'No existing console authority volume')
        job.require(job._docker('volume', 'create', '--label', label + '=' + target.project, name) == name,
                    'Console authority volume creation refused')
    objects = json.loads(job._docker('volume', 'inspect', name))
    job.require(len(objects) == 1 and objects[0]['Name'] == name and objects[0]['Driver'] == 'local'
                and not objects[0].get('Options') and objects[0].get('Labels', {}).get(label) == target.project,
                'Unqualified operator console authority volume')
    return name


def install(target: job.Target, name: str, mode: str, packet: bytes) -> None:
    issuer = evidence.authority_volume(target)
    args = ['docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none', '--read-only',
            '--label', 'com.docker.compose.service=ssh-console-isolated', '--user', '0:0',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--log-driver', 'none',
            '--workdir', '/workspace/kaori', '--entrypoint', 'python',
            '--mount', f'type=volume,source={issuer},target=/run/kaori/issuer-authority,readonly,volume-nocopy',
            '--mount', f'type=volume,source={name},target=/console-install,volume-nocopy',
            *evidence.source_mounts(ROOT), target.image, '-B', '-m', 'scripts.devcontainer.console_authority', mode]
    result = subprocess.run(args, input=packet, capture_output=True, cwd=ROOT, timeout=60)
    expected = b'CONSOLE_ROOT=INSTALLED' if mode == 'root' else b'CONSOLE_EVIDENCE=INSTALLED; no trust or execution decision'
    job.require(result.returncode == 0 and result.stdout.strip() == expected, 'Independent console installation refused')


def save_checkpoint(custody: Path, raw: bytes, packets: list[dict]) -> str:
    data = evidence.canonical({'targets_sha256': hashlib.sha256(raw).hexdigest(), 'packets': packets})
    job.require(len(data) <= 262144, 'Console checkpoint too large')
    identifier = hashlib.sha256(data).hexdigest()
    path = custody / ('console-' + identifier + '.json')
    with tempfile.TemporaryDirectory(dir=custody, prefix='.console-checkpoint-') as temp:
        staged = Path(temp) / 'checkpoint'
        staged.write_bytes(data)
        staged.chmod(0o600)
        with staged.open('rb') as stream:
            os.fsync(stream.fileno())
        try:
            os.link(staged, path)
        except FileExistsError:
            pass
    job.require(load_checkpoint(custody, identifier, raw) == packets, 'Console checkpoint differs')
    return identifier


def load_checkpoint(custody: Path, identifier: str, raw: bytes) -> list[dict]:
    job.require(re.fullmatch(r'[a-f0-9]{64}', identifier) is not None, 'Exact public checkpoint required')
    info = custody.lstat()
    job.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700, 'Unsafe console custody directory')
    path = custody / ('console-' + identifier + '.json')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        job.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 262144,
                    'Unsafe public checkpoint')
        data = stream.read(262145)
    value = json.loads(data)
    targets = [row['target'] for row in json.loads(raw)['targets']]
    packets = value['packets']
    job.require(hashlib.sha256(data).hexdigest() == identifier and evidence.canonical(value) == data
                and set(value) == {'targets_sha256', 'packets'}
                and value['targets_sha256'] == hashlib.sha256(raw).hexdigest()
                and [packet['target'] for packet in packets] == targets
                and all(datetime.now(UTC) < datetime.fromisoformat(packet['envelope']['payload']['expires_at'])
                        for packet in packets), 'Console checkpoint no longer current')
    return packets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--connection', type=int, required=True)
    parser.add_argument('--checker', type=int, required=True)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--resume', metavar='CHECKPOINT')
    args = parser.parse_args()
    try:
        job.require(os.getuid() == os.getgid() == 1000 and not os.environ.get('DOCKER_HOST')
                    and job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
                    == 'unix:///var/run/docker.sock', 'Expected local Development operator')
        source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        target = job.resolve_target(args.project)
        raw = targets(target, source, args.connection, args.checker)
        rows = json.loads(raw)['targets']
        pins = [public_pin(row, Path.home() / '.ssh' / 'known_hosts') for row in rows]
        if args.prepare_only:
            print(f'CONSOLE_TARGETS_QUALIFIED={len(rows)}; no root, artifact or trust created')
            return 0
        job.require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
                    'Private independent operator terminal required')
        directory = Path.home() / '.kaori-console-signers'
        bootstrap = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        custody = directory / target.project
        if args.resume:
            pin = evidence.existing_signer_pin(custody)
            packets = load_checkpoint(custody, args.resume, raw)
            job.require(input('Type RESUME CONSOLE EVIDENCE to install the attested public checkpoint: ')
                        == 'RESUME CONSOLE EVIDENCE', 'Independent resume not confirmed')
        else:
            print('Open each trusted VMware console. Read the host Ed25519 public-key fingerprint from that console, not SSH.')
            payloads = []
            for row, (pubkey, expected) in zip(rows, pins, strict=True):
                print(f"Console host: {row['host']}")
                observed = input('Enter the freshly observed console SHA256 fingerprint: ').strip()
                payloads.append(verify_observation(row, pubkey, expected, observed, now=datetime.now(UTC)))
            job.require(input('Type PUBLISH CONSOLE EVIDENCE to attest these observations: ') == 'PUBLISH CONSOLE EVIDENCE',
                        'Independent console evidence not attested')
            job.require(targets(target, source, args.connection, args.checker) == raw, 'Current console targets changed')
            bootstrap['_private_signer_directory'](directory)
            pin = bootstrap['ensure_deployment_signer'](custody)
            packets = []
            with tempfile.TemporaryDirectory(dir='/run/user/1000', prefix='kaori-console-public-') as tmp:
                for payload in payloads:
                    signature = evidence.sign_public_proof(custody, Path(tmp), evidence.canonical(payload))
                    packets.append({'target': payload['target'], 'envelope': {'payload': payload, 'signature': signature}})
            checkpoint = save_checkpoint(custody, raw, packets)
            print('CONSOLE_ATTESTED_CHECKPOINT=' + checkpoint, flush=True)
        name = volume(target, create=True)
        install(target, name, 'root', pin)
        for packet in packets:
            job.require(targets(target, source, args.connection, args.checker) == raw, 'Current console targets changed')
            install(target, name, 'install', evidence.canonical(packet))
        print(f'CONSOLE_EVIDENCE_PUBLICATION=PASS; {len(packets)} public artifacts; trust and execution unchanged')
        return 0
    except (OSError, UnicodeError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError):
        print('Console evidence preparation stopped. Preserve independently controlled custody; no automatic retry.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
