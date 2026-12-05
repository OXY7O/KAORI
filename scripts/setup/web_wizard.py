"""Temporary loopback Setup Wizard for the existing isolated native CLI (#5976)."""

import json
import os
import re
import secrets
import select
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
from hashlib import sha256
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from jinja2 import Environment, FileSystemLoader, select_autoescape

if __package__:
    from .external_connection import DEFAULTS, valid_application_hostname, validate_connection
else:
    from external_connection import DEFAULTS, valid_application_hostname, validate_connection

ROOT = Path(__file__).resolve().parents[2]
STEPS = ('Environment', 'Database & Storage', 'Security & Identity', 'Review & Install', 'Ready')
PROJECT = re.compile(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}')
GLOBAL_PROJECT = re.compile(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*')
DIGEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}')
RELEASE = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?')
COOKIE = 'kaori_setup'
MAX_BODY = 8192
AWAITING_CONFIRMATION = 'Awaiting private terminal confirmation'


def run_ok(args, root):
    """Read-only host prerequisite; never expose command output to the browser."""
    try:
        return (
            subprocess.run(
                args,
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def local_docker(root):
    """Refuse a remote Docker endpoint; the existing adapter rechecks its target."""
    try:
        endpoint = os.environ.get('DOCKER_HOST')
        if not endpoint or os.environ.get('DOCKER_CONTEXT'):
            endpoint = subprocess.check_output(
                ['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            ).strip()
        return bool(endpoint.startswith('unix:///')) and run_ok(['docker', 'info'], root)
    except (OSError, subprocess.SubprocessError):
        return False


def source_identity(root):
    command = ['git', 'rev-parse', 'HEAD']
    if os.path.lexists(root / 'deployment-bundle.json'):
        command = [sys.executable, '-I', str(root / 'scripts/setup/deployment_bundle.py'), 'verify']
    try:
        return subprocess.check_output(
            command,
            cwd=root,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def bundle_release_plan(root):
    if not os.path.lexists(root / 'deployment-bundle.json'):
        return {}
    try:
        raw = subprocess.check_output(
            [sys.executable, '-I', str(root / 'scripts/setup/deployment_bundle.py'), 'plan'],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).splitlines()
    except (OSError, subprocess.SubprocessError):
        raise ValueError('Verified installer release plan unavailable.') from None
    if raw == ['unbound']:
        return {}
    if len(raw) != 6:
        raise ValueError('Invalid installer release plan.')
    return dict(
        zip(('source', 'release', 'image', 'postgres_image', 'redis_image', 'provider_image'), raw, strict=True)
    )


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
    def __init__(self, root=ROOT, *, global_qualification=False):
        self.root = root
        self.source = source_identity(root)
        self.step = 1
        self.global_qualification = global_qualification
        self.project = 'kaori-app-uat-wizard' if global_qualification else 'kaori-dev-fresh-wizard'
        self.plan = dict(
            image='',
            release='',
            hostname='',
            database_input='',
            redis_image='',
            provider_image='',
            tls_dir='auto',
            admin_email='',
        )
        self.pinned = bundle_release_plan(root) if global_qualification else {}
        if self.pinned:
            if self.pinned['source'] != self.source:
                raise ValueError('Installer source identity mismatch.')
            self.plan.update({key: self.pinned[key] for key in ('image', 'release', 'redis_image', 'provider_image')})
        self.port = '5500'
        self.profile = 'bundled'
        self.external = dict(DEFAULTS)
        self.dark = False
        self.custody = False
        self.phase = 'Not started'
        self.install_requested = False
        self.verify_requested = False
        self.install_process = None
        self.verify_process = None
        self.verified = False
        self.verification = 'Not run'
        self.upstream = {}
        self.local_port = '5501' if global_qualification else ''
        self.local_access = {}
        self.finished = False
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
        if self.global_qualification:
            try:
                self.command('install')
                valid = True
            except ValueError:
                valid = False
            return [
                ('Complete immutable installation plan', valid),
                ('Independent custody acknowledged', self.custody),
                ('Exact source unchanged', bool(self.source) and source_identity(self.root) == self.source),
                (
                    'Verified deployment bundle or clean tracked source',
                    bool(self.source) and source_identity(self.root) == self.source
                    if os.path.lexists(self.root / 'deployment-bundle.json')
                    else run_ok(['git', 'diff', '--quiet'], self.root)
                    and run_ok(['git', 'diff', '--cached', '--quiet'], self.root),
                ),
                ('Host administrator handoff available', bool(shutil.which('sudo'))),
                ('OpenSSL available for internal PKI', bool(shutil.which('openssl'))),
                *(
                    [
                        (
                            'Local application port available',
                            1024 <= int(self.local_port) <= 65535
                            and int(self.local_port) != self.wizard_port
                            and available_port(int(self.local_port)),
                        )
                    ]
                    if self.local_port and re.fullmatch(r'[1-9][0-9]{3,4}', self.local_port)
                    else []
                ),
                (
                    'Local Docker and Compose available',
                    local_docker(self.root) and run_ok(['docker', 'compose', 'version'], self.root),
                ),
            ]
        state = Path.home() / '.kaori-dev/fresh' / self.project
        tools = all(shutil.which(name) for name in ('bash', 'git', 'docker', 'openssl', 'flock'))
        return [
            ('Bundled PostgreSQL candidate selected', self.profile == 'bundled'),
            ('Independent custody acknowledged', self.custody),
            ('Host UID/GID 1000', os.getuid() == 1000 and os.getgid() == 1000),
            ('Linux filesystem', not re.match(r'^/mnt/[A-Za-z]/', str(self.root))),
            ('Exact source unchanged', bool(self.source) and source_identity(self.root) == self.source),
            (
                'Clean tracked source',
                run_ok(['git', 'diff', '--quiet'], self.root)
                and run_ok(['git', 'diff', '--cached', '--quiet'], self.root),
            ),
            (
                'Unused checkout and target',
                not any(os.path.lexists(path) for path in (self.root / '.env', self.root / 'secrets', state)),
            ),
            ('Host tools available', tools),
            (
                'Local Docker and Compose available',
                tools and local_docker(self.root) and run_ok(['docker', 'compose', 'version'], self.root),
            ),
            ('Application port available', int(self.port) != self.wizard_port and available_port(int(self.port))),
        ]

    def command(self, action):
        # No shell, no browser-supplied executable, no credentials in argv.
        if self.global_qualification:
            return self.global_command(action)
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

    def global_command(self, action):
        if (
            action != 'install'
            or not GLOBAL_PROJECT.fullmatch(self.project)
            or len(self.project) > 48
            or not re.fullmatch(r'[0-9a-f]{40}', self.source)
        ):
            raise ValueError('Invalid global qualification target.')
        plan = self.plan
        if (
            not all(DIGEST.fullmatch(plan[key]) for key in ('image', 'redis_image', 'provider_image'))
            or not RELEASE.fullmatch(plan['release'])
            or (plan['hostname'] != self.project + '.invalid' and not valid_application_hostname(plan['hostname']))
            or not re.fullmatch(r'[^@\s]+@[^@\s]+', plan['admin_email'])
            or plan['tls_dir'] != 'auto'
        ):
            raise ValueError('Invalid global qualification plan.')
        if (
            plan['hostname'] != self.project + '.invalid'
            or not re.fullmatch(r'[1-9][0-9]{3,4}', self.local_port)
            or not 1024 <= int(self.local_port) <= 65535
            or int(self.local_port) == self.wizard_port
        ):
            raise ValueError('Choose a distinct application port (1024–65535).')
        if self.pinned and (
            any(plan[key] != self.pinned[key] for key in ('image', 'release', 'redis_image', 'provider_image'))
            or (self.profile == 'bundled' and plan['database_input'] != self.pinned['postgres_image'])
        ):
            raise ValueError('Installer release identity cannot be changed.')
        if self.profile == 'bundled' and DIGEST.fullmatch(plan['database_input']):
            database_flag = '--postgres-image'
        elif self.profile == 'external':
            connection = validate_connection(self.external)
            return [
                'sudo',
                '--',
                'python3',
                '-I',
                str(self.root / 'scripts/setup/external_connection.py'),
                '--target',
                self.project,
                '--image',
                plan['image'],
                '--source',
                self.source,
                '--release',
                plan['release'],
                '--redis-image',
                plan['redis_image'],
                '--provider-image',
                plan['provider_image'],
                '--hostname',
                plan['hostname'],
                '--admin-email',
                plan['admin_email'],
                '--connection',
                json.dumps(connection),
                '--local-port',
                self.local_port,
            ]
        else:
            raise ValueError('Invalid PostgreSQL profile input.')
        args = [
            'sudo',
            '--',
            'bash',
            str(self.root / 'kaori'),
            'install',
            '--qualification',
            '--target',
            self.project,
            '--image',
            plan['image'],
            '--source',
            self.source,
            '--release',
            plan['release'],
            database_flag,
            plan['database_input'],
            '--redis-image',
            plan['redis_image'],
            '--provider-image',
            plan['provider_image'],
            '--tls-dir',
            plan['tls_dir'],
            '--hostname',
            plan['hostname'],
            '--admin-email',
            plan['admin_email'],
        ]
        if self.local_port:
            args += ['--local-port', self.local_port]
        return args

    def global_advance(self, values):
        fields = {
            1: {'project', 'image', 'release'},
            2: {'profile', 'database_input'},
            3: {'redis_image', 'provider_image', 'admin_email', 'custody'},
        }
        if self.step == 2:
            if values['action'] in ('select-bundled', 'select-external'):
                if not set(values) <= {'action', 'profile', 'database_input', *DEFAULTS}:
                    raise ValueError('Invalid database selection.')
                self.profile = values['action'].removeprefix('select-')
                self.custody = False
                return
            fields[2] = {'profile', *DEFAULTS} if self.profile == 'external' else {'profile', 'database_input'}
        expected = fields[self.step] | {'action'}
        if values['action'] == 'back' and self.step > 1 and set(values) <= expected:
            self.step -= 1
            self.custody = False
            return
        if self.step == 1:
            expected.update(set(values) & {'local_port'})
        if values['action'] != 'next' or set(values) != expected:
            raise ValueError('Invalid installation fields.')
        if self.pinned and any(
            key in values and values[key] != self.pinned[key]
            for key in ('image', 'release', 'redis_image', 'provider_image')
        ):
            raise ValueError('Installer release identity cannot be changed.')
        if self.step == 1:
            # Keep the isolated engine identity; the form accepts a short instance name.
            name = values['project']
            if not name.startswith('kaori-app-uat-'):
                name = 'kaori-app-uat-' + name
            if (
                not GLOBAL_PROJECT.fullmatch(name)
                or len(name) > 48
                or not DIGEST.fullmatch(values['image'])
                or not RELEASE.fullmatch(values['release'])
                or any(
                    os.path.lexists(Path(parent) / name)
                    for parent in ('/etc/kaori/targets', '/var/lib/kaori/targets', '/opt/kaori/targets')
                )
            ):
                raise ValueError('Invalid target or immutable artifact.')
            local_port = values.get('local_port', self.local_port).strip()
            if (
                not re.fullmatch(r'[1-9][0-9]{3,4}', local_port)
                or not 1024 <= int(local_port) <= 65535
                or int(local_port) == self.wizard_port
            ):
                raise ValueError('Choose a distinct application port (1024–65535).')
            self.project = name
            self.local_port = local_port
            self.plan['hostname'] = name + '.invalid'
        elif self.step == 2:
            if values['profile'] != self.profile:
                raise ValueError('Select the database profile before continuing.')
            if self.profile == 'external':
                self.external = validate_connection({key: values[key] for key in DEFAULTS})
                self.plan['database_input'] = ''
            else:
                value = values['database_input']
                if self.pinned:
                    if value not in ('', self.pinned['postgres_image']):
                        raise ValueError('Bundled PostgreSQL uses the pinned installer image.')
                    value = values['database_input'] = self.pinned['postgres_image']
                if not DIGEST.fullmatch(value):
                    raise ValueError('Invalid bundled database image.')
        else:
            if (
                values['custody'] != 'yes'
                or not all(DIGEST.fullmatch(values[key]) for key in ('redis_image', 'provider_image'))
                or not re.fullmatch(r'[^@\s]+@[^@\s]+', values['admin_email'])
            ):
                raise ValueError('Invalid security plan.')
            self.custody = True
        self.plan.update({key: values[key] for key in fields[self.step] if key in self.plan})
        self.step += 1

    def advance(self, values):
        action = values.get('action')
        if action == 'finish' and set(values) == {'action'}:
            if not self.can_finish:
                raise ValueError('Wait until installation has stopped.')
            self.finished = True
            return
        if action == 'theme' and set(values) == {'action'}:
            self.dark = not self.dark
            return
        if self.global_qualification and self.step < 4:
            self.global_advance(values)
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
            self.phase = AWAITING_CONFIRMATION
            self.install_requested = True
        elif self.step == 5 and action == 'verify' and set(values) == {'action'}:
            if (
                self.global_qualification
                or self.phase != 'Installation running'
                or self.verify_process is not None
                or self.verify_requested
                or self.verified
            ):
                raise ValueError('Installation is not available for verification.')
            self.verify_requested = True
        else:
            raise ValueError('Invalid action for the current stage.')

    @property
    def application_url(self):
        hostname = self.plan['hostname']
        if self.global_qualification and self.local_port:
            return f'https://localhost:{self.local_port}/'
        if self.global_qualification and valid_application_hostname(hostname):
            return 'https://' + hostname + '/'
        return ''

    @property
    def open_application_url(self):
        if not self.verified or (self.local_port and not self.local_access.get('ready')):
            return ''
        return self.application_url

    def refresh_local_access(self):
        if not self.verified or not self.local_port:
            return
        try:
            result = json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        '-I',
                        str(self.root / 'scripts/setup/private_upstream.py'),
                        self.project,
                        '--local-json',
                        self.local_port,
                    ],
                    cwd=self.root,
                    stdin=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=8,
                )
            )
            self.local_access = result if isinstance(result, dict) else {}
        except (OSError, subprocess.SubprocessError, ValueError):
            self.local_access = {}

    @property
    def can_finish(self):
        return (
            self.global_qualification
            and self.step == 5
            and not self.confirmation_pending
            and not self.install_requested
            and self.install_process is None
            and self.verify_process is None
            and not self.verify_requested
        )

    @property
    def confirmation_text(self):
        name = self.project.removeprefix('kaori-app-uat-') if self.global_qualification else self.project
        return f'INSTALL {name}'

    @property
    def confirmation_pending(self):
        return self.step == 5 and self.phase == AWAITING_CONFIRMATION

    def poll(self, *, terminal_ready=True):
        if self.install_requested:
            self.install_requested = False
            # HTTP merely requests a handoff. Only the private host terminal authorizes it.
            if self.global_qualification:
                print(f'\nApplication instance: {self.project.removeprefix("kaori-app-uat-")}')
                print(f'Release: {self.plan["release"]}')
                print(f'Database profile: {self.profile.title()}')
                print(f'Application URL: {self.application_url or "HTTPS ingress not configured"}')
                print('Authorize the reviewed plan, required images, private configuration and recovery setup.')
                if self.profile == 'external':
                    print('Confirm DBA-approved private single-writer database routing and independent custody.')
                if os.getenv('KAORI_TECHNICAL_OUTPUT') == '1':
                    print('Administrator command (review only; do not execute):')
                    print(shlex.join([*self.command('install'), '--install-confirmation', self.confirmation_text]))
            else:
                print(f'\nReview isolated target: {self.project}; application port: {self.port}.')
            print('\nKeep this terminal private; do not record recovery shares or passwords.')
            print(f'Type exactly: {self.confirmation_text}')
            print('Or type CANCEL to return to Review & Install.')
            print('Confirmation: ', end='', flush=True)
        if self.confirmation_pending and terminal_ready:
            answer = input('')
            if answer == 'CANCEL':
                self.step = 4
                self.phase = 'Installation cancelled. Nothing was started.'
                print(f'{self.phase} Refresh the Setup Wizard to review again. Ctrl+C closes the Wizard.', flush=True)
                return
            if answer != self.confirmation_text:
                print(f'Invalid confirmation. Nothing was started. Type exactly: {self.confirmation_text}')
                print('Or type CANCEL to return to Review & Install.')
                print('Confirmation: ', end='', flush=True)
                return
            if not all(ok for _, ok in self.checks()):
                self.step = 4
                self.phase = 'Installation not started; host prerequisites changed.'
                print(f'{self.phase} Refresh the Setup Wizard and resolve the blocked checks.', flush=True)
                return
            try:
                command = self.command('install')
                if self.global_qualification:
                    command += ['--install-confirmation', answer]
                self.install_process = subprocess.Popen(command, cwd=self.root)
                self.phase = 'Installation running'
            except OSError:
                self.phase = 'Installation could not start; inspect the terminal.'
                print(
                    f'{self.phase} Refresh the Setup Wizard. Preserve any target state. Select Finish or type EXIT to close setup.',
                    flush=True,
                )
        if self.install_process is not None and self.install_process.poll() is not None:
            self.verified = self.global_qualification and self.install_process.returncode == 0
            self.phase = (
                'Application runtime verified'
                if self.verified
                else 'Installation stopped. Inspect the terminal; preserve the instance.'
            )
            if self.global_qualification:
                self.verification = 'Install and doctor completed' if self.verified else 'Install or doctor failed'
                if self.verified:
                    try:
                        self.upstream = json.loads(
                            subprocess.check_output(
                                [
                                    sys.executable,
                                    '-I',
                                    str(self.root / 'scripts/setup/private_upstream.py'),
                                    self.project,
                                    '--json',
                                ],
                                cwd=self.root,
                                stdin=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                text=True,
                                timeout=8,
                            )
                        )
                    except (OSError, subprocess.SubprocessError, ValueError):
                        self.upstream = {}
                    self.refresh_local_access()
            if self.global_qualification:
                print(
                    '\nInstallation completed. Refresh the Setup Wizard for the result.'
                    if self.verified
                    else '\nInstallation stopped. Refresh the Setup Wizard for the result; preserve the instance.',
                    flush=True,
                )
                print(
                    'Select Finish in the browser, or type EXIT and press Enter to close setup without stopping services.',
                    flush=True,
                )
            self.install_process = None
        if self.verify_requested:
            self.verify_requested = False
            if self.install_process is not None and self.verify_process is None:
                if not web_available(int(self.port)):
                    self.verification = 'Web readiness not observed; doctor not run.'
                    return
                try:
                    self.verify_process = subprocess.Popen(
                        self.command('doctor'),
                        cwd=self.root,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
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
                self.verification = (
                    'Doctor passed'
                    if self.verified
                    else 'Doctor did not prove readiness; inspect target in the terminal.'
                )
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

    def reply(self, status, body=b'', kind='text/plain; charset=utf-8', *, referrer_policy='no-referrer', **headers):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', referrer_policy)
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
                cookies[COOKIE].value.encode('utf-8'),
                self.wizard.session.encode('utf-8'),
            )
        except (CookieError, ValueError, TypeError):
            return False

    def render(self, error='', status=HTTPStatus.OK):
        w = self.wizard
        checks = w.checks() if w.step == 4 else []
        body = (
            w.templates.get_template('setup/wizard.html')
            .render(
                w=w,
                steps=STEPS,
                checks=checks,
                error=error,
                can_install=bool(checks) and all(ok for _, ok in checks),
            )
            .encode('utf-8')
        )
        # Authenticated form documents live at the canonical "/" URL, after
        # the one-time entry capability has been consumed. no-referrer would
        # make native browser form POSTs carry Origin: null. Keep exact Origin
        # and CSRF enforcement, and never disclose referrers across origins.
        self.reply(status, body, 'text/html; charset=utf-8', referrer_policy='same-origin')

    def do_GET(self):
        w = self.wizard
        if not self.host_ok():
            self.reply(HTTPStatus.FORBIDDEN)
            return
        if not w.opened and secrets.compare_digest(self.path.encode('utf-8'), ('/open/' + w.entry).encode('utf-8')):
            w.opened = True
            self.reply(
                HTTPStatus.SEE_OTHER,
                Location='/',
                Set_Cookie=f'{COOKIE}={w.session}; Path=/; HttpOnly; SameSite=Strict',
            )
            return
        if w.finished or not self.authorized():
            self.reply(HTTPStatus.FORBIDDEN)
            return
        if self.path == '/':
            w.refresh_local_access()
            self.render()
            return
        if self.path == '/local-ca.crt':
            if not w.local_port or not w.open_application_url:
                self.reply(HTTPStatus.FORBIDDEN)
                return
            try:
                path = Path('/opt/kaori/targets') / w.project / 'local-ca.crt'
                data = path.read_bytes()
                fingerprint = sha256(ssl.PEM_cert_to_DER_cert(data.decode('ascii'))).hexdigest()
                if fingerprint != w.local_access.get('fingerprint'):
                    raise ValueError('Certificate changed')
            except (OSError, ValueError, UnicodeError):
                self.reply(HTTPStatus.NOT_FOUND)
                return
            self.reply(
                HTTPStatus.OK,
                data,
                'application/x-x509-ca-cert',
                Content_Disposition='attachment; filename="kaori-local-ca.crt"',
            )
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
        if (
            w.finished
            or not self.host_ok()
            or not self.authorized()
            or self.path != '/'
            or self.headers.get_all('Origin') != [w.origin]
        ):
            self.reply(HTTPStatus.FORBIDDEN)
            return
        try:
            if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                raise ValueError('Invalid form.')
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= MAX_BODY:
                raise ValueError('Invalid form.')
            fields = parse_qs(
                self.rfile.read(size).decode('utf-8'), keep_blank_values=True, strict_parsing=True, max_num_fields=16
            )
            if any(len(values) != 1 for values in fields.values()):
                raise ValueError('Invalid form.')
            if not secrets.compare_digest(fields.pop('csrf', [''])[0].encode('utf-8'), w.csrf.encode('utf-8')):
                self.reply(HTTPStatus.FORBIDDEN)
                return
            w.advance({key: values[0] for key, values in fields.items()})
        except (ValueError, UnicodeError):
            self.render('Invalid input or blocked prerequisite. Review this stage.', HTTPStatus.BAD_REQUEST)
            return
        if w.finished:
            # The temporary HTTP server will exit after this response. Do not
            # depend on a second request, static assets or a session cookie.
            body = (
                w.templates.from_string(
                    '<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<title>KAORI Setup Closed</title><main><h1>Setup closed</h1>'
                    '<p>The temporary setup session has ended. Application services were not stopped.</p>'
                    '{% if url %}<p><a href="{{ url }}" rel="noopener noreferrer">Open KAORI</a> '
                    '— configured HTTPS address; verify first login.</p>{% endif %}'
                    '<p>You may close this tab.</p></main></html>'
                )
                .render(url=w.open_application_url)
                .encode('utf-8')
            )
            self.reply(
                HTTPStatus.OK,
                body,
                'text/html; charset=utf-8',
                Set_Cookie=f'{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0',
            )
            return
        self.reply(HTTPStatus.SEE_OTHER, Location='/')


def main():
    if (
        sys.argv[1:] not in ([], ['--qualification'])
        or os.getuid() == 0
        or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
    ):
        raise SystemExit('Setup Wizard requires a private, non-root host terminal.')
    wizard = Wizard(global_qualification=sys.argv[1:] == ['--qualification'])
    with SetupServer(wizard) as server:
        print(
            'KAORI Setup Wizard — Server installation'
            if wizard.global_qualification
            else 'KAORI Setup Wizard — Development'
        )
        print(f'Open once in your local browser: {wizard.origin}/open/{wizard.entry}')
        print('Do not share the URL or forward the wizard port. Ctrl+C stops the session.')
        try:
            while not wizard.finished:
                server.handle_request()
                if wizard.finished:
                    break
                pending = wizard.confirmation_pending
                ready = (pending or wizard.can_finish) and bool(select.select([sys.stdin], [], [], 0)[0])
                if ready and not pending:
                    if input().strip() == 'EXIT':
                        wizard.finished = True
                        break
                    print('Type EXIT and press Enter, or select Finish in the browser.', flush=True)
                wizard.poll(terminal_ready=pending and ready)
            print('Setup closed. Installed application services remain unchanged.', flush=True)
        except (KeyboardInterrupt, EOFError):
            print('\nWizard closed. Preserve the target; do not automatically reset or retry.')


if __name__ == '__main__':
    main()
