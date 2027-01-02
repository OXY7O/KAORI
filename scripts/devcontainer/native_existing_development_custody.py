"""Explicit one-time existing Development recovery; not a fresh custody roster.

App Owner/Checker decisions and stock native quorum are still independently
verified. One already bound local operating-system custodian may hold the
legacy recovery shares. Do not claim seven independently enrolled principals.
This gate handles only public session/certificate assertions, never a secret.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_five_key_credential_sequence import qualify_request
from scripts.devcontainer.portable_native_setup_display import _scope, _utc

WINDOW = timedelta(minutes=2)


def _deny():
    return ValueError('Existing Development custody is not current; preserve exact attempt')


@dataclass(frozen=True, slots=True, repr=False)
class ClientIdentity:
    certificate: bytes
    subject_ref: str
    fingerprint: str
    spki: str
    expires_at: datetime


def qualify_client_identity(pem, subject_ref, *, now):
    """Exact local self-signed, client-only public leaf; native key stays in OS custody."""
    try:
        if (
            type(pem) is not bytes
            or not 0 < len(pem) <= 8192
            or pem.count(b'-----BEGIN CERTIFICATE-----') != 1
            or pem.count(b'-----END CERTIFICATE-----') != 1
            or not offer._hex(subject_ref)
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
        ):
            raise _deny()
        cert = x509.load_pem_x509_certificate(pem)
        key = cert.public_key()
        if hasattr(cert, 'not_valid_before_utc'):
            not_before, not_after = cert.not_valid_before_utc, cert.not_valid_after_utc
        else:  # Native stock host may have the older supported OpenSSL bindings.
            not_before, not_after = cert.not_valid_before.replace(tzinfo=UTC), cert.not_valid_after.replace(tzinfo=UTC)
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        basic = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        purposes = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if (
            not isinstance(key, rsa.RSAPublicKey)
            or key.key_size < 2048
            or cert.issuer != cert.subject
            or basic.ca
            or not usage.digital_signature
            or usage.key_cert_sign
            or usage.crl_sign
            or tuple(purposes) != (ExtendedKeyUsageOID.CLIENT_AUTH,)
            or not not_before <= now < not_after
        ):
            raise _deny()
        cert.verify_directly_issued_by(cert)
        der = cert.public_bytes(serialization.Encoding.DER)
        spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return ClientIdentity(
            cert.public_bytes(serialization.Encoding.PEM),
            subject_ref,
            sha256(der).hexdigest(),
            sha256(spki).hexdigest(),
            not_after,
        )
    except Exception:
        raise _deny() from None


def qualify_custody_audit(
    value, *, scope, offer_fingerprint, lifecycle_ref, owner_pin, permit_ref, legacy_selection_ref
):
    """Public host claim: distinguish one real legacy operator from a fresh roster."""
    fixed = dict(
        schema='kaori.automation.existing_development_custody_input.v1',
        mode='one-time-existing-development-local-operator',
        scope=scope,
        offer_fingerprint=offer_fingerprint,
        lifecycle_ref=lifecycle_ref,
        owner_pin=owner_pin,
        permit_ref=permit_ref,
        legacy_selection_ref=legacy_selection_ref,
        recovery_quorum=3,
        independent_native_roster=False,
        local_operator_may_hold_original_shares=True,
        **{flag: False for flag in offer.FLAGS},
    )
    if (
        type(value) is not dict
        or set(value) != set(fixed) | {'operator_subject_ref', 'client_certificate_sha256'}
        or any(value[k] != v or type(value[k]) is not type(v) for k, v in fixed.items())
        or not all(offer._hex(value[k]) for k in ('operator_subject_ref', 'client_certificate_sha256'))
    ):
        raise _deny()
    return json.loads(canonical(value))


class ExistingDevelopmentCustodyGate:
    """Four one-use request slots tied to one live exact Development dispatch.

    A trusted host installer must supply actual native CurrentUser identity
    readback and the stock current-pair callback. This is not a general App
    authorization gate, a way to enroll a custodian, or a fresh setup fallback.
    """

    def __init__(self, context, identity, *, legacy_selection_ref, read_identity, clock, timed_operation=False):
        try:
            if (
                type(context) is not dict
                or set(context)
                != {
                    'project',
                    'scope',
                    'offer_fingerprint',
                    'lifecycle_ref',
                    'owner_pin',
                    'permit_ref',
                    'expires_at',
                    *offer.FLAGS,
                }
                or context['project'] != context['scope']['project']
                or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', context['project'])
                or any(
                    not offer._hex(context[k])
                    for k in ('offer_fingerprint', 'lifecycle_ref', 'owner_pin', 'permit_ref')
                )
                or any(context[k] is not False for k in offer.FLAGS)
                or not offer._hex(legacy_selection_ref)
                or type(identity) is not ClientIdentity
                or not callable(read_identity)
                or not callable(clock)
            ):
                raise _deny()
            _scope(context['scope'])
            now = clock()
            expires = _utc(context['expires_at'])
            if (
                type(timed_operation) is not bool
                or not now < expires <= now + timedelta(minutes=30 if timed_operation else 15)
                or qualify_client_identity(identity.certificate, identity.subject_ref, now=now) != identity
                or identity.expires_at < expires
                or read_identity() != identity
            ):
                raise _deny()
            self._context = json.loads(canonical(context))
            self._legacy_selection_ref = legacy_selection_ref
            self._identity, self._read_identity, self._clock = identity, read_identity, clock
            self._expiry, self._live = expires, None
            self._sequence, self._slot, self._paired = 1, None, False
            self._seen = set()
            self._failed = False
        except Exception:
            raise _deny() from None

    @property
    def identity(self):
        return self._identity

    @property
    def session_nonce(self):
        return self._context['lifecycle_ref'][:32]

    def require_current(self):
        self.require_context(self._context)

    def require_live(self):
        self._require_context(self._context, check_identity=False)

    @property
    def complete_all(self):
        return not self._failed and self._sequence == len(native.FIVE_KEY_STEPS) + 1 and self._slot is None

    def bind_live(self, live):
        if self._live is not None or not callable(live):
            raise _deny()
        self._live = live
        self.require_context(self._context)

    def require_context(self, context):
        self._require_context(context, check_identity=True)

    def _require_context(self, context, *, check_identity):
        if (
            self._failed
            or self._live is None
            or context != self._context
            or not self._clock() < self._expiry <= self._identity.expires_at
        ):
            raise _deny()
        self._live()
        if (check_identity and self._read_identity() != self._identity) or not self._clock() < self._expiry:
            raise _deny()

    def audit_metadata(self):
        self.require_current()
        context = self._context
        row = dict(
            schema='kaori.automation.existing_development_custody_input.v1',
            mode='one-time-existing-development-local-operator',
            scope=context['scope'],
            offer_fingerprint=context['offer_fingerprint'],
            lifecycle_ref=context['lifecycle_ref'],
            owner_pin=context['owner_pin'],
            permit_ref=context['permit_ref'],
            legacy_selection_ref=self._legacy_selection_ref,
            recovery_quorum=3,
            independent_native_roster=False,
            local_operator_may_hold_original_shares=True,
            operator_subject_ref=self._identity.subject_ref,
            client_certificate_sha256=self._identity.fingerprint,
            **{flag: False for flag in offer.FLAGS},
        )
        return qualify_custody_audit(
            row,
            scope=context['scope'],
            offer_fingerprint=context['offer_fingerprint'],
            lifecycle_ref=context['lifecycle_ref'],
            owner_pin=context['owner_pin'],
            permit_ref=context['permit_ref'],
            legacy_selection_ref=self._legacy_selection_ref,
        )

    def _qualify(self, request, origin, browser_session_sha256, prompt_nonce):
        self.require_live()
        qualify_request(
            request,
            scope=self._context['scope'],
            offer_fingerprint=self._context['offer_fingerprint'],
            lifecycle_ref=self._context['lifecycle_ref'],
            sequence=self._sequence,
        )
        if (
            type(origin) is not str
            or re.fullmatch(r'https://127\.0\.0\.1:[1-9][0-9]{3,4}', origin) is None
            or not 1024 <= int(origin.rsplit(':', 1)[1]) <= 65535
            or not offer._hex(browser_session_sha256)
            or type(prompt_nonce) is not str
            or re.fullmatch(r'[a-f0-9]{32}', prompt_nonce) is None
        ):
            raise _deny()
        return request, origin, browser_session_sha256, prompt_nonce

    def begin(self, request, *, origin, browser_session_sha256, prompt_nonce):
        self.require_current()
        exact = self._qualify(request, origin, browser_session_sha256, prompt_nonce)
        if self._slot is not None or request.request_nonce in self._seen or self.complete_all:
            raise _deny()
        self._slot = (exact, min(self._expiry, self._clock() + WINDOW))
        self._paired = False

    def require_pending(self, request, *, origin, browser_session_sha256, prompt_nonce):
        exact = self._qualify(request, origin, browser_session_sha256, prompt_nonce)
        if self._slot is None or self._slot[0] != exact or not self._clock() < self._slot[1]:
            raise _deny()

    def matches(self, certificate_der):
        self.require_live()
        return (
            type(certificate_der) is bytes
            and 0 < len(certificate_der) <= 8192
            and compare_digest(sha256(certificate_der).hexdigest(), self._identity.fingerprint)
        )

    def pair(self, request, *, certificate_der, origin, browser_session_sha256, prompt_nonce):
        self.require_current()
        self.require_pending(
            request, origin=origin, browser_session_sha256=browser_session_sha256, prompt_nonce=prompt_nonce
        )
        if self._paired or not self.matches(certificate_der):
            raise _deny()
        self._seen.add(request.request_nonce)
        self._paired = True

    def require_prompt(self, request, *, origin, browser_session_sha256, prompt_nonce):
        self.require_pending(
            request, origin=origin, browser_session_sha256=browser_session_sha256, prompt_nonce=prompt_nonce
        )
        if not self._paired:
            raise _deny()

    def finish(self, request, *, origin, browser_session_sha256, prompt_nonce):
        self.require_current()
        self.require_prompt(
            request, origin=origin, browser_session_sha256=browser_session_sha256, prompt_nonce=prompt_nonce
        )
        self._slot, self._paired = None, False
        self._sequence += 1

    def abort(self):
        self._failed = True
        self._slot, self._paired = None, False
