"""Temporary loopback Setup Wizard for the existing isolated native CLI (#5976)."""

from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
from urllib.parse import parse_qs

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[2]
STEPS = ('Environment', 'Database & Storage', 'Security & Identity', 'Review & Install', 'Ready')
PROJECT = re.compile(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}')
COOKIE = 'kaori_setup'
MAX_BODY = 4096


def run_ok(args, root):
    """Read-only host prerequisite; never expose command output to the browser."""
    try:
        return subprocess.run(
            args, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10, check=False,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def local_docker(root):
    """Refuse a remote Docker endpoint; the existing adapter rechecks its target."""
    try:
        endpoint = os.environ.get('DOCKER_HOST')
        if not endpoint or os.environ.get('DOCKER_CONTEXT'):
            endpoint = subprocess.check_output(
                ['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'],
                cwd=root, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                text=True, timeout=5,
            ).strip()
        return bool(endpoint.startswith('unix:///')) and run_ok(['docker', 'info'], root)
    except (OSError, subprocess.SubprocessError):
        return False


def source_identity(root):
    try:
        return subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=root, stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, text=True, timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def web_available(port):
    """Only decide when to start the existing doctor; never report Ready here."""
    connection = HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        connection.request('GET', '/health/ready', headers={'Host': 'localhost'})
        return connection.getresponse().status == 200
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def available_port(port):
    try:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', port))
        return True
    except OSError:
        return False


class Wizard:
    def __init__(self, root=ROOT):
        self.root = root
        self.source = source_identity(root)
        self.step = 1
        self.project = 'kaori-dev-fresh-wizard'
        self.port = '5500'
        self.profile = 'bundled'
        self.dark = False
        self.custody = False
        self.phase = 'Not started'
        self.install_requested = False
        self.verify_requested = False
        self.install_process = None
        self.verify_process = None
        self.verified = False
        self.verification = 'Not run'
        self.entry = secrets.token_urlsafe(32)
        self.session = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        self.opened = False
        self.origin = ''
        self.wizard_port = 0
        self.templates = Environment(
            loader=FileSystemLoader(root / 'app/templates'),
            autoescape=select_autoescape(('html',)),
        )

    def checks(self):
        state = Path.home() / '.kaori-dev/fresh' / self.project
        tools = all(shutil.which(name) for name in ('bash', 'git', 'docker', 'openssl', 'flock'))
        return [
            ('Bundled PostgreSQL candidate selected', self.profile == 'bundled'),
            ('Independent custody acknowledged', self.custody),
            ('Host UID/GID 1000', os.getuid() == 1000 and os.getgid() == 1000),
            ('Linux filesystem', not re.match(r'^/mnt/[A-Za-z]/', str(self.root))),
            ('Exact source unchanged', bool(self.source) and source_identity(self.root) == self.source),
            ('Clean tracked source', run_ok(['git', 'diff', '--quiet'], self.root)
             and run_ok(['git', 'diff', '--cached', '--quiet'], self.root)),
            ('Unused checkout and target', not any(os.path.lexists(path) for path in
             (self.root / '.env', self.root / 'secrets', state))),
            ('Host tools available', tools),
            ('Local Docker and Compose available', tools and local_docker(self.root)
             and run_ok(['docker', 'compose', 'version'], self.root)),
            ('Application port available', int(self.port) != self.wizard_port
             and available_port(int(self.port))),
        ]

    def command(self, action):
        # No shell, no browser-supplied executable, no credentials in argv.
        if action not in ('install', 'doctor') or not PROJECT.fullmatch(self.project):
            raise ValueError('Invalid lifecycle action or target.')
        if not re.fullmatch(r'[1-9][0-9]{3,4}', self.port) or not 1024 <= int(self.port) <= 65535:
            raise ValueError('Invalid application port.')
        if int(self.port) == 5000 or int(self.port) == self.wizard_port:
            raise ValueError('Select a distinct application port.')
        args = ['bash', str(self.root / 'kaori'), action, '--project', self.project]
        if action == 'install':
            args += ['--port', self.port]
        return args

    def advance(self, values):
        action = values.get('action')
        if action == 'theme' and set(values) == {'action'}:
            self.dark = not self.dark
            return
        if action == 'back' and 1 < self.step < 5:
            allowed = {2: {'action', 'profile'}, 3: {'action', 'custody'}, 4: {'action'}}
            if not set(values) <= allowed[self.step]:
                raise ValueError('Invalid back navigation.')
            if self.step <= 3:
                self.custody = False
            self.step -= 1
            return
        if self.step == 1 and action == 'next' and set(values) == {'action', 'project', 'port'}:
            old = self.project, self.port
            self.project, self.port = values['project'], values['port']
            try:
                self.command('install')
            except ValueError:
                self.project, self.port = old
                raise
            self.step = 2
        elif self.step == 2 and action == 'next' and set(values) == {'action', 'profile'}:
            if values['profile'] not in ('bundled', 'external'):
                raise ValueError('Select a database profile.')
            self.profile = values['profile']
            self.custody = False
            self.step = 3
        elif self.step == 3 and action == 'next' and set(values) == {'action', 'custody'}:
            if values['custody'] != 'yes':
                raise ValueError('Confirm independent custody.')
            self.custody = True
            self.step = 4
        elif self.step == 4 and action == 'install' and set(values) == {'action'}:
            if not all(ok for _, ok in self.checks()):
                raise ValueError('Resolve the blocked prerequisites before installation.')
            self.step = 5
            self.phase = 'Awaiting private terminal confirmation'
            self.install_requested = True
        elif self.step == 5 and action == 'verify' and set(values) == {'action'}:
            if (self.phase != 'Installation running' or self.verify_process is not None
                    or self.verify_requested or self.verified):
                raise ValueError('Installation is not available for verification.')
            self.verify_requested = True
        else:
            raise ValueError('Invalid action for the current stage.')

    def poll(self):
        if self.install_requested:
            self.install_requested = False
            # HTTP merely requests a handoff. Only the private host terminal authorizes it.
            print(f'\nReview isolated target: {self.project}; application port: {self.port}.')
            print('Keep this terminal private; do not record recovery shares or passwords.')
            answer = input(f'Type INSTALL {self.project} to continue: ')
            if answer != f'INSTALL {self.project}' or not all(ok for _, ok in self.checks()):
                self.phase = 'Installation not started; reopen the wizard to review.'
                return
            try:
                self.install_process = subprocess.Popen(self.command('install'), cwd=self.root)
                self.phase = 'Installation running'
            except OSError:
                self.phase = 'Installation could not start; inspect the terminal.'
        if self.install_process is not None and self.install_process.poll() is not None:
            self.phase = 'Installer exited; inspect the target. No automatic retry.'
            self.verified = False
            self.install_process = None
        if self.verify_requested:
            self.verify_requested = False
            if self.install_process is not None and self.verify_process is None:
                if not web_available(int(self.port)):
                    self.verification = 'Web readiness not observed; doctor not run.'
                    return
                try:
                    self.verify_process = subprocess.Popen(
                        self.command('doctor'), cwd=self.root, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    self.verified = False
                    self.verification = 'Running'
                except OSError:
                    self.verified = False
                    self.verification = 'Doctor could not start.'
        if self.verify_process is not None:
            code = self.verify_process.poll()
            if code is not None:
                self.verify_process = None
                self.verified = code == 0 and self.install_process is not None
                self.verification = ('Doctor passed' if self.verified else
                                     'Doctor did not prove readiness; inspect target in the terminal.')
                if not self.verified and self.install_process is not None:
                    self.phase = 'Installation running'


class SetupServer(HTTPServer):
    def __init__(self, wizard):
        self.wizard = wizard
        super().__init__(('127.0.0.1', 0), SetupHandler)
        wizard.wizard_port = self.server_port
        wizard.origin = f'http://127.0.0.1:{self.server_port}'
        self.timeout = 0.5


class SetupHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    @property
    def wizard(self):
        return self.server.wizard

    def log_message(self, *_args):
        # Do not log the one-time entry capability, requests, or input.
        return

    def reply(self, status, body=b'', kind='text/plain; charset=utf-8', **headers):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'none'; style-src 'self'; font-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        for key, value in headers.items():
            self.send_header(key.replace('_', '-'), value)
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        return self.headers.get_all('Host') == [self.wizard.origin.removeprefix('http://')]

    def authorized(self):
        try:
            cookies = SimpleCookie(self.headers.get('Cookie', ''))
            return COOKIE in cookies and secrets.compare_digest(
                cookies[COOKIE].value.encode('utf-8'), self.wizard.session.encode('utf-8'),
            )
        except (CookieError, ValueError, TypeError):
            return False

    def render(self, error='', status=HTTPStatus.OK):
        w = self.wizard
        checks = w.checks() if w.step == 4 else []
        body = w.templates.get_template('setup/wizard.html').render(
            w=w, steps=STEPS, checks=checks, error=error,
            can_install=bool(checks) and all(ok for _, ok in checks),
        ).encode('utf-8')
        self.reply(status, body, 'text/html; charset=utf-8')

    def do_GET(self):
        w = self.wizard
        if not self.host_ok():
            self.reply(HTTPStatus.FORBIDDEN)
            return
        if not w.opened and secrets.compare_digest(self.path.encode('utf-8'), ('/open/' + w.entry).encode('utf-8')):
            w.opened = True
            self.reply(
                HTTPStatus.SEE_OTHER, Location='/',
                Set_Cookie=f'{COOKIE}={w.session}; Path=/; HttpOnly; SameSite=Strict',
            )
            return
        if not self.authorized():
            self.reply(HTTPStatus.FORBIDDEN)
            return
        if self.path == '/':
            self.render()
            return
        static = w.root / 'app/static'
        if self.path == '/static/css/output.css':
            path = static / 'css/output.css'
            if not path.is_file():
                path = static / 'css/output-IISM032483.css'
            kind = 'text/css; charset=utf-8'
        elif self.path == '/static/fonts/inter/inter-latin-wght-normal.woff2':
            path = static / 'fonts/inter/inter-latin-wght-normal.woff2'
            kind = 'font/woff2'
        else:
            self.reply(HTTPStatus.NOT_FOUND)
            return
        if not path.is_file():
            self.reply(HTTPStatus.NOT_FOUND)
            return
        self.reply(HTTPStatus.OK, path.read_bytes(), kind)

    def do_POST(self):
        w = self.wizard
        if (not self.host_ok() or not self.authorized() or self.path != '/'
                or self.headers.get_all('Origin') != [w.origin]):
            self.reply(HTTPStatus.FORBIDDEN)
            return
        try:
            if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                raise ValueError('Invalid form.')
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= MAX_BODY:
                raise ValueError('Invalid form.')
            fields = parse_qs(self.rfile.read(size).decode('utf-8'), keep_blank_values=True,
                              strict_parsing=True, max_num_fields=8)
            if any(len(values) != 1 for values in fields.values()):
                raise ValueError('Invalid form.')
            if not secrets.compare_digest(fields.pop('csrf', [''])[0].encode('utf-8'), w.csrf.encode('utf-8')):
                self.reply(HTTPStatus.FORBIDDEN)
                return
            w.advance({key: values[0] for key, values in fields.items()})
        except (ValueError, UnicodeError):
            self.render('Invalid input or blocked prerequisite. Review this stage.', HTTPStatus.BAD_REQUEST)
            return
        self.reply(HTTPStatus.SEE_OTHER, Location='/')


def main():
    if len(sys.argv) != 1 or os.getuid() == 0 or not all(
        stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
    ):
        raise SystemExit('Setup Wizard requires a private, non-root host terminal.')
    wizard = Wizard()
    with SetupServer(wizard) as server:
        print('KAORI Setup Wizard — isolated local review candidate')
        print(f'Open once in your local browser: {wizard.origin}/open/{wizard.entry}')
        print('Do not share the URL or forward the wizard port. Ctrl+C stops the session.')
        try:
            while True:
                server.handle_request()
                wizard.poll()
        except (KeyboardInterrupt, EOFError):
            print('\nWizard closed. Preserve the target; do not automatically reset or retry.')


if __name__ == '__main__':
    main()
