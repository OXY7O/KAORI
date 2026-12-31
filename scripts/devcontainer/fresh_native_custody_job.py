"""Fixed fresh installer child entrypoint and protected lifecycle launcher.

Not a public product command. Only the existing portable installer with both
lifecycle locks and a verified signed whole-cohort approval can use it.
Offline approval jobs receive public evidence; native provisioning alone
receives the existing fresh bootstrap root on bounded stdin. No final
handoff, registration, worker activation, or execution authority.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import stat
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_delivery as delivery
from scripts.devcontainer import fresh_native_custody_host as host
from scripts.devcontainer import fresh_native_custody_ports as ports
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer.portable_worker_custody_setup import _job, _mount, _read_private

STATE = Path('/run/kaori/fresh-custody-state')
RECEIPTS = ('prepared-source', 'native-schema-ready', records.PREPARATION_CLAIM)
PHASES = ('create', 'write', 'read', 'provision', 'inspect')
OUTPUT_LIMIT = 4096
CA = '/run/kaori/operator-ca.crt'
ROOT_LIMIT = 4096
NATIVE_LEASE = 'fresh-custody-native-lease.json'
LEASE_TARGET = STATE / NATIVE_LEASE
LEASE_SECONDS = 150
LEASE_LABEL = 'org.kaori.fresh-custody-lease'
FORBIDDEN_ENV = (
    'BAO_TOKEN',
    'VAULT_TOKEN',
    'DATABASE_URL',
    'KAORI_DB_MIGRATION_URL',
    'BAO_PG_CONNECTION_URL',
    'ADMIN_PASSWORD',
    'REDIS_PASSWORD',
    'KAORI_SERVER_NATIVE_TARGET',
)


def _deny():
    return ValueError('Fresh native installer job refused; preserve target without retry')


def _read_state(binding, name, limit):
    if name not in RECEIPTS:
        raise _deny()
    return ports._read_protected_file(STATE / name, ports.private_subpath(binding.project, name), limit)


def _require_preinit(binding):
    info = ports._require_mount(
        STATE / 'native-preinit', ports.private_subpath(binding.project, 'native-preinit'), file=True
    )
    if info.st_size != 0 or info.st_nlink != 1:
        raise _deny()


def read_bound_state(binding):
    """Read exact public virgin-state records from fixed RO subpaths."""
    try:
        if not cohort._binding_valid(binding):
            raise _deny()
        _require_preinit(binding)
        expected = {
            'prepared-source': (binding.source + chr(10)).encode('ascii'),
            'native-schema-ready': (binding.source + ' ' + binding.cluster + chr(10)).encode('ascii'),
            records.PREPARATION_CLAIM: records.preparation_record(asdict(binding)),
        }
        if any(_read_state(binding, name, 4096) != raw for name, raw in expected.items()):
            raise _deny()
        _require_preinit(binding)
        if any(_read_state(binding, name, 4096) != raw for name, raw in expected.items()):
            raise _deny()
        return binding
    except Exception:
        raise _deny() from None


def lease_wire(value, nonce, issued):
    if (
        type(value) is not cohort.FreshCustodyCohort
        or re.fullmatch(r'[a-f0-9]{32}', nonce) is None
        or type(issued) is not datetime
        or issued.utcoffset() != timedelta(0)
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.native_fresh_custody.live_lease.v1',
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'nonce': nonce,
            'issued_at': issued.isoformat(),
            'expires_at': (issued + timedelta(seconds=LEASE_SECONDS)).isoformat(),
        }
    )


def read_live_lease(binding, nonce, fingerprint, now):
    """The root-bearing child may proceed only while the exact host ofd is locked."""
    try:
        subpath = ports.private_subpath(binding.project, NATIVE_LEASE)
        initial = ports._require_mount(LEASE_TARGET, subpath, file=True)
        with os.fdopen(os.open(LEASE_TARGET, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            fd = stream.fileno()
            info = os.fstat(fd)
            if (
                (info.st_dev, info.st_ino) != (initial.st_dev, initial.st_ino)
                or not stat.S_ISREG(info.st_mode)
                or info.st_uid != 1000
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size <= 4096
            ):
                raise _deny()
            raw = stream.read(4097)
            value = json.loads(raw)
            if (
                len(raw) != info.st_size
                or type(value) is not dict
                or canonical_statement(value) != raw
                or set(value) != {'schema', 'binding', 'cohort_fingerprint', 'nonce', 'issued_at', 'expires_at'}
                or value['schema'] != 'kaori.native_fresh_custody.live_lease.v1'
                or value['binding'] != asdict(binding)
                or re.fullmatch(r'[a-f0-9]{64}', value['cohort_fingerprint']) is None
                or (fingerprint is not None and fingerprint != value['cohort_fingerprint'])
                or re.fullmatch(r'[a-f0-9]{32}', nonce) is None
                or value['nonce'] != nonce
            ):
                raise _deny()
            issued = datetime.fromisoformat(value['issued_at'])
            expires = datetime.fromisoformat(value['expires_at'])
            if (
                issued.utcoffset() != timedelta(0)
                or expires.utcoffset() != timedelta(0)
                or issued.isoformat() != value['issued_at']
                or expires.isoformat() != value['expires_at']
                or expires - issued != timedelta(seconds=LEASE_SECONDS)
                or not issued <= now < expires
            ):
                raise _deny()
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass  # Exclusive parent lock is currently held on this exact inode.
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                raise _deny()
            after = ports._require_mount(LEASE_TARGET, subpath, file=True)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
            ):
                raise _deny()
            return value['cohort_fingerprint']
    except Exception:
        raise _deny() from None


def _child_name(nonce):
    if re.fullmatch(r'[a-f0-9]{32}', nonce) is None:
        raise _deny()
    return 'kaori-fresh-native-custody-' + nonce


def job_command(value, *, checkout, phase, lease_nonce=None):
    """Canonical Docker command: fixed phase, exact verified image and narrow mounts."""
    if type(value) is not cohort.FreshCustodyCohort or not cohort._binding_valid(value.binding) or phase not in PHASES:
        raise _deny()
    if (phase == 'provision') != (lease_nonce is not None):
        raise _deny()
    binding = value.binding
    args = _job(binding.project, checkout, network=binding.project + '_default' if phase == 'provision' else 'none')
    if phase in ('create', 'write'):
        args[args.index('--user') + 1] = '0:0'
        args.extend(['--cap-add', 'DAC_OVERRIDE'])
    if phase not in ('read', 'inspect'):
        args.append('--interactive')
    mounts = [
        *(_mount(binding.project, name, str(STATE / name)) for name in (*RECEIPTS, 'native-preinit')),
        *ports.fresh_intake_mounts(binding),
        delivery.installed_owner_pin_mount(binding),
    ]
    if phase == 'create':
        mounts.append(delivery.fresh_approval_parent_mount(binding))
    elif phase == 'write':
        mounts.append(delivery.fresh_approval_writer_mount(value))
    elif phase != 'inspect':
        mounts.append(ports.fresh_approval_mount(value))
    if phase == 'provision':
        mounts.extend(
            [
                ports.fresh_provision_claim_mount(value),
                _mount(binding.project, 'public-ca.crt', CA),
                _mount(binding.project, NATIVE_LEASE, str(LEASE_TARGET)),
            ]
        )
        args.extend(['--name', _child_name(lease_nonce), '--label', LEASE_LABEL + '=' + lease_nonce])
        args.extend(
            [
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + binding.project,
                '-e',
                'KAORI_LOCAL_FRESH_CUSTODY_PROVISION=1',
                '-e',
                OpenBaoClient.allowed_origins_env + '=https://secret-store:8200',
                '-e',
                OpenBaoClient.ca_bundle_env + '=' + CA,
            ]
        )
    for mount in mounts:
        args.extend(['--mount', mount])
    return [
        *args,
        binding.image,
        '-B',
        '-m',
        'scripts.devcontainer.fresh_native_custody_job',
        phase,
        binding.project,
        binding.cluster,
        binding.source,
        binding.image,
        *([lease_nonce] if lease_nonce is not None else []),
    ]


def pending_wire(value, pending):
    if (
        type(pending) is not cohort.PendingFreshCustody
        or pending.binding != value.binding
        or pending.cohort_fingerprint != value.fingerprint
    ):
        raise _deny()
    pins = cohort._qualified_pins(value, pending.pins)
    return canonical_statement(
        {
            'schema': 'kaori.native_fresh_custody.pending.v1',
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'pins': [[list(row) for row in group] for group in pins],
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
    )


def read_pending(value, wire):
    try:
        if type(wire) is not bytes or not 0 < len(wire) <= OUTPUT_LIMIT:
            raise _deny()
        data = json.loads(wire)
        if type(data) is not dict or canonical_statement(data) != wire:
            raise _deny()
        pending = cohort.PendingFreshCustody(
            value.binding,
            data['cohort_fingerprint'],
            tuple(tuple(tuple(row) for row in group) for group in data['pins']),
        )
        if pending_wire(value, pending) != wire:
            raise _deny()
        return pending
    except Exception:
        raise _deny() from None


def _require_host_current(value):
    binding = value.binding
    observed, checkout = host._read_fresh_binding(binding.project, binding.cluster)
    state = host._state(binding.project)
    if (
        observed != binding
        or _read_private(state / records.PREPARATION_CLAIM, 4096) != records.preparation_record(asdict(binding))
        or tuple(_read_private(state / relative / 'intake.json', 16384) for relative in records.GROUPS)
        != value.raw_intakes
        or cohort._parse(binding, value.raw_intakes, datetime.now(UTC)).fingerprint != value.fingerprint
    ):
        raise _deny()
    return checkout


def _docker_owned_child(name, nonce):
    def capture(args):
        result = subprocess.run(['docker', *args], capture_output=True, check=False, timeout=15)
        if result.returncode or len(result.stdout) > 1024:
            raise _deny()
        return result.stdout.decode('ascii').strip()

    lookup = ['ps', '-a', '--no-trunc', '--filter', 'name=^/' + name + '$', '--format', '{{.ID}}']
    rows = capture(lookup).splitlines()
    if not rows:
        return None
    if len(rows) != 1 or re.fullmatch(r'[a-f0-9]{64}', rows[0]) is None:
        raise _deny()
    cid = rows[0]
    inspected = subprocess.run(
        ['docker', 'inspect', '--type', 'container', '--format',
         '{{.Id}}|{{.Name}}|{{index .Config.Labels "' + LEASE_LABEL + '"}}|{{.State.Running}}', cid],
        capture_output=True, check=False, timeout=15,
    )
    if inspected.returncode:
        # An auto-removed child can disappear between listing and inspect.
        # Never trust the inspect error itself: independently confirm exact
        # name absence. Any present/replaced identity or lookup error refuses.
        if not capture(lookup).splitlines():
            return None
        raise _deny()
    if len(inspected.stdout) > 1024:
        raise _deny()
    found = inspected.stdout.decode('ascii').strip()
    fields = found.split('|')
    if len(fields) != 4 or fields[:3] != [cid, '/' + name, nonce] or fields[3] not in ('true', 'false'):
        raise _deny()
    return cid, fields[3] == 'true'


def _ensure_child_ceased(name, nonce):
    """Verify exact daemon-owned child absence/stopped state; stop only matching nonce."""
    child = _docker_owned_child(name, nonce)
    if child is None or not child[1]:
        return False
    subprocess.run(
        ['docker', 'stop', '--time', '5', child[0]],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=20,
    )
    after = _docker_owned_child(name, nonce)
    if after is not None and (after[0] != child[0] or after[1]):
        raise _deny()
    return True


def _invoke(value, checkout, phase, data):
    fd = None
    nonce = None
    stopped = False
    try:
        if phase == 'provision':
            nonce = secrets.token_hex(16)
            lease = host._state(value.binding.project) / NATIVE_LEASE
            wire = lease_wire(value, nonce, datetime.now(UTC))
            host._create_once(lease, wire)
            fd = os.open(lease, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.read(fd, 4097) != wire:
                raise _deny()
        try:
            result = subprocess.run(
                ['docker', *job_command(value, checkout=checkout, phase=phase, lease_nonce=nonce)],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=120 if phase == 'provision' else 30,
            )
        finally:
            if nonce is not None:
                # Docker CLI exit/timeout is not proof of container exit.
                # Keep lease and enclosing lifecycle locks until verified
                # cessation. If daemon readback fails, dropping this exact
                # lease prevents subsequent native writes and the durable
                # attempt/claim forbids a retry.
                stopped = _ensure_child_ceased(_child_name(nonce), nonce)
        if stopped or result.returncode or not 0 < len(result.stdout) <= OUTPUT_LIMIT:
            raise _deny()
        return result.stdout
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def _root_wire(root):
    if type(root) is not str or not 1 <= len(root) <= ROOT_LIMIT or not all(33 <= ord(c) <= 126 for c in root):
        raise _deny()
    return (root + chr(10)).encode('ascii')


def launch_approved_cohort(value, signed_receipt, bootstrap_root):
    """Protected operator parent. Caller holds both existing lifecycle locks.

    The caller obtained the signed exact approval from the independently
    admitted host owner. Do not call this with a UI flag or ambient root.
    Every child independently verifies its RO binding and pin; reservation
    consumes the signed cohort after separate readback. No automatic retry.
    """
    try:
        if (
            type(value) is not cohort.FreshCustodyCohort
            or type(signed_receipt) is not bytes
            or not 0 < len(signed_receipt) <= ports.APPROVAL_LIMIT
        ):
            raise _deny()
        private = _root_wire(bootstrap_root)
        checkout = _require_host_current(value)
        expected = (value.fingerprint + chr(10)).encode('ascii')

        def invoke(phase, data):
            if _require_host_current(value) != checkout:
                raise _deny()
            raw = _invoke(value, checkout, phase, data)
            if _require_host_current(value) != checkout:
                raise _deny()
            return raw

        for phase in ('create', 'write'):
            if invoke(phase, signed_receipt) != expected:
                raise _deny()

        def read_approval():
            if invoke('read', b'') != expected:
                raise _deny()
            return value.fingerprint

        host.reserve_fresh_native_provision(value, ports=host.FreshHostApprovalPorts(read_approval))
        return read_pending(value, invoke('provision', private))
    except Exception:
        raise _deny() from None


def _bounded_input(limit):
    raw = sys.stdin.buffer.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise _deny()
    return raw


def _native_transport():
    return KV2HTTPTransport(
        endpoint=bootstrap.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )


def inspection_wire(value, raw_intakes, pin):
    """A bounded native readback, independently derived; never an approval."""
    if (
        type(value) is not cohort.FreshCustodyCohort
        or not cohort._binding_valid(value.binding)
        or type(raw_intakes) is not tuple
        or len(raw_intakes) != 3
        or type(pin) is not bytes
        or len(pin) != 32
    ):
        raise _deny()
    digests = [sha256(raw).hexdigest() for raw in raw_intakes]
    if digests != [row.intake_sha256 for row in value.intakes]:
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.native_fresh_custody.independent_inspection.v1',
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'intake_sha256': digests,
            'owner_pin_sha256': sha256(pin).hexdigest(),
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
    )


def main():
    try:
        if (
            len(sys.argv) not in (6, 7)
            or sys.argv[1] not in PHASES
            or sys.stdin.isatty()
            or any(os.getenv(k) for k in FORBIDDEN_ENV)
        ):
            raise _deny()
        phase = sys.argv[1]
        if (phase == 'provision') != (len(sys.argv) == 7):
            raise _deny()
        binding = cohort.FreshCustodyBinding(*sys.argv[2:6])
        nonce = sys.argv[6] if phase == 'provision' else None
        active_fingerprint = None
        if os.geteuid() != (0 if phase in ('create', 'write') else 1000):
            raise _deny()

        def clock():
            return datetime.now(UTC)

        def read_binding():
            bound = read_bound_state(binding)
            if phase == 'provision':
                read_live_lease(binding, nonce, active_fingerprint, clock())
            return bound

        read_binding()
        if phase in ('create', 'write'):
            action = delivery.prepare_approval_generation if phase == 'create' else delivery.publish_owner_approval
            result = action(binding, _bounded_input(ports.APPROVAL_LIMIT), read_binding=read_binding, clock=clock)
            print(result)
            return
        if phase == 'inspect':
            if sys.stdin.buffer.read(1):
                raise _deny()
            raw = delivery._read_intakes(binding)
            value = cohort.prepare_fresh_custody_cohort(
                binding=binding,
                ports=cohort.FreshCustodyReadPorts(
                    read_binding, lambda: delivery._read_intakes(binding), clock, lambda: None
                ),
            )
            key = delivery.read_installed_owner_pin(binding)
            wire = inspection_wire(value, raw, key)
            if (
                read_binding() != binding
                or delivery._read_intakes(binding) != raw
                or delivery.read_installed_owner_pin(binding) != key
                or clock() >= min(row.expires_at for row in value.intakes)
            ):
                raise _deny()
            sys.stdout.buffer.write(wire)
            return
        if phase == 'read':
            if sys.stdin.buffer.read(1):
                raise _deny()
            print(delivery.read_delivered_approval(binding, read_binding=read_binding, clock=clock))
            return
        if (
            os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != binding.project
            or os.getenv('KAORI_LOCAL_FRESH_CUSTODY_PROVISION') != '1'
            or os.getenv(OpenBaoClient.allowed_origins_env) != 'https://secret-store:8200'
            or os.getenv(OpenBaoClient.ca_bundle_env) != CA
        ):
            raise _deny()
        value = cohort.prepare_fresh_custody_cohort(
            binding=binding,
            ports=cohort.FreshCustodyReadPorts(
                read_binding, lambda: delivery._read_intakes(binding), clock, lambda: None
            ),
        )
        active_fingerprint = value.fingerprint
        if delivery.read_delivered_approval(
            binding, read_binding=read_binding, clock=clock
        ) != value.fingerprint or ports._read_provision_claim(value) != records.provision_claim(
            asdict(binding), value.fingerprint
        ):
            raise _deny()
        raw = _bounded_input(ROOT_LIMIT + 1)
        root = raw.decode('ascii').removesuffix(chr(10))
        if _root_wire(root) != raw:
            raise _deny()
        pending = ports.provision_fresh_managed_custody_from_owner(
            binding=binding,
            transport=_native_transport(),
            root=root,
            read_binding=read_binding,
            read_owner_key=lambda: delivery.read_installed_owner_pin(binding),
            clock=clock,
        )
        sys.stdout.buffer.write(pending_wire(value, pending))
    except Exception:
        raise SystemExit('ABORT: fresh native installer job refused; preserve target without retry') from None


if __name__ == '__main__':
    main()
