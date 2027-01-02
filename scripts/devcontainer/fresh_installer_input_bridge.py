"""Bridge public setup -> protected HTTPS -> exact native input.

This does not enroll or recover anything. The live installer must supply an
independently qualified native peer/currentness callback and establish
certificate trust before invoking it. Failed input is never replayed.
"""
from __future__ import annotations

import time

from scripts.devcontainer.fresh_custodian_identity import CustodianGate
from scripts.devcontainer.fresh_installer_https import ProtectedInstallerUI
from scripts.devcontainer.fresh_installer_native_input import WINDOW, NativeInputServer, Request
from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI
from scripts.devcontainer.native_five_key_daemon_exec_transport import DirectDaemonExecInput


def _deny():
    return ValueError('Protected installer bridge refused; preserve target')


def _serve(public, secure, channel, request, *, qualify, live, deadline, authenticate, delivery, custodian_gate,
           existing_gate=None):
    try:
        if type(public) is not InstallerUI or type(secure) is not ProtectedInstallerUI or type(channel) not in (NativeInputServer, DirectDaemonExecInput):
            raise _deny()
        if type(channel) is DirectDaemonExecInput:
            from scripts.devcontainer.fresh_installer_native_input import FiveKeyInputRequest
            if type(request) is not FiveKeyInputRequest or delivery or authenticate is None:
                raise _deny()
        if secure.public_origin != public.origin or time.monotonic() >= deadline:
            raise _deny()
        if existing_gate is not None:
            from scripts.devcontainer.fresh_installer_native_input import FiveKeyInputRequest
            from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate
            if (type(existing_gate) is not ExistingDevelopmentCustodyGate or type(request) is not FiveKeyInputRequest
                    or custodian_gate is not None or delivery or authenticate is None):
                raise _deny()
            secure.require_browser_trust(request.session_nonce)
        elif request.sequence!=0:
            if type(custodian_gate) is not CustodianGate:
                raise _deny()
            secure.require_browser_trust(request.session_nonce)
        elif custodian_gate is not None:
            raise _deny()
        live()
        def current(peer, offered):
            live()
            if offered != request or time.monotonic() >= deadline:
                raise _deny()
            qualify(peer, offered)
        def collect(offered, share=None):
            live()
            if existing_gate is not None:
                if share is not None:
                    raise _deny()
                secure.prepare_existing_development(offered,existing_gate)
            elif offered.sequence!=0:
                secure.prepare_bound(offered,custodian_gate,share=share)
            elif delivery:
                secure.prepare_share_delivery(offered.ordinal,share)
            else:
                secure.prepare(offered.kind, offered.ordinal)
            public.await_protected_input(secure)
            while time.monotonic() < deadline:
                live()
                with secure.lock:
                    if not secure.current():
                        raise _deny()
                    if delivery and secure.phase == 'acknowledged':
                        return secure.take_share_ack(offered.ordinal)
                    if not delivery and secure.phase == 'submitted':
                        return secure.take(offered.kind, offered.ordinal)
                public.server.handle_request()
                secure.server.handle_request()
            raise _deny()
        if type(channel) is NativeInputServer:
            channel.listener.settimeout(min(WINDOW, max(0.01, deadline-time.monotonic())))
        if delivery:
            channel.serve_delivery(request,current,collect,authenticate=authenticate)
        else:
            channel.serve(request,current,collect,authenticate=authenticate)
        live()
        public.finish_protected_input(secure)
    except Exception:
        secure.abort()
        public.phase='failed'
        raise _deny() from None


def serve_protected_input(public: InstallerUI, secure: ProtectedInstallerUI, channel: NativeInputServer,
                          request: Request, *, qualify, live, deadline: float, authenticate=None, custodian_gate=None):
    if request.kind == 'custodian-delivery':
        raise _deny()
    _serve(public,secure,channel,request,qualify=qualify,live=live,deadline=deadline,
           authenticate=authenticate,delivery=False,custodian_gate=custodian_gate)


def serve_protected_share(public: InstallerUI, secure: ProtectedInstallerUI, channel: NativeInputServer,
                          request: Request, *, qualify, live, deadline: float, authenticate, custodian_gate=None):
    if request.kind != 'custodian-delivery' or authenticate is None:
        raise _deny()
    _serve(public,secure,channel,request,qualify=qualify,live=live,deadline=deadline,
           authenticate=authenticate,delivery=True,custodian_gate=custodian_gate)


def serve_existing_development_input(public, secure, channel, request, *, qualify, live, deadline,
                                     authenticate, existing_gate):
    """Named one-time existing Development gate; no fresh or unbound fallback."""
    from scripts.devcontainer.fresh_installer_native_input import FiveKeyInputRequest
    from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate
    if (type(request) is not FiveKeyInputRequest or type(existing_gate) is not ExistingDevelopmentCustodyGate
            or authenticate is None):
        raise _deny()
    _serve(public, secure, channel, request, qualify=qualify, live=live, deadline=deadline,
           authenticate=authenticate, delivery=False, custodian_gate=None, existing_gate=existing_gate)
