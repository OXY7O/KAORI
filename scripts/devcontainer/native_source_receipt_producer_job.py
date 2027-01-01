"""Fixed networkless source-identity producer and protected installer read pipe.

A live registered catalog identifies the native signer. The independently
installed source owner supplies exact asset bindings, not browser data.
The child has no credentials, socket or write mount; it can request one narrow
source-identity signature from the protected parent.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import managed_native_source_signing as signing
from scripts.devcontainer import native_provider_source_signer_job as signer_job
from scripts.devcontainer.combined_native_setup_host_job import _Frames
from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, _stop
from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_worker_custody_setup import _job

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 65536


def _deny():
    return ValueError('Protected native source receipt producer refused; preserve selection')


def qualify_producer_read(frame, purpose, assets):
    if type(frame) is not dict or set(frame) != {'op', 'argument'} or purpose not in registration.PURPOSES:
        raise _deny()
    op, arg = frame['op'], frame['argument']
    if (
        op in ('scope', 'owner', 'catalog', 'catalog_fingerprint')
        and arg is None
        or op == 'pin'
        and arg == 'provider:' + purpose
        or op == 'binding'
        and arg in (('reference',) if purpose == 'independent_clock_reference' else assets)
        or op == 'network-authority'
        and purpose == 'network_path_policy'
        and arg is None
        or op == 'sign'
        and type(arg) is str
        and re.fullmatch(r'(?:[a-f0-9]{2}){1,4096}', arg)
    ):
        return op, arg
    raise _deny()



def guarded_producer_reply(row, purpose, assets, packet, *, current, read_pin, read_binding, read_network_authority, sign):
    """Return one bounded reply, current immediately before transmission.

    Scope, owner and catalog values are immutable packet fields. They need
    one currentness check after local lookup, not identical checks around
    an operation with no external effects. Every native read or signing
    operation retains gates before and after the external call.
    """
    op, arg = qualify_producer_read(row, purpose, assets)
    if op in ('scope', 'owner', 'catalog', 'catalog_fingerprint'):
        value = packet[op]
    else:
        current()
        if op == 'pin':
            value = read_pin(arg)
        elif op == 'binding':
            value = read_binding(purpose, arg)
        elif op == 'network-authority':
            value = read_network_authority()
        else:
            value = sign(arg)
    current()
    return value


def _assets(value):
    if (
        type(value) not in (tuple, list)
        or len(value) != 3
        or any(type(a) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,96}', a) is None for a in value)
        or len(set(value)) != 3
    ):
        raise _deny()
    return tuple(value)


def _receive():
    raw = sys.stdin.buffer.readline(LIMIT + 1)
    if not 0 < len(raw) <= LIMIT or not raw.endswith(b'\n'):
        raise _deny()
    value = json.loads(raw)
    if canonical(value) + b'\n' != raw:
        raise _deny()
    return value


def _send(value):
    raw = canonical(value) + b'\n'
    if len(raw) > LIMIT:
        raise _deny()
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def main():
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
    from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
    from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope

    if os.geteuid() != 1000 or sys.stdin.isatty() or sys.stdout.isatty():
        raise _deny()
    p = _receive()
    if type(p) is not dict or set(p) != {
        'scope',
        'owner',
        'catalog',
        'catalog_fingerprint',
        'purpose',
        'assets',
        'issued_at',
        'expires_at',
        'excluded_keys',
    }:
        raise _deny()
    scope = NativeWitnessScope(**p['scope'])
    purpose = p['purpose']
    assets = _assets(p['assets'])
    owner = bytes.fromhex(p['owner'])
    excluded = tuple(bytes.fromhex(k) for k in p['excluded_keys'])

    def clock():
        return datetime.now(UTC)

    def rpc(op, arg=None):
        frame = {'op': op, 'argument': arg}
        qualify_producer_read(frame, purpose, assets)
        _send(frame)
        value = _receive()
        if type(value) is not dict or set(value) != {'value'}:
            raise _deny()
        return value['value']

    def read_scope():
        if rpc('scope') != p['scope']:
            raise _deny()
        return scope

    def read_owner():
        if rpc('owner') != p['owner']:
            raise _deny()
        return owner

    def read_catalog():
        if rpc('catalog') != p['catalog']:
            raise _deny()
        return bytes.fromhex(p['catalog'])

    expectation = identity.bind_native_source_expectation_catalog(
        scope=scope,
        read_scope=read_scope,
        read_owner_key=read_owner,
        read_catalog=read_catalog,
        read_expected_fingerprint=lambda: rpc('catalog_fingerprint'),
        clock=clock,
        excluded_keys=excluded,
    )

    def read_pin(role):
        value = rpc('pin', role)
        return NativePublicPin(bytes.fromhex(value['public_key']), value['authority_ref'])

    def read_network():
        value = rpc('network-authority')
        return NetworkPolicyAuthority(
            bytes.fromhex(value['public_key']), value['authority_ref'], value['source_fingerprint']
        )

    wire = identity.issue_native_source_identity(
        scope=scope,
        purpose=purpose,
        assets=assets,
        read_binding=lambda asset: LocalSourceBinding(**rpc('binding', asset)),
        sign=lambda statement: bytes.fromhex(rpc('sign', statement.hex())),
        issued_at=_time(p['issued_at']),
        expires_at=_time(p['expires_at']),
        read_scope=read_scope,
        read_expectation=expectation,
        read_native_pin=read_pin,
        clock=clock,
        excluded_keys=(owner, *excluded),
        read_network_authority=read_network if purpose == 'network_path_policy' else None,
    )
    _send({'wire': wire.hex()})


def invoke_registered_source_receipt_producer(
    host,
    selected,
    purpose,
    *,
    readers,
    read_assets,
    read_binding,
    read_network_authority,
    read_excluded_keys,
    clock,
):
    """Invoke one existing purpose. No source selection or signing input from the UI."""
    process = None
    try:
        if (
            type(selected) is not registration.RegisteredNativeOwner
            or selected.wire is None
            or type(readers) is not registration.NativeProviderMetadataReaders
            or readers.host is not host
            or readers.selected != selected
            or purpose not in registration.PURPOSES
            or selected.catalog['sources'][purpose]['state'] != 'registered'
            or not all(callable(p) for p in (read_assets, read_binding, read_excluded_keys, clock))
            or (purpose == 'network_path_policy' and not callable(read_network_authority))
        ):
            raise _deny()
        scope = selected.request['scope']
        assets = _assets(read_assets())
        excluded = read_excluded_keys()
        if (
            type(excluded) is not tuple
            or any(type(k) is not bytes or len(k) != 32 for k in excluded)
            or host.pin in excluded
        ):
            raise _deny()
        issued = clock()
        expires = min(issued + timedelta(minutes=10), _time(selected.request['expires_at']))
        packet = dict(
            scope=scope,
            owner=host.pin.hex(),
            catalog=selected.request['catalog_wire'],
            catalog_fingerprint=selected.request['catalog_fingerprint'],
            purpose=purpose,
            assets=list(assets),
            issued_at=issued.isoformat(),
            expires_at=expires.isoformat(),
            excluded_keys=[k.hex() for k in excluded],
        )
        frozen = canonical(packet)

        def current():
            host.runtime()
            readers.current()
            if (
                canonical(packet) != frozen
                or _assets(read_assets()) != assets
                or read_excluded_keys() != excluded
                or host.pin.hex() != packet['owner']
                or not issued <= clock() < expires
            ):
                raise _deny()
            readers.current()

        signer_job.qualify_mounted_source(scope['source'])
        current()
        nonce = secrets.token_hex(16)
        name = 'kaori-native-source-producer-' + nonce
        args = _job(scope['project'], str(ROOT), network='none')
        args.extend(
            [
                '--name',
                name,
                '--label',
                LABEL + '=' + nonce,
                '--interactive',
                host.permit.job_image,
                '-B',
                '-m',
                'scripts.devcontainer.native_source_receipt_producer_job',
            ]
        )
        process = subprocess.Popen(
            ['docker', '--context', host.context, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        frames = _Frames(process, time.monotonic() + min(180, (expires - clock()).total_seconds()))
        frames.send(packet)
        signed = None
        for _ in range(256):
            row = frames.receive()
            if type(row) is dict and set(row) == {'wire'}:
                current()
                wire = bytes.fromhex(row['wire'])
                if signed is None or len(wire) > 4096:
                    raise _deny()
                envelope = json.loads(wire)
                if (
                    canonical(envelope) != wire
                    or canonical(envelope['payload']) != signed[0]
                    or bytes.fromhex(envelope['signature']) != signed[1]
                ):
                    raise _deny()
                registration.source_receipt_approval(selected, purpose, wire, now=clock())
                process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                current()
                signer_job.qualify_mounted_source(scope['source'])
                return wire
            def sign_statement(arg):
                nonlocal signed
                if signed is not None:
                    raise _deny()
                statement = bytes.fromhex(arg)
                payload = json.loads(statement)
                if payload['issued_at'] != packet['issued_at'] or payload['expires_at'] != packet['expires_at']:
                    raise _deny()
                current()
                signature = signing.sign_registered_source_receipt(
                    host, selected, purpose, statement, readers=readers, clock=clock
                )
                signed = (statement, signature)
                return signature.hex()

            value = guarded_producer_reply(
                row, purpose, assets, packet, current=current,
                read_pin=readers.read_pin, read_binding=read_binding,
                read_network_authority=read_network_authority, sign=sign_statement,
            )
            frames.send({'value': value})
        raise _deny()
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                _stop(process, context=host.context, name=name, nonce=nonce, image=host.permit.job_image)
            finally:
                signer_job.require_signer_child_absent(
                    docker_context=host.context, name=name, nonce=nonce, image=host.permit.job_image
                )
            if not process.stdin.closed:
                process.stdin.close()
            process.stdout.close()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('ABORT: protected native source producer refused') from None
