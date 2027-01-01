"""Distinct existing-development recovery input; never masquerades as fresh installation."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


def scope():
    return dict(
        project='kaori-dev-fresh-vscode-' + 'a' * 16,
        source='b' * 40,
        cluster='11111111-1111-4111-8111-111111111111',
        image='sha256:' + 'c' * 64,
        connection_id=2,
        source_review_fingerprint='d' * 64,
        ee_digest='sha256:' + 'e' * 64,
    )


def test_exact_four_inputs_bound_to_current_offer_and_lifecycle(tmp_path):
    from scripts.devcontainer.native_five_key_credential_sequence import FiveKeyCredentialSequence, qualify_request

    s = scope()
    value = FiveKeyCredentialSequence(s, offer_fingerprint='f' * 64, lifecycle_ref='7' * 64)
    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes_raw()
    seen = []
    folder = tmp_path / 'peer'
    folder.mkdir(mode=0o700)
    with native.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=2) as pool:
        for index, (kind, ordinal) in enumerate(
            [('custodian-share', 1), ('custodian-share', 2), ('custodian-share', 3), ('recovery-proof-password', 0)], 1
        ):
            request = value.begin()
            assert isinstance(request, native.FiveKeyInputRequest)
            assert (request.sequence, request.kind, request.ordinal) == (index, kind, ordinal)
            assert request.scope_fingerprint == sha256(canonical(s)).hexdigest()
            assert native._read_request(native._wire(request)) == request
            assert (
                qualify_request(request, scope=s, offer_fingerprint='f' * 64, lifecycle_ref='7' * 64, sequence=index)
                == request
            )
            with pytest.raises(ValueError):
                qualify_request(
                    replace(request, lifecycle_ref='8' * 64),
                    scope=s,
                    offer_fingerprint='f' * 64,
                    lifecycle_ref='7' * 64,
                    sequence=index,
                )
            with pytest.raises(ValueError):
                value.begin()

            def sign(r):
                payload = native.server_proof_payload(r, datetime.now(UTC))
                return canonical(dict(payload=payload, signature=key.sign(canonical(payload)).hex()))

            def verify(r, w):
                return native.verify_server_proof(w, pin, r, datetime.now(UTC))

            future = pool.submit(
                server.serve,
                request,
                lambda peer, r: None,
                lambda r: bytearray(b'fixture-only-input'),
                authenticate=sign,
            )
            received = native.native_input(folder, request, verify_server=verify)
            assert received == b'fixture-only-input'
            received[:] = b'\0' * len(received)
            future.result(timeout=5)
            if seen:
                with pytest.raises(ValueError):
                    value.complete(seen[-1])
            value.complete(request)
            seen.append(request)
            with pytest.raises(ValueError):
                server.serve(request, lambda *_: None, lambda *_: pytest.fail('replayed input'), authenticate=sign)
    assert value.complete_all
    assert len({r.request_nonce for r in seen}) == 4
    with pytest.raises(ValueError):
        value.begin()
    legacy = native.Request(s['project'], s['source'], '7' * 32, '4' * 32, 'custodian-share', 1, 8)
    assert native._read_request(native._wire(legacy)) == legacy
    assert native._wire(legacy) != native._wire(seen[0])


def test_native_private_child_collects_only_via_signed_socket(tmp_path):
    from scripts.devcontainer.native_five_key_credential_sequence import qualify_request
    from scripts.devcontainer.native_five_key_private_job import collect_private_recovery_inputs, credential_ready

    folder = tmp_path / 'input'
    folder.mkdir(mode=0o700)
    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes_raw()
    s = scope()
    offer_ref, lifecycle = 'f' * 64, '7' * 64
    private = [bytes([i]) * 32 for i in (1, 2, 3)]
    password = 'fixture-only-recovery-password-000000'
    futures = []
    frames = []
    with native.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=2) as pool:

        def read_owner(frame):
            request = native._read_request(bytes.fromhex(frame['argument']))
            qualify_request(
                request, scope=s, offer_fingerprint=offer_ref, lifecycle_ref=lifecycle, sequence=len(frames) + 1
            )
            frames.append(frame)

            def sign(r):
                payload = native.server_proof_payload(r, datetime.now(UTC))
                return canonical(dict(payload=payload, signature=key.sign(canonical(payload)).hex()))

            content = private[request.ordinal - 1].hex() if request.kind == 'custodian-share' else password
            futures.append(
                pool.submit(
                    server.serve,
                    request,
                    lambda *_: None,
                    lambda _: bytearray(content.encode('ascii')),
                    authenticate=sign,
                )
            )
            return credential_ready(request)

        got_shares, got_password = collect_private_recovery_inputs(
            folder=folder,
            scope=s,
            offer_fingerprint=offer_ref,
            lifecycle_ref=lifecycle,
            owner_pin=pin,
            read_owner=read_owner,
            require_current=lambda: lifecycle,
            clock=lambda: datetime.now(UTC),
        )
        assert got_shares == tuple(private) and got_password == password
        for future in futures:
            future.result(timeout=5)
        assert len(frames) == 4
        serialized = canonical(frames)
        assert password.encode() not in serialized and all(v.hex().encode() not in serialized for v in private)
