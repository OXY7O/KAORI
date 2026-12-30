"""Isolated producer with no private signing identity or database credentials.

The trusted host controller owns the exclusive private pipe, re-reads the
committed workspace and reserved attempt on each nonce-bound request, and
launches the two role-specific JWT jobs. Only public canonical payload exits.
"""

from __future__ import annotations

import base64
import os
import secrets
import sys
from datetime import UTC, datetime

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage, mark_stage
from scripts.devcontainer.managed_ssh_evidence_job_packet import verify_packet
from scripts.devcontainer.managed_ssh_evidence_producer import _prepare_managed_proof
from scripts.devcontainer.managed_ssh_evidence_protocol import (
    REQUEST,
    RESPONSE,
    RESULT,
    START,
    _token,
    decode,
    frame,
    public_payload,
    write,
)


def _deny():
    return ValueError('Managed SSH evidence isolated producer is unavailable or unqualified.')


def producer_job(reader, writer) -> None:
    try:
        mark_stage('packet-frame')
        initial = frame(reader)
        if initial is None or set(initial) != {'schema', 'attempt_ref', 'packet'} or initial['schema'] != START:
            raise _deny()
        packet = verify_packet(decode(initial['packet'], 65536), now=datetime.now(UTC))
        mark_stage('packet-binding')
        ref = packet.attempt.evidence_ref
        if initial['attempt_ref'] != ref:
            raise _deny()
        seq = 0
        purposes = []

        def ask(operation, **extra):
            nonlocal seq
            seq += 1
            if seq >= 128:
                raise _deny()
            challenge = secrets.token_hex(16)
            request = {
                'schema': REQUEST,
                'attempt_ref': ref,
                'sequence': seq,
                'challenge': challenge,
                'operation': operation,
                **extra,
            }
            write(writer, request)
            response = frame(reader)
            expected = {**request, 'schema': RESPONSE}
            if operation == 'current':
                if response != expected:
                    raise _deny()
                return True
            if (
                response is None
                or set(response) != set(expected) | {'parent'}
                or any(response.get(k) != v for k, v in expected.items())
                or not _token(response.get('parent'))
            ):
                raise _deny()
            return response['parent']

        def current_selection():
            mark_stage('workspace-current')
            if ask('current') is not True:
                raise _deny()
            return packet.selection

        def login(role):
            purpose = role.purpose
            if len(purposes) >= 2 or purpose != ('sign', 'inspect')[len(purposes)]:
                raise _deny()
            purposes.append(purpose)
            mark_stage('role-parent')
            return ask('login', purpose=purpose)

        mark_stage('transport')
        transport = KV2HTTPTransport(
            endpoint=native.ENDPOINT,
            policy=KV2TransportPolicy(
                provider_label=OpenBaoClient.provider_label,
                allowed_origins_env=OpenBaoClient.allowed_origins_env,
                ca_bundle_env=OpenBaoClient.ca_bundle_env,
            ),
        )
        payload = _prepare_managed_proof(
            original=packet.selection,
            raw_attempt=packet.raw_attempt,
            raw_install=packet.raw_install,
            pin=packet.pin,
            project=packet.project,
            connection_id=packet.connection_id,
            source=packet.source,
            image=packet.image,
            identity_pins=packet.identity_pins,
            nonce=packet.nonce,
            qualify=current_selection,
            reservation_current=lambda evidence_ref: evidence_ref == ref,
            transport=transport,
            login=login,
            isolated_currentness=True,
        )
        mark_stage('result-frame')
        if purposes != ['sign', 'inspect'] or ask('current') is not True:
            raise _deny()
        write(
            writer,
            {
                'schema': RESULT,
                'attempt_ref': ref,
                'sequence': seq + 1,
                'payload': base64.b64encode(public_payload(payload)).decode('ascii'),
            },
        )
    except Exception:
        raise _deny() from None


def main() -> int:
    try:
        if (
            len(sys.argv) != 1
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_MANAGED_SSH_PRODUCER_JOB') != '1'
            or os.geteuid() != 1000
            or os.getpid() != 1
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
            write(sys.stdout.buffer, {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': 'producer'})
        with FailureStage('producer') as diagnostic:
            try:
                producer_job(sys.stdin.buffer, sys.stdout.buffer)
            except Exception:
                if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
                    diagnostic.emit(sys.stdout.buffer)
                raise
        return 0
    except Exception:
        print('MANAGED_SSH_PRODUCER_JOB=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
