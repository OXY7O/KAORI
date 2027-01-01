"""A selected installer requires an enrolled, independently owned native signer."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_native_custody_public as public


def test_signed_local_enrollment_rejects_foreign_session_and_duplicate_native_uid(tmp_path):
    from scripts.devcontainer import fresh_local_authenticator as local

    now = datetime.now(UTC)
    owner = Ed25519PrivateKey.generate()
    pin = owner.public_key().public_bytes_raw()
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    source, session = 'b' * 40, 'c' * 32
    expected = dict(project=project, source=source, session_nonce=session, now=now)
    rows = []
    for index, (role, slot) in enumerate(identity.ROLES):
        key = Ed25519PrivateKey.generate()
        row = local.enrollment_payload(
            project,
            source,
            session,
            role,
            slot,
            1000 + index,
            f'lab-{index}',
            key.public_key().public_bytes_raw().hex(),
            str(tmp_path / f'auth-{index}.sock'),
            1,
            10 + index,
            1000 + index,
            now,
            **(
                {}
                if role == 'recovery-operator'
                else dict(
                    encryption_fingerprint=format(index + 1, '040X'),
                    encryption_key_sha256=format(index + 1, '064x'),
                    escrow_receipt_sha256='e' * 64,
                )
            ),
        )
        wire = public.canonical({'payload': row, 'signature': owner.sign(public.canonical(row)).hex()})
        rows.append((wire, row))
    verified = [local.read_enrollment(wire, pin, **expected) for wire, _ in rows]
    assert len({v.uid for v in verified}) == 7
    assert all(
        v.principal.enrollment_sha256 == sha256(wire).hexdigest() for v, (wire, _) in zip(verified, rows, strict=True)
    )
    with pytest.raises(ValueError):
        local.read_enrollment(rows[0][0], pin, **(expected | {'session_nonce': 'd' * 32}))
    with pytest.raises(ValueError):
        local.qualify_cohort(tuple(verified[:-1] + [verified[0]]))
    assert local.qualify_cohort(tuple(verified)) == tuple(verified)


def _signer(path, uid, gid, pipe, fault, wait_seconds=30):
    import json
    import os
    import socket

    from scripts.devcontainer import fresh_installer_native_input as native

    os.setgid(gid)
    os.setuid(uid)
    key = Ed25519PrivateKey.generate()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        path.chmod(0o660)
        listener.listen(1)
        info = path.stat()
        pipe.send((key.public_key().public_bytes_raw().hex(), info.st_dev, info.st_ino))
        if not pipe.poll(wait_seconds) or pipe.recv() != 'serve':
            return
        listener.settimeout(10)
        try:
            connection, _ = listener.accept()
        except TimeoutError:
            return
        with connection:
            if fault == 'foreign-peer':
                # The controller must refuse the peer UID before sending a
                # public challenge; any bytes here would be a regression.
                assert connection.recv(1) == b''
                return
            request = json.loads(native._read_frame(connection, 4096))
            assert request['schema'] == 'kaori.native_posix_authenticator.request.v1'
            proof = request['proof']
            assert proof['challenge_sha256'] == sha256(public.canonical(request['challenge'])).hexdigest()
            if fault == 'refused':
                return
            if fault == 'none' and (not pipe.poll(10) or pipe.recv() != 'approve'):
                return
            actual = Ed25519PrivateKey.generate() if fault == 'wrong-signer' else key
            signed = public.canonical({'payload': proof, 'signature': actual.sign(public.canonical(proof)).hex()})
            native._send_frame(connection, signed, 4096)


@pytest.mark.parametrize(
    'fault,five_key',
    [
        ('none', False),
        ('wrong-signer', False),
        ('foreign-peer', False),
        ('refused', False),
        ('none', True),
    ],
)
def test_actual_native_peer_approval_via_protected_https(tmp_path, monkeypatch, fault, five_key):
    import multiprocessing
    import os
    import ssl
    from http.client import HTTPSConnection
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from threading import Thread
    from types import SimpleNamespace
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_native_input as native
    from scripts.devcontainer import fresh_installer_trust as trust
    from scripts.devcontainer import fresh_local_authenticator as local

    if os.geteuid() != 0:
        pytest.skip('requires disposable root-owned namespace fixture')
    # Actual distinct kernel UID/GID peers, but synthetic registered account
    # labels and keys only inside this disposable test runner.
    monkeypatch.setattr(local.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name=f'lab-{uid}'))
    mp = multiprocessing.get_context('fork')
    with TemporaryDirectory(prefix='kaori-lab-auth-', dir='/dev/shm') as temp:
        folder = Path(temp)
        folder.chmod(0o711)
        records = folder / 'records'
        records.mkdir(mode=0o700)
        processes = []
        entries = []
        exchanges = []
        now = datetime.now(UTC)
        owner = Ed25519PrivateKey.generate()
        pin = owner.public_key().public_bytes_raw()
        project = 'kaori-dev-fresh-vscode-' + 'a' * 16
        source, nonce = 'b' * 40, 'c' * 32
        try:
            # Custodian 2 is the first original proof slot in this exact roster.
            selected = 3
            for index, (role, slot) in enumerate(identity.ROLES):
                uid = 61001 + index
                actual_uid = uid + 100 if index == selected and fault == 'foreign-peer' else uid
                socket_folder = folder / f'a{index}'
                socket_folder.mkdir(mode=0o700)
                os.chown(socket_folder, actual_uid, actual_uid)
                endpoint = socket_folder / 'peer.sock'
                parent, child = mp.Pipe()
                proc = mp.Process(
                    target=_signer,
                    args=(
                        endpoint,
                        actual_uid,
                        actual_uid,
                        child,
                        fault if index == selected else 'none',
                        120 if five_key else 30,
                    ),
                    daemon=True,
                )
                proc.start()
                child.close()
                processes.append(proc)
                exchanges.append(parent)
                assert parent.poll(5)
                key_pin, device, inode = parent.recv()
                if actual_uid != uid:
                    os.chown(endpoint, uid, uid)
                    os.chown(socket_folder, uid, uid)
                metadata = (
                    {}
                    if role == 'recovery-operator'
                    else dict(
                        encryption_fingerprint=format(index + 1, '040X'),
                        encryption_key_sha256=format(index + 1, '064x'),
                        escrow_receipt_sha256='e' * 64,
                    )
                )
                row = local.enrollment_payload(
                    project,
                    source,
                    nonce,
                    role,
                    slot,
                    uid,
                    f'lab-{uid}',
                    key_pin,
                    str(endpoint),
                    device,
                    inode,
                    uid,
                    now,
                    **metadata,
                )
                wire = public.canonical({'payload': row, 'signature': owner.sign(public.canonical(row)).hex()})
                name = role + ('-' + str(slot) if role == 'custodian' else '') + '.json'
                (records / name).write_bytes(wire)
                (records / name).chmod(0o600)
                entries.append(
                    local.read_enrollment(wire, pin, project=project, source=source, session_nonce=nonce, now=now)
                )
            roster = identity.roster_payload(
                project, source, nonce, tuple(v.principal for v in entries), (2, 4, 5), now
            )
            (records / 'roster.json').write_bytes(
                public.canonical({'payload': roster, 'signature': owner.sign(public.canonical(roster)).hex()})
            )
            (records / 'roster.json').chmod(0o600)
            adapter = local.NativeAuthenticator(
                records,
                pin,
                project=project,
                source=source,
                session_nonce=nonce,
                clock=lambda: datetime.now(UTC),
                qualify_authority=lambda: pin,
            )
            assert adapter.status() == {'principals': 7, 'recipients': 6, 'quorum': 3, 'state': 'enrolled'}
            assert adapter.qualify_recipient(2).principal == entries[selected].principal
            browser_cohort = None
            if fault == 'none':
                from cryptography import x509
                from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

                from scripts.devcontainer import fresh_recipient_https_approval as browser
                from tests.unit.test_fresh_recipient_https_approval_5636 import _client, _openssl

                ca, ca_key = tmp_path / 'ca.crt', tmp_path / 'ca.key'
                _openssl(
                    'req',
                    '-x509',
                    '-newkey',
                    'rsa:2048',
                    '-nodes',
                    '-days',
                    '1',
                    '-subj',
                    '/CN=fixture-ca',
                    '-keyout',
                    ca_key,
                    '-out',
                    ca,
                )
                ca_pin = sha256(ssl.PEM_cert_to_DER_cert(ca.read_text())).hexdigest()
                ca_file = records / ('browser-ca-' + ca_pin + '.pem')
                ca_file.write_text(ca.read_text())
                ca_file.chmod(0o600)
                owner_key, owner_cert = _client(tmp_path, ca, ca_key, 'owner')
                recipient_key, recipient_cert = _client(tmp_path, ca, ca_key, 'recipient')
                clients = {0: (owner_key, owner_cert), selected: (recipient_key, recipient_cert)}
                if five_key:
                    for index in (1, 5, 6):
                        clients[index] = _client(tmp_path, ca, ca_key, 'recipient-' + str(index))
                for index, entry in enumerate(entries):
                    role, slot = entry.principal.role, entry.principal.slot
                    cert = clients[index][1] if index in clients else None
                    client_pin = (
                        sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
                        if cert
                        else format(index + 20, '064x')
                    )
                    spki = (
                        sha256(
                            x509.load_pem_x509_certificate(cert.read_bytes())
                            .public_key()
                            .public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
                        ).hexdigest()
                        if cert
                        else format(index + 30, '064x')
                    )
                    policy = browser.policy_payload(
                        adapter.roster,
                        entry,
                        client_pin=client_pin,
                        client_spki=spki,
                        ca_pin=ca_pin,
                        port=25000 + index,
                        issued=now,
                    )
                    path = records / ('browser-' + role + ('-' + str(slot) if role == 'custodian' else '') + '.json')
                    path.write_bytes(
                        public.canonical({'payload': policy, 'signature': owner.sign(public.canonical(policy)).hex()})
                    )
                    path.chmod(0o600)
                browser_cohort = browser.RecipientBrowserCohort(adapter)
            gate = identity.CustodianGate(adapter.roster)
            req = native.Request(project, source, nonce, 'd' * 32, 'custodian-delivery', 2, 2)
            tls = https.create_local_certificate(tmp_path / 'tls')
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_verify_locations(cafile=str(tls.certificate))
            if browser_cohort:
                ctx.load_cert_chain(owner_cert, owner_key)
            material = bytearray(b'VEVTVC1PTkxZLVNIQVJF')
            with https.ProtectedInstallerUI(tls, tls.fingerprint, 'http://127.0.0.1:54321') as ui:
                ui.bind_native_authenticator(adapter, recipient_browser_cohort=browser_cohort)
                # Existing strict TLS browser acceptance remains a separate
                # platform gate. This lab exercises the actual HTTPS wire.
                ui.prepare_browser_trust(trust.WindowsTLSReadback(ui.origin, tls.fingerprint, 'Root', now), nonce, now)
                thread = Thread(target=ui.server.serve_forever, daemon=True)
                thread.start()
                try:
                    url = urlsplit(ui.origin)
                    conn = HTTPSConnection(url.hostname, url.port, context=ctx, timeout=20)

                    def post(path, fields, cookie='', origin=None):
                        headers = {'Origin': origin or ui.origin, 'Content-Type': 'application/x-www-form-urlencoded'}
                        if cookie:
                            headers['Cookie'] = cookie
                        conn.request('POST', path, urlencode(fields), headers)
                        response = conn.getresponse()
                        return response.status, dict(response.getheaders()), response.read()

                    def pair():
                        status, headers, _ = post('/pair', {'claim': ui.claim}, origin=ui.public_origin)
                        assert status == 303
                        return headers['Set-Cookie'].split(';')[0]

                    cookie = pair()
                    assert (
                        post('/trust-ack', {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'action': 'verify'}, cookie)[0]
                        == 303
                    )
                    ui.take_browser_trust(nonce)
                    if five_key:
                        from scripts.devcontainer.native_five_key_credential_sequence import FiveKeyCredentialSequence
                        from tests.unit.test_native_five_key_credential_sequence_4800 import scope

                        sequence = FiveKeyCredentialSequence(
                            scope(), offer_fingerprint='f' * 64, lifecycle_ref=nonce + '7' * 32
                        )
                        controller_conn = conn
                        for index in (3, 5, 6, 1):
                            request = sequence.begin()
                            ui.prepare_bound(request, gate)
                            conn = controller_conn
                            assert post('/pair', {'claim': ui.claim}, origin=ui.public_origin)[0] == 403
                            recipient_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                            recipient_ctx.load_verify_locations(cafile=str(tls.certificate))
                            key, certificate = clients[index]
                            recipient_ctx.load_cert_chain(certificate, key)
                            conn = HTTPSConnection(url.hostname, url.port, context=recipient_ctx, timeout=20)
                            cookie = pair()
                            # Knowing a valid cookie cannot compensate for the wrong enrolled client.
                            controller_conn.request('GET', '/', headers={'Cookie': cookie})
                            response = controller_conn.getresponse()
                            assert response.status == 403
                            response.read()
                            conn.request('GET', '/', headers={'Cookie': cookie})
                            response = conn.getresponse()
                            markup = response.read()
                            assert response.status == 200 and b'Confirm Designated Identity' in markup
                            assert b'type="password"' not in markup
                            exchanges[index].send('serve')
                            assert (
                                post(
                                    '/native-identity',
                                    {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'action': 'verify'},
                                    cookie,
                                )[0]
                                == 303
                            )
                            exchanges[index].send('approve')
                            import time

                            until = time.monotonic() + 5
                            while ui.phase == 'identity-review' and time.monotonic() < until:
                                time.sleep(0.02)
                            assert ui.phase == 'input'
                            value = (
                                'VEVTVC1PTkxZLVNIQVJF' if request.kind == 'custodian-share' else 'fixture-only-password'
                            )
                            fields = {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'value': value}
                            controller_conn.request(
                                'POST',
                                '/submit',
                                urlencode(fields),
                                {
                                    'Origin': ui.origin,
                                    'Cookie': cookie,
                                    'Content-Type': 'application/x-www-form-urlencoded',
                                },
                            )
                            response = controller_conn.getresponse()
                            assert response.status == 403
                            response.read()
                            assert post('/submit', fields, cookie)[0] == 303
                            assert post('/submit', fields, cookie)[0] == 409
                            conn.request('GET', '/', headers={'Cookie': cookie})
                            response = conn.getresponse()
                            assert response.status == 200 and value.encode() not in response.read()
                            received = ui.take(request.kind, request.ordinal)
                            assert received == bytearray(value.encode())
                            received[:] = b'\0' * len(received)
                            sequence.complete(request)
                            conn.close()
                        assert sequence.complete_all
                        controller_conn.close()
                        return
                    ui.next_share_delivery = 2
                    ui.prepare_bound(req, gate, share=material)
                    if browser_cohort:
                        # Controller/owner cert cannot redeem the exact custodian
                        # pairing token, even though it knows the token.
                        assert post('/pair', {'claim': ui.claim}, origin=ui.public_origin)[0] == 403
                        recipient_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                        recipient_ctx.load_verify_locations(cafile=str(tls.certificate))
                        recipient_ctx.load_cert_chain(recipient_cert, recipient_key)
                        controller_conn = conn
                        conn = HTTPSConnection(url.hostname, url.port, context=recipient_ctx, timeout=20)
                    cookie = pair()
                    if browser_cohort:
                        controller_conn.request('GET', '/', headers={'Cookie': cookie})
                        resp = controller_conn.getresponse()
                        assert resp.status == 403 and bytes(material) not in resp.read()
                    conn.request('GET', '/', headers={'Cookie': cookie})
                    response = conn.getresponse()
                    body = response.read()
                    assert response.status == 200 and b'Confirm Designated Identity' in body
                    assert b'data-challenge' not in body and bytes(material) not in body
                    assert (
                        post(
                            '/identity-proof', {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'proof': 'foreign'}, cookie
                        )[0]
                        == 409
                    )
                    exchanges[selected].send('serve')
                    status, _, _ = post(
                        '/native-identity', {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'action': 'verify'}, cookie
                    )
                    if fault == 'none':
                        assert status == 303
                        if browser_cohort:
                            conn.request('GET', '/', headers={'Cookie': cookie})
                            pending = conn.getresponse()
                            assert pending.status == 200 and b'Open Independent Approval' in pending.read()
                            exchanges[selected].send('approve')
                            import time

                            until = time.monotonic() + 5
                            while ui.phase == 'identity-review' and time.monotonic() < until:
                                time.sleep(0.02)
                            assert ui.phase == 'share'
                        if browser_cohort:
                            controller_conn.request('GET', '/', headers={'Cookie': cookie})
                            resp = controller_conn.getresponse()
                            assert resp.status == 403 and bytes(material) not in resp.read()
                            controller_conn.request(
                                'POST',
                                '/ack',
                                urlencode({'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'action': 'ack'}),
                                {
                                    'Origin': ui.origin,
                                    'Cookie': cookie,
                                    'Content-Type': 'application/x-www-form-urlencoded',
                                },
                            )
                            resp = controller_conn.getresponse()
                            assert resp.status == 403
                            resp.read()
                        conn.request('GET', '/', headers={'Cookie': cookie})
                        response = conn.getresponse()
                        assert response.status == 200 and bytes(material) in response.read()
                        assert (
                            post('/ack', {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'action': 'ack'}, cookie)[0]
                            == 303
                        )
                        assert ui.take_share_ack(2) is True
                        if browser_cohort:
                            # The owner stage must require the opposite exact
                            # identity, not merely any enrolled browser cert.
                            owner_request = native.Request(project, source, nonce, 'e' * 32, 'admin-password', 0, 6)
                            ui.prepare_bound(owner_request, gate)
                            assert post('/pair', {'claim': ui.claim}, origin=ui.public_origin)[0] == 403
                            recipient_conn = conn
                            conn = controller_conn
                            owner_cookie = pair()
                            exchanges[0].send('serve')
                            assert (
                                post(
                                    '/native-identity',
                                    {'csrf': ui.csrf, 'prompt': ui.prompt_nonce, 'action': 'verify'},
                                    owner_cookie,
                                )[0]
                                == 303
                            )
                            conn.request('GET', '/', headers={'Cookie': owner_cookie})
                            pending = conn.getresponse()
                            assert pending.status == 200 and b'Open Independent Approval' in pending.read()
                            exchanges[0].send('approve')
                            until = time.monotonic() + 5
                            while ui.phase == 'identity-review' and time.monotonic() < until:
                                time.sleep(0.02)
                            assert ui.phase == 'input'
                            recipient_conn.request('GET', '/', headers={'Cookie': owner_cookie})
                            resp = recipient_conn.getresponse()
                            assert resp.status == 403
                            resp.read()
                            fields = {
                                'csrf': ui.csrf,
                                'prompt': ui.prompt_nonce,
                                'value': 'only-fixture-password',
                                'confirmation': 'only-fixture-password',
                            }
                            recipient_conn.request(
                                'POST',
                                '/submit',
                                urlencode(fields),
                                {
                                    'Origin': ui.origin,
                                    'Cookie': owner_cookie,
                                    'Content-Type': 'application/x-www-form-urlencoded',
                                },
                            )
                            resp = recipient_conn.getresponse()
                            assert resp.status == 403
                            resp.read()
                            assert post('/submit', fields, owner_cookie)[0] == 303
                            assert ui.take('admin-password', 0) == bytearray(b'only-fixture-password')
                    else:
                        assert status == 403
                        assert ui.phase == 'aborted' and not any(material)
                finally:
                    ui.server.shutdown()
                    thread.join(5)
        finally:
            for parent, proc in zip(exchanges, processes, strict=True):
                parent.close()
                proc.join(0.1)
                if proc.is_alive():
                    proc.terminate()
                    proc.join(3)


def test_existing_recipient_agent_signs_only_its_selected_ed25519_key(tmp_path):
    import os
    import subprocess
    import time

    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer import fresh_local_authenticator as local

    # Test-only key and agent in a disposable private directory. Production
    # code never reads or exports a signing private key.
    folder = tmp_path / 'agent'
    folder.mkdir(mode=0o700)
    sock = folder / 'agent.sock'
    key = folder / 'lab-key'
    subprocess.run(
        ['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)], check=True, stdout=subprocess.DEVNULL
    )
    public_key = serialization.load_ssh_public_key(key.with_suffix('.pub').read_bytes())
    pin = public_key.public_bytes_raw().hex()
    agent = subprocess.Popen(['ssh-agent', '-D', '-a', str(sock)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 5
        while not sock.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sock.exists()
        subprocess.run(
            ['ssh-add', str(key)],
            env={**os.environ, 'SSH_AUTH_SOCK': str(sock)},
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        statement = b'fixture-only signed installer proof'
        signature = local.sign_with_existing_agent(agent_socket=sock, key_pin=pin, statement=statement)
        public_key.verify(signature, statement)
        with pytest.raises(ValueError):
            local.sign_with_existing_agent(agent_socket=sock, key_pin='f' * 64, statement=statement)
    finally:
        agent.terminate()
        agent.wait(5)


def test_independent_native_approval_page_requires_exact_csrf_and_request():
    from http.client import HTTPConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    now = datetime.now(UTC)
    with InstallerUI() as ui:
        ui.await_native_proof(
            {
                'role': 'custodian',
                'slot': 2,
                'purpose': 'decrypt-own-envelope',
                'challenge_sha256': 'a' * 64,
                'expires_at': (now + timedelta(seconds=45)).isoformat(),
            },
            now,
        )
        thread = Thread(target=ui.server.serve_forever, daemon=True)
        thread.start()
        try:
            url = urlsplit(ui.url)
            conn = HTTPConnection(url.hostname, url.port, timeout=3)
            conn.request('GET', url.path)
            result = conn.getresponse()
            cookie = result.getheader('Set-Cookie').split(';')[0]
            result.read()
            conn.request('GET', '/', headers={'Cookie': cookie})
            result = conn.getresponse()
            assert result.status == 200 and b'Approve Request' in result.read()

            def post(csrf, fingerprint):
                conn.request(
                    'POST',
                    '/',
                    urlencode({'csrf': csrf, 'fingerprint': fingerprint, 'action': 'approve-native-proof'}),
                    {'Origin': ui.origin, 'Cookie': cookie, 'Content-Type': 'application/x-www-form-urlencoded'},
                )
                result = conn.getresponse()
                result.read()
                return result.status

            assert post('wrong', 'a' * 64) == 403
            assert post(ui.csrf, 'b' * 64) == 409
            assert ui.native_proof_approval is None
            assert post(ui.csrf, 'a' * 64) == 303
            assert ui.native_proof_approval is True
            assert post(ui.csrf, 'a' * 64) == 409
        finally:
            ui.server.shutdown()
            thread.join(3)


@pytest.mark.parametrize('approved', [True, False])
def test_native_recipient_answer_requires_own_approval_and_exact_controller_uid(monkeypatch, approved):
    import multiprocessing
    import os
    import socket
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace

    from scripts.devcontainer import fresh_installer_native_input as native
    from scripts.devcontainer import fresh_local_authenticator as local

    if os.geteuid() != 0:
        pytest.skip('requires disposable root-owned namespace fixture')
    monkeypatch.setattr(local.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name=f'lab-{uid}'))
    mp = multiprocessing.get_context('fork')
    with TemporaryDirectory(prefix='kaori-answer-', dir='/dev/shm') as temp:
        folder = Path(temp)
        folder.chmod(0o750)
        os.chown(folder, 61001, 61001)
        claims = folder / 'claims'
        claims.mkdir(mode=0o700)
        os.chown(claims, 61001, 61001)
        endpoint = folder / 'peer.sock'
        p, c = mp.Pipe()

        def signer(pipe):
            os.setgid(61001)
            os.setuid(61001)
            key = Ed25519PrivateKey.generate()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(endpoint))
                endpoint.chmod(0o660)
                listener.listen(1)
                info = endpoint.stat()
                pipe.send((key.public_key().public_bytes_raw().hex(), info.st_dev, info.st_ino))
                value, principals, now, project, source, nonce, digest = pipe.recv()
                roster = identity.QualifiedRoster(
                    project, source, nonce, principals, (2, 4, 5), now, digest, lambda principal: principal
                )
                connection, _ = listener.accept()
                try:
                    with connection:
                        local.answer_native_request(
                            connection,
                            value,
                            controller_uid=61002,
                            qualify_roster=lambda: roster,
                            qualify_enrollment=lambda _: value,
                            claim_directory=folder / 'claims',
                            approve=lambda summary: (
                                approved
                                and summary['role'] == 'owner'
                                and summary['purpose'] == 'authorize-protected-input'
                            ),
                            sign=key.sign,
                            clock=lambda: datetime.now(UTC),
                        )
                    pipe.send('approved')
                except ValueError:
                    pipe.send('refused')

        proc = mp.Process(target=signer, args=(c,), daemon=True)
        proc.start()
        c.close()
        try:
            assert p.poll(4)
            pin, device, inode = p.recv()
            now = datetime.now(UTC)
            project = 'kaori-dev-fresh-vscode-' + 'a' * 16
            source, nonce = 'b' * 40, 'c' * 32
            authority = Ed25519PrivateKey.generate()
            row = local.enrollment_payload(
                project,
                source,
                nonce,
                'owner',
                0,
                61001,
                'lab-61001',
                pin,
                str(endpoint),
                device,
                inode,
                61001,
                now,
                encryption_fingerprint='A' * 40,
                encryption_key_sha256='b' * 64,
                escrow_receipt_sha256='e' * 64,
            )
            value = local.read_enrollment(
                public.canonical({'payload': row, 'signature': authority.sign(public.canonical(row)).hex()}),
                authority.public_key().public_bytes_raw(),
                project=project,
                source=source,
                session_nonce=nonce,
                now=now,
            )
            principals = (value.principal,) + tuple(
                identity.Principal(role, slot, format(i + 1, '064x'), format(i + 2, '064x'), format(i + 3, '064x'))
                for i, (role, slot) in enumerate(identity.ROLES[1:])
            )
            digest = 'e' * 64
            roster = identity.QualifiedRoster(
                project, source, nonce, principals, (2, 4, 5), now, digest, lambda principal: principal
            )
            gate = identity.CustodianGate(roster)
            req = native.Request(project, source, nonce, 'f' * 32, 'admin-password', 0, 6)
            challenge = gate.begin(
                req, origin='https://127.0.0.1:54888', browser_session_sha256='1' * 64, prompt_nonce='2' * 32, now=now
            )
            proof = gate.proof_payload(challenge, now)
            p.send((value, principals, now, project, source, nonce, digest))
            result, client = mp.Pipe()

            def request(pipe):
                os.setgroups([61001])
                os.setgid(61002)
                os.setuid(61002)
                try:
                    wire = local.authenticate(
                        value, challenge, proof, clock=lambda: datetime.now(UTC), qualify=lambda principal: principal
                    )
                    pipe.send(wire)
                except ValueError:
                    pipe.send(None)

            requester = mp.Process(target=request, args=(client,), daemon=True)
            requester.start()
            client.close()
            assert result.poll(10)
            wire = result.recv()
            requester.join(3)
            assert not requester.is_alive() and requester.exitcode == 0
            assert p.poll(5) and p.recv() == ('approved' if approved else 'refused')
            if approved:
                assert gate.authorize(challenge, wire, now=datetime.now(UTC)) == challenge.fingerprint
            else:
                assert wire is None
        finally:
            p.close()
            proc.join(1)
            if proc.is_alive():
                proc.terminate()
                proc.join(3)


def test_default_browser_approval_and_unqualified_local_agent_refuse():
    from scripts.devcontainer import fresh_local_authenticator as local

    assert local.approve_in_recipient_browser({}) is False
    with pytest.raises(ValueError):
        local.answer_with_local_agent(
            None,
            None,
            controller_uid=1001,
            qualify_roster=None,
            qualify_enrollment=None,
            agent_socket=None,
            clock=None,
            claim_directory=None,
        )


def test_native_claim_survives_new_call_and_reissued_challenge(tmp_path):
    from scripts.devcontainer import fresh_local_authenticator as local

    claims = tmp_path / 'claims'
    claims.mkdir(mode=0o700)
    scope = {'project': 'lab', 'request_nonce': 'd' * 32}
    local._claim_native_request(claims, 'a' * 64, scope)
    with pytest.raises(FileExistsError):
        local._claim_native_request(claims, 'a' * 64, scope)
    with pytest.raises(FileExistsError):
        local._claim_native_request(claims, 'b' * 64, scope)
    assert len(list(claims.iterdir())) == 1
