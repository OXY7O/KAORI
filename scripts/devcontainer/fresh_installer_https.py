"""Local HTTPS credential input transport for the fresh installer.

The public wizard never handles secret material. This is a source-level
transport: the host must qualify the installation, arrange explicit trust for
the unique local leaf, and deliver the resulting one-shot input directly to its
bound native consumer. No trust-store modification, Docker or recovery action
is performed here. Python cannot guarantee memory zeroization; minimize the
lifetime and never persist or intentionally log submitted inputs.
"""
from __future__ import annotations

import base64
import hashlib
import html
import os
import re
import secrets
import ssl
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from scripts.devcontainer.fresh_native_custody_installer_ui import CSS

PROTECTED_CSS = CSS + """
label{display:block;font-size:14px;font-weight:650;margin-top:12px}
input[type=password]{width:100%;font:inherit;min-height:44px;margin-top:6px;padding:10px 12px;border:1px solid #dcd6e8;border-radius:9px;background:white;color:#211a32}
input[type=password]:focus-visible{outline:3px solid #ae8bff;outline-offset:2px}
@media(prefers-color-scheme:dark){input[type=password]{background:#20192d;color:#eee9f8;border-color:#564768}}
"""
STYLE_HASH = base64.b64encode(hashlib.sha256(PROTECTED_CSS.encode()).digest()).decode('ascii')
WINDOW = 300
MAX_BODY = 4096
KINDS = {
    'browser-trust': ('Verify Secure Connection', 'Confirm this trusted local KAORI connection before protected setup.', False),
    'admin-password': ('Create Administrator Password', 'Choose the password for the initial administrator.', True),
    'recovery-password': ('Create Recovery Password', 'Choose the separate recovery operator password.', True),
    'recovery-proof-password': ('Confirm Recovery Password', 'Enter the recovery operator password to verify custody.', False),
    'custodian-share': ('Verify Recovery Share', 'The designated custodian enters their own original share.', False),
    'encrypted-recipient': ('Confirm Recovery Material', 'Verify your identity to hand off your encrypted recovery material.', False),
    'custodian-delivery': ('Receive Your Recovery Share', 'Only the designated custodian should view and retain this share.', False),
}


def _deny():
    return ValueError('Protected installer input unavailable; preserve target without retry')


@dataclass(frozen=True, slots=True, repr=False)
class LocalTLS:
    certificate: Path
    key: Path
    fingerprint: str


def _directory(path):
    if path.resolve(strict=True) != path:
        raise _deny()
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise _deny()
    return info


def _private_file(path):
    if path.resolve(strict=True) != path:
        raise _deny()
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 16384
    ):
        raise _deny()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _fingerprint(path):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text(encoding='ascii'))).hexdigest()


def _openssl(args):
    result = subprocess.run(['openssl', *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=False, timeout=30)
    if result.returncode or len(result.stdout) > 16384:
        raise _deny()
    return result.stdout


def create_local_certificate(directory: Path) -> LocalTLS:
    """Create one owner-only leaf/key; never add it to any trust store."""
    try:
        if directory.parent.resolve(strict=True) != directory.parent:
            raise _deny()
        directory.mkdir(mode=0o700, exist_ok=False)
        _directory(directory)
        cert, key = directory / 'localhost.crt', directory / 'localhost.key'
        # Precreate both exclusive files with restrictive permissions before OpenSSL writes.
        for path in (cert, key):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        _openssl(['req', '-x509', '-newkey', 'rsa:3072', '-nodes', '-sha256', '-days', '1',
                  '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1',
                  '-addext', 'basicConstraints=critical,CA:FALSE',
                  '-addext', 'keyUsage=critical,digitalSignature,keyEncipherment',
                  '-addext', 'extendedKeyUsage=serverAuth', '-keyout', str(key), '-out', str(cert)])
        _private_file(cert)
        _private_file(key)
        result = LocalTLS(cert, key, _fingerprint(cert))
        _context(result, result.fingerprint)
        return result
    except Exception:
        raise _deny() from None


def _context(tls, expected):
    try:
        if (
            type(tls) is not LocalTLS or type(expected) is not str
            or re.fullmatch(r'[a-f0-9]{64}', expected) is None
            or tls.fingerprint != expected or tls.certificate.parent != tls.key.parent
            or tls.certificate.name != 'localhost.crt' or tls.key.name != 'localhost.key'
        ):
            raise _deny()
        _directory(tls.certificate.parent)
        before = tuple(_private_file(p) for p in (tls.certificate, tls.key))
        if not secrets.compare_digest(_fingerprint(tls.certificate), expected):
            raise _deny()
        cert = str(tls.certificate)
        extensions = _openssl(['x509', '-in', cert, '-noout', '-ext', 'subjectAltName,basicConstraints,extendedKeyUsage'])
        if (
            b'DNS:localhost, IP Address:127.0.0.1' not in {row.strip() for row in extensions.splitlines()}
            or b'CA:FALSE' not in extensions or b'TLS Web Server Authentication' not in extensions
        ):
            raise _deny()
        _openssl(['x509', '-in', cert, '-noout', '-checkend', '60'])
        _openssl(['verify', '-CAfile', cert, cert])
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, str(tls.key))
        after = tuple(_private_file(p) for p in (tls.certificate, tls.key))
        if before != after or not secrets.compare_digest(_fingerprint(tls.certificate), expected):
            raise _deny()
        return context
    except Exception:
        raise _deny() from None


