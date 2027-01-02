"""Installed one-shot existing Development custody browser factory.

The native installer prepares an exact local client identity after the committed
dual review and requires explicit prequalified server leaf trust. This entry consumes neither an arbitrary web session nor a
fresh custody roster; the actual stock coordinator independently qualifies the
committed pair and source before calling it. No certificate-store mutation,
host access or general recovery command.
"""

from __future__ import annotations

import base64
import re
import threading
import time
from contextlib import ExitStack
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_credential_launcher as launcher
from scripts.devcontainer import fresh_installer_https as https
from scripts.devcontainer import fresh_installer_trust as trust
from scripts.devcontainer import native_existing_custody_selection as legacy
from scripts.devcontainer import native_existing_custody_windows as windows
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.fresh_native_custody_host_exchange import _open_browser
from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI
from scripts.devcontainer.managed_issuer_host_controller import read_controller_permit, read_existing_host_pin
from scripts.devcontainer.managed_issuer_host_service import HostService
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.managed_native_five_key_dispatch import (
    NativeCeremonyBudgetUnavailable,
    require_timed_operation,
    reserve_timed_operation,
)
from scripts.devcontainer.managed_native_owner_host_review import ManagedNativeOwnerWorkspaceRead
from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate
from scripts.devcontainer.native_five_key_installer_dispatch import (
    FiveKeyProtectedInputs,
    NativePeerNamespaceUnavailable,
    invoke_stock_five_key_installer,
)
from scripts.devcontainer.portable_native_setup_display import _utc


def _deny():
    return ValueError('Existing Development protected installer unavailable; no automatic retry')


def _open_maintenance_console(public_url, secure_origin, thumbprint, fingerprint):
    # One-time existing Development only. No change to the protected endpoints,
    # TLS, selected client certificate, dual review, recovery, or retirement.
    if (
        not all(type(v) is str for v in (public_url, secure_origin, thumbprint, fingerprint))
        or not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{3,4}/open/[A-Za-z0-9_-]{43}', public_url)
        or not re.fullmatch(r'https://127\.0\.0\.1:[1-9][0-9]{3,4}', secure_origin)
        or not 1024 <= int(public_url.split(':')[2].split('/')[0]) <= 65535
        or not 1024 <= int(secure_origin.rsplit(':', 1)[1]) <= 65535
        or not re.fullmatch(r'[A-F0-9]{40}', thumbprint)
        or not offer._hex(fingerprint)
    ):
        raise _deny()
    prefix = (
        f"$PublicUrl='{public_url}';$SecureOrigin='{secure_origin}';"
        f"$ClientThumbprint='{thumbprint}';$LeafSha256='{fingerprint}'\n"
    )
    script = (Path(__file__).with_name('native_existing_custody_console.ps1')).read_text(encoding='utf-8')
    encoded = base64.b64encode((prefix + script).encode('utf-16-le')).decode('ascii')
    if len(encoded) > 27000:
        raise _deny()
    if windows._run(
        "Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') "
        f"-ArgumentList @('-NoProfile','-EncodedCommand','{encoded}') -WindowStyle Normal; 'started'"
    ) != 'started':
        raise _deny()


