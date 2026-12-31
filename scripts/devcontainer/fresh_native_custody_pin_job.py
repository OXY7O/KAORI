"""Single-purpose native pin readback after canonical bootstrap retirement.

Only the exact mounted public pending/retirement evidence and one scoped
workload key are readable. No root token, native signing or execution.
"""

from __future__ import annotations

import os
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_job as job
from scripts.devcontainer import fresh_native_custody_ports as ports
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer import fresh_native_custody_retirement as finish
from scripts.devcontainer.technical_custody_public import purposes


def _deny():
    return ValueError('Fresh native purpose readback unqualified')


def _read(binding, name, limit):
    return ports._read_protected_file(job.STATE / name, ports.private_subpath(binding.project, name), limit)


def read_record(binding):
    job.read_bound_state(binding)
    host_binding = public.Binding(**asdict(binding))
    raw = tuple(ports._read_protected_intake(binding, i) for i in range(3))
    pending = _read(binding, public.PENDING_FILE, public.LIMIT)
    value = public.read_pending_record(host_binding, raw, pending)
    if (
        _read(binding, records.PROVISION_CLAIM, 4096)
        != records.provision_claim(asdict(binding), value.cohort.fingerprint)
        or _read(binding, finish.MARKER, 128) != (binding.source + ' ' + binding.cluster + chr(10)).encode()
        or job.read_bound_state(binding) != binding
        or _read(binding, public.PENDING_FILE, public.LIMIT) != pending
    ):
        raise _deny()
    return value


def read_pin(binding, purpose):
    record = read_record(binding)
    indexes = [
        i for i, (runtime, technical) in enumerate(public.GROUP_FLAGS) if purpose in purposes(runtime, technical)
    ]
    if len(indexes) != 1:
        raise _deny()
    index = indexes[0]
    runtime, technical = public.GROUP_FLAGS[index]
    workload = record.cohort.intakes[index].workloads[purposes(runtime, technical).index(purpose)]
    pin = dict(record.pins[index])[purpose]
    target = Path(finish.PIN_DIR) / (purpose + '.pem')
    relative = records.GROUPS[index] + '/identities/' + purpose + '.pem'
    initial = ports._require_mount(target, ports.private_subpath(binding.project, relative), file=True)
    if initial.st_nlink != 1:
        raise _deny()
    transport, token = acquire_worker_custody_token(
        project=binding.project, purpose=purpose, cluster_id=binding.cluster, expected_public_sha256=workload
    )
    try:
        _require_current_cluster(transport, cluster_id=binding.cluster)
        _, _, mount, key = worker_custody_contract(binding.project, purpose)
        code, body = transport._request(f'/v1/{mount}/keys/{key}', token=token)
        bound = TransitIssuerBinding(
            'openbao',
            'https://secret-store:8200',
            binding.cluster,
            '',
            mount,
            key,
            1,
            sha256(bytes.fromhex(pin)).hexdigest(),
        )
        if code != 200 or qualify_transit_public_key(body.get('data'), bound) != bytes.fromhex(pin):
            raise _deny()
        _require_current_cluster(transport, cluster_id=binding.cluster)
        after = ports._require_mount(target, ports.private_subpath(binding.project, relative), file=True)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
            initial.st_dev,
            initial.st_ino,
            initial.st_size,
            initial.st_mtime_ns,
        ) or read_record(binding) != record:
            raise _deny()
        return pin
    finally:
        del token


def main():
    try:
        if (
            len(sys.argv) != 6
            or os.geteuid() != 1000
            or sys.stdin.isatty()
            or any(os.getenv(key) for key in job.FORBIDDEN_ENV)
        ):
            raise _deny()
        binding = cohort.FreshCustodyBinding(*sys.argv[1:5])
        purpose = sys.argv[5]
        if (
            os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != binding.project
            or os.getenv(OpenBaoClient.allowed_origins_env) != 'https://secret-store:8200'
            or os.getenv(OpenBaoClient.ca_bundle_env) != finish.CA
            or sys.stdin.buffer.read(1)
        ):
            raise _deny()
        print(read_pin(binding, purpose))
    except Exception:
        raise SystemExit('ABORT: native purpose readback refused; preserve target') from None


if __name__ == '__main__':
    main()
