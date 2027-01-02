"""One-time loopback KAORI setup UI; public setup information only."""
from __future__ import annotations

import base64
import hashlib
import html
import re
import secrets
import time
from datetime import UTC, datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

from scripts.devcontainer import fresh_lifecycle_decision as lifecycle_decision
from scripts.devcontainer import fresh_preinit_decision as preinit_decision

CSS = '''
*{box-sizing:border-box}body{margin:0;background:#f6f4fa;color:#211a32;font:15px/1.55 system-ui,sans-serif}
main{max-width:760px;margin:5vh auto;padding:24px}.hero{background:linear-gradient(125deg,#5422ad,#8139e9);
color:white;border-radius:18px;padding:28px;box-shadow:0 8px 32px #5126a321}.brand{display:flex;gap:12px;align-items:center;
font-weight:700;font-size:13px;letter-spacing:.08em}.mark{display:grid;place-items:center;width:36px;height:36px;
background:#ffffff22;border:1px solid #ffffff55;border-radius:10px;font-size:20px}.hero h1{margin:18px 0 4px;font-size:26px}
.hero p{margin:0;color:#f0e6ff}.card{margin-top:18px;background:white;border:1px solid #e4e0ec;border-radius:16px;padding:24px;
box-shadow:0 4px 18px #1f124008}.eyebrow{font-size:12px;font-weight:650;color:#7242c6;text-transform:uppercase;letter-spacing:.06em}
h2{margin:6px 0 8px;font-size:20px}p{margin:8px 0}.details{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:18px 0}
.detail{background:#f8f6fc;border:1px solid #ebe5f3;border-radius:10px;padding:12px}.detail small{display:block;color:#625971}
.detail strong{display:block;margin-top:5px}.boundary{margin-top:18px;padding:12px;background:#f3effd;border-radius:10px;color:#563985}
.actions{display:flex;justify-content:flex-end;gap:10px;flex-wrap:wrap;margin-top:22px;padding-top:18px;border-top:1px solid #eeeaf3}
button{font:inherit;font-weight:650;padding:10px 16px;border-radius:9px;border:1px solid #dcd6e8;background:white;color:#3e3450;cursor:pointer}
button.primary{background:#7135dc;border-color:#7135dc;color:white}button:focus-visible{outline:3px solid #ae8bff;outline-offset:3px}
code{overflow-wrap:anywhere;font-size:12px}.subtitle{color:#665d75}.footer{color:#665d75;font-size:13px;margin:18px 2px}
@media(max-width:520px){main{padding:12px;margin:12px auto}.hero,.card{padding:18px}.details{grid-template-columns:1fr}
.actions button{width:100%}}@media(prefers-color-scheme:dark){body{background:#171323;color:#eee9f8}.card{background:#241d33;border-color:#463853}
.detail{background:#20192d;border-color:#463853}.detail small,.subtitle,.footer{color:#c6bdd7}.boundary{background:#372451;color:#dfcbff}
.actions{border-color:#463853}button{background:#2c243d;color:#eee9f8;border-color:#564768}.eyebrow{color:#c2a3ff}}
'''
STYLE_HASH = base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode('ascii')


