"""Independent native console provider receipt producer, protected source port.

The source adapter must independently read the exact enrolled native asset's
current public SSH host key through its management plane, not through SSH or
a retained expected key. This module has no guest login, generic command,
browser input, provider registration writer or installed invocation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.managed_console_renewal import intent_current, target_binding_ref
from app.infrastructure_automation.ssh_host_key import qualify_ed25519_host_key
from scripts.devcontainer.managed_console_observation import (
    OBSERVATION,
    NativeConsoleRegistration,
    _observation,
)


@dataclass(frozen=True, slots=True, repr=False)
class NativeConsoleReadback:
    native_asset_ref: str
    provider_source_ref: str
    public_key: str
    observed_at: datetime


def produce_native_console_receipt(
    *, expected, registration, read_intent, read_registration, read_native_public_key, clock, sign_provider
):
    """Read once via the authorized provider's narrow, fixed public-key port.

    A future deployment adapter supplies the protected, separately verified
    source registration and the actual native management read; no callback
    is selected or configured by an HTTP request or general command line.
    """
    try:

        def current():
            now = clock()
            return (
                intent_current(expected, now=now)
                and type(registration) is NativeConsoleRegistration
                and registration.binding_ref == target_binding_ref(expected.target)
                and registration.issued_at <= now < registration.expires_at
                and read_intent() == expected
                and read_registration() == registration
            )

        if not current():
            return None
        observed = read_native_public_key(
            registration.native_asset_ref, deadline=min(expected.expires_at, registration.expires_at)
        )
        now = clock()
        if (
            type(observed) is not NativeConsoleReadback
            or observed.native_asset_ref != registration.native_asset_ref
            or observed.provider_source_ref != registration.provider_source_ref
            or not isinstance(observed.observed_at, datetime)
            or observed.observed_at.utcoffset() != timedelta(0)
            or not max(expected.issued_at, registration.issued_at) <= observed.observed_at <= now
            or qualify_ed25519_host_key(observed.public_key, expected_digest=expected.target.host_key_digest) is None
            or not current()
        ):
            return None
        expires = min(expected.expires_at, registration.expires_at, now + timedelta(minutes=2))
        if now >= expires:
            return None
        body = dict(
            schema=OBSERVATION,
            intent_ref=expected.fingerprint,
            registration_ref=registration.fingerprint,
            native_asset_ref=observed.native_asset_ref,
            provider_source_ref=observed.provider_source_ref,
            public_key=observed.public_key,
            observed_at=observed.observed_at.isoformat(),
            expires_at=expires.isoformat(),
        )
        signature = sign_provider(canonical_statement(body))
        if type(signature) is not bytes or len(signature) != 64:
            return None
        raw = canonical_statement(dict(payload=body, signature=signature.hex()))
        return raw if current() and _observation(expected, registration, raw, now=clock()) is not None else None
    except Exception:
        return None
