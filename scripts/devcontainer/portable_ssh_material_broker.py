"""One-time protected broker deployment supervisor; no provider authority in Docker owner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from scripts.devcontainer.broker_plan_limits import (
    PLAN_PROOF_TIMEOUT,
    PLAN_READ_TIMEOUT,
    PLAN_SOCKET_TIMEOUT,
    has_broker_budget,
)
from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT
from scripts.devcontainer.portable_worker_custody_setup import _exclusive_file, _job, _mount, _read_private, require
from scripts.devcontainer.worker_authority_ledger_launcher import (
    BoundLedger,
    LedgerJobScope,
    ledger_job,
    prepare_ledger_binding,
)

RELATIVE = 'ssh-material-broker'
PUBLIC = '/run/kaori/broker-install/public.pem'
MAX = 16384


class BrokerPlanError(ValueError):
    """Only a fixed, sanitized stage code may leave the plan supervisor."""


def plan_job(bound: BoundLedger, nonce: str, operation: str) -> list[str]:
    require(operation in ('prove', 'read'), 'Exact broker plan operation required')
    scope = LedgerJobScope(
        project=bound.project,
        cluster=bound.cluster,
        source=bound.source,
        native_source=bound.native_source,
        image=bound.image,
        checkout=bound.checkout,
        connection_id=bound.connection_id,
        nonce=nonce,
    )
    args = ledger_job(
        **scope,
        operation=operation,
        db_version=bound.db_version if operation == 'read' else None,
        review_scope=bound.review_scope if operation == 'read' else None,
    )
    image_index = args.index(bound.image)
    args[image_index:image_index] = ['--mount', _mount(bound.project, RELATIVE + '/public.pem', PUBLIC)]
    args[args.index('scripts.devcontainer.worker_ledger_transport')] = (
        'scripts.devcontainer.worker_broker_plan_transport'
    )
    return args


def recovery_job(bound: BoundLedger, *, reconcile: bool = False) -> list[str]:
    args = _job(bound.project, bound.checkout, network=bound.project + '_default')
    args += ['--interactive', '--tty']
    for relative, target in (
        ('worker-custody-provision/intake.json', '/run/kaori/worker-attachment-input/intake.json'),
        ('worker-custody-provision/output/public-pins.json', '/run/kaori/worker-attachment-input/public-pins.json'),
        ('worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        ('public-ca.crt', '/run/kaori/operator-ca.crt'),
        (RELATIVE + '/public.pem', PUBLIC),
        (RELATIVE + '/exchange', '/run/kaori/broker-exchange'),
    ):
        args += ['--mount', _mount(bound.project, relative, target)]
    args += [
        '--mount',
        f'type=volume,source={bound.project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
    ]
    for k, v in {
        'APP_ENV': 'development',
        'KAORI_LOCAL_RECOVERY_TARGET': bound.project,
        'KAORI_LOCAL_BROKER_RECOVERY': '1',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE': '/run/kaori/operator-ca.crt',
    }.items():
        args += ['-e', k + '=' + v]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.ssh_material_broker_recovery',
        bound.project,
        bound.cluster,
        bound.native_source,
        bound.image,
        str(bound.connection_id),
        *(['--reconcile'] if reconcile else []),
    ]


def read_plan(bound: BoundLedger, nonce: str) -> bytes:
    require(re.fullmatch(r'[a-f0-9]{64}', nonce) is not None, 'Exact plan nonce required')
    try:
        bound.require_current()
    except Exception:
        raise BrokerPlanError('binding-before-proof-refused') from None
    try:
        proof = subprocess.run(
            ['docker', *plan_job(bound, nonce, 'prove')], capture_output=True, timeout=PLAN_PROOF_TIMEOUT, check=False
        )
    except subprocess.TimeoutExpired:
        raise BrokerPlanError('reviewer-proof-timeout') from None
    if proof.returncode != 0 or not 0 < len(proof.stdout) <= MAX:
        raise BrokerPlanError('reviewer-proof-refused')
    try:
        bound.require_current()
    except Exception:
        raise BrokerPlanError('binding-before-reader-refused') from None
    try:
        result = subprocess.run(
            ['docker', *plan_job(bound, nonce, 'read')],
            input=proof.stdout,
            capture_output=True,
            timeout=PLAN_READ_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise BrokerPlanError('plan-reader-timeout') from None
    if result.returncode != 0 or not 0 < len(result.stdout) <= MAX:
        raise BrokerPlanError('plan-reader-refused')
    try:
        bound.require_current()
    except Exception:
        raise BrokerPlanError('binding-after-reader-refused') from None
    return result.stdout


def serve(server: socket.socket, stop: threading.Event, refresh):
    """Fixed one-request socket; no client-selected DB operation or path."""
    server.settimeout(0.5)
    seen = set()
    while not stop.is_set() and len(seen) < 32:
        try:
            client, _ = server.accept()
        except TimeoutError:
            continue
        with client:
            try:
                client.settimeout(PLAN_SOCKET_TIMEOUT)
                raw = bytearray()
                while len(raw) <= 64:
                    block = client.recv(65 - len(raw))
                    if not block:
                        break
                    raw.extend(block)
                nonce = bytes(raw).decode('ascii')
                if re.fullmatch(r'[a-f0-9]{64}', nonce) is None or nonce in seen:
                    continue
                seen.add(nonce)
                data = refresh(nonce)
                if 0 < len(data) <= MAX:
                    client.sendall(data)
            except BrokerPlanError as exc:
                # Stage codes are fixed above; never disclose subprocess output or selectors.
                print(f'BROKER_PLAN_REFUSED={exc}', file=sys.stderr, flush=True)
            except Exception:
                print('BROKER_PLAN_REFUSED=socket-or-internal', file=sys.stderr, flush=True)


def protected_file(path: Path):
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 1000
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
        and 0 < info.st_size <= 8192,
        'Exact protected broker identity file required',
    )


def identity(folder: Path, *, reconcile: bool = False, resume: bool = False) -> bytes:
    require(not resume or reconcile, 'Explicit checkpoint resume requires reconciliation')
    if reconcile:
        require(os.path.lexists(folder), 'Existing broker identity required for explicit reconciliation')
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o700)
        with (folder / 'identity.pem').open('xb') as stream:
            subprocess.run(
                ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072'],
                stdout=stream,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=60,
            )
        (folder / 'identity.pem').chmod(0o600)
        pub = subprocess.check_output(
            ['openssl', 'pkey', '-in', str(folder / 'identity.pem'), '-pubout'], stderr=subprocess.DEVNULL, timeout=15
        )
        _exclusive_file(folder / 'public.pem', pub)
    info = folder.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o700,
        'Exact protected broker custody directory required',
    )
    names = {'identity.pem', 'public.pem'}
    if reconcile:
        names.add('attempted')
    if resume:
        names.add('reconcile-attempted')
    require(
        set(p.name for p in folder.iterdir()) == names,
        'Prior or partial native install exists; preserve target and reconcile, no automatic retry',
    )
    if reconcile:
        require(
            re.fullmatch(rb'[a-f0-9]{40}\n', _read_private(folder / 'attempted', 128)) is not None,
            'Protected original attempt marker required',
        )
    if resume:
        require(
            re.fullmatch(rb'[a-f0-9]{40}\n', _read_private(folder / 'reconcile-attempted', 128)) is not None,
            'Protected reconciliation attempt marker required',
        )
    protected_file(folder / 'identity.pem')
    pub = _read_private(folder / 'public.pem', 4096)
    derived = subprocess.check_output(
        ['openssl', 'pkey', '-in', str(folder / 'identity.pem'), '-pubout'], stderr=subprocess.DEVNULL, timeout=15
    )
    require(derived == pub, 'Protected broker public key mismatch')
    return pub


def resume_checkpoint(bound: BoundLedger, original: bytes, reconciliation: bytes, pub: bytes, plan: bytes) -> bytes:
    """Bind both immutable previous markers and the new current intent; never include material or selector paths."""
    require(
        all(re.fullmatch(rb'[a-f0-9]{40}\n', item) is not None for item in (original, reconciliation)),
        'Exact previous custody markers required',
    )
    value = json.loads(plan)
    require(
        value.get('schema') == 'kaori.automation.broker_install_private_plan.v1'
        and value.get('project') == bound.project
        and value.get('connection_id') == bound.connection_id,
        'Exact current plan required',
    )
    intent = value['intent']
    names = (
        'install_fingerprint',
        'public_key_sha256',
        'request_fingerprint',
        'acknowledgement_fingerprint',
        'source_evidence_sha256',
    )
    require(
        all(isinstance(intent.get(name), str) and re.fullmatch(r'[a-f0-9]{64}', intent[name]) for name in names)
        and intent.get('deployment_authorized') is False
        and intent.get('execution_authorized') is False,
        'Exact non-authorizing broker intent required',
    )
    return (
        json.dumps(
            {
                'schema': 'kaori.automation.broker_resume_checkpoint.v1',
                'project': bound.project,
                'connection_id': bound.connection_id,
                'source': bound.source,
                'original_marker_sha256': hashlib.sha256(original).hexdigest(),
                'reconciliation_marker_sha256': hashlib.sha256(reconciliation).hexdigest(),
                'public_pem_sha256': hashlib.sha256(pub).hexdigest(),
                **{name: intent[name] for name in names},
                'expires_at': intent['expires_at'],
            },
            sort_keys=True,
            separators=(',', ':'),
        ).encode('ascii')
        + b'\n'
    )


def main(project: str, connection: int, *, reconcile: bool = False, resume: bool = False):
    require(
        PROJECT.fullmatch(project) is not None and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)),
        'Private exact broker deployment terminal required',
    )
    bound = prepare_ledger_binding(project, connection, interactive=True)
    folder = PARENT / project / RELATIVE
    require(not resume or reconcile, 'Resume requires exact reconciliation mode')
    confirmation = (
        'RESUME SSH MATERIAL BROKER'
        if resume
        else 'RECONCILE SSH MATERIAL BROKER'
        if reconcile
        else 'PREPARE SSH MATERIAL BROKER'
    )
    print(
        'Reconcile existing broker identity and initial enrollment by exact native metadata; absent only may resume.'
        if reconcile
        else 'Prepare one protected workload identity and exact initial broker enrollment only. No host access, grant, or execution.',
        flush=True,
    )
    require(input(f'Type {confirmation} to continue: ') == confirmation, 'Operator declined')
    old = os.umask(0o077)
    try:
        pub = identity(folder, reconcile=reconcile, resume=resume)
        prior = {}
        if reconcile:
            for marker in ('attempted', 'reconcile-attempted') if resume else ('attempted',):
                prior[marker] = _read_private(folder / marker, 128)
                subprocess.run(
                    [
                        'git',
                        '-C',
                        str(ROOT),
                        'merge-base',
                        '--is-ancestor',
                        prior[marker].decode('ascii').strip(),
                        bound.source,
                    ],
                    check=True,
                    timeout=15,
                )
        if resume:
            subprocess.run(
                [
                    'git',
                    '-C',
                    str(ROOT),
                    'merge-base',
                    '--is-ancestor',
                    prior['attempted'].decode('ascii').strip(),
                    prior['reconcile-attempted'].decode('ascii').strip(),
                ],
                check=True,
                timeout=15,
            )
        checkpoint = None

        def refresh(nonce):
            require(_read_private(folder / 'public.pem', 4096) == pub, 'Public key drift')
            raw = read_plan(bound, nonce)
            if checkpoint is not None:
                require(_read_private(folder / 'resume-attempted', 4096) == checkpoint, 'Resume marker drift')
                require(
                    all(_read_private(folder / name, 128) == value for name, value in prior.items()),
                    'Prior marker drift',
                )
                require(
                    resume_checkpoint(bound, prior['attempted'], prior['reconcile-attempted'], pub, raw) == checkpoint,
                    'Current resume checkpoint drift',
                )
            return raw

        # Current plan is required before opening a native recovery ceremony.
        # A stale ledger preserves the create-only identity but never starts recovery.
        started = monotonic()
        initial_plan = refresh(secrets.token_hex(32))
        elapsed = monotonic() - started
        print(f'BROKER_PLAN_READ_SECONDS={elapsed:.2f}', flush=True)
        if elapsed > 30:
            raise BrokerPlanError('readback-latency-too-high')
        try:
            expires = datetime.fromisoformat(json.loads(initial_plan)['intent']['expires_at'])
        except Exception:
            raise BrokerPlanError('initial-plan-deadline-refused') from None
        if not has_broker_budget(expires, now=datetime.now(UTC), stage='initial'):
            raise BrokerPlanError('insufficient-review-window')
        if resume:
            checkpoint = resume_checkpoint(bound, prior['attempted'], prior['reconcile-attempted'], pub, initial_plan)
            fingerprint = hashlib.sha256(checkpoint).hexdigest()
            print('Exact append-only resume checkpoint:', fingerprint, flush=True)
            require(
                input('Type RESUME ' + fingerprint + ' to continue: ') == 'RESUME ' + fingerprint,
                'Operator declined exact checkpoint',
            )
            if not has_broker_budget(expires, now=datetime.now(UTC), stage='initial'):
                raise BrokerPlanError('insufficient-review-window')
        del initial_plan
        bound.require_current()
        exchange = folder / 'exchange'
        exchange.mkdir(mode=0o700, exist_ok=False)
        dirfd = os.open(exchange, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stop = threading.Event()
        worker = None
        try:
            # Linux sockaddr length is bounded; open-dir indirection keeps the
            # exact socket inside the protected volume even on a long project path.
            server.bind(f'/proc/self/fd/{dirfd}/plan.sock')
            (exchange / 'plan.sock').chmod(0o600)
            server.listen(1)
            worker = threading.Thread(target=serve, args=(server, stop, refresh), daemon=True)
            worker.start()
            marker = 'resume-attempted' if resume else 'reconcile-attempted' if reconcile else 'attempted'
            if resume:
                require(checkpoint is not None, 'Exact resume checkpoint required')
                assert checkpoint is not None
                _exclusive_file(folder / marker, checkpoint)
            else:
                _exclusive_file(folder / marker, bound.source.encode('ascii') + b'\n')
            result = subprocess.run(['docker', *recovery_job(bound, reconcile=reconcile)], check=False)
            require(result.returncode == 0, 'Native broker enrollment incomplete; preserve target, no automatic retry')
            if checkpoint is not None:
                require(_read_private(folder / 'resume-attempted', 4096) == checkpoint, 'Resume marker drift')
                require(
                    all(_read_private(folder / name, 128) == value for name, value in prior.items()),
                    'Prior marker drift',
                )
            bound.require_current()
            protected_file(folder / 'identity.pem')
            require(_read_private(folder / 'public.pem', 4096) == pub, 'Public key drift')
            der = subprocess.check_output(
                ['openssl', 'pkey', '-pubin', '-in', str(folder / 'public.pem'), '-pubout', '-outform', 'DER'],
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
            _exclusive_file(folder / 'public-pin', hashlib.sha256(der).hexdigest().encode('ascii') + b'\n')
            print('SSH_MATERIAL_BROKER_DEPLOYMENT=PASS; public pin retained; no host access or execution.', flush=True)
        finally:
            stop.set()
            if worker is not None:
                worker.join(timeout=PLAN_SOCKET_TIMEOUT + 5)
            server.close()
            os.close(dirfd)
            if not worker or not worker.is_alive():
                (exchange / 'plan.sock').unlink(missing_ok=True)
                exchange.rmdir()
    finally:
        os.umask(old)


if __name__ == '__main__':
    try:
        require(
            (len(sys.argv) == 3 or (len(sys.argv) == 4 and sys.argv[3] in ('--reconcile', '--resume')))
            and re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is not None,
            'Exact connection required',
        )
        main(
            sys.argv[1],
            int(sys.argv[2]),
            reconcile=len(sys.argv) == 4,
            resume=len(sys.argv) == 4 and sys.argv[3] == '--resume',
        )
    except BrokerPlanError as exc:
        raise SystemExit(f'ABORT: broker plan refused ({exc}); preserve target. No automatic retry.') from None
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: broker setup incomplete. Preserve target; no automatic retry.') from None
