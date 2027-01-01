"""Fixed public wire for the private five-key recovery child and its stock coordinator.

The wire cannot carry recovery shares, passwords, root tokens, arbitrary native
requests or host commands. The private native input transport is separate.
"""

from __future__ import annotations

import json
from hashlib import sha256

from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_provider_key_plan as provider
from scripts.devcontainer import native_vmware_authority_key as authority
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_public_review_primitives import source_manifest_fingerprint

MAX_FRAME = 196608


def _deny():
    return ValueError('Protected five-key private wire refused; preserve native attempt')


def read_frame(stream):
    raw = stream.readline(MAX_FRAME + 1)
    if not raw.endswith(b'\n') or len(raw) > MAX_FRAME:
        raise _deny()
    value = json.loads(raw)
    if type(value) is not dict or canonical(value) + b'\n' != raw:
        raise _deny()
    return value


def write_frame(stream, value):
    if type(value) is not dict:
        raise _deny()
    raw = canonical(value) + b'\n'
    if len(raw) > MAX_FRAME:
        raise _deny()
    stream.write(raw)
    stream.flush()


def qualify_public_frame(frame):
    if type(frame) is not dict or set(frame) != {'op', 'argument'}:
        raise _deny()
    op, arg = frame['op'], frame['argument']
    if op in ('review', 'lifecycle-proof'):
        if not offer._hex(arg):
            raise _deny()
    elif op in ('intent', 'batch-approval'):
        if arg is not None:
            raise _deny()
    elif op == 'credential-request':
        from scripts.devcontainer import fresh_installer_native_input as native

        raw = protocol._decode_hex(arg, limit=native.MAX_REQUEST)
        if type(native._read_request(raw)) is not native.FiveKeyInputRequest:
            raise _deny()
    elif op == 'sign-phase':
        if type(arg) is not dict or set(arg) != {'phase', 'payload'} or arg['phase'] not in ('authority', 'provider'):
            raise _deny()
        raw = protocol._decode_hex(arg['payload'], limit=4096)
        data = json.loads(raw)
        if type(data) is not dict or canonical(data) != raw:
            raise _deny()
    else:
        raise _deny()
    return frame


class NativeRootPublicWire:
    """Bounded public requests and one fixed nested read on the private child pipe."""

    def __init__(self, incoming, outgoing):
        self._incoming, self._outgoing = incoming, outgoing
        self._native_read = None

    def bind_native_read(self, read):
        if self._native_read is not None or not callable(read):
            raise _deny()
        self._native_read = read

    def __call__(self, frame):
        qualify_public_frame(frame)
        write_frame(self._outgoing, {'frame': frame})
        for _ in range(24):
            row = read_frame(self._incoming)
            if set(row) == {'value'}:
                return row['value']
            if set(row) != {'native-read'} or self._native_read is None:
                raise _deny()
            request = row['native-read']
            if (
                type(request) is not dict
                or set(request) != {'op', 'lifecycle_ref'}
                or request['op'] != 'network-authority'
                or not offer._hex(request['lifecycle_ref'])
            ):
                raise _deny()
            result = self._native_read(request)
            if result is not None:
                qualify_authority_row(result)
            write_frame(self._outgoing, {'native-value': result})
        raise _deny()


def qualify_authority_row(row):
    if type(row) is not dict or set(row) != {'public_key', 'authority_ref', 'source_fingerprint'}:
        raise _deny()
    pin = protocol._decode_hex(row['public_key'], limit=32)
    native = NetworkPolicyAuthority(pin, row['authority_ref'], row['source_fingerprint'])
    if native.public_payload() != row:
        raise _deny()
    return native


def read_native_authority(frames, lifecycle_ref):
    """Host sends an exact public metadata read; no root or generic API path."""
    if not offer._hex(lifecycle_ref):
        raise _deny()
    frames.send({'native-read': {'op': 'network-authority', 'lifecycle_ref': lifecycle_ref}})
    row = frames.receive()
    if type(row) is not dict or set(row) != {'native-value'}:
        raise _deny()
    return None if row['native-value'] is None else qualify_authority_row(row['native-value'])


def qualify_retired_result(receipt, decoded, *, now):
    """Retirement is not registration or execution. Requalify all public key rows."""
    try:
        if type(decoded) is not protocol.NativeFiveKeyDispatch:
            raise _deny()
        intent = decoded.prepared.intent
        p = intent.authority_plan
        current = protocol.qualify_dispatch_packet(
            decoded.packet,
            scope=p.scope,
            owner_pin=p.deployment_owner,
            offer_fingerprint=sha256(decoded.prepared.offer_wire).hexdigest(),
            lifecycle_ref=decoded.lifecycle_ref,
            now=now,
        )
        if (
            current != decoded
            or type(receipt) is not dict
            or set(receipt)
            != {
                'schema',
                'lifecycle_ref',
                'intent_fingerprint',
                'result',
                'temporary_authority',
                'operator_authority',
            }
        ):
            raise _deny()
        if (
            receipt['schema'] != 'kaori.automation.native_five_key_recovery_retirement.v1'
            or receipt['lifecycle_ref'] != decoded.lifecycle_ref
            or receipt['intent_fingerprint'] != intent.fingerprint
            or receipt['temporary_authority'] != 'retired'
            or receipt['operator_authority'] != 'retired'
        ):
            raise _deny()
        raw = protocol._decode_hex(receipt['result'], limit=16384)
        body = json.loads(raw)
        if (
            type(body) is not dict
            or canonical(body) != raw
            or set(body)
            != {
                'schema',
                'intent_fingerprint',
                'authority',
                'provider_keys',
                *offer.FLAGS,
            }
            or body['schema'] != 'kaori.automation.native_five_key_result.v1'
            or body['intent_fingerprint'] != intent.fingerprint
            or any(body[f] is not False for f in offer.FLAGS)
        ):
            raise _deny()
        network = qualify_authority_row(body['authority'])
        ref = sha256(canonical(dict(cluster=p.scope.cluster, mount=p.mount, key=authority.KEY, version=1))).hexdigest()
        if (
            network.authority_ref != ref
            or network.source_fingerprint != p.source.source_fingerprint
            or network.public_key == p.deployment_owner
        ):
            raise _deny()
        refs = dict(intent.source_fingerprints)
        bindings = {(purpose, asset): binding for purpose, asset, binding in intent.bindings}
        refs['network_path_policy'] = source_manifest_fingerprint(
            'network_path_policy',
            intent.assets,
            lambda asset: bindings['network_path_policy', asset],
            network_authority=network,
        )
        rows = body['provider_keys']
        if type(rows) is not dict or set(rows) != provider.PURPOSES:
            raise _deny()
        pins = {network.public_key, p.deployment_owner}
        for purpose, row in rows.items():
            if type(row) is not dict or set(row) != {'state', 'public_key', 'authority_ref', 'source_fingerprint'}:
                raise _deny()
            pin = protocol._decode_hex(row['public_key'], limit=32)
            mount, key = provider.provider_mount_key(p.scope.project, purpose)
            ref = sha256(canonical(dict(cluster=p.scope.cluster, mount=mount, key=key, version=1))).hexdigest()
            if (
                len(pin) != 32
                or pin in pins
                or row['authority_ref'] != ref
                or row['source_fingerprint'] != refs[purpose]
                or row['state'] != 'registered'
            ):
                raise _deny()
            pins.add(pin)
        return json.loads(canonical(receipt))
    except Exception:
        raise _deny() from None
