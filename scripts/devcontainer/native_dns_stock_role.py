"""Stock operator's one-purpose DNS native role transport.

The networkless portable owner holds the existing lifecycle locks. It does not
hold host signing keys, and the child mounts only its native DNS role workload
and public custody records. Exact host approval and durable claim are checked
at every current frame. No automatic signing retry, even after lost output.
"""

from __future__ import annotations

import secrets
import subprocess
import time
from hashlib import sha256

from scripts.devcontainer import native_dns_policy_stock_review as stock
from scripts.devcontainer import native_dns_stock_approval as bridge
from scripts.devcontainer.combined_native_setup_host_job import _Frames
from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, _stop
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_role_cleanup import require_signer_child_absent
from scripts.devcontainer.portable_native_setup_display import _scope, _utc
from scripts.devcontainer.portable_technical_witness_install import technical_readback_command

_PURPOSE = 'technical-dns-policy'


def _deny():
    return ValueError('Protected stock DNS role incomplete; preserve attempt')


def role_command(scope, origin, *, checkout, nonce):
    _scope(scope)
    if type(nonce) is not str or len(nonce) != 32 or any(c not in '0123456789abcdef' for c in nonce):
        raise _deny()
    args = technical_readback_command(
        project=scope['project'],
        cluster=scope['cluster'],
        source=origin,
        image=scope['image'],
        checkout=checkout,
        purpose=_PURPOSE,
        session=True,
    )
    position = args.index(scope['image'])
    expected = [
        '-B',
        '-m',
        'scripts.devcontainer.technical_witness_authority_install',
        _PURPOSE,
        scope['project'],
        scope['cluster'],
        origin,
        scope['image'],
        '--public-pin-session',
    ]
    if args[position + 1 :] != expected:
        raise _deny()
    return [
        *args[:position],
        '--name',
        'kaori-native-dns-policy-role-' + nonce,
        '--label',
        LABEL + '=' + nonce,
        scope['image'],
        '-B',
        '-m',
        'scripts.devcontainer.native_preinstall_dns_policy_role_job',
    ]


