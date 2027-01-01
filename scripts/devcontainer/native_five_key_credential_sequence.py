"""One-use private credential slots for an exact existing five-key ceremony."""

from __future__ import annotations

import secrets
from hashlib import sha256

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _scope


def _deny():
    return ValueError('Protected five-key recovery input out of scope; preserve attempt')


def qualify_request(request, *, scope, offer_fingerprint, lifecycle_ref, sequence):
    try:
        _scope(scope)
        if (
            type(request) is not native.FiveKeyInputRequest
            or not offer._hex(offer_fingerprint)
            or not offer._hex(lifecycle_ref)
            or type(sequence) is not int
            or (
                request.project,
                request.source,
                request.session_nonce,
                request.scope_fingerprint,
                request.offer_fingerprint,
                request.lifecycle_ref,
                request.sequence,
            )
            != (
                scope['project'],
                scope['source'],
                lifecycle_ref[:32],
                sha256(canonical(scope)).hexdigest(),
                offer_fingerprint,
                lifecycle_ref,
                sequence,
            )
        ):
            raise _deny()
        native._wire(request)
        return request
    except Exception:
        raise _deny() from None


class FiveKeyCredentialSequence:
    def __init__(self, scope, *, offer_fingerprint, lifecycle_ref):
        _scope(scope)
        if not offer._hex(offer_fingerprint) or not offer._hex(lifecycle_ref):
            raise _deny()
        self._scope = dict(scope)
        self._offer = offer_fingerprint
        self._lifecycle = lifecycle_ref
        self._index = 0
        self._inflight = None

    @property
    def complete_all(self):
        return self._index == len(native.FIVE_KEY_STEPS) and self._inflight is None

    def begin(self):
        if self._inflight is not None or self._index >= len(native.FIVE_KEY_STEPS):
            raise _deny()
        kind, ordinal = native.FIVE_KEY_STEPS[self._index]
        request = native.FiveKeyInputRequest(
            self._scope['project'],
            self._scope['source'],
            self._lifecycle[:32],
            secrets.token_hex(16),
            kind,
            ordinal,
            self._index + 1,
            sha256(canonical(self._scope)).hexdigest(),
            self._offer,
            self._lifecycle,
        )
        self._inflight = qualify_request(
            request,
            scope=self._scope,
            offer_fingerprint=self._offer,
            lifecycle_ref=self._lifecycle,
            sequence=self._index + 1,
        )
        return self._inflight

    def complete(self, request):
        if self._inflight is None or self._inflight != request:
            raise _deny()
        self._index += 1
        self._inflight = None