class InstallerUI:
    def __init__(self):
        self.entry = secrets.token_urlsafe(32)
        self.session = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        self.cookie = 'kaori_setup_' + secrets.token_hex(8)
        self.opened = False
        self.decision = None
        self.approved = None
        self.fingerprint = None
        self.phase = 'selection'
        self.final_seen = False
        self.preinit_request = None
        self.preinit_approval = None
        self.preinit_binding = None
        self.stage_request = None
        self.stage_approval = None
        self.previous_phase = None
        self.completed_stages = set()
        self.stage_binding = None
        self.native_authenticator = None
        self.native_proof = None
        self.native_proof_approval = None
        self.protected_input = None
        self.protected_previous = None
        self.existing_development = False
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.server.wizard = self
        self.server.timeout = 0.4
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.url = self.origin + '/open/' + self.entry

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.server_close()

    def begin_existing_development(self, gate):
        from scripts.devcontainer.native_existing_development_custody import ExistingDevelopmentCustodyGate

        if self.phase != 'selection' or self.opened or self.decision is not None or type(gate) is not ExistingDevelopmentCustodyGate:
            raise ValueError('Existing Development custody is not current')
        gate.require_current()
        self.existing_development = True
        self.phase = 'preparing'

    def await_exact(self, fingerprint):
        if self.phase != 'preparing' or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None:
            raise ValueError('Installer review is not current')
        self.fingerprint = fingerprint
        self.phase = 'approval'

    def await_native_proof(self,summary,now):
        from scripts.devcontainer.fresh_custodian_identity import PROOF_WINDOW, ROLES
        from scripts.devcontainer.fresh_native_custody_exchange import _time

        if (self.phase!='selection' or type(summary) is not dict
                or set(summary)!={'role','slot','purpose','challenge_sha256','expires_at'}
                or type(summary['slot']) is not int or (summary['role'],summary['slot']) not in ROLES
                or summary['purpose'] not in {'authorize-protected-input','decrypt-own-envelope'}
                or re.fullmatch(r'[a-f0-9]{64}',summary['challenge_sha256']) is None
                or not now<_time(summary['expires_at'])<=now+PROOF_WINDOW):
            raise ValueError('Native independent approval is not current')
        self.native_proof=dict(summary)
        self.phase='native-proof-review'

    def bind_native_enrollment(self,authenticator):
        from scripts.devcontainer.fresh_local_authenticator import NativeAuthenticator

        if (self.phase!='preparing' or self.native_authenticator is not None
                or type(authenticator) is not NativeAuthenticator):
            raise ValueError('Independent native enrollment is not current')
        authenticator.status()
        self.native_authenticator=authenticator

    def native_enrollment_status(self):
        if self.native_authenticator is None:
            return None
        return self.native_authenticator.status()

    def await_preinit(self, request, now):
        preinit_decision.approval_payload(request, now)
        if self.phase != 'preparing' or self.preinit_request is not None or self.preinit_binding is not None:
            raise ValueError('Fresh initialization decision is not current')
        self.preinit_request = request
        self.preinit_approval = None
        self.phase = 'preinit-review'

    def finish_preinit(self, request, now):
        """The signed decision was delivered; initialization itself is not asserted."""
        preinit_decision.approval_payload(request, now)
        if (
            self.phase != 'preinit-approved' or self.preinit_request != request
            or self.preinit_approval != request.fingerprint
        ):
            raise ValueError('Fresh initialization decision is not current')
        self.preinit_binding = (request.binding, request.session_nonce)
        self.preinit_request = self.preinit_approval = None
        self.phase = 'preparing'

    def await_stage(self, request, now):
        lifecycle_decision.approval_payload(request, now)
        previous = {'virgin-schema': 'preparing', 'internal-workers': 'approved'}[request.stage]
        if (
            self.phase != previous
            or self.stage_request is not None
            or request.stage in self.completed_stages
            or (self.preinit_binding is not None and (
                self.preinit_binding[0].project != request.binding.project
                or self.preinit_binding[0].source != request.binding.source
                or self.preinit_binding[0].operator_image != request.binding.image
                or self.preinit_binding[1] != request.session_nonce
            ))
            or (request.stage == "internal-workers" and (
                "virgin-schema" not in self.completed_stages
                or self.stage_binding != (request.binding, request.session_nonce)
            ))
        ):
            raise ValueError('Installer stage review is not current')
        self.previous_phase = previous
        self.stage_request = request
        self.stage_approval = None
        self.phase = 'stage-review'

    def finish_stage(self, request, now):
        """Called only after the host has qualified and delivered its signed decision."""
        lifecycle_decision.approval_payload(request, now)
        if (
            self.phase != 'stage-approved'
            or self.stage_request != request
            or self.stage_approval != request.fingerprint
        ):
            raise ValueError('Installer stage approval is not current')
        self.completed_stages.add(request.stage)
        self.stage_binding = (request.binding, request.session_nonce)
        self.phase = self.previous_phase
        self.previous_phase = self.stage_request = self.stage_approval = None

    def await_protected_input(self, protected):
        from scripts.devcontainer.fresh_installer_https import ProtectedInstallerUI

        if (type(protected) is not ProtectedInstallerUI or protected.public_origin != self.origin
                or self.phase not in {'preparing', 'approved'} or self.protected_input is not None
                or not protected.current() or protected.phase != 'pair'):
            raise ValueError('Protected installer input is not current')
        self.protected_previous = self.phase
        self.protected_input = protected
        self.phase = 'protected-input'

    def finish_protected_input(self, protected):
        if (self.phase != 'protected-input' or self.protected_input is not protected
                or protected.phase != 'consumed'):
            raise ValueError('Protected installer input has not been consumed')
        self.phase = self.protected_previous
        self.protected_input = self.protected_previous = None

    def wait(self, predicate, deadline):
        while not predicate() and time.monotonic() < deadline:
            self.server.handle_request()
        return predicate()

    def page(self):
        csrf = html.escape(self.csrf)
        hero_title = 'Infrastructure Automation'
        hero_detail = 'Secure, managed setup for a new installation.'
        if self.phase in {'stage-review', 'stage-approved'}:
            hero_title = 'Application Setup'
            hero_detail = {
                'virgin-schema': 'Step 3 of 5 · Application database and administrator',
                'internal-workers': 'Step 4 of 5 · Application services',
            }[self.stage_request.stage]
        if self.phase in {'preinit-review', 'preinit-approved'}:
            hero_title = 'Application Setup'
            hero_detail = 'Step 2 of 5 · Secret Store and recovery custody'
        snap = '<meta http-equiv="refresh" content="3">' if self.phase in {'preparing', 'approved', 'stage-approved', 'protected-input', 'preinit-approved'} else ''
        if self.phase == 'selection':
            heading = 'Prepare Managed Infrastructure Automation'
            detail = 'KAORI can create the protected identities needed for governed infrastructure automation. You can also continue without preparing them.'
            cards = '<div class="details"><div class="detail"><small>Setup scope</small><strong>New installation</strong></div><div class="detail"><small>Credential handling</small><strong>Managed by KAORI</strong></div></div>'
            buttons = '<button name="action" value="skip">Continue Without Automation</button><button class="primary" name="action" value="prepare">Prepare Automation</button>'
        elif self.phase == 'native-proof-review':
            hero_title='Independent Custody Approval'
            hero_detail='Approve only your designated setup role.'
            value=self.native_proof
            heading='Confirm Designated Identity'
            detail='Approve this specific protected setup request using your locally enrolled native authenticator.'
            role=html.escape(value['role'].replace('-',' ').title())
            label=(f'{role} {value["slot"]}' if value['role']=='custodian' else role)
            purpose=('Decrypt My Encrypted Envelope' if value['purpose']=='decrypt-own-envelope' else 'Authorize Protected Input')
            cards=f'<div class="details"><div class="detail"><small>Designated Role</small><strong>{label}</strong></div><div class="detail"><small>Requested Action</small><strong>{purpose}</strong></div></div><p class="subtitle">Exact request reference</p><code>{html.escape(value["challenge_sha256"])}</code>'
            buttons=f'<input type="hidden" name="fingerprint" value="{html.escape(value["challenge_sha256"])}"><button name="action" value="refuse-native-proof">Decline</button><button class="primary" name="action" value="approve-native-proof">Approve Request</button>'
        elif self.phase == 'protected-input':
            hero_title = 'Application Setup'
            hero_detail = 'Protected input for this installation'
            heading = 'Continue With Secure Input'
            detail = ('Verify the exact secure local connection. Keep this setup tab open.'
                      if self.protected_input.kind=='browser-trust'
                      else 'Open the protected KAORI form. Keep this setup tab open for verification.')
            cards = buttons = ''
        elif self.phase == 'preinit-review':
            request = self.preinit_request
            heading = 'Initialize Secret Store'
            detail = 'Create the protected Secret Store for this new installation. Existing installations stay unchanged.'
            cards = '<div class="details"><div class="detail"><small>Secret Store</small><strong>OpenBao · Not Initialized</strong></div><div class="detail"><small>Recovery Custody</small><strong>3 of 5 independent shares</strong></div></div><p class="subtitle">Next, the designated custodians receive their individual recovery shares securely.</p>'
            buttons = f'<input type="hidden" name="fingerprint" value="{html.escape(request.fingerprint)}"><button name="action" value="cancel-preinit">Cancel Setup</button><button class="primary" name="action" value="approve-preinit">Approve Initialization</button>'
        elif self.phase == 'stage-review':
            stage = self.stage_request
            heading, detail = {
                'virgin-schema': ('Prepare Application Database', 'Initialize this new database; existing installations stay unchanged.'),
                'internal-workers': ('Start Application Services', 'Start the verified local workers and scheduler; remote execution stays unavailable.'),
            }[stage.stage]
            cards = f'<div class="details"><div class="detail"><small>Installation</small><strong>New Development target</strong></div><div class="detail"><small>Operation</small><strong>Local setup only</strong></div></div><p class="subtitle">Verified setup reference</p><code>{html.escape(stage.fingerprint)}</code>'
            buttons = f'<input type="hidden" name="fingerprint" value="{html.escape(stage.fingerprint)}"><button name="action" value="cancel-stage">Cancel</button><button class="primary" name="action" value="approve-stage">Approve Stage</button>'
        elif self.phase == 'approval':
            heading = 'Review Protected Setup'
            detail = 'The installer independently verified the prepared identities. Approve this exact setup to continue.'
            cards = f'<div class="details"><div class="detail"><small>Workload identities</small><strong>10 protected identities</strong></div><div class="detail"><small>Owner key</small><strong>Verified</strong></div></div><p class="subtitle">Setup reference</p><code>{html.escape(self.fingerprint)}</code>'
            buttons = f'<input type="hidden" name="fingerprint" value="{html.escape(self.fingerprint)}"><button name="action" value="cancel">Cancel</button><button class="primary" name="action" value="approve">Approve Setup</button>'
        else:
            phases = {
                'preparing': ('Preparing Installation', 'KAORI is preparing the protected identities. Follow any initial setup requirements; keep this tab open.'),
                'approved': ('Setup Approved', 'KAORI is completing the protected installation. No manual token or signature is required.'),
                'preinit-approved': ('Initialization Decision Received', 'KAORI is verifying your approval. Keep this setup tab open.'),
                'stage-approved': ('Stage Approval Received', 'KAORI is verifying your decision against the current installation. Keep this tab open.'),
                'skipped': ('Continue Without Automation', 'The installation will continue without managed automation custody.'),
                'complete': ('Setup Complete', 'The protected custody installation finished. You can close this tab.'),
                'failed': ('Setup Stopped', 'The installation did not complete. Preserve the target; do not retry automatically.'),
                'independent-enrollment-required': ('Setup Needs Independent Enrollment', 'Managed setup requires independently enrolled recipients and a qualified installer coordinator. No infrastructure was initialized. Close this tab and contact your deployment administrator.'),
                'native-proof-approved': ('Request Approved', 'Your independent authenticator is verifying the exact request.'),
                'native-proof-refused': ('Request Declined', 'Protected input remains locked.'),
            }
            heading, detail = phases[self.phase]
            cards = buttons = ''
            if self.phase=='preparing' and self.native_authenticator is not None:
                try:
                    status=self.native_enrollment_status()
                    if status=={'principals':7,'recipients':6,'quorum':3,'state':'enrolled'}:
                        heading='Independent Custody Enrollment'
                        detail='The separately authorized native identities and public recipient records have been verified. Each protected input still requires its designated authenticator.'
                        cards='<div class="details"><div class="detail"><small>Independent Identities</small><strong>7 / 7 Enrolled</strong></div><div class="detail"><small>Encrypted Recipients</small><strong>6 / 6 Enrolled</strong></div></div>'
                except ValueError:
                    heading='Independent Custody Requires Review'
                    detail='The selected enrollment is no longer qualified. Protected input remains locked.'
        if self.existing_development:
            hero_title = 'Existing Development Custody'
            hero_detail = 'One-time protected key setup'
            if self.phase == 'preparing':
                heading = 'Prepare Secure Input'
                detail = 'KAORI verifies the existing approval, local connection and original recovery custody.'
                cards = '<div class="details"><div class="detail"><small>Recovery Shares</small><strong>3 Original Shares</strong></div><div class="detail"><small>Recovery Password</small><strong>Existing Operator</strong></div></div>'
            elif self.phase == 'complete':
                heading = 'Protected Key Setup Complete'
                detail = 'The exact key setup and temporary authority retirement were verified. You may close this tab.'
            elif self.phase == 'failed':
                heading = 'Protected Key Setup Stopped'
                detail = 'No automatic retry. Return to KAORI for the next verified step.'
        form = f'<form method="post" action="/"><input type="hidden" name="csrf" value="{csrf}"><div class="actions">{buttons}</div></form>' if buttons else ''
        if self.phase == 'protected-input':
            protected = self.protected_input
            with protected.lock:
                if protected.current() and protected.phase == 'pair' and protected.claim is not None:
                    label='Verify Secure Connection' if protected.kind=='browser-trust' else 'Open Secure Input'
                    form = f'<form method="post" action="{html.escape(protected.origin)}/pair" target="_blank" rel="noopener"><input type="hidden" name="claim" value="{html.escape(protected.claim)}"><div class="actions"><button class="primary" type="submit">{label}</button></div></form>'
                elif protected.phase in {'input', 'submitted', 'consumed', 'share', 'share-displayed', 'acknowledged','trust-review','trust-acknowledged','identity-review'}:
                    cards = '<p class="boundary">Secure input is open or being verified. Return to this tab after completion.</p>'
                else:
                    cards = '<p class="boundary">Secure input stopped or expired. Preserve this installation for review.</p>'
        return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{snap}<title>KAORI Setup</title><style>{CSS}</style></head><body><main><header class="hero"><div class="brand"><span class="mark" aria-hidden="true">&#9671;</span>KAORI &middot; INSTALLATION</div><h1>{html.escape(hero_title)}</h1><p>{html.escape(hero_detail)}</p></header><section class="card"><div class="eyebrow">Protected Setup</div><h2>{heading}</h2><p>{detail}</p>{cards}<div class="boundary">This setup does not grant host access, register providers, or authorize execution.</div>{form}</section><p class="footer">Local setup session &middot; Public approvals only</p></main></body></html>'.encode()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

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
        target = ''
        if self.wizard.phase == 'protected-input' and self.wizard.protected_input is not None:
            target = ' ' + self.wizard.protected_input.origin
        self.send_header('Content-Security-Policy', f"default-src 'none'; style-src 'sha256-{STYLE_HASH}'; form-action 'self'{target}; base-uri 'none'; frame-ancestors 'none'")
        for key, value in headers.items():
            self.send_header(key.replace('_', '-'), value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def host_ok(self):
        return self.headers.get_all('Host') == [self.wizard.origin.removeprefix('http://')]

    def authorized(self):
        try:
            if len(self.headers.get_all('Cookie', [])) != 1:
                return False
            cookie = SimpleCookie(self.headers['Cookie'])
            return self.wizard.cookie in cookie and secrets.compare_digest(cookie[self.wizard.cookie].value, self.wizard.session)
        except (CookieError, UnicodeError, ValueError):
            return False

    def do_GET(self):
        w = self.wizard
        if not self.host_ok():
            self.reply(403)
        elif not w.opened and secrets.compare_digest(self.path.encode(), ('/open/' + w.entry).encode()):
            w.opened = True
            self.reply(303, Location='/', Set_Cookie=f'{w.cookie}={w.session}; Path=/; HttpOnly; SameSite=Strict')
        elif self.path == '/' and self.authorized():
            self.reply(200, w.page())
            if w.phase in {'complete', 'failed', 'skipped','native-proof-approved','native-proof-refused','independent-enrollment-required'}:
                w.final_seen = True
        else:
            self.reply(403)

    def do_POST(self):
        w = self.wizard
        if not self.host_ok() or not self.authorized() or self.path != '/' or self.headers.get_all('Origin') != [w.origin]:
            self.reply(403)
            return
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                raise ValueError()
            size = int(lengths[0])
            if not 0 < size <= 1024:
                raise ValueError()
            fields = parse_qs(self.rfile.read(size).decode('ascii'), strict_parsing=True, max_num_fields=3)
            if any(len(value) != 1 for value in fields.values()):
                raise ValueError()
            data = {key: value[0] for key, value in fields.items()}
            if not secrets.compare_digest(data.pop('csrf', '').encode(), w.csrf.encode()):
                self.reply(403)
                return
        except (ValueError, UnicodeError, OSError):
            self.reply(400)
            return
        action = data.get('action')
        if w.phase == 'selection' and set(data) == {'action'} and action in {'prepare', 'skip'}:
            w.decision = action
            w.phase = 'preparing' if action == 'prepare' else 'skipped'
        elif w.phase=='native-proof-review' and set(data)=={'action','fingerprint'} and action in {'approve-native-proof','refuse-native-proof'}:
            from scripts.devcontainer.fresh_native_custody_exchange import _time
            if (w.native_proof is None or not secrets.compare_digest(data['fingerprint'],w.native_proof['challenge_sha256'])
                    or not datetime.now(UTC)<_time(w.native_proof['expires_at'])):
                self.reply(409)
                return
            w.native_proof_approval=action=='approve-native-proof'
            w.phase='native-proof-approved' if w.native_proof_approval else 'native-proof-refused'
        elif w.phase == 'preinit-review' and set(data) == {'action', 'fingerprint'} and action in {'approve-preinit', 'cancel-preinit'}:
            request = w.preinit_request
            try:
                preinit_decision.approval_payload(request, datetime.now(UTC))
                if not secrets.compare_digest(data['fingerprint'],request.fingerprint):
                    raise ValueError()
            except ValueError:
                self.reply(409)
                return
            w.preinit_approval=request.fingerprint if action=='approve-preinit' else 'cancelled'
            w.phase='preinit-approved' if action=='approve-preinit' else 'failed'
        elif w.phase == 'stage-review' and set(data) == {'action', 'fingerprint'} and action in {'approve-stage', 'cancel-stage'}:
            stage = w.stage_request
            try:
                lifecycle_decision.approval_payload(stage, datetime.now(UTC))
                if not secrets.compare_digest(data['fingerprint'], stage.fingerprint):
                    raise ValueError()
            except ValueError:
                self.reply(409)
                return
            w.stage_approval = stage.fingerprint if action == 'approve-stage' else 'cancelled'
            w.phase = 'stage-approved' if action == 'approve-stage' else 'failed'
        elif w.phase == 'approval' and set(data) == {'action', 'fingerprint'} and secrets.compare_digest(data['fingerprint'], w.fingerprint) and action in {'approve', 'cancel'}:
            w.approved = w.fingerprint if action == 'approve' else 'cancelled'
            w.phase = 'approved' if action == 'approve' else 'failed'
        else:
            self.reply(409)
            return
        if w.phase == 'skipped':
            self.reply(200, w.page())
            w.final_seen = True
        else:
            self.reply(303, Location='/')