class ExistingDevelopmentUIFactory:
    """One host-owned private ceremony, never a public App route that handles secrets."""

    def __init__(self, host, tls, *, thumbprint, subject_ref, selection, selection_ref, clock, maintenance_console=False):
        if type(maintenance_console) is not bool:
            raise _deny()
        self.maintenance_console = maintenance_console
        if type(host) is not HostService or type(tls) is not https.LocalTLS or not callable(clock):
            raise _deny()
        self.host, self.tls, self.clock = host, tls, clock
        self.thumbprint, self.subject_ref = thumbprint, subject_ref
        if not offer._hex(selection_ref) or selection['operator_subject_ref'] != subject_ref:
            raise _deny()
        self.selection, self.selection_ref = selection, selection_ref
        self.permit, self.pin = host.permit, host.pin
        self._stack = ExitStack()
        self._public = None
        self._used = False
        self._entered = False
        self._completed = False

    def _owner_current(self):
        host, permit, pin = self.host, self.permit, self.pin
        if (
            host.permit != permit
            or host.pin != pin
            or read_existing_host_pin(host.directory) != pin
            or read_controller_permit(
                host.directory, project=permit.project, source=permit.source_sha, now=self.clock()
            )
            != permit
            or not self.clock() < permit.expires_at
        ):
            raise _deny()

    def _identity(self):
        self._owner_current()
        return windows.qualify_windows_client(self.thumbprint, self.subject_ref, now=self.clock())

    def __enter__(self):
        if self._entered:
            raise _deny()
        self._entered = True
        self._owner_current()
        self.host.runtime()
        https._context(self.tls, self.tls.fingerprint)
        self.identity = self._identity()
        return self

    def __call__(self, context):
        if not self._entered or self._used:
            raise _deny()
        self._used = True
        self._owner_current()
        permit, pin = self.permit, self.pin
        scope = context['scope']
        if (
            (scope['project'], scope['cluster'], scope['source'], scope['image'], scope['connection_id'])
            != (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            or context['project'] != permit.project
            or context['owner_pin'] != pin.hex()
            or context['permit_ref'] != permit.evidence_ref
            or any(
                context[k] != self.selection[k]
                for k in ('scope', 'offer_fingerprint', 'owner_pin', 'permit_ref')
            )
            or not self.clock() < _utc(context['expires_at']) <= min(permit.expires_at, _utc(self.selection['expires_at']))
            or ('approval_expires_at' not in self.selection and context['expires_at'] != self.selection['expires_at'])
            or self._identity() != self.identity
        ):
            raise _deny()
        gate = ExistingDevelopmentCustodyGate(
            context,
            self.identity,
            legacy_selection_ref=self.selection_ref,
            read_identity=self._identity,
            clock=self.clock,
            timed_operation='approval_expires_at' in self.selection,
        )
        public = self._stack.enter_context(InstallerUI())
        secure = self._stack.enter_context(https.ProtectedInstallerUI(self.tls, self.tls.fingerprint, public.origin))
        self._public = public

        def refresh_trust():
            # The strict Windows TLS reader must connect to this exact listener.
            # Serve only the non-secret, unpaired TLS handshake until it returns.
            stop = threading.Event()

            def poll():
                while not stop.is_set():
                    secure.server.handle_request()

            worker = threading.Thread(target=poll, daemon=True)
            worker.start()
            try:
                gate.require_current()
                readback = trust.qualify_windows_tls(self.tls, secure.origin)
            finally:
                stop.set()
                worker.join(7)
                if worker.is_alive():
                    raise _deny()
            gate.require_current()
            if public.opened:
                raise _deny()
            if self.maintenance_console:
                _open_maintenance_console(public.url, secure.origin, self.thumbprint, self.tls.fingerprint)
            else:
                _open_browser(public.url)
            remaining = (_utc(context['expires_at']) - self.clock()).total_seconds()
            if remaining <= 0:
                raise _deny()
            launcher.serve_browser_trust(
                public,
                secure,
                readback,
                gate.session_nonce,
                deadline=time.monotonic() + min(120, remaining),
                live=gate.require_live,
            )

        return FiveKeyProtectedInputs(public, secure, gate, refresh_trust=refresh_trust)

    def finish(self, result):
        if (
            self._public is None
            or type(result) is not dict
            or set(result) != {'state', 'result_fingerprint', *offer.FLAGS}
            or result['state'] != 'private-recovery-retired'
            or not offer._hex(result['result_fingerprint'])
            or any(result[f] is not False for f in offer.FLAGS)
        ):
            raise _deny()
        self._completed = True

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._public is not None and self._public.opened:
                self._public.phase = 'complete' if self._completed and exc is None else 'failed'
                self._public.wait(lambda: self._public.final_seen, time.monotonic() + 4)
        finally:
            self._stack.close()


def run_existing_development_approved_installer(host, *, tls, maintenance_console=False, **ports):
    """Actual private installer entry: no caller-created custodian or browser key.

    The current installed App pair authorizes the exact five-key operation.
    A temporary Windows CurrentUser client leaf is only a local browser
    authenticator, not an OpenBao key or a provider credential. Retire it
    after the one ceremony; uncertainty is a preserved failed attempt.
    """
    if type(host) is not HostService or type(tls) is not https.LocalTLS or type(maintenance_console) is not bool:
        raise _deny()
    scope, ref, clock = ports['scope'], ports['offer_fingerprint'], ports['clock']
    scoped = asdict(scope)
    permit, pin = host.permit, host.pin
    if not offer._hex(ref):
        raise _deny()
    prepared = None
    operation_lease = None
    # Fixed stage labels only; never surface underlying native errors or input.
    stage = 'approval-readback'
    try:
        with ManagedNativeOwnerWorkspaceRead(host, scope=scoped, clock=clock) as reader:
            approved = reader.read_existing_development_custody_approval(ref)
            if approved is None:
                raise _deny()
            public = offer.parse_key_offer(approved[0], now=clock())
            if not offer.decision_open(public, now=clock()) or (maintenance_console and 'approval_expires_at' not in public):
                raise _deny()
            selection_wire = approved[2]
            selection = legacy.verify_selection(
                selection_wire, approved[0], owner_pin=pin, permit_ref=permit.evidence_ref, now=clock()
            )
            selection_ref = sha256(selection_wire).hexdigest()
            subject = selection['operator_subject_ref']
            if (
                public['scope'] != scoped
                or public['deployment_ref'] != permit.deployment_ref
                or (public['source_owner_id'], public['checker_id']) != (permit.source_owner_id, permit.checker_id)
                or not clock() < _utc(public['expires_at']) <= permit.expires_at
            ):
                raise _deny()

            def current():
                if operation_lease is not None:
                    require_timed_operation(host, operation_lease, scope=scope, offer_wire=approved[0],
                                            decision=approved[1], clock=clock)
                if (
                    host.permit != permit
                    or host.pin != pin
                    or ports['read_scope']() != scope
                    or reader.read_existing_development_custody_approval(ref) != approved
                    or not clock() < _utc(public['expires_at']) <= permit.expires_at
                ):
                    raise _deny()

            stage = 'approval-currentness'
            current()
            stage = 'local-tls'
            https._context(tls, tls.fingerprint)
            stage = 'local-profile'
            if windows.current_windows_subject_ref() != subject:
                raise _deny()
            temporary_ref = sha256(
                canonical(
                    dict(
                        schema='kaori.automation.existing_development_browser_client.v1',
                        scope=scoped,
                        offer_fingerprint=ref,
                        permit_ref=permit.evidence_ref,
                        operator_subject_ref=subject,
                        legacy_selection_ref=selection_ref,
                    )
                )
            ).hexdigest()
            if 'approval_expires_at' in public:
                stage = 'operation-lease'
                def read_pair(fingerprint):
                    value = reader.read_existing_development_custody_approval(fingerprint)
                    return value[:2] if value is not None and value[2] == selection_wire else None
                operation_lease = reserve_timed_operation(host, scope=scope, offer_wire=approved[0],
                                                          decision=approved[1], read_current_review=read_pair,
                                                          clock=clock)
            stage = 'temporary-client'
            prepared = windows.prepare_windows_client(temporary_ref, subject, clock=clock, current=current)
            stage = 'approval-after-client'
            current()
        stage = 'private-ui'
        with ExistingDevelopmentUIFactory(
            host,
            tls,
            thumbprint=prepared.thumbprint,
            subject_ref=subject,
            selection=selection,
            selection_ref=selection_ref,
            clock=clock,
            **({'maintenance_console': True} if maintenance_console else {}),
        ) as factory:
            stage = 'stock-dispatch'
            result = invoke_stock_five_key_installer(
                host, private_ui_factory=factory, legacy_selection_wire=selection_wire,
                **({'operation_lease': operation_lease} if operation_lease is not None else {}), **ports
            )
            temporary = prepared
            prepared = None
            stage = 'client-retirement'
            windows.retire_windows_client(temporary)
            stage = 'completion'
            factory.finish(result)
            return result
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, NativePeerNamespaceUnavailable):
            stage = 'private-peer-namespace'
        elif isinstance(exc, NativeCeremonyBudgetUnavailable):
            stage = 'ceremony-time-budget'
        if prepared is not None:
            temporary = prepared
            prepared = None
            try:
                windows.retire_windows_client(temporary)
            except (Exception, KeyboardInterrupt):
                # Cleanup uncertainty is the controlling refusal. Do not retry.
                stage = 'client-retirement'
        raise ValueError(
            f'Existing Development protected installer unavailable; stage={stage}; no automatic retry'
        ) from None
