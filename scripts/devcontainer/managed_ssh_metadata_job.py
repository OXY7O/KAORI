"""Dedicated metadata custody and collector jobs; no web/API token interface."""

import os
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    _protected_runtime_key,
)
from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_evidence_protocol import decode, frame, write
from scripts.devcontainer.managed_ssh_metadata_commands import KEY, TARGET
from scripts.devcontainer.managed_ssh_metadata_custody import prepare_metadata_custody, prepare_metadata_root
from scripts.devcontainer.managed_ssh_metadata_exchange import RESULT, START, child_exchange
from scripts.devcontainer.managed_ssh_metadata_lease import with_metadata_child
from scripts.devcontainer.managed_ssh_metadata_packet import qualify_metadata_packet
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, verify_metadata_permit

PROJECT_ROOT = Path(TARGET)


def _deny():
    return ValueError('Managed SSH metadata job refused; preserve target.')


def _transport():
    return KV2HTTPTransport(
        endpoint=native.ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
    )


def prepare_job(message, *, now, allow_create=True):
    packet = qualify_metadata_packet(message, now=now)
    directory = PROJECT_ROOT / 'managed-ssh-metadata'
    if (
        not directory.is_dir()
        or directory.is_symlink()
        or bool(os.statvfs(directory).f_flag & os.ST_RDONLY) == allow_create
    ):
        raise _deny()
    public = prepare_metadata_custody(PROJECT_ROOT, packet.plan, allow_create=allow_create)
    return {
        'schema': 'kaori.local.managed_ssh_metadata.prepared.v1',
        'plan_ref': packet.plan.fingerprint,
        'public': public,
        'payload': metadata_payload(packet.issuer, packet.receipt, public['public_sha256'], now=now),
    }


def health_job(message):
    if (
        type(message) is not dict
        or set(message) != {'schema', 'public_sha256'}
        or message['schema'] != 'kaori.local.managed_ssh_metadata.health.v1'
        or not re.fullmatch(r'[a-f0-9]{64}', message['public_sha256'])
    ):
        raise _deny()
    pin = _public_pin(_protected_runtime_key(KEY).public_key())
    if pin != message['public_sha256']:
        raise _deny()
    return {'schema': 'kaori.local.managed_ssh_metadata.healthy.v1', 'public_sha256': pin}


def collect_job(request, reader, writer):
    try:
        if (
            type(request) is not dict
            or set(request) != {'schema', 'packet', 'permit', 'identity_pin', 'deadline'}
            or request['schema'] != START
        ):
            raise _deny()
        now = datetime.now(UTC)
        deadline = datetime.fromisoformat(request['deadline'])
        if (
            deadline.utcoffset() != timedelta(0)
            or deadline.isoformat() != request['deadline']
            or not 0 < (deadline - now).total_seconds() <= 150
        ):
            raise _deny()
        packet = qualify_metadata_packet(request['packet'], now=now)
        key = _protected_runtime_key(KEY)
        pin = _public_pin(key.public_key())
        if pin != request['identity_pin']:
            raise _deny()
        raw = decode(request['permit'], 16384)
        permit = verify_metadata_permit(raw, packet.pin, packet.issuer, packet.receipt, pin, now=now)
        if isinstance(reader, _DeadlineReader):
            reader.deadline = time.monotonic() + (deadline - now).total_seconds()
        if isinstance(writer, _DeadlineWriter):
            writer.deadline = time.monotonic() + (deadline - now).total_seconds()

        def current():
            current_time = datetime.now(UTC)
            return (
                current_time < deadline
                and qualify_metadata_packet(request['packet'], now=current_time) == packet
                and verify_metadata_permit(raw, packet.pin, packet.issuer, packet.receipt, pin, now=current_time)
                == permit
            )

        count = with_metadata_child(
            issuer=packet.issuer,
            receipt=packet.receipt,
            key=key,
            raw=raw,
            pin=packet.pin,
            transport=_transport(),
            authority_current=current,
            deadline=deadline,
            collect=lambda child, check: child_exchange(
                reader, writer, permit_ref=permit.evidence_ref, child=child, current=check
            ),
        )
        # The lease returns only after native parent/child retirement.
        write(writer, {'schema': RESULT, 'permit_ref': permit.evidence_ref, 'count': count, 'retired': True})
    except Exception:
        raise _deny() from None


def main():
    try:
        args = sys.argv[1:]
        if (
            args not in (['root'], ['prepare'], ['prepare-reuse'], ['health'], ['collect'])
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_MANAGED_SSH_METADATA_JOB') != '1'
            or os.geteuid() != 1000
            or os.getpid() != 1
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        reader = _DeadlineReader(sys.stdin.fileno(), time.monotonic() + 15)
        writer = _DeadlineWriter(sys.stdout.fileno(), time.monotonic() + 15)
        message = frame(reader)
        if args == ['collect']:
            collect_job(message, reader, writer)
            return 0
        if args == ['root']:
            if message != {'schema': 'kaori.local.managed_ssh_metadata.root.v1'}:
                raise _deny()
            prepare_metadata_root(PROJECT_ROOT)
            result = {'schema': 'kaori.local.managed_ssh_metadata.root_ready.v1'}
        elif args == ['health']:
            result = health_job(message)
        else:
            result = prepare_job(message, now=datetime.now(UTC), allow_create=args == ['prepare'])
        write(writer, result)
        return 0
    except Exception:
        print('MANAGED_SSH_METADATA_JOB=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
