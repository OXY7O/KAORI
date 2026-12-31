"""One-time loopback KAORI setup UI; public setup information only."""
from __future__ import annotations

import base64
import hashlib
import html
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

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
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.server.wizard = self
        self.server.timeout = 0.4
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.url = self.origin + '/open/' + self.entry

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.server_close()

    def await_exact(self, fingerprint):
        if self.phase != 'preparing' or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None:
            raise ValueError('Installer review is not current')
        self.fingerprint = fingerprint
        self.phase = 'approval'

    def wait(self, predicate, deadline):
        while not predicate() and time.monotonic() < deadline:
            self.server.handle_request()
        return predicate()

    def page(self):
        csrf = html.escape(self.csrf)
        snap = '<meta http-equiv="refresh" content="3">' if self.phase in {'preparing', 'approved'} else ''
        if self.phase == 'selection':
            heading = 'Prepare Managed Infrastructure Automation'
            detail = 'KAORI can create the protected identities needed for governed infrastructure automation. You can also continue without preparing them.'
            cards = '<div class="details"><div class="detail"><small>Setup scope</small><strong>New installation</strong></div><div class="detail"><small>Credential handling</small><strong>Managed by KAORI</strong></div></div>'
            buttons = '<button name="action" value="skip">Continue Without Automation</button><button class="primary" name="action" value="prepare">Prepare Automation</button>'
        elif self.phase == 'approval':
            heading = 'Review Protected Setup'
            detail = 'The installer independently verified the prepared identities. Approve this exact setup to continue.'
            cards = f'<div class="details"><div class="detail"><small>Workload identities</small><strong>10 protected identities</strong></div><div class="detail"><small>Owner key</small><strong>Verified</strong></div></div><p class="subtitle">Setup reference</p><code>{html.escape(self.fingerprint)}</code>'
            buttons = f'<input type="hidden" name="fingerprint" value="{html.escape(self.fingerprint)}"><button name="action" value="cancel">Cancel</button><button class="primary" name="action" value="approve">Approve Setup</button>'
        else:
            phases = {
                'preparing': ('Preparing Installation', 'KAORI is preparing the protected identities. Follow any initial setup requirements; keep this tab open.'),
                'approved': ('Setup Approved', 'KAORI is completing the protected installation. No manual token or signature is required.'),
                'skipped': ('Continue Without Automation', 'The installation will continue without managed automation custody.'),
                'complete': ('Setup Complete', 'The protected custody installation finished. You can close this tab.'),
                'failed': ('Setup Stopped', 'The installation did not complete. Preserve the target; do not retry automatically.'),
            }
            heading, detail = phases[self.phase]
            cards = buttons = ''
        form = f'<form method="post" action="/"><input type="hidden" name="csrf" value="{csrf}"><div class="actions">{buttons}</div></form>' if buttons else ''
        return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{snap}<title>KAORI Setup</title><style>{CSS}</style></head><body><main><header class="hero"><div class="brand"><span class="mark" aria-hidden="true">&#9671;</span>KAORI &middot; INSTALLATION</div><h1>Infrastructure Automation</h1><p>Secure, managed setup for a new installation.</p></header><section class="card"><div class="eyebrow">Protected Setup</div><h2>{heading}</h2><p>{detail}</p>{cards}<div class="boundary">This setup does not grant host access, register providers, or authorize execution.</div>{form}</section><p class="footer">Local setup session &middot; No manual credential handling</p></main></body></html>'.encode()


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
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', f"default-src 'none'; style-src 'sha256-{STYLE_HASH}'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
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
            if w.phase in {'complete', 'failed', 'skipped'}:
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
