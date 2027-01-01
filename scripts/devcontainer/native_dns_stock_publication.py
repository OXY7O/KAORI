"""Read-only stock policy delivery protocol and exact public generation mounts."""

from __future__ import annotations

import secrets
import subprocess
import time
from hashlib import sha256

from scripts.devcontainer.combined_native_setup_host_job import _Frames
from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, _stop
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_role_cleanup import require_signer_child_absent
from scripts.devcontainer.portable_native_setup_display import _hex, _scope, _utc
from scripts.devcontainer.portable_worker_custody_setup import _job, _mount


def _deny():
    return ValueError('Protected stock DNS policy delivery incomplete; preserve generation')


def expected_guard(packet, result):
    if (
        type(result) is not dict
        or result.get('schema') != 'kaori.automation.native_dns_policy_signing_completion.v2'
        or result.get('intent_fingerprint') != packet['intent_fingerprint']
        or result.get('review_fingerprint') != packet['review_fingerprint']
        or result.get('packet_fingerprint') != sha256(canonical(packet)).hexdigest()
        or not _hex(result.get('generation'))
        or sha256(bytes.fromhex(result['wire'])).hexdigest() != result['generation']
        or result.get('execution_authorized') is not False
        or result.get('mutation_authorized') is not False
    ):
        raise _deny()
    return dict(
        intent_fingerprint=packet['intent_fingerprint'],
        policy_approval=packet['review_fingerprint'],
        signing_approval=packet['intent_fingerprint'],
        claim_fingerprint=packet['intent_fingerprint'],
        generation=result['generation'],
        completion_fingerprint=sha256(canonical(result)).hexdigest(),
        active_generation=None,
    )


def public_role_command(scope, generation, mode, *, checkout, nonce):
    _scope(scope)
    if not _hex(generation) or mode not in ('writer', 'reader') or not _hex(nonce, 32):
        raise _deny()
    args = _job(scope['project'], checkout, network='none')
    if mode == 'writer':
        args[args.index('--user') + 1] = '0:0'
    target = '/run/kaori/combined-provider-dns-policy' + ('-writer' if mode == 'writer' else '')
    return [
        *args,
        '--interactive',
        '--name',
        'kaori-native-dns-policy-' + mode + '-' + nonce,
        '--label',
        LABEL + '=' + nonce,
        '--mount',
        _mount(
            scope['project'], 'combined-independent-witness/policy/' + generation, target, read_only=mode == 'reader'
        ),
        scope['image'],
        '-B',
        '-m',
        'scripts.devcontainer.native_dns_stock_public_role',
        mode,
    ]


def invoke_public_role(mode, packet, result, *, checkout, read_current, read_signed, clock, docker_context='default'):
    process = None
    nonce = secrets.token_hex(16)
    name = 'kaori-native-dns-policy-' + mode + '-' + nonce
    image = packet['scope']['image']
    expected = expected_guard(packet, result)

    def current():
        actual = read_current(deep=False)
        if (
            actual
            != {
                k: expected[k]
                for k in ('intent_fingerprint', 'policy_approval', 'signing_approval', 'claim_fingerprint')
            }
            or read_signed() != result
        ):
            raise _deny()
        if not clock() < _utc(packet['scope_expires_at']):
            raise _deny()
        return expected

    try:
        current()
        args = public_role_command(packet['scope'], result['generation'], mode, checkout=checkout, nonce=nonce)
        process = subprocess.Popen(
            ['docker', '--context', docker_context, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        window = min(300, (_utc(packet['scope_expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = _Frames(process, time.monotonic() + window)
        frames.send({'packet': packet, 'completion': result})
        for _ in range(256):
            row = frames.receive()
            if row == {'op': 'current'}:
                frames.send({'value': current()})
            elif type(row) is dict and set(row) == {'result'}:
                value = row['result']
                states = ('published', 'already-recorded') if mode == 'writer' else ('verified',)
                if value not in [
                    dict(
                        state=state,
                        generation=result['generation'],
                        execution_authorized=False,
                        mutation_authorized=False,
                    )
                    for state in states
                ]:
                    raise _deny()
                process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                require_signer_child_absent(docker_context=docker_context, name=name, nonce=nonce, image=image)
                # Reader's last typed mounted read immediately follows its
                # final protected current frame. Do not introduce a later
                # approval callback before a caller's owner signature.
                if mode == 'writer':
                    current()
                elif clock() >= _utc(packet['scope_expires_at']):
                    raise _deny()
                return value
            else:
                raise _deny()
        raise _deny()
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                _stop(process, context=docker_context, name=name, nonce=nonce, image=image)
            finally:
                require_signer_child_absent(docker_context=docker_context, name=name, nonce=nonce, image=image)
                if not process.stdin.closed:
                    process.stdin.close()
                process.stdout.close()


def publish_stock_policy_generation(request, packet, result, *, checkout, ports, read_current, read_signed, clock):
    """Under original lease, prepare one exact root-owned leaf; writer then readonly reader."""
    from scripts.devcontainer.combined_native_setup_host_mounts import ProtectedNativePublicMounts

    expected_guard(packet, result)
    read_current()
    if read_signed() != result:
        raise _deny()
    mounts = ProtectedNativePublicMounts(
        request['selection']['native_request'], checkout=checkout, ports=ports, clock=clock, source_generation=True
    )
    mounts._prepare('policy/' + result['generation'])
    read_current(deep=False)
    writer = invoke_public_role(
        'writer', packet, result, checkout=checkout, read_current=read_current, read_signed=read_signed, clock=clock
    )
    mounts._recheck()
    read_current()
    reader = invoke_public_role(
        'reader', packet, result, checkout=checkout, read_current=read_current, read_signed=read_signed, clock=clock
    )
    mounts._recheck()
    read_current()
    if reader['generation'] != writer['generation'] or read_signed() != result:
        raise _deny()
    return reader
