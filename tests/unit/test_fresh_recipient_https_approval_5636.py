"""Actual TLS client authentication plus affirmative independent approval."""

import re
import socket
import ssl
import subprocess
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPSConnection
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_installer_https as https
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_recipient_https_approval as approval


def _openssl(*args):
    subprocess.run(['openssl', *map(str, args)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _client(folder, ca, ca_key, name):
    key, csr, cert = [folder / (name + ending) for ending in ('.key', '.csr', '.crt')]
    _openssl('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=' + name, '-keyout', key, '-out', csr)
    ext = folder / 'client.ext'
    ext.write_text('basicConstraints=CA:FALSE\nextendedKeyUsage=clientAuth\nkeyUsage=digitalSignature\n')
    _openssl(
        'x509',
        '-req',
        '-in',
        csr,
        '-CA',
        ca,
        '-CAkey',
        ca_key,
        '-CAcreateserial',
        '-days',
        '1',
        '-extfile',
        ext,
        '-out',
        cert,
    )
    return key, cert


@pytest.mark.parametrize('decision', ['approve', 'decline'])
def test_actual_recipient_https_rejects_foreign_cert_and_wrong_post(tmp_path, decision):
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
    key, cert = _client(tmp_path, ca, ca_key, 'recipient')
    foreign_key, foreign_cert = _client(tmp_path, ca, ca_key, 'other')
    tls = https.create_local_certificate(tmp_path / 'tls')
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    owner = Ed25519PrivateKey.generate()
    pin = owner.public_key().public_bytes_raw()
    now = datetime.now(UTC)
    p = identity.Principal('owner', 0, 'a' * 64, 'b' * 64, 'c' * 64)
    value = SimpleNamespace(principal=p)
    principals = (p,) + tuple(
        identity.Principal(role, slot, format(i + 2, '064x'), format(i + 3, '064x'), format(i + 4, '064x'))
        for i, (role, slot) in enumerate(identity.ROLES[1:])
    )
    values = {principal: SimpleNamespace(principal=principal) for principal in principals}
    values[p] = value
    roster = identity.QualifiedRoster(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        'b' * 40,
        'c' * 32,
        principals,
        (1, 2, 3),
        now,
        'd' * 64,
        lambda principal: principal,
    )
    row = approval.policy_payload(
        roster,
        value,
        client_pin=sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest(),
        client_spki=sha256(
            x509.load_pem_x509_certificate(cert.read_bytes())
            .public_key()
            .public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        ).hexdigest(),
        ca_pin=sha256(ssl.PEM_cert_to_DER_cert(ca.read_text())).hexdigest(),
        port=port,
        issued=now,
    )

    def sign(row):
        return public.canonical({'payload': row, 'signature': owner.sign(public.canonical(row)).hex()})

    others = tuple(
        approval.policy_payload(
            roster,
            values[principal],
            client_pin=format(i + 30, '064x'),
            client_spki=format(i + 40, '064x'),
            ca_pin=row['ca_sha256'],
            port=1025 + i if port > 1032 else 2040 + i,
            issued=now,
        )
        for i, principal in enumerate(principals[1:])
    )
    cohort = (sign(row),) + tuple(sign(record) for record in others)
    duplicate = (sign(row), sign(others[0] | {'client_spki_sha256': row['client_spki_sha256']})) + cohort[2:]
    with pytest.raises(ValueError):
        approval.RecipientHTTPSApproval(
            value=value,
            tls=tls,
            ca_pem=ca.read_text(),
            read_policy=lambda: duplicate,
            qualify_authority=lambda: pin,
            qualify_roster=lambda: roster,
            qualify_enrollment=lambda principal: values[principal],
            clock=lambda: datetime.now(UTC),
        )
    service = approval.RecipientHTTPSApproval(
        value=value,
        tls=tls,
        ca_pem=ca.read_text(),
        read_policy=lambda: cohort,
        qualify_authority=lambda: pin,
        qualify_roster=lambda: roster,
        qualify_enrollment=lambda principal: values[principal],
        clock=lambda: datetime.now(UTC),
    )
    summary = {k: row[k] for k in ('project', 'source', 'session_nonce', 'role', 'slot')}
    summary |= {
        'purpose': 'authorize-protected-input',
        'request_kind': 'admin-password',
        'request_ordinal': 0,
        'request_sequence': 6,
        'request_sha256': 'e' * 64,
        'challenge_sha256': 'f' * 64,
        'expires_at': (datetime.now(UTC) + timedelta(seconds=10)).isoformat(),
    }
    result = []
    worker = Thread(target=lambda: result.append(service(summary)), daemon=True)
    worker.start()

    def connection(client_key, client_cert):
        ctx = ssl.create_default_context(cafile=str(tls.certificate))
        if client_key is not None:
            ctx.load_cert_chain(client_cert, client_key)
        return HTTPSConnection('127.0.0.1', port, context=ctx, timeout=2)

    for _ in range(30):
        try:
            c = connection(foreign_key, foreign_cert)
            c.request('GET', '/')
            response = c.getresponse()
            assert response.status == 403
            response.read()
            break
        except ConnectionRefusedError:
            time.sleep(0.05)
    else:
        pytest.fail('recipient HTTPS never listening')
    with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
        c = connection(None, None)
        c.request('GET', '/')
        c.getresponse()
    c = connection(key, cert)
    c.request('GET', '/')
    response = c.getresponse()
    assert response.status == 200
    body = response.read().decode()
    csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', body).group(1)
    assert 'Confirm Your Request' in body and 'admin-password' in body
    for origin, token, expected_status in [
        ('https://wrong', csrf, 403),
        (service.origin, 'bad', 403),
        (service.origin, csrf, 200),
    ]:
        c.request(
            'POST',
            '/',
            urlencode({'csrf': token, 'decision': decision}),
            {'Origin': origin, 'Content-Type': 'application/x-www-form-urlencoded'},
        )
        response = c.getresponse()
        assert response.status == expected_status
        response.read()
    worker.join(5)
    assert result == [decision == 'approve']