class TLSServer(HTTPServer):
    def handle_error(self, *_):
        # Transport failures must not expose request contents in a traceback.
        return

    def get_request(self):
        sock, address = super().get_request()
        try:
            sock.settimeout(5)
            return self.context.wrap_socket(sock, server_side=True), address
        except (OSError, ssl.SSLError):
            sock.close()
            raise


class ProtectedInstallerUI:
    def __init__(self, tls, expected_fingerprint, public_origin):
        if (
            type(public_origin) is not str
            or re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}', public_origin) is None
            or not 1024 <= int(public_origin.rsplit(':', 1)[1]) <= 65535
        ):
            raise _deny()
        context = _context(tls, expected_fingerprint)
        self.public_origin = public_origin
        self.fingerprint = expected_fingerprint
        self._browser_session = None
        self._browser_expires = 0.0
        self._pending_browser_session = None
        self._bound_request = self._identity_gate = self.identity_challenge = None
        self._encrypted_gate = self._encrypted_deliver = self._encrypted_qualify = self._encrypted_result = None
        self._auth_clock=lambda:datetime.now(UTC)
        self._native_authenticator=None
        self._recipient_browser_cohort=None
        self._native_pending=False
        self._existing_gate = self._existing_request = None
        self.lock = threading.RLock()
        self.kind = None
        self.ordinal = None
        self.value = None
        self.phase = 'idle'
        self.claim = self.session = self.csrf = self.prompt_nonce = None
        self.cookie = '__Host-kaori_setup_' + secrets.token_hex(8)
        self.deadline = 0.0
        self.next_share_delivery = 1
        self.server = TLSServer(('127.0.0.1', 0), ProtectedHandler)
        self.server.context = context
        self.server.wizard = self
        self.server.timeout = 0.4
        self.origin = f'https://127.0.0.1:{self.server.server_port}'

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.abort()
        self.server.server_close()

    def abort(self):
        with self.lock:
            if self.value is not None:
                self.value[:] = b'\0' * len(self.value)
            self.value = self.claim = self.session = self.csrf = self.prompt_nonce = None
            self.phase = 'aborted'
            self._native_pending=False
            self._browser_session = self._pending_browser_session = None
            self._browser_expires = 0.0
            if self._identity_gate is not None:
                self._identity_gate.abort()
            self._bound_request = self._identity_gate = self.identity_challenge = None
            if self._existing_gate is not None:
                self._existing_gate.abort()
            self._existing_request = None
            if self._encrypted_gate is not None:
                self._encrypted_gate.abort()
            self._encrypted_gate = self._encrypted_deliver = self._encrypted_qualify = self._encrypted_result = None

    def prepare(self, kind, ordinal):
        if self._existing_gate is not None or kind in {'custodian-delivery','browser-trust','encrypted-recipient'}:
            raise _deny()
        self._prepare(kind, ordinal)

    def _prepare(self, kind, ordinal):
        with self.lock:
            if (
                self.phase not in {'idle', 'consumed'}
                or kind not in KINDS or type(ordinal) is not int
                or (kind == 'custodian-share' and ordinal not in (1, 2, 3))
                or (kind == 'custodian-delivery' and ordinal not in (1, 2, 3, 4, 5))
                or (kind == 'encrypted-recipient' and ordinal not in (1,2,3,4,5,6))
                or (kind not in {'custodian-share', 'custodian-delivery','encrypted-recipient'} and ordinal != 0)
            ):
                raise _deny()
            self.kind, self.ordinal = kind, ordinal
            self._native_pending=False
            self.claim = secrets.token_urlsafe(32)
            self.session = secrets.token_urlsafe(32)
            self.csrf = secrets.token_urlsafe(32)
            self.prompt_nonce = secrets.token_hex(16)
            self.deadline = time.monotonic() + WINDOW
            self.phase = 'pair'

    def prepare_browser_trust(self,readback,session_nonce,now):
        from scripts.devcontainer.fresh_installer_trust import WindowsTLSReadback

        with self.lock:
            if (
                self._existing_gate is not None or type(readback) is not WindowsTLSReadback or readback.origin!=self.origin
                or readback.fingerprint!=self.fingerprint or readback.store not in {'Root','TrustedPeople'}
                or re.fullmatch(r'[a-f0-9]{32}',session_nonce) is None
                or type(now) is not datetime or now.utcoffset()!=timedelta(0)
                or not readback.observed_at<=now<readback.observed_at+timedelta(seconds=30)
            ):
                raise _deny()
            self._prepare('browser-trust',0)
            self._browser_session=None
            self._browser_expires=0.0
            self._pending_browser_session=session_nonce
            self.deadline=min(self.deadline,time.monotonic()+60)

    def take_browser_trust(self,session_nonce):
        with self.lock:
            if (
                not self.current() or self.kind!='browser-trust' or self.phase!='trust-acknowledged'
                or self._pending_browser_session!=session_nonce
            ):
                raise _deny()
            self._browser_session=session_nonce
            self._browser_expires=time.monotonic()+WINDOW
            self._pending_browser_session=None
            self.claim=self.session=self.csrf=self.prompt_nonce=None
            self.phase='consumed'

    def require_browser_trust(self,session_nonce):
        with self.lock:
            if self._browser_session!=session_nonce or not time.monotonic()<self._browser_expires:
                raise _deny()

    def bind_native_authenticator(self,authenticator,*,recipient_browser_cohort=None):
        from scripts.devcontainer.fresh_local_authenticator import NativeAuthenticator
        from scripts.devcontainer.fresh_recipient_https_approval import RecipientBrowserCohort

        with self.lock:
            if (self._existing_gate is not None or type(authenticator) is not NativeAuthenticator or self.phase not in {'idle','consumed'}
                    or self._native_authenticator is not None
                    or authenticator.qualify_roster()!=authenticator.roster):
                raise _deny()
            if recipient_browser_cohort is not None:
                if (type(recipient_browser_cohort) is not RecipientBrowserCohort
                        or recipient_browser_cohort.adapter is not authenticator):
                    raise _deny()
                recipient_browser_cohort.require_current()
                self.server.context.load_verify_locations(cadata=recipient_browser_cohort.ca_pem)
                self.server.context.verify_mode=ssl.CERT_REQUIRED
                self._recipient_browser_cohort=recipient_browser_cohort
            self._native_authenticator=authenticator

    def bind_existing_development_gate(self, gate):
        """After strict server TLS trust, require the exact native local client leaf."""
        from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate

        with self.lock:
            if (
                type(gate) is not ExistingDevelopmentCustodyGate or self.phase != 'consumed'
                or self._existing_gate is not None or self._bound_request is not None
                or self._encrypted_gate is not None or self._native_authenticator is not None
                or self._recipient_browser_cohort is not None
            ):
                raise _deny()
            gate.require_current()
            self.require_browser_trust(gate.session_nonce)
            self.server.context.load_verify_locations(cadata=gate.identity.certificate.decode('ascii'))
            self.server.context.verify_mode = ssl.CERT_REQUIRED
            self._existing_gate = gate

    def _existing_args(self):
        return dict(origin=self.origin, browser_session_sha256=hashlib.sha256(self.session.encode()).hexdigest(),
                    prompt_nonce=self.prompt_nonce)

    def prepare_existing_development(self, request, gate):
        """Never dispatch a fresh Request or another protected identity mode here."""
        from scripts.devcontainer.fresh_installer_native_input import FiveKeyInputRequest
        from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate

        with self.lock:
            try:
                if (type(request) is not FiveKeyInputRequest or type(gate) is not ExistingDevelopmentCustodyGate
                        or self._existing_gate is not gate or self._existing_request is not None):
                    raise _deny()
                self.require_browser_trust(request.session_nonce)
                self._prepare(request.kind, request.ordinal)
                self._existing_request = request
                gate.begin(request, **self._existing_args())
            except Exception:
                self.abort()
                raise _deny() from None

    def pair_existing_development(self, connection):
        if self._existing_gate is None or self._existing_request is None:
            raise _deny()
        self.require_browser_trust(self._existing_request.session_nonce)
        self._existing_gate.pair(self._existing_request, certificate_der=connection.getpeercert(binary_form=True),
                                 **self._existing_args())

    def _recipient_principal(self):
        cohort=self._recipient_browser_cohort
        if cohort is None:
            return None
        if self.kind=='browser-trust':
            return cohort.roster.principals[0]
        if self.identity_challenge is not None:
            if self._encrypted_gate is not None:
                return self.identity_challenge.enrollment.principal
            return self.identity_challenge.principal
        raise _deny()

    def recipient_browser_matches(self, connection):
        if self._existing_gate is not None:
            try:
                return self._existing_gate.matches(connection.getpeercert(binary_form=True))
            except Exception:
                return False
        if self._recipient_browser_cohort is None:
            return True
        try:
            return self._recipient_browser_cohort.matches(
                self._recipient_principal(),connection.getpeercert(binary_form=True))
        except Exception:
            return False

    def _authorize_native_identity(self):
        with self.lock:
            adapter=self._native_authenticator
            challenge=self.identity_challenge
            if self.phase!='identity-review' or not self.current() or adapter is None:
                raise _deny()
            if self._encrypted_gate is not None:
                gate=self._encrypted_gate
                roster=gate.roster
                proof=gate.proof_payload(challenge)
            else:
                gate=self._identity_gate
                if gate is None:
                    raise _deny()
                roster=gate._roster
                proof=gate.proof_payload(challenge,self._auth_clock())
            if adapter.qualify_roster()!=roster or adapter.roster!=roster:
                raise _deny()
        wire=adapter.proof(challenge,proof)
        with self.lock:
            if not self.current() or adapter.qualify_roster()!=roster or self.identity_challenge!=challenge:
                raise _deny()
            self._authorize_identity(wire)
            self._native_pending=False

    def start_native_identity(self):
        # The selected recipient HTTPS approval is independent. Release the
        # wizard HTTP request so the recipient can open the authenticated
        # approval page while the one native request is outstanding.
        if self._recipient_browser_cohort is None:
            self._authorize_native_identity()
            return
        with self.lock:
            if self._native_pending or self.phase!='identity-review' or not self.current():
                raise _deny()
            self._native_pending=True
            def perform():
                try:
                    self._authorize_native_identity()
                except Exception:
                    self.abort()
            threading.Thread(target=perform,daemon=True).start()

    def prepare_bound(self,request,gate,*,share=None):
        from scripts.devcontainer.fresh_custodian_identity import CustodianGate
        from scripts.devcontainer.fresh_installer_native_input import FiveKeyInputRequest, Request, _wire

        with self.lock:
            if (self._existing_gate is not None or type(request) not in (Request, FiveKeyInputRequest)
                    or request.sequence==0 or type(gate) is not CustodianGate):
                raise _deny()
            _wire(request)
            self.require_browser_trust(request.session_nonce)
            if request.kind=='custodian-delivery':
                self.prepare_share_delivery(request.ordinal,share)
            elif share is None:
                self.prepare(request.kind,request.ordinal)
            else:
                raise _deny()
            try:
                self._bound_request=request
                self._identity_gate=gate
                self.identity_challenge=gate.begin(request,origin=self.origin,
                    browser_session_sha256=hashlib.sha256(self.session.encode()).hexdigest(),
                    prompt_nonce=self.prompt_nonce,now=self._auth_clock())
            except Exception:
                self.abort()
                raise _deny() from None

    def prepare_encrypted_recipient(self,slot,gate,*,deliver,qualify_handoff):
        from scripts.devcontainer.fresh_encrypted_recipient import RecipientGate

        with self.lock:
            if self._existing_gate is not None or type(gate) is not RecipientGate or not callable(deliver) or not callable(qualify_handoff):
                raise _deny()
            self.require_browser_trust(gate.roster.session_nonce)
            self._prepare('encrypted-recipient',slot)
            try:
                self._encrypted_gate,self._encrypted_deliver,self._encrypted_qualify=gate,deliver,qualify_handoff
                self.identity_challenge=gate.begin(slot,origin=self.origin,
                    browser_session_sha256=hashlib.sha256(self.session.encode()).hexdigest(),prompt_nonce=self.prompt_nonce)
            except Exception:
                self.abort()
                raise _deny() from None

    def _authorize_encrypted(self,wire):
        gate=self._encrypted_gate
        challenge=self.identity_challenge
        self.require_browser_trust(gate.roster.session_nonce)
        def browser_current(bound):
            if (
                self._encrypted_gate is not gate or self.identity_challenge!=bound
                or self.phase not in {'identity-review','encrypted-handed-off'} or self.session is None
                or bound.origin!=self.origin or bound.prompt_nonce!=self.prompt_nonce
                or bound.browser_session_sha256!=hashlib.sha256(self.session.encode()).hexdigest()
                or time.monotonic()>=self.deadline
            ):
                raise _deny()
            self.require_browser_trust(gate.roster.session_nonce)

        result=gate.handoff(challenge,wire,origin=self.origin,
            browser_session_sha256=hashlib.sha256(self.session.encode()).hexdigest(),prompt_nonce=self.prompt_nonce,
            deliver=self._encrypted_deliver,qualify_handoff=self._encrypted_qualify,require_browser_current=browser_current)
        self.require_browser_trust(gate.roster.session_nonce)
        self._encrypted_result=result
        self.phase='encrypted-handed-off'
        if not self.current():
            raise _deny()

    def take_encrypted_handoff(self,slot):
        with self.lock:
            if not self.current() or self.phase!='encrypted-handed-off' or self.ordinal!=slot:
                raise _deny()
            try:
                value=self._encrypted_gate.require_handoff_current(self.identity_challenge,self._encrypted_result,finish=True)
            except Exception:
                self.abort()
                raise _deny() from None
            self.claim=self.session=self.csrf=self.prompt_nonce=self.identity_challenge=None
            self._encrypted_gate=self._encrypted_deliver=self._encrypted_qualify=self._encrypted_result=None
            self.phase='consumed'
            return value

    def _authorize_identity(self,wire):
        with self.lock:
            if self._encrypted_gate is not None:
                if self.phase!='identity-review' or not self.current():
                    raise _deny()
                return self._authorize_encrypted(wire)
            if (
                self.phase!='identity-review' or not self.current()
                or self._identity_gate is None or self.identity_challenge is None or self._bound_request is None
            ):
                raise _deny()
            request=self._bound_request
            self.require_browser_trust(request.session_nonce)
            self._identity_gate.authorize(self.identity_challenge,wire,now=self._auth_clock())
            self._identity_gate.consume_authorization(request,origin=self.origin,
                browser_session_sha256=hashlib.sha256(self.session.encode()).hexdigest(),
                prompt_nonce=self.prompt_nonce,now=self._auth_clock())
            if not self.current():
                raise _deny()
            self.require_browser_trust(request.session_nonce)
            self.phase='share' if self.kind=='custodian-delivery' else 'input'
            if not self.current():
                raise _deny()

    def _identity_current(self,*,finish=False):
        if self._existing_request is not None:
            operation = self._existing_gate.finish if finish else self._existing_gate.require_prompt
            operation(self._existing_request, **self._existing_args())
            return
        if self._bound_request is None:
            return
        if self._identity_gate is None:
            raise _deny()
        operation=self._identity_gate.finish_prompt if finish else self._identity_gate.require_prompt_current
        operation(self._bound_request,origin=self.origin,
                  browser_session_sha256=hashlib.sha256(self.session.encode()).hexdigest(),
                  prompt_nonce=self.prompt_nonce,clock=self._auth_clock)

    def prepare_share_delivery(self, ordinal, share):
        with self.lock:
            if self._existing_gate is not None or ordinal != self.next_share_delivery or type(share) is not bytearray or not 1 <= len(share) <= 1024 or re.fullmatch(rb'[A-Za-z0-9+/=]+', share) is None:
                raise _deny()
            self._prepare('custodian-delivery', ordinal)
            self.value = share

    def take_share_ack(self, ordinal):
        with self.lock:
            if not self.current() or self.phase != 'acknowledged' or (self.kind, self.ordinal) != ('custodian-delivery', ordinal):
                raise _deny()
            try:
                self._identity_current(finish=True)
            except Exception:
                self.abort()
                raise _deny() from None
            self.claim = self.session = self.csrf = self.prompt_nonce = None
            self.phase = 'consumed'
            self._bound_request = self._identity_gate = self.identity_challenge = None
            self.next_share_delivery += 1
            return True

    def current(self):
        if self._existing_request is not None:
            try:
                self.require_browser_trust(self._existing_request.session_nonce)
                if self.phase == 'pair':
                    self._existing_gate.require_pending(self._existing_request, **self._existing_args())
                else:
                    self._identity_current()
            except Exception:
                self.abort()
                return False
        if self._recipient_browser_cohort is not None:
            try:
                self._recipient_browser_cohort.require_current()
            except Exception:
                self.abort()
                return False
        if self._encrypted_gate is not None:
            try:
                self.require_browser_trust(self._encrypted_gate.roster.session_nonce)
                if self.phase in {'pair','identity-review'}:
                    self._encrypted_gate.proof_payload(self.identity_challenge)
                elif self.phase=='encrypted-handed-off':
                    self._encrypted_gate.require_handoff_current(self.identity_challenge,self._encrypted_result)
                else:
                    raise _deny()
            except Exception:
                self.abort()
                return False
        if self._bound_request is not None and (
            self._browser_session!=self._bound_request.session_nonce or time.monotonic()>=self._browser_expires
        ):
            self.abort()
            return False
        if self._bound_request is not None:
            try:
                if self.phase in {'pair','identity-review'}:
                    from scripts.devcontainer.fresh_custodian_identity import PROOF_WINDOW
                    if self.identity_challenge is None or not self._auth_clock()<self.identity_challenge.issued+PROOF_WINDOW:
                        raise _deny()
                else:
                    self._identity_current()
            except Exception:
                self.abort()
                return False
        if self.phase not in {'idle', 'aborted', 'consumed'} and time.monotonic() >= self.deadline:
            self.abort()
            return False
        return self.phase not in {'idle', 'aborted', 'consumed'}

    def take(self, kind, ordinal):
        with self.lock:
            if not self.current() or self.phase != 'submitted' or (kind, ordinal) != (self.kind, self.ordinal):
                raise _deny()
            try:
                self._identity_current(finish=True)
            except Exception:
                self.abort()
                raise _deny() from None
            result = self.value
            self.value = self.claim = self.session = self.csrf = self.prompt_nonce = None
            self.phase = 'consumed'
            self._bound_request = self._identity_gate = self.identity_challenge = None
            self._existing_request = None
            return result

    def page(self):
        heading, detail, confirm = KINDS[self.kind]
        if self._existing_request is not None:
            if self.kind == 'custodian-share':
                heading = f'Original Recovery Share {self.ordinal} of 3'
                detail = 'Enter the original share privately for this existing Development installation.'
            else:
                heading = 'Confirm Existing Recovery Password'
                detail = 'Enter the original recovery operator password privately.'
        elif self.kind == 'custodian-share':
            detail += f' Custodian {self.ordinal} of 3.'
        hidden = f'<input type="hidden" name="csrf" value="{html.escape(self.csrf)}"><input type="hidden" name="prompt" value="{html.escape(self.prompt_nonce)}">'
        form = action = ''
        boundary = 'Inputs are not displayed again or stored by this wizard.'
        if self.phase=='identity-review':
            heading='Verify Designated Identity'
            detail='Confirm the designated identity with its own authenticated credential before continuing.'
            boundary='Protected input remains locked until identity verification succeeds.'
            if self._native_authenticator is not None:
                detail='Continue using the designated independent native authenticator. Its approval is required before protected input opens.'
                form=f'<form id="credential-entry" method="post" action="/native-identity">{hidden}<input type="hidden" name="action" value="verify"></form>'
                if self._recipient_browser_cohort is not None and self._native_pending:
                    origin=self._recipient_browser_cohort.origin_for(self._recipient_principal())
                    detail='Open your independently authenticated approval, then return here to check the decision.'
                    form=(f'<p><a target="_blank" rel="noopener noreferrer" href="{html.escape(origin)}">Open Independent Approval</a></p>'
                          '<p><a href="/">Check Approval Status</a></p>')
                    action=''
                else:
                    action='Confirm Designated Identity'
            else:
                encoded=base64.b64encode(self.identity_challenge.raw).decode('ascii')
                form=f'<div id="identity-verification" data-challenge="{html.escape(encoded)}" data-csrf="{html.escape(self.csrf)}" data-prompt="{html.escape(self.prompt_nonce)}"></div>'
        elif self.kind == 'encrypted-recipient' and self.phase=='encrypted-handed-off':
            heading,detail='Encrypted Material Handed Off','The designated recovery provider received the encrypted envelope.'
            boundary='Decryption Not Yet Verified. No recovery share or root token has been displayed.'
        elif self.kind == 'browser-trust':
            boundary='This check confirms the local HTTPS connection only. No credential or recovery share is collected.'
            if self.phase=='trust-review':
                form=f'<form id="credential-entry" method="post" action="/trust-ack">{hidden}<input type="hidden" name="action" value="verify"></form>'
                action='Verify Connection'
            elif self.phase=='trust-acknowledged':
                heading,detail='Secure Connection Verified','Return to the setup wizard.'
            else:
                raise _deny()
        elif self.kind == 'custodian-delivery':
            detail += f' Custodian {self.ordinal} of 5.'
            boundary = 'Keep only your own share in independent custody. KAORI does not store it here.'
            if self.phase in {'share', 'share-displayed'}:
                share = f'<div class="boundary"><code>{html.escape(self.value.decode("ascii"))}</code></div>' if self.phase == 'share' else '<div class="boundary">This recovery share was displayed once. Do not acknowledge unless you stored it securely.</div>'
                form = f'{share}<form id="credential-entry" method="post" action="/ack">{hidden}<input type="hidden" name="action" value="ack"></form>'
                action = 'I Stored My Share'
            elif self.phase == 'acknowledged':
                heading, detail = 'Custody Acknowledged', 'Return to the setup wizard.'
            else:
                raise _deny()
        elif self.phase == 'submitted':
            heading, detail = 'Input Received', 'KAORI is verifying the protected input.'
        elif self.phase == 'input':
            label = {'admin-password':'Administrator Password','recovery-password':'Recovery Password',
                     'recovery-proof-password':'Recovery Password','custodian-share':'Recovery Share'}[self.kind]
            second = '<p><label>Confirm Password<br><input type="password" name="confirmation" required autocomplete="off"></label></p>' if confirm else ''
            form = f'<form id="credential-entry" method="post" action="/submit">{hidden}<p><label>{html.escape(label)}<br><input type="password" name="value" required autocomplete="off"></label></p>{second}</form>'
            action = 'Continue'
        else:
            raise _deny()
        if self._existing_request is not None:
            boundary = 'Existing Development custody only. No new grant, host access or execution is authorized.'
        footer = ''
        if self.phase=='identity-review' and (self._native_authenticator is None or self._native_pending):
            footer=f'<form method="post" action="/cancel">{hidden}<div class="actions"><button type="submit">Cancel Setup</button></div></form>'
        elif action:
            footer = f'<form id="cancel-setup" method="post" action="/cancel">{hidden}</form><div class="actions"><button type="submit" form="cancel-setup">Cancel Setup</button><button class="primary" type="submit" form="credential-entry">{html.escape(action)}</button></div>'
        return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>KAORI Protected Setup</title><style>{PROTECTED_CSS}</style></head><body><main><header class="hero"><div class="brand"><span class="mark" aria-hidden="true">&#9671;</span>KAORI &middot; INSTALLATION</div><h1>Protected Setup</h1><p>Secure local credential entry.</p></header><section class="card"><div class="eyebrow">Private Input</div><h2>{html.escape(heading)}</h2><p>{html.escape(detail)}</p>{form}<div class="boundary">{html.escape(boundary)}</div>{footer}</section></main></body></html>'.encode()


class ProtectedHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    @property
    def wizard(self):
        return self.server.wizard

    def reply(self, status, body=b'', **headers):
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'strict-origin')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', f"default-src 'none'; style-src 'sha256-{STYLE_HASH}'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for key, value in headers.items():
            self.send_header(key.replace('_', '-'), value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def host_ok(self):
        return self.headers.get_all('Host') == [self.wizard.origin.removeprefix('https://')]

    def authorized(self):
        w = self.wizard
        try:
            if w.session is None or len(self.headers.get_all('Cookie', [])) != 1:
                return False
            cookie = SimpleCookie(self.headers['Cookie'])
            return (w.recipient_browser_matches(self.connection) and w.cookie in cookie
                    and secrets.compare_digest(cookie[w.cookie].value, w.session))
        except (CookieError, UnicodeError, ValueError):
            return False

    def fields(self):
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
            raise _deny()
        size = int(lengths[0])
        if not 0 < size <= MAX_BODY:
            raise _deny()
        fields = parse_qs(self.rfile.read(size).decode('ascii'), strict_parsing=True, max_num_fields=4, errors='strict')
        if any(len(value) != 1 for value in fields.values()):
            raise _deny()
        return {key: value[0] for key, value in fields.items()}

    def do_GET(self):
        w = self.wizard
        with w.lock:
            if not self.host_ok() or not w.current() or not self.authorized() or self.path != '/' or w.phase not in {'input', 'submitted', 'share', 'share-displayed', 'acknowledged','trust-review','trust-acknowledged','identity-review','encrypted-handed-off'}:
                self.reply(403)
            else:
                body = w.page()
                if w.phase == 'share':
                    w.phase = 'share-displayed'
                self.reply(200, body)

    def do_POST(self):
        w = self.wizard
        with w.lock:
            if not self.host_ok() or not w.current():
                self.reply(403)
                return
            if self.path == '/pair' and self.headers.get_all('Origin') == [w.public_origin] and w.phase == 'pair':
                if not w.recipient_browser_matches(self.connection):
                    self.reply(403)
                    return
                try:
                    data = self.fields()
                    if set(data) != {'claim'} or not secrets.compare_digest(data['claim'], w.claim):
                        raise _deny()
                    if w._existing_gate is not None:
                        w.pair_existing_development(self.connection)
                except (ValueError, UnicodeError, OSError, TypeError):
                    self.reply(403)
                    return
                w.claim = None
                w.phase = ('identity-review' if w._bound_request is not None or w._encrypted_gate is not None
                           else 'trust-review' if w.kind=='browser-trust'
                           else 'share' if w.kind=='custodian-delivery' else 'input')
                # Finish the cross-site POST on this HTTPS origin before the
                # next navigation: a redirect chain suppresses the Strict
                # cookie in real browsers. This page carries no input or secret.
                cookie = f'{w.cookie}={w.session}; Path=/; HttpOnly; Secure; SameSite=Strict'
                if self.headers.get_all('Sec-Fetch-Mode') == ['navigate']:
                    landing = (
                        b'<!doctype html><html lang="en"><meta charset="utf-8">'
                        b'<meta http-equiv="refresh" content="0;url=/"><title>Opening Secure Input</title>'
                        b'<p>Opening secure input. <a href="/">Continue</a></p></html>'
                    )
                    self.reply(200, landing, Set_Cookie=cookie)
                else:
                    self.reply(303, Location='/', Set_Cookie=cookie)
                return
            if self.path == '/cancel' and self.headers.get_all('Origin') == [w.origin] and self.authorized():
                if w.phase not in {'input','share','share-displayed','trust-review','identity-review'}:
                    self.reply(409)
                    return
                try:
                    data = self.fields()
                    if (set(data) != {'csrf','prompt'} or not secrets.compare_digest(data['csrf'],w.csrf)
                            or not secrets.compare_digest(data['prompt'],w.prompt_nonce)):
                        raise _deny()
                    w.abort()
                except (ValueError, UnicodeError, OSError, TypeError):
                    self.reply(403)
                    return
                body=f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Setup Stopped</title><style>{PROTECTED_CSS}</style><main><section class="card"><h2>Setup Stopped</h2><p>The protected step was cancelled. Preserve this installation for inspection.</p></section></main></html>'.encode()
                self.reply(200,body)
                return
            if self.path=='/native-identity' and self.headers.get_all('Origin')==[w.origin] and self.authorized():
                if w.phase!='identity-review' or w._native_authenticator is None or w._native_pending:
                    self.reply(409)
                    return
                try:
                    data=self.fields()
                    if (set(data)!={'csrf','prompt','action'} or data['action']!='verify'
                            or not secrets.compare_digest(data['csrf'],w.csrf)
                            or not secrets.compare_digest(data['prompt'],w.prompt_nonce)):
                        raise _deny()
                    w.start_native_identity()
                except (ValueError,UnicodeError,OSError,TypeError):
                    w.abort()
                    self.reply(403)
                    return
                self.reply(303,Location='/')
                return
            if self.path=='/identity-proof' and self.headers.get_all('Origin')==[w.origin] and self.authorized():
                if w.phase!='identity-review' or w._native_authenticator is not None:
                    self.reply(409)
                    return
                try:
                    data=self.fields()
                    if (set(data)!={'csrf','prompt','proof'}
                            or not secrets.compare_digest(data['csrf'],w.csrf)
                            or not secrets.compare_digest(data['prompt'],w.prompt_nonce)):
                        raise _deny()
                    wire=base64.b64decode(data['proof'],validate=True)
                    w._authorize_identity(wire)
                except (ValueError,UnicodeError,OSError,TypeError):
                    self.reply(403)
                    return
                self.reply(303,Location='/')
                return
            if self.path=='/trust-ack' and self.headers.get_all('Origin')==[w.origin] and self.authorized():
                if w.phase!='trust-review' or w.kind!='browser-trust':
                    self.reply(409)
                    return
                try:
                    data=self.fields()
                    if (set(data)!={'csrf','prompt','action'} or data['action']!='verify'
                            or not secrets.compare_digest(data['csrf'],w.csrf)
                            or not secrets.compare_digest(data['prompt'],w.prompt_nonce)):
                        raise _deny()
                    w.phase='trust-acknowledged'
                except (ValueError,UnicodeError,OSError,TypeError):
                    self.reply(403)
                    return
                self.reply(303,Location='/')
                return
            if self.path == '/ack' and self.headers.get_all('Origin') == [w.origin] and self.authorized():
                if w.phase != 'share-displayed' or w.kind != 'custodian-delivery':
                    self.reply(409)
                    return
                try:
                    data = self.fields()
                    if (set(data) != {'csrf', 'prompt', 'action'} or data['action'] != 'ack'
                            or not secrets.compare_digest(data['csrf'], w.csrf)
                            or not secrets.compare_digest(data['prompt'], w.prompt_nonce)):
                        raise _deny()
                    w.value[:] = b'\0' * len(w.value)
                    w.value = None
                    w.phase = 'acknowledged'
                except (ValueError, UnicodeError, OSError, TypeError):
                    self.reply(403)
                    return
                self.reply(303, Location='/')
                return
            if self.path != '/submit' or self.headers.get_all('Origin') != [w.origin] or not self.authorized():
                self.reply(403)
                return
            if w.phase != 'input':
                self.reply(409)
                return
            try:
                data = self.fields()
                confirm = KINDS[w.kind][2]
                expected = {'csrf', 'prompt', 'value'} | ({'confirmation'} if confirm else set())
                if set(data) != expected or not secrets.compare_digest(data['csrf'], w.csrf) or not secrets.compare_digest(data['prompt'], w.prompt_nonce):
                    self.reply(403)
                    return
                value = data['value'].encode('utf-8')
                if (
                    not 1 <= len(value) <= 1024 or any(c < 32 or c == 127 for c in value)
                    or (confirm and not secrets.compare_digest(value, data['confirmation'].encode('utf-8')))
                    or (w.kind == 'custodian-share' and re.fullmatch(rb'[A-Za-z0-9+/=]+', value) is None)
                ):
                    raise _deny()
                w.value = bytearray(value)
                w.phase = 'submitted'
            except (ValueError, UnicodeError, OSError, TypeError):
                self.reply(400)
                return
            self.reply(303, Location='/')