def invoke_stock_dns_role(packet, *, checkout, clock, read_current, claim_once, record_signature):
    """Parent owns the lease and verifies each fresh exact RPC response."""
    process = None
    nonce = secrets.token_hex(16)
    name = 'kaori-native-dns-policy-role-' + nonce
    image = packet['scope']['image']
    expected = dict(
        intent_fingerprint=packet['intent_fingerprint'],
        policy_approval=packet['review_fingerprint'],
        signing_approval=packet['intent_fingerprint'],
        claim_fingerprint=packet['intent_fingerprint'],
    )
    try:
        args = role_command(packet['scope'], packet['custody']['origin'], checkout=checkout, nonce=nonce)
        if claim_once(packet) != packet['intent_fingerprint'] or read_current(deep=False) != expected:
            raise _deny()
        process = subprocess.Popen(
            ['docker', *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        window = min(300, (_utc(packet['scope_expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = _Frames(process, time.monotonic() + window)
        frames.send({'packet': packet})
        count = 0
        for _ in range(10):
            row = frames.receive()
            if row == {'op': 'current'}:
                count += 1
                # The child performs exactly four currents. Full source
                # receipt qualification immediately before physical sign
                # (second) and after verified signature (fourth); the
                # other frames still re-read actual App decision/claim,
                # native DNS metadata, custody, scope and clock.
                if count > 4 or read_current(deep=count in (2, 4)) != expected:
                    raise _deny()
                frames.send({'value': expected})
            elif type(row) is dict and set(row) == {'signature'}:
                signature = bytes.fromhex(row['signature'])
                if (
                    signature.hex() != row['signature']
                    or len(signature) != 64
                    or count != 4
                    or read_current(deep=False) != expected
                ):
                    raise _deny()
                process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                require_signer_child_absent(docker_context='default', name=name, nonce=nonce, image=image)
                if read_current(deep=False) != expected:
                    raise _deny()
                result = record_signature(signature)
                if (
                    result.get('intent_fingerprint') != packet['intent_fingerprint']
                    or result.get('review_fingerprint') != packet['review_fingerprint']
                    or result.get('generation') != sha256(bytes.fromhex(result['wire'])).hexdigest()
                    or result.get('execution_authorized') is not False
                    or result.get('mutation_authorized') is not False
                ):
                    raise _deny()
                return result
            else:
                raise _deny()
        raise _deny()
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                _stop(process, context='default', name=name, nonce=nonce, image=image)
            finally:
                require_signer_child_absent(docker_context='default', name=name, nonce=nonce, image=image)
                if not process.stdin.closed:
                    process.stdin.close()
                process.stdout.close()


def run_stock_signing(request, *, checkout, read_owner, clock, finish):
    """Internal stock operation: continue only with actual approved offer.

    The caller-provided internal finish function must deliver and adopt under
    the same portable lifecycle lease. No standalone user or service action.
    """

    def sign(raw, read_current_offer, metadata, native_pin, ports):
        offer_fp = sha256(raw).hexdigest()
        approved = read_owner('approval', offer_fp)
        if approved is None or approved['offer_wire'] != raw.hex():
            raise _deny()
        packet = bridge.build_stock_role_packet(
            request, approved, metadata.current(), dns_metadata=native_pin('provider:dns_resolution'), now=clock()
        )
        packet_ref = sha256(canonical(packet)).hexdigest()

        def requalify(*, deep=True):
            # Re-derive from the actual readonly source receipts, independently
            # authenticated App dual decision and existing native custody.
            actual = read_owner('approval', offer_fp)
            if actual != approved or read_current_offer(deep=deep) != raw:
                raise _deny()
            probe = bridge.build_stock_role_packet(
                request, actual, metadata.current(), dns_metadata=native_pin('provider:dns_resolution'), now=clock()
            )
            if probe != packet:
                raise _deny()
            return bridge.require_stock_approval(request, actual, probe, now=clock())

        def current(*, deep=True):
            expected = requalify(deep=deep)
            if read_owner('signing-current', packet_ref) != expected:
                raise _deny()
            return expected

        def claim_once(candidate):
            if candidate != packet:
                raise _deny()
            requalify(deep=False)
            return read_owner('signing-claim', packet)

        def record_signature(signature):
            current(deep=False)
            return read_owner('signing-complete', dict(packet_fingerprint=packet_ref, signature=signature.hex()))

        result = invoke_stock_dns_role(
            packet,
            checkout=checkout,
            clock=clock,
            read_current=current,
            claim_once=claim_once,
            record_signature=record_signature,
        )
        current()
        return finish(request, packet, result, read_current=current, ports=ports, clock=clock)

    return stock._run_stock_context(request, checkout=checkout, read_owner=read_owner, clock=clock, operation=sign)


def run_stock_approved_delivery(request, *, checkout, read_owner, clock):
    """Single fixed signer, public delivery and adoption under one lease."""
    from scripts.devcontainer.native_dns_stock_publication import publish_stock_policy_generation

    def finish(request, packet, result, *, read_current, ports, clock):
        packet_ref = sha256(canonical(packet)).hexdigest()

        def read_signed():
            return read_owner('signed-readback', packet_ref)

        public = publish_stock_policy_generation(
            request,
            packet,
            result,
            checkout=checkout,
            ports=ports,
            read_current=read_current,
            read_signed=read_signed,
            clock=clock,
        )
        read_current()
        adopted = read_owner('adopt', dict(packet_fingerprint=packet_ref, publication=public))
        if (
            type(adopted) is not dict
            or set(adopted)
            != {
                'state',
                'generation',
                'packet_fingerprint',
                'adoption_fingerprint',
                'execution_authorized',
                'mutation_authorized',
                'full_preflight_verified',
            }
            or adopted['state'] != 'dns_policy_adopted'
            or adopted['generation'] != result['generation']
            or adopted['packet_fingerprint'] != packet_ref
            or any(
                adopted[k] is not False
                for k in ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
            )
            or read_owner('delivery-result', adopted) != adopted
        ):
            raise _deny()
        return adopted

    return run_stock_signing(request, checkout=checkout, read_owner=read_owner, clock=clock, finish=finish)
