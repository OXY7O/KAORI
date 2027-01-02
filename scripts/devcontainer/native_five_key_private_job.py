"""Fixed isolated native root-holder. Public frames and private input are separate."""

from __future__ import annotations

import json
import os
import re
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import native_five_key_daemon_exec_transport as daemon_input
from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_private_wire as wire
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_five_key_credential_sequence import FiveKeyCredentialSequence
from scripts.devcontainer.native_public_review_primitives import NativeWitnessScope
from scripts.devcontainer.portable_native_setup_display import _scope, _utc

LEASE = Path('/run/kaori/five-key-lease.json')
JOURNAL = Path('/run/kaori/five-key-journal')
INPUT = Path('/run/kaori/five-key-input')
PIN_DIR = Path('/run/kaori/issuer-authority')


def _deny():
    return ValueError('Protected private five-key native job refused; preserve attempt')


def credential_ready(request):
    if type(request) is not native.FiveKeyInputRequest:
        raise _deny()
    return dict(
        schema='kaori.automation.native_five_key_input_ready.v1',
        request_sha256=sha256(native._wire(request)).hexdigest(),
        ready=True,
        **{f: False for f in offer.FLAGS},
    )


def collect_private_recovery_inputs(
    *, folder, scope, offer_fingerprint, lifecycle_ref, owner_pin, read_owner, require_current, clock, receive=None
):
    from scripts import openbao_native_recovery as recovery

    sequence = FiveKeyCredentialSequence(scope, offer_fingerprint=offer_fingerprint, lifecycle_ref=lifecycle_ref)
    if type(owner_pin) is not bytes or len(owner_pin) != 32:
        raise _deny()
    shares = []
    password = None

    def current():
        if require_current() != lifecycle_ref:
            raise _deny()

    def verify_server(request, proof):
        current()
        result = native.verify_server_proof(proof, owner_pin, request, clock())
        current()
        return result

    try:
        while not sequence.complete_all:
            current()
            request = sequence.begin()
            ready = read_owner({'op': 'credential-request', 'argument': native._wire(request).hex()})
            if ready != credential_ready(request):
                raise _deny()
            current()
            value = (native.native_input(folder, request, verify_server=verify_server)
                     if receive is None else receive(request, verify_server=verify_server))
            try:
                current()
                if type(value) is not bytearray or not value or b'\n' in value or b'\r' in value or b'\0' in value:
                    raise _deny()
                text = value.decode('ascii')
                if request.kind == 'custodian-share':
                    share = recovery._decode_recovery_share(text)
                    if (
                        not recovery._MIN_RECOVERY_SHARE_BYTES <= len(share) <= recovery._MAX_RECOVERY_SHARE_BYTES
                        or share in shares
                    ):
                        raise _deny()
                    shares.append(share)
                elif request.kind == 'recovery-proof-password':
                    if re.fullmatch(r'[!-~]{32,64}', text) is None:
                        raise _deny()
                    password = text
                else:
                    raise _deny()
                del text
                sequence.complete(request)
            finally:
                value[:] = b'\0' * len(value)
            current()
        if len(shares) != 3 or password is None:
            raise _deny()
        return tuple(shares), password
    except BaseException:
        shares.clear()
        password = None
        raise _deny() from None


def _lease_wire():
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    raw = _read_private(LEASE, 16384)
    row = json.loads(raw)
    if (
        type(row) is not dict
        or canonical(row) != raw
        or set(row)
        != {
            'schema',
            'project',
            'scope',
            'offer_fingerprint',
            'lifecycle_ref',
            'owner_pin',
            'permit_ref',
            'expires_at',
            'packet_fingerprint',
            *offer.FLAGS,
        }
        or row['schema'] != 'kaori.automation.native_five_key_stock_lease.v1'
    ):
        raise _deny()
    _scope(row['scope'])
    if (
        row['project'] != row['scope']['project']
        or not all(
            offer._hex(row[k])
            for k in ('offer_fingerprint', 'lifecycle_ref', 'owner_pin', 'permit_ref', 'packet_fingerprint')
        )
        or any(row[f] is not False for f in offer.FLAGS)
    ):
        raise _deny()
    return raw, row


