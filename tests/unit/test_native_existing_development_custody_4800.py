"""A distinct existing-installation input authorization, never a fresh roster."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.native_five_key_credential_sequence import FiveKeyCredentialSequence
from tests.unit.test_native_five_key_credential_sequence_4800 import scope


def client_leaf(now):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'disposable custody proof')])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, None, None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), cert.public_bytes(serialization.Encoding.DER), key


def context(now):
    s = scope()
    return dict(
        project=s['project'],
        scope=s,
        offer_fingerprint='f' * 64,
        lifecycle_ref='7' * 64,
        owner_pin='1' * 64,
        permit_ref='2' * 64,
        expires_at=(now + timedelta(minutes=10)).isoformat(),
        **{flag: False for flag in offer.FLAGS},
    )


@pytest.mark.parametrize(
    'fault',
    [
        'none',
        'foreign-cert',
        'wrong-session',
        'fresh-request',
        'wrong-sequence',
        'changed-client',
        'expired',
        'lost-review',
        'wrong-scope',
        'wrong-offer',
    ],
)
def test_existing_development_gate_exact_four_slots_and_bound_browser(fault):
    from scripts.devcontainer import native_existing_development_custody as legacy

    now = datetime.now(UTC)
    clock = [now]
    context_row = context(now)
    pem, der, _ = client_leaf(now)
    identity = legacy.qualify_client_identity(pem, 'a' * 64, now=now)
    current = [identity]
    active = [True]

    def live():
        if not active[0]:
            raise ValueError('review changed')

    gate = legacy.ExistingDevelopmentCustodyGate(
        context_row, identity, legacy_selection_ref='3' * 64, read_identity=lambda: current[0], clock=lambda: clock[0]
    )
    gate.bind_live(live)
    audit = gate.audit_metadata()
    assert audit['recovery_quorum'] == 3 and audit['independent_native_roster'] is False
    assert audit['local_operator_may_hold_original_shares'] is True
    assert audit['client_certificate_sha256'] == identity.fingerprint
    with pytest.raises(ValueError):
        legacy.qualify_custody_audit(
            audit | {'independent_native_roster': True},
            scope=context_row['scope'],
            offer_fingerprint=context_row['offer_fingerprint'],
            lifecycle_ref=context_row['lifecycle_ref'],
            owner_pin=context_row['owner_pin'],
            permit_ref=context_row['permit_ref'],
            legacy_selection_ref='3' * 64,
        )
    sequence = FiveKeyCredentialSequence(context_row['scope'], offer_fingerprint='f' * 64, lifecycle_ref='7' * 64)
    origin = 'https://127.0.0.1:5555'
    for i in range(4):
        req = sequence.begin()
        args = dict(origin=origin, browser_session_sha256='b' * 64, prompt_nonce='c' * 32)
        if i == 0 and fault != 'none':
            if fault == 'fresh-request':
                req = native.Request(
                    req.project, req.source, req.session_nonce, req.request_nonce, 'custodian-share', 1, 1
                )
            elif fault == 'wrong-sequence':
                req = replace(req, sequence=2)
            elif fault == 'wrong-scope':
                req = replace(req, scope_fingerprint='0' * 64)
            elif fault == 'wrong-offer':
                req = replace(req, offer_fingerprint='0' * 64)
            if fault in {'fresh-request', 'wrong-sequence', 'wrong-scope', 'wrong-offer'}:
                with pytest.raises(ValueError):
                    gate.begin(req, **args)
                return
        gate.begin(req, **args)
        with pytest.raises(ValueError):
            gate.require_prompt(req, **args)
        if i == 0 and fault != 'none':
            if fault == 'foreign-cert':
                _, der, _ = client_leaf(now)
            elif fault == 'wrong-session':
                args['browser_session_sha256'] = 'd' * 64
            elif fault == 'changed-client':
                other, _, _ = client_leaf(now)
                current[0] = legacy.qualify_client_identity(other, 'a' * 64, now=now)
            elif fault == 'expired':
                clock[0] = now + timedelta(minutes=11)
            elif fault == 'lost-review':
                active[0] = False
            with pytest.raises(ValueError):
                gate.pair(req, certificate_der=der, **args)
            return
        gate.pair(req, certificate_der=der, **args)
        with pytest.raises(ValueError):
            gate.pair(req, certificate_der=der, **args)
        gate.require_prompt(req, **args)
        gate.finish(req, **args)
        with pytest.raises(ValueError):
            gate.begin(req, **args)
        sequence.complete(req)
    assert gate.complete_all and sequence.complete_all


@pytest.mark.parametrize('through_bridge', [False, True])
def test_actual_protected_https_existing_development_four_inputs(tmp_path, through_bridge):
    import os
    import ssl
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from http.client import HTTPSConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_input_bridge as bridge
    from scripts.devcontainer import fresh_installer_trust as trust
    from scripts.devcontainer import native_existing_development_custody as legacy
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

    now = datetime.now(UTC)
    row = context(now)
    pem, _, key = client_leaf(now)
    leaf, keyfile = tmp_path / 'client.pem', tmp_path / 'client.key'
    leaf.write_bytes(pem)
    keyfile.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    identity = legacy.qualify_client_identity(pem, 'a' * 64, now=now)
    gate = legacy.ExistingDevelopmentCustodyGate(
        row, identity, legacy_selection_ref='3' * 64, read_identity=lambda: identity, clock=lambda: datetime.now(UTC)
    )
    gate.bind_live(lambda: None)
    sequence = FiveKeyCredentialSequence(row['scope'], offer_fingerprint='f' * 64, lifecycle_ref='7' * 64)
    tls = https.create_local_certificate(tmp_path / 'server')
    with InstallerUI() as public, https.ProtectedInstallerUI(tls, tls.fingerprint, public.origin) as secure:
        public.phase = 'preparing'
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(tls.certificate))
        secure.prepare_browser_trust(
            trust.WindowsTLSReadback(secure.origin, tls.fingerprint, 'Root', now), '7' * 32, now
        )
        thread = Thread(target=secure.server.serve_forever, daemon=True)
        thread.start()

        def post(connection, path, fields, *, cookie=None, origin=None):
            headers = {'Origin': origin or secure.origin, 'Content-Type': 'application/x-www-form-urlencoded'}
            if cookie:
                headers['Cookie'] = cookie
            connection.request('POST', path, urlencode(fields), headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

        pool = ThreadPoolExecutor(max_workers=2)
        channel = None
        polling = True
        try:
            url = urlsplit(secure.origin)
            with closing(HTTPSConnection(url.hostname, url.port, context=ctx, timeout=5)) as conn:
                status, headers, _ = post(conn, '/pair', {'claim': secure.claim}, origin=public.origin)
                assert status == 303
                cookie = headers['Set-Cookie'].split(';')[0]
                assert (
                    post(
                        conn,
                        '/trust-ack',
                        {'csrf': secure.csrf, 'prompt': secure.prompt_nonce, 'action': 'verify'},
                        cookie=cookie,
                    )[0]
                    == 303
                )
                secure.take_browser_trust('7' * 32)
            secure.bind_existing_development_gate(gate)
            with pytest.raises(ValueError):
                secure.prepare('admin-password', 0)
            mctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            mctx.load_verify_locations(cafile=str(tls.certificate))
            mctx.load_cert_chain(leaf, keyfile)
            if through_bridge:
                secure.server.shutdown()
                thread.join(5)
                polling = False
                folder = tmp_path / 'native-socket'
                folder.mkdir(mode=0o700)
                channel = native.NativeInputServer(folder)
                signer = Ed25519PrivateKey.generate()
                pin = signer.public_key().public_bytes_raw()

                def sign(request):
                    payload = native.server_proof_payload(request, datetime.now(UTC))
                    return canonical(dict(payload=payload, signature=signer.sign(canonical(payload)).hex()))

                def verify(request, wire):
                    return native.verify_server_proof(wire, pin, request, datetime.now(UTC))

            for _ in range(4):
                req = sequence.begin()
                if through_bridge:

                    def qualify(peer, offered):
                        assert offered == req and peer.uid == os.geteuid() and peer.pid == os.getpid()

                    serve = pool.submit(
                        bridge.serve_existing_development_input,
                        public,
                        secure,
                        channel,
                        req,
                        qualify=qualify,
                        live=lambda: None,
                        deadline=time.monotonic() + 25,
                        authenticate=sign,
                        existing_gate=gate,
                    )
                    consume = pool.submit(native.native_input, folder, req, verify_server=verify)
                    until = time.monotonic() + 5
                    while public.phase != 'protected-input' and time.monotonic() < until:
                        if serve.done():
                            serve.result()
                        time.sleep(0.02)
                    assert public.phase == 'protected-input'
                else:
                    secure.prepare_existing_development(req, gate)
                    public.await_protected_input(secure)
                assert b'type="password"' not in public.page()
                # A browser without the exact enrolled local private key cannot pair.
                with closing(HTTPSConnection(url.hostname, url.port, context=ctx, timeout=3)) as bad:
                    with pytest.raises((ssl.SSLError, OSError)):
                        post(bad, '/pair', {'claim': secure.claim}, origin=public.origin)
                with closing(HTTPSConnection(url.hostname, url.port, context=mctx, timeout=5)) as conn:
                    status, headers, _ = post(conn, '/pair', {'claim': secure.claim}, origin=public.origin)
                    assert status == 303
                    cookie = headers['Set-Cookie'].split(';')[0]
                    conn.request('GET', '/', headers={'Cookie': cookie})
                    response = conn.getresponse()
                    assert response.status == 200
                    body = response.read()
                    assert b'Existing Development' in body and b'type="password"' in body
                    value = 'VEVTVC1PTkxZLVNIQVJF' if req.kind == 'custodian-share' else 'fixture-password'
                    fields = {'csrf': secure.csrf, 'prompt': secure.prompt_nonce, 'value': value}
                    assert post(conn, '/submit', fields, cookie=cookie)[0] == 303
                    if not through_bridge:
                        assert post(conn, '/submit', fields, cookie=cookie)[0] == 409
                        conn.request('GET', '/', headers={'Cookie': cookie})
                        response = conn.getresponse()
                        assert value.encode() not in response.read()
                        received = secure.take(req.kind, req.ordinal)
                if through_bridge:
                    received = consume.result(timeout=5)
                    serve.result(timeout=5)
                    assert public.phase == 'preparing' and secure.phase == 'consumed'
                else:
                    public.finish_protected_input(secure)
                assert received == bytearray(value.encode())
                received[:] = bytearray(len(received))
                sequence.complete(req)
            assert gate.complete_all and sequence.complete_all
        finally:
            if polling:
                secure.server.shutdown()
                thread.join(5)
            else:
                secure.abort()
            pool.shutdown(wait=True)
            if channel is not None:
                channel.__exit__(None, None, None)
