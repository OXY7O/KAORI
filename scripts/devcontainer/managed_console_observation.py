"""Protected native console receipt qualification; no installed launcher.

The independent console root authorizes the exact enrolled provider source;
the provider signs a fresh request-bound observation over its native asset.
The trusted console owner may prepare only the existing console evidence
schema after exact current readbacks. Nothing here starts provider access,
writes trust, publishes files, or grants execution.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.managed_console_renewal import (
    ConsoleRenewalIntent,
    digest,
    intent_current,
    target_binding_ref,
    utc,
)
from app.infrastructure_automation.ssh_host_key import qualify_ed25519_host_key
from app.infrastructure_automation.ssh_trust_authority import qualify_console_artifact

REGISTRATION = 'kaori.automation.native_console_registration.v1'
OBSERVATION = 'kaori.automation.native_console_observation.v1'


@dataclass(frozen=True, slots=True, repr=False)
class NativeConsoleRegistration:
    fingerprint: str
    binding_ref: str
    native_asset_ref: str
    provider_source_ref: str
    provider_public_key: bytes
    issued_at: datetime
    expires_at: datetime


def _pin(value):
    if type(value) is not bytes or not re.fullmatch(rb'[a-f0-9]{64}\n?', value):
        raise ValueError('Console pin unavailable.')
    return bytes.fromhex(value.strip().decode('ascii'))


def _envelope(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= 16384:
        raise ValueError('Console envelope unavailable.')
    envelope = json.loads(raw)
    if type(envelope) is not dict or set(envelope) != {'payload', 'signature'} or canonical_statement(envelope) != raw:
        raise ValueError('Console envelope unavailable.')
    body, sig = envelope['payload'], envelope['signature']
    if type(body) is not dict or type(sig) is not str or re.fullmatch(r'[a-f0-9]{128}', sig) is None:
        raise ValueError('Console envelope unavailable.')
    return body, bytes.fromhex(sig)


def _host_digest(pin):
    material = Ed25519PublicKey.from_public_bytes(pin).public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    return 'sha256:' + sha256(base64.b64decode(material.split()[1], validate=True)).hexdigest()


def _verified(body, sig, pin, *, issued, expires, now):
    return verify_statement(
        canonical_statement(body),
        issued_at=issued,
        expires_at=expires,
        signature=sig,
        verification_key=Ed25519PublicKey.from_public_bytes(pin),
        now=now,
    )


def qualify_native_console_registration(intent, raw, *, console_pin, issuer_pin, now):
    """Registration is signed by the pre-existing independently pinned console root."""
    try:
        if not intent_current(intent, now=now):
            return None
        root, issuer = _pin(console_pin), _pin(issuer_pin)
        body, sig = _envelope(raw)
        if set(body) != {
            'schema',
            'binding_ref',
            'native_asset_ref',
            'provider_source_ref',
            'provider_public_key',
            'issued_at',
            'expires_at',
        }:
            return None
        issued, expires = utc(body['issued_at']), utc(body['expires_at'])
        if (
            root == issuer
            or _host_digest(root) == intent.target.host_key_digest
            or body['schema'] != REGISTRATION
            or body['binding_ref'] != target_binding_ref(intent.target)
            or not all(digest(body[k]) for k in ('native_asset_ref', 'provider_source_ref', 'provider_public_key'))
            or not issued <= now < expires <= issued + timedelta(hours=24)
            or not _verified(body, sig, root, issued=issued, expires=expires, now=now)
        ):
            return None
        provider = bytes.fromhex(body['provider_public_key'])
        if provider in (root, issuer) or _host_digest(provider) == intent.target.host_key_digest:
            return None
        return NativeConsoleRegistration(
            sha256(raw).hexdigest(),
            body['binding_ref'],
            body['native_asset_ref'],
            body['provider_source_ref'],
            provider,
            issued,
            expires,
        )
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def _observation(intent, registration, raw, *, now):
    try:
        body, sig = _envelope(raw)
        if set(body) != {
            'schema',
            'intent_ref',
            'registration_ref',
            'native_asset_ref',
            'provider_source_ref',
            'public_key',
            'observed_at',
            'expires_at',
        }:
            return None
        observed, expires = utc(body['observed_at']), utc(body['expires_at'])
        key = qualify_ed25519_host_key(body['public_key'], expected_digest=intent.target.host_key_digest)
        if (
            body['schema'] != OBSERVATION
            or body['intent_ref'] != intent.fingerprint
            or body['registration_ref'] != registration.fingerprint
            or body['native_asset_ref'] != registration.native_asset_ref
            or body['provider_source_ref'] != registration.provider_source_ref
            or key is None
            or not max(intent.issued_at, registration.issued_at) <= observed <= now < expires
            or expires > min(intent.expires_at, registration.expires_at)
            or not _verified(body, sig, registration.provider_public_key, issued=observed, expires=expires, now=now)
        ):
            return None
        # The short receipt window controls publication, not the separate
        # existing one-hour Development console trust validity.
        end = min(observed + timedelta(hours=1), registration.expires_at)
        if end <= now:
            return None
        return dict(
            schema='kaori.automation.ssh_console_evidence.v1',
            state='active',
            target=asdict(intent.target),
            source_kind='independent_console',
            console_asset_ref=sha256(raw).hexdigest(),
            public_key=key.public_key,
            verified_at=observed.isoformat(),
            expires_at=end.isoformat(),
        )
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def prepare_managed_console_evidence(
    *, expected, read_intent, read_registration, provider_receipt, console_pin, issuer_pin, clock, sign_console
):
    """Only a protected installer/controller may supply independently read ports.

    No publication or retry. Live use still requires installed source binding,
    authenticated provider acquisition and a durable one-attempt reservation.
    """
    try:
        if type(expected) is not ConsoleRenewalIntent or read_intent() != expected:
            return None
        raw = read_registration()
        registration = qualify_native_console_registration(
            expected, raw, console_pin=console_pin, issuer_pin=issuer_pin, now=clock()
        )
        if registration is None:
            return None
        payload = _observation(expected, registration, provider_receipt, now=clock())
        if payload is None:
            return None

        def current():
            now = clock()
            return (
                read_intent() == expected
                and read_registration() == raw
                and qualify_native_console_registration(
                    expected,
                    raw,
                    console_pin=console_pin,
                    issuer_pin=issuer_pin,
                    now=now,
                )
                == registration
                and _observation(expected, registration, provider_receipt, now=now) == payload
            )

        if not current():
            return None
        signature = sign_console(canonical_statement(payload))
        if type(signature) is not bytes or len(signature) != 64:
            return None
        result = canonical_statement({'payload': payload, 'signature': signature.hex()})
        if not current() or qualify_console_artifact(expected.target, console_pin, result, now=clock()) is None:
            return None
        return result
    except Exception:
        return None
