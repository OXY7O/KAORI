"""Recipient-only HTTPS approval. No launcher, bearer link, or implicit assent.

The deployment owner independently admits the recipient browser client
certificate, its issuing CA, exact native enrollment and endpoint. The
recipient browser owns its client private key; the installer does not read it.
A client certificate is an authenticated session, not WebAuthn user verification.
The affirmative decision is a distinct, purpose-bound browser POST.
"""

from __future__ import annotations

import hashlib
import html
import re
import secrets
import ssl
from datetime import timedelta
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_installer_https as https
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope


def _deny():
    return ValueError('Recipient HTTPS approval not admitted')


def policy_payload(roster, value, *, client_pin, client_spki, ca_pin, port, issued):
    if (
        value.principal not in roster.principals
        or roster.qualify_principal(value.principal) != value.principal
        or not all(type(p) is str and re.fullmatch(r'[a-f0-9]{64}', p) for p in (client_pin, client_spki, ca_pin))
        or client_pin == ca_pin
        or type(port) is not int
        or not 1024 <= port <= 65535
        or issued.utcoffset() != timedelta(0)
        or not roster.issued <= issued < roster.issued + identity.ROSTER_WINDOW
    ):
        raise _deny()
    return {
        'schema': 'kaori.fresh_recipient_https_approval.v1',
        'project': roster.project,
        'source': roster.source,
        'session_nonce': roster.session_nonce,
        'roster_sha256': roster.fingerprint,
        'enrollment_sha256': value.principal.enrollment_sha256,
        'role': value.principal.role,
        'slot': value.principal.slot,
        'client_sha256': client_pin,
        'client_spki_sha256': client_spki,
        'ca_sha256': ca_pin,
        'origin': f'https://127.0.0.1:{port}',
        'issued_at': issued.isoformat(),
        'expires_at': (roster.issued + identity.ROSTER_WINDOW).isoformat(),
        **public.FLAGS,
    }


def qualified_policy_cohort(read_policy, pin, qualify_roster, qualify_enrollment, clock):
    cohort = read_policy()
    roster = qualify_roster()
    if (
        type(cohort) is not tuple
        or len(cohort) != 7
        or type(roster) is not identity.QualifiedRoster
        or tuple((p.role, p.slot) for p in roster.principals) != identity.ROLES
    ):
        raise _deny()
    rows = []
    for wire, principal in zip(cohort, roster.principals, strict=True):
        if type(wire) is not bytes or not 0 < len(wire) <= 4096:
            raise _deny()
        row = _verify_envelope(wire, pin)
        issued, expires = _time(row['issued_at']), _time(row['expires_at'])
        enrollment = qualify_enrollment(principal)
        if (
            enrollment.principal != principal
            or not issued <= clock() < expires
            or row
            != policy_payload(
                roster,
                enrollment,
                client_pin=row['client_sha256'],
                client_spki=row['client_spki_sha256'],
                ca_pin=row['ca_sha256'],
                port=int(row['origin'].rsplit(':', 1)[1]),
                issued=issued,
            )
        ):
            raise _deny()
        rows.append(row)
    if any(len({row[k] for row in rows}) != 7 for k in ('client_sha256', 'client_spki_sha256', 'origin')):
        raise _deny()
    return cohort, roster, tuple(rows)


def certificate_matches(cert, row):
    try:
        return (
            type(cert) is bytes
            and hashlib.sha256(cert).hexdigest() == row['client_sha256']
            and hashlib.sha256(
                x509.load_der_x509_certificate(cert)
                .public_key()
                .public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
            ).hexdigest()
            == row['client_spki_sha256']
        )
    except Exception:
        return False


class RecipientBrowserCohort:
    """Controller-side exact public cohort. Private recipient keys never enter it."""

    def __init__(self, adapter):
        from scripts.devcontainer.fresh_local_authenticator import NativeAuthenticator

        if type(adapter) is not NativeAuthenticator:
            raise _deny()
        self.adapter = adapter
        self.cohort, self.roster, self.rows = self._current()
        self.ca_pem = self._ca_bundle()

    def _current(self):
        a = self.adapter

        def read():
            return tuple(
                a._read('browser-' + role + ('-' + str(slot) if role == 'custodian' else '') + '.json')
                for role, slot in identity.ROLES
            )

        return qualified_policy_cohort(
            read,
            a.qualify_authority(),
            a.qualify_roster,
            lambda principal: next(v for v in a._entries if v.principal == a.qualify_principal(principal)),
            a.clock,
        )

    def _ca_bundle(self):
        blocks = []
        for pin in sorted({row['ca_sha256'] for row in self.rows}):
            pem = self.adapter._read('browser-ca-' + pin + '.pem').decode('ascii')
            if (
                pem.count('-----BEGIN CERTIFICATE-----') != 1
                or hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() != pin
            ):
                raise _deny()
            blocks.append(pem)
        return '\n'.join(blocks)

    def require_current(self):
        if self._current() != (self.cohort, self.roster, self.rows) or self._ca_bundle() != self.ca_pem:
            raise _deny()

    def matches(self, principal, cert):
        self.require_current()
        row = self.rows[self.roster.principals.index(principal)]
        return certificate_matches(cert, row)

    def origin_for(self, principal):
        self.require_current()
        return self.rows[self.roster.principals.index(principal)]['origin']


