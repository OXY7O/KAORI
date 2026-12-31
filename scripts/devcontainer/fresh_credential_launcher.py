"""Credential launcher orchestration, scoped to a selected verified fresh target.

No stock activation or provider mutation. The actual launcher must establish
the exact native mounts, authenticated custodian roster and independent runtime
completion readback before entering this exchange.
"""
from __future__ import annotations

import os
import time
from datetime import UTC, datetime

from scripts.devcontainer import fresh_credential_announcement as mailbox
from scripts.devcontainer import fresh_installer_input_bridge as bridge
from scripts.devcontainer import fresh_installer_native_input as native


def _deny():
    return ValueError('Protected credential launcher unavailable; preserve target and independent custody')


def serve_browser_trust(public,secure,readback,session_nonce,*,deadline,live):
    """Public pairing -> HTTPS browser confirmation without any secret prompt."""
    try:
        live()
        secure.prepare_browser_trust(readback,session_nonce,datetime.now(UTC))
        public.await_protected_input(secure)
        while time.monotonic()<deadline:
            live()
            with secure.lock:
                if not secure.current():
                    raise _deny()
                if secure.phase=='trust-acknowledged':
                    secure.take_browser_trust(session_nonce)
                    break
            public.server.handle_request()
            secure.server.handle_request()
        else:
            raise _deny()
        secure.require_browser_trust(session_nonce)
        public.finish_protected_input(secure)
    except Exception:
        secure.abort()
        public.phase='failed'
        raise _deny() from None


def wait_announced(public,directory,index,*,deadline,live):
    req,_=mailbox._names(index)
    while time.monotonic()<deadline:
        live()
        if os.path.lexists(directory/req):
            return
        public.server.handle_request()
    raise _deny()


def service_sequence(public,secure,channel,directory,*,project,source,session_nonce,custodian_gate,
                     qualify,live,authenticate,deadline,wait_for,refresh_trust,prefix=None,qualify_prefix=None):
    """Run all exact announced slots; never infer credential or command success."""
    first=6 if prefix is not None else 1
    if prefix is not None and (not callable(qualify_prefix) or qualify_prefix()!=prefix):
        raise _deny()
    for index in range(first,len(native.STEPS)+1):
        live()
        if time.monotonic()>=deadline:
            raise _deny()
        try:
            secure.require_browser_trust(session_nonce)
        except ValueError:
            # Re-verify the secure connection only before a new request.
            # No credential is replayed, and a failed refresh stops the flow.
            refresh_trust()
            secure.require_browser_trust(session_nonce)
        wait_for(index)
        live()
        if time.monotonic()>=deadline:
            raise _deny()
        request=mailbox.read_next(directory,project=project,source=source,session_nonce=session_nonce,index=index,prefix=prefix,qualify_prefix=qualify_prefix)
        serve=bridge.serve_protected_share if request.kind=='custodian-delivery' else bridge.serve_protected_input
        serve(public,secure,channel,request,qualify=qualify,live=live,deadline=deadline,
              authenticate=authenticate,custodian_gate=custodian_gate)
        live()
        mailbox.mark_delivered(directory,request,prefix=prefix,qualify_prefix=qualify_prefix)
