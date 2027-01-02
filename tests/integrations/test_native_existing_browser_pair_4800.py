"""Real disposable Chromium cross-origin browser trust; no live installer."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from playwright.sync_api import sync_playwright
from cryptography.hazmat.primitives import serialization
from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate, qualify_client_identity
from scripts.devcontainer.native_five_key_credential_sequence import FiveKeyCredentialSequence
from tests.unit.test_native_existing_development_custody_4800 import client_leaf, context as custody_context

from scripts.devcontainer import fresh_installer_https as https, fresh_installer_trust as trust
from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI


def test_browser_pair_keeps_exact_origin_and_strict_cookie(tmp_path):
    tls = https.create_local_certificate(tmp_path / 'tls')
    with InstallerUI() as public, https.ProtectedInstallerUI(tls, tls.fingerprint, public.origin) as protected:
        now = datetime.now(UTC)
        row = custody_context(now)
        pem, _, key = client_leaf(now)
        leaf_path = tmp_path / 'client.pem'
        key_path = tmp_path / 'client.key'
        leaf_path.write_bytes(pem)
        key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ))
        identity = qualify_client_identity(pem, 'a' * 64, now=now)
        gate = ExistingDevelopmentCustodyGate(
            row, identity, legacy_selection_ref='3' * 64, read_identity=lambda: identity,
            clock=lambda: datetime.now(UTC)
        )
        gate.bind_live(lambda: None)
        public.begin_existing_development(gate)
        nonce = gate.session_nonce
        protected.prepare_browser_trust(trust.WindowsTLSReadback(protected.origin, tls.fingerprint, 'Root', now), nonce, now)
        public.await_protected_input(protected)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(public.server.serve_forever)
            pool.submit(protected.server.serve_forever)
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])
                    # Only the disposable fixture certificate is self-signed.
                    # The test covers actual Chromium Origin/cookie handling;
                    # strict Windows certificate qualification is separate.
                    context = browser.new_context(
                        ignore_https_errors=True,
                        client_certificates=[{'origin': protected.origin, 'certPath': str(leaf_path), 'keyPath': str(key_path)}],
                    )
                    page = context.new_page()
                    responses = []
                    context.on('response', lambda response: responses.append(response.status)
                               if response.url.startswith(protected.origin) else None)
                    page.goto(public.url)
                    with context.expect_page(timeout=10000) as popup:
                        page.get_by_role('button', name='Verify Secure Connection').click()
                    secure = popup.value
                    secure.wait_for_load_state()
                    assert 403 not in responses, (responses, protected.phase)
                    secure.get_by_role('heading', name='Verify Secure Connection').wait_for(timeout=5000)
                    secure.get_by_role('button', name='Verify Connection').click(timeout=5000)
                    secure.wait_for_load_state()
                    assert protected.phase == 'trust-acknowledged'
                    assert 403 not in responses
                    protected.take_browser_trust(nonce)
                    protected.require_browser_trust(nonce)
                    public.finish_protected_input(protected)
                    secure.close()
                    protected.bind_existing_development_gate(gate)
                    sequence = FiveKeyCredentialSequence(
                        row['scope'], offer_fingerprint=row['offer_fingerprint'], lifecycle_ref=row['lifecycle_ref']
                    )
                    for _ in range(4):
                        request = sequence.begin()
                        protected.prepare_existing_development(request, gate)
                        public.await_protected_input(protected)
                        page.reload()
                        with context.expect_page(timeout=10000) as popup:
                            page.get_by_role('button', name='Open Secure Input').click()
                        private = popup.value
                        field = private.locator('input[name="value"]')
                        field.wait_for(timeout=5000)
                        value = 'VEVTVC1PTkxZLVNIQVJF' if request.kind == 'custodian-share' else 'fixture-password'
                        field.fill(value)
                        private.get_by_role('button', name='Continue').click(timeout=5000)
                        assert protected.phase == 'submitted'
                        received = protected.take(request.kind, request.ordinal)
                        assert received == bytearray(value.encode())
                        received[:] = bytearray(len(received))
                        public.finish_protected_input(protected)
                        sequence.complete(request)
                        private.close()
                    assert gate.complete_all and sequence.complete_all
                    assert 403 not in responses
                    browser.close()
            finally:
                public.server.shutdown()
                protected.server.shutdown()
