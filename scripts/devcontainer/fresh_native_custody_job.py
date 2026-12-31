"""Fixed fresh installer child entrypoint and protected lifecycle launcher.

Not a public product command. Only the existing portable installer with both
lifecycle locks and a verified signed whole-cohort approval can use it.
Offline approval jobs receive public evidence; native provisioning alone
receives the existing fresh bootstrap root on bounded stdin. No final
handoff, registration, worker activation, or execution authority.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime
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
PHASES = ('create', 'write', 'read', 'provision')
OUTPUT_LIMIT = 4096
CA = '/run/kaori/operator-ca.crt'
ROOT_LIMIT = 4096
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


def job_command(value, *, checkout, phase):
    """Canonical Docker command: fixed phase, exact verified image and narrow mounts."""
    if type(value) is not cohort.FreshCustodyCohort or not cohort._binding_valid(value.binding) or phase not in PHASES:
        raise _deny()
    binding = value.binding
    args = _job(binding.project, checkout, network=binding.project + '_default' if phase == 'provision' else 'none')
    if phase in ('create', 'write'):
        args[args.index('--user') + 1] = '0:0'
        args.extend(['--cap-add', 'DAC_OVERRIDE'])
    if phase != 'read':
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
    else:
        mounts.append(ports.fresh_approval_mount(value))
    if phase == 'provision':
        mounts.extend([ports.fresh_provision_claim_mount(value), _mount(binding.project, 'public-ca.crt', CA)])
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


def _invoke(value, checkout, phase, data):
    result = subprocess.run(
        ['docker', *job_command(value, checkout=checkout, phase=phase)],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=120 if phase == 'provision' else 30,
    )
    if result.returncode or not 0 < len(result.stdout) <= OUTPUT_LIMIT:
        raise _deny()
    return result.stdout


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


def main():
    try:
        if (
            len(sys.argv) != 6
            or sys.argv[1] not in PHASES
            or sys.stdin.isatty()
            or any(os.getenv(k) for k in FORBIDDEN_ENV)
        ):
            raise _deny()
        phase = sys.argv[1]
        binding = cohort.FreshCustodyBinding(*sys.argv[2:])
        if os.geteuid() != (0 if phase in ('create', 'write') else 1000):
            raise _deny()

        def clock():
            return datetime.now(UTC)

        def read_binding():
            return read_bound_state(binding)

        read_binding()
        if phase in ('create', 'write'):
            action = delivery.prepare_approval_generation if phase == 'create' else delivery.publish_owner_approval
            result = action(binding, _bounded_input(ports.APPROVAL_LIMIT), read_binding=read_binding, clock=clock)
            print(result)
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