class RecipientHTTPSApproval:
    """An explicitly admitted fixed HTTPS port, independently read each time.

    read_policy must return the exact owner-signed seven-recipient cohort; it cannot
    manufacture authority. Browser navigation uses the nonsecret fixed origin,
    never an argv bearer capability. No default exists for WSL or other hosts.
    """

    def __init__(
        self, *, value, tls, ca_pem, read_policy, qualify_authority, qualify_roster, qualify_enrollment, clock
    ):
        self.value, self.tls, self.ca_pem = value, tls, ca_pem
        self.read_policy, self.qualify_authority = read_policy, qualify_authority
        self.qualify_roster, self.qualify_enrollment, self.clock = qualify_roster, qualify_enrollment, clock
        self.pin = qualify_authority()
        if type(self.pin) is not bytes or len(self.pin) != 32 or type(ca_pem) is not str:
            raise _deny()
        self.ca_pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca_pem)).hexdigest()
        self.policy = self._current()
        self.origin = self.policy['origin']

    def _current(self):
        if self.qualify_authority() != self.pin or self.qualify_enrollment(self.value.principal) != self.value:
            raise _deny()
        cohort, roster, rows = qualified_policy_cohort(
            self.read_policy, self.pin, self.qualify_roster, self.qualify_enrollment, self.clock
        )
        if getattr(self, '_cohort', cohort) != cohort:
            raise _deny()
        self._cohort = cohort
        row = rows[roster.principals.index(self.value.principal)]
        if row['ca_sha256'] != self.ca_pin or getattr(self, 'policy', row) != row:
            raise _deny()
        return row

    def __call__(self, summary):
        try:
            row = self._current()
            expected = {k: row[k] for k in ('project', 'source', 'session_nonce', 'role', 'slot')}
            if type(summary) is not dict or any(summary.get(k) != v for k, v in expected.items()):
                raise _deny()
            common = set(expected) | {'purpose', 'challenge_sha256', 'expires_at'}
            if summary['purpose'] == 'authorize-protected-input':
                details = {'request_kind', 'request_ordinal', 'request_sequence', 'request_sha256'}
            elif summary['purpose'] == 'decrypt-own-envelope':
                details = {'dispatch_sha256', 'completion_sha256', 'ciphertext_sha256'}
            else:
                raise _deny()
            expire = _time(summary['expires_at'])
            if (
                set(summary) != common | details
                or not self.clock() < expire <= self.clock() + identity.PROOF_WINDOW
                or re.fullmatch(r'[a-f0-9]{64}', summary['challenge_sha256']) is None
            ):
                raise _deny()
            context = https._context(self.tls, self.tls.fingerprint)
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(cadata=self.ca_pem)
            csrf = secrets.token_hex(32)
            decision = None
            port = int(self.origin.rsplit(':', 1)[1])
            outer = self

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def send(self, status, body=b''):
                    self.send_response(status)
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header(
                        'Content-Security-Policy',
                        "default-src 'none'; form-action 'self'; frame-ancestors 'none'; style-src 'unsafe-inline'",
                    )
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.send_header('Referrer-Policy', 'no-referrer')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def bound(self):
                    cert = self.connection.getpeercert(binary_form=True)
                    return (
                        certificate_matches(cert, row)
                        and outer._current() == row
                        and outer.clock() < expire
                        and self.path == '/'
                        and self.headers.get('Host') == f'127.0.0.1:{port}'
                    )

                def do_GET(self):
                    if not self.bound():
                        self.send(403)
                        return
                    info = ''.join(
                        '<dt>' + html.escape(k.replace('_', ' ').title()) + '</dt><dd>' + html.escape(str(v)) + '</dd>'
                        for k, v in summary.items()
                    )
                    body = (
                        '<!doctype html><html lang="en"><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<title>KAORI | Confirm Your Request</title><style>'
                        + https.PROTECTED_CSS
                        + '</style><main><section class="card"><h1>Confirm Your Request</h1>'
                        '<p>Review the designated recipient and exact setup operation. '
                        'This does not authorize another recipient or execution.</p><dl>'
                        + info
                        + '</dl><form method="post"><input type="hidden" name="csrf" value="'
                        + csrf
                        + '"><button name="decision" value="approve">Approve Request</button> '
                        '<button name="decision" value="decline">Decline</button></form></section></main></html>'
                    )
                    self.send(200, body.encode())

                def do_POST(self):
                    nonlocal decision
                    if (
                        not self.bound()
                        or decision is not None
                        or self.headers.get('Origin') != outer.origin
                        or self.headers.get_content_type() != 'application/x-www-form-urlencoded'
                    ):
                        self.send(403)
                        return
                    try:
                        size = int(self.headers.get('Content-Length', '0'))
                        if not 0 < size <= 512:
                            raise _deny()
                        data = parse_qs(self.rfile.read(size).decode('ascii'), strict_parsing=True)
                        if (
                            set(data) != {'csrf', 'decision'}
                            or data['csrf'] != [csrf]
                            or data['decision'] not in (['approve'], ['decline'])
                        ):
                            raise _deny()
                    except Exception:
                        self.send(403)
                        return
                    if not self.bound():
                        self.send(403)
                        return
                    decision = data['decision'] == ['approve']
                    self.send(200, b'<!doctype html><title>KAORI</title><p>Decision recorded. Return to setup.</p>')

            with https.TLSServer(('127.0.0.1', port), Handler) as server:
                server.context = context
                server.timeout = 0.25
                while decision is None and self.clock() < expire:
                    self._current()
                    server.handle_request()
            return decision is True and self._current() == row and self.clock() < expire
        except Exception:
            return False