def main():
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.security.authority_files import read_authority_file
    from scripts.devcontainer import managed_issuer_host_controller as issuer
    from scripts.devcontainer.native_five_key_dispatch_native import NativeFiveKeyPublicClient, run_private_recovery

    try:
        if (
            os.geteuid() != 1000
            or sys.stdin.isatty()
            or sys.stdout.isatty()
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_SERVER_NATIVE_TARGET')
            or os.getenv('KAORI_NATIVE_FIVE_KEY_PRIVATE_JOB') != '1'
            or os.getenv('INTEGRATION_OPENBAO_ALLOWED_ORIGINS') != 'https://secret-store:8200'
            or os.getenv('INTEGRATION_OPENBAO_CA_BUNDLE') != '/run/kaori/operator-ca.crt'
            or any(os.getenv(k) for k in ('BAO_TOKEN', 'VAULT_TOKEN', 'DATABASE_URL', 'ADMIN_PASSWORD'))
            or Path('/var/run/docker.sock').exists()
        ):
            raise _deny()
        mode = os.getenv('KAORI_NATIVE_FIVE_KEY_INPUT_TRANSPORT')
        if mode not in ('unix-peer', 'daemon-exec'):
            raise _deny()
        lease_raw, lease = _lease_wire()
        if os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != lease['project']:
            raise _deny()
        pin = bytes.fromhex(read_authority_file(PIN_DIR, 'root.pub', max_bytes=65).decode('ascii').strip())
        if pin.hex() != lease['owner_pin']:
            raise _deny()
        fd = issuer._directory_fd(JOURNAL)
        try:
            if issuer._pin(fd) != pin:
                raise _deny()
        finally:
            os.close(fd)

        def clock():
            return datetime.now(UTC)

        def current():
            if _lease_wire() != (lease_raw, lease) or not clock() < _utc(lease['expires_at']):
                raise _deny()
            return lease['lifecycle_ref']

        initial = wire.read_frame(sys.stdin.buffer)
        if set(initial) != {'packet'}:
            raise _deny()
        packet = protocol._decode_hex(initial['packet'], limit=protocol.LIMIT)
        if sha256(packet).hexdigest() != lease['packet_fingerprint']:
            raise _deny()
        scope = NativeWitnessScope(**lease['scope'])
        channel = wire.NativeRootPublicWire(sys.stdin.buffer, sys.stdout.buffer)
        client = NativeFiveKeyPublicClient(
            packet=packet,
            scope=scope,
            owner_pin=pin,
            offer_fingerprint=lease['offer_fingerprint'],
            lifecycle_ref=lease['lifecycle_ref'],
            read_owner=channel,
            read_lifecycle_ref=current,
            clock=clock,
        )
        channel.bind_native_read(client.read_native_authority_frame)
        client.bind_private_lifecycle().current()
        with daemon_input.receiver(current) if mode == 'daemon-exec' else nullcontext() as receive:
            shares, password = collect_private_recovery_inputs(
                folder=INPUT,
                scope=lease['scope'],
                offer_fingerprint=lease['offer_fingerprint'],
                lifecycle_ref=lease['lifecycle_ref'],
                owner_pin=pin,
                read_owner=channel,
                require_current=current,
                clock=clock,
                receive=receive,
            )
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )
        try:
            receipt = run_private_recovery(
                client=client, directory=JOURNAL, transport=transport, password=password, prepared_shares=shares
            )
        finally:
            del shares, password
        current()
        decoded = protocol.qualify_dispatch_packet(
            packet,
            scope=scope,
            owner_pin=pin,
            offer_fingerprint=lease['offer_fingerprint'],
            lifecycle_ref=lease['lifecycle_ref'],
            now=clock(),
        )
        wire.write_frame(sys.stdout.buffer, {'result': wire.qualify_retired_result(receipt, decoded, now=clock())})
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: protected native five-key job refused; preserve attempt') from None


if __name__ == '__main__':
    main()
