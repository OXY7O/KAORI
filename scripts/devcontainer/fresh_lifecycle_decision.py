"""Public exact-stage installer decision contract; not an activation authority.

The caller must independently qualify the live native installer and consume a
verified approval exactly once under a protected durable claim. This module
does not touch Docker, the app, credentials, recovery state or service startup.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope

REQUEST_SCHEMA = 'kaori.native_fresh_lifecycle.stage_request.v1'
APPROVAL_SCHEMA = 'kaori.native_fresh_lifecycle.stage_approval.v1'
STAGES = frozenset({'virgin-schema', 'internal-workers'})
WINDOW = timedelta(minutes=5)


def _deny() -> ValueError:
    return ValueError('Fresh installer stage decision unqualified; preserve target')


@dataclass(frozen=True, slots=True, repr=False)
class StageRequest:
    binding: public.Binding
    session_nonce: str
    request_nonce: str
    stage: str
    issued: datetime
    raw: bytes

    @property
    def fingerprint(self) -> str:
        return sha256(self.raw).hexdigest()


def request_wire(binding, session_nonce, request_nonce, stage, issued) -> bytes:
    try:
        if (
            not public.valid(binding)
            or type(session_nonce) is not str
            or type(request_nonce) is not str
            or re.fullmatch(r'[a-f0-9]{32}', session_nonce) is None
            or re.fullmatch(r'[a-f0-9]{32}', request_nonce) is None
            or session_nonce == request_nonce
            or type(stage) is not str
            or stage not in STAGES
            or type(issued) is not datetime
            or issued.utcoffset() != timedelta(0)
        ):
            raise _deny()
        return public.canonical({
            'schema': REQUEST_SCHEMA,
            'binding': asdict(binding),
            'session_nonce': session_nonce,
            'request_nonce': request_nonce,
            'stage': stage,
            'issued_at': issued.isoformat(),
            'expires_at': (issued + WINDOW).isoformat(),
            **public.FLAGS,
        })
    except Exception:
        raise _deny() from None


def read_request(raw, *, binding, session_nonce, request_nonce, stage, now) -> StageRequest:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 4096:
            raise _deny()
        data = json.loads(raw)
        issued = _time(data['issued_at'])
        if (
            type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not issued <= now < issued + WINDOW
            or request_wire(binding, session_nonce, request_nonce, stage, issued) != raw
        ):
            raise _deny()
        return StageRequest(binding, session_nonce, request_nonce, stage, issued, raw)
    except Exception:
        raise _deny() from None


def _current(request, now):
    if type(request) is not StageRequest or read_request(
        request.raw, binding=request.binding, session_nonce=request.session_nonce,
        request_nonce=request.request_nonce, stage=request.stage, now=now,
    ) != request:
        raise _deny()


def approval_payload(request, now) -> dict:
    try:
        _current(request, now)
        return {
            'schema': APPROVAL_SCHEMA,
            'binding': asdict(request.binding),
            'session_nonce': request.session_nonce,
            'request_nonce': request.request_nonce,
            'stage': request.stage,
            'request_sha256': request.fingerprint,
            'decision': 'approve',
            'issued_at': now.isoformat(),
            'expires_at': (request.issued + WINDOW).isoformat(),
            **public.FLAGS,
        }
    except Exception:
        raise _deny() from None


def verify_approval(wire, pin, *, request, now) -> dict:
    try:
        _current(request, now)
        value = _verify_envelope(wire, pin)
        issued = _time(value['issued_at'])
        if not request.issued <= issued <= now or approval_payload(request, issued) != value:
            raise _deny()
        return value
    except Exception:
        raise _deny() from None
