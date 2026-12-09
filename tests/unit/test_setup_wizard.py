"""Behavioral tests for the isolated Setup Wizard (#5976); no provider mutation."""

from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

import pytest

from scripts.setup import web_wizard

ROOT = Path(__file__).resolve().parents[2]


def _element_attributes(page: str, tag: str, **selector: str | None) -> dict[str, str | None]:
    """Find one rendered element regardless of source line breaks and attribute order."""
    matches = []

    class ElementParser(HTMLParser):
        def handle_starttag(self, name, attrs):
            attributes = dict(attrs)
            if name == tag and all(key in attributes and attributes[key] == value for key, value in selector.items()):
                matches.append(attributes)

    parser = ElementParser()
    parser.feed(page)
    parser.close()
    assert len(matches) == 1, f'Expected exactly one {tag} matching {selector}; found {len(matches)}'
    return matches[0]


@pytest.fixture
def wizard(monkeypatch):
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: 'a' * 40)
    w = web_wizard.Wizard(ROOT)
    monkeypatch.setattr(
        w,
        'checks',
        lambda: [
            ('Bundled profile', w.profile == 'bundled'),
            ('Custody', w.custody),
        ],
    )
    return w


def complete_plan(w, profile='bundled'):
    w.advance({'action': 'next', 'project': 'kaori-dev-fresh-example', 'port': '5501'})
    w.advance({'action': 'next', 'profile': profile})
    w.advance({'action': 'next', 'custody': 'yes'})


@pytest.mark.parametrize(
    ('project', 'port'),
    [
        ('../../etc', '5501'),
        ('kaori-dev-fresh-x;id', '5501'),
        ('kaori-dev-fresh-x', '5000'),
        ('kaori-dev-fresh-x', '65536'),
        ('kaori-dev-fresh-x', '05500'),
        ('kaori-dev-fresh-x', '$(id)'),
    ],
)
def test_invalid_target_is_rejected_without_changing_stage(wizard, project, port):
    with pytest.raises(ValueError):
        wizard.advance({'action': 'next', 'project': project, 'port': port})
    assert wizard.step == 1
    assert wizard.project == 'kaori-dev-fresh-wizard'


def test_navigation_and_exact_cli_handoff(wizard):
    wizard.advance({'action': 'next', 'project': 'kaori-dev-fresh-example', 'port': '5501'})
    wizard.advance({'action': 'back', 'profile': 'external'})
    assert wizard.step == 1
    complete_plan(wizard)
    assert wizard.step == 4
    assert wizard.command('install') == [
        'bash',
        str(ROOT / 'kaori'),
        'install',
        '--project',
        'kaori-dev-fresh-example',
        '--port',
        '5501',
    ]
    wizard.advance({'action': 'install'})
    assert wizard.step == 5 and wizard.install_requested
    assert not wizard.verified
    with pytest.raises(ValueError):
        wizard.advance({'action': 'install'})


def test_external_profile_cannot_activate(wizard):
    complete_plan(wizard, 'external')
    with pytest.raises(ValueError):
        wizard.advance({'action': 'install'})
    assert wizard.step == 4 and not wizard.install_requested


def test_terminal_confirmation_is_required(wizard, monkeypatch):
    complete_plan(wizard)
    wizard.advance({'action': 'install'})
    monkeypatch.setattr('builtins.input', lambda _prompt: 'CANCEL')
    monkeypatch.setattr(web_wizard.subprocess, 'Popen', lambda *_a, **_kw: pytest.fail('unexpected mutation'))
    wizard.poll()
    assert wizard.install_process is None and not wizard.verified
    assert wizard.step == 4 and not wizard.install_requested


def test_confirmation_wait_retry_and_cancel(wizard, monkeypatch, capsys):
    complete_plan(wizard)
    wizard.advance({'action': 'install'})
    answers = iter(['kaori-dev-fresh-example', 'CANCEL'])
    monkeypatch.setattr('builtins.input', lambda _prompt: next(answers))
    monkeypatch.setattr(web_wizard.subprocess, 'Popen', lambda *_a, **_kw: pytest.fail('unexpected mutation'))
    wizard.poll(terminal_ready=False)
    assert wizard.confirmation_pending and wizard.install_process is None
    assert 'Type exactly: INSTALL kaori-dev-fresh-example' in capsys.readouterr().out
    wizard.poll()
    assert wizard.confirmation_pending and wizard.step == 5
    assert 'Invalid confirmation. Nothing was started.' in capsys.readouterr().out
    wizard.poll()
    assert wizard.step == 4 and not wizard.confirmation_pending
    assert 'Refresh the Setup Wizard' in capsys.readouterr().out


def test_confirmation_rechecks_prerequisites(wizard, monkeypatch, capsys):
    complete_plan(wizard)
    wizard.advance({'action': 'install'})
    monkeypatch.setattr('builtins.input', lambda _prompt: wizard.confirmation_text)
    monkeypatch.setattr(wizard, 'checks', lambda: [('Host changed', False)])
    monkeypatch.setattr(web_wizard.subprocess, 'Popen', lambda *_a, **_kw: pytest.fail('unexpected mutation'))
    wizard.poll()
    assert wizard.step == 4 and wizard.install_process is None
    assert 'host prerequisites changed' in capsys.readouterr().out


class Process:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


def test_ready_requires_actual_doctor_exit(wizard, monkeypatch):
    complete_plan(wizard)
    wizard.advance({'action': 'install'})
    monkeypatch.setattr('builtins.input', lambda _prompt: 'INSTALL kaori-dev-fresh-example')
    installer, doctor = Process(), Process()
    calls = []

    def spawn(args, **kwargs):
        calls.append((args, kwargs))
        return installer if args[2] == 'install' else doctor

    monkeypatch.setattr(web_wizard.subprocess, 'Popen', spawn)
    monkeypatch.setattr(web_wizard, 'web_available', lambda _port: True)
    wizard.poll()
    assert not wizard.verified
    assert calls[0][0] == wizard.command('install')
    assert 'stdout' not in calls[0][1]
    wizard.advance({'action': 'verify'})
    wizard.poll()
    assert not wizard.verified
    assert calls[1][0] == wizard.command('doctor')
    doctor.code = 1
    wizard.poll()
    assert not wizard.verified
    doctor.code = None
    wizard.advance({'action': 'verify'})
    wizard.poll()
    doctor.code = 0
    wizard.poll()
    assert wizard.verified
    installer.code = 0
    wizard.poll()
    assert not wizard.verified


def test_verify_not_run_before_web_available(wizard, monkeypatch):
    complete_plan(wizard)
    wizard.step = 5
    wizard.phase = 'Installation running'
    wizard.install_process = Process()
    monkeypatch.setattr(web_wizard, 'web_available', lambda _port: False)
    monkeypatch.setattr(web_wizard.subprocess, 'Popen', lambda *_a, **_kw: pytest.fail('premature doctor'))
    wizard.advance({'action': 'verify'})
    wizard.poll()
    assert not wizard.verified and wizard.verify_process is None


@pytest.fixture
def browser(wizard):
    with web_wizard.SetupServer(wizard) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(method, path='/', fields=None, headers=None):
            connection = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                body = urlencode(fields) if fields is not None else None
                request_headers = {'Content-Type': 'application/x-www-form-urlencoded'}
                request_headers.update(headers or {})
                connection.request(method, path, body, request_headers)
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read().decode()
            finally:
                connection.close()

        yield request
        server.shutdown()
        thread.join(timeout=5)


def test_finish_requires_authorized_post_and_preserves_services(wizard, browser):
    wizard.global_qualification = True
    wizard.plan['hostname'] = 'kaori.company.net'
    wizard.step = 5
    wizard.phase = 'Application runtime verified'
    wizard.verified = True
    status, headers, _ = browser('GET', '/open/' + wizard.entry)
    assert status == 303
    auth = {'Cookie': headers['Set-Cookie'].split(';', 1)[0], 'Origin': wizard.origin}
    form = {'csrf': wizard.csrf, 'action': 'finish'}
    assert browser('POST', fields=form)[0] == 403
    assert browser('POST', fields={**form, 'csrf': 'wrong'}, headers=auth)[0] == 403
    wizard.install_process = Process()
    assert browser('POST', fields=form, headers=auth)[0] == 400
    assert not wizard.finished
    wizard.install_process = None
    status, headers, page = browser('POST', fields=form, headers=auth)
    assert status == 200 and wizard.finished
    assert 'Max-Age=0' in headers['Set-Cookie']
    assert 'Setup closed' in page and 'href="https://kaori.company.net/"' in page
    assert browser('GET', headers=auth)[0] == 403


def test_loopback_access_csrf_and_all_five_stages(wizard, browser):
    assert browser('GET')[0] == 403
    assert browser('GET', '/open/' + wizard.entry, headers={'Host': 'example.test'})[0] == 403
    status, headers, _ = browser('GET', '/open/' + wizard.entry)
    assert status == 303
    assert 'HttpOnly' in headers['Set-Cookie'] and 'SameSite=Strict' in headers['Set-Cookie']
    assert headers['Cache-Control'] == 'no-store'
    assert headers['Referrer-Policy'] == 'no-referrer'
    assert browser('GET', '/open/' + wizard.entry)[0] == 403
    cookie = headers['Set-Cookie'].split(';', 1)[0]
    auth = {'Cookie': cookie, 'Origin': wizard.origin}

    def post(fields):
        return browser('POST', fields={'csrf': wizard.csrf, **fields}, headers=auth)

    status, headers, body = browser('GET', headers=auth)
    assert status == 200 and 'Step 1 of 5' in body
    assert headers['Referrer-Policy'] == 'same-origin'
    assert wizard.entry not in body
    assert (
        browser('POST', fields={'csrf': wizard.csrf, 'action': 'theme'}, headers={**auth, 'Origin': 'null'})[0] == 403
    )
    assert browser('POST', fields={'csrf': wizard.csrf, 'action': 'theme'}, headers={'Cookie': cookie})[0] == 403
    assert not wizard.dark
    assert post({'action': 'theme'})[0] == 303
    assert wizard.dark and wizard.step == 1
    status, headers, body = browser('GET', headers=auth)
    assert status == 200 and 'Switch to light mode' in body
    assert headers['Referrer-Policy'] == 'same-origin'
    assert post({'action': 'theme'})[0] == 303
    assert not wizard.dark and wizard.step == 1
    status, headers, _ = post({'action': 'invalid'})
    assert status == 400 and headers['Referrer-Policy'] == 'same-origin'
    assert browser('POST', fields={'csrf': 'wrong', 'action': 'theme'}, headers=auth)[0] == 403
    assert (
        browser(
            'POST', fields={'csrf': wizard.csrf, 'action': 'theme'}, headers={**auth, 'Origin': 'http://example.test'}
        )[0]
        == 403
    )
    assert post({'action': 'next', 'project': 'kaori-dev-fresh-http', 'port': '5501'})[0] == 303
    assert 'Step 2 of 5' in browser('GET', headers=auth)[2]
    assert post({'action': 'next', 'profile': 'bundled'})[0] == 303
    assert 'Step 3 of 5' in browser('GET', headers=auth)[2]
    assert post({'action': 'next', 'custody': 'yes'})[0] == 303
    assert 'Step 4 of 5' in browser('GET', headers=auth)[2]
    assert post({'action': 'install'})[0] == 303
    status, _, body = browser('GET', headers=auth)
    assert status == 200 and 'Step 5 of 5' in body and 'Installation not yet verified' in body
    assert 'Open KAORI' not in body
    assert wizard.install_requested and not wizard.verified
    assert browser('GET', '/../../.env', headers=auth)[0] == 404


@pytest.mark.parametrize(
    ('profile', 'database_input', 'flag'),
    [
        ('bundled', 'registry.invalid/postgres@sha256:' + 'b' * 64, '--postgres-image'),
        ('external', '', '--connection'),
    ],
)
def test_global_wizard_hands_off_to_same_cli(monkeypatch, capsys, profile, database_input, flag):
    monkeypatch.delenv('KAORI_TECHNICAL_OUTPUT', raising=False)
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: 'a' * 40)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    image = 'registry.invalid/kaori@sha256:' + 'c' * 64
    w.advance({'action': 'next', 'project': 'example', 'image': image, 'release': 'v1.2.3'})
    if profile == 'external':
        w.advance({'action': 'select-external'})
        w.advance(
            {
                'action': 'next',
                'profile': profile,
                **web_wizard.DEFAULTS,
                'db_host': 'db.internal',
                'ca_path': '/root/postgres-ca.pem',
            }
        )
    else:
        w.advance({'action': 'next', 'profile': profile, 'database_input': database_input})
    w.advance(
        {
            'action': 'next',
            'redis_image': image,
            'provider_image': image,
            'admin_email': 'admin@example.org',
            'custody': 'yes',
        }
    )
    args = w.command('install')
    if profile == 'bundled':
        assert args[:6] == ['sudo', '--', 'bash', str(ROOT / 'kaori'), 'install', '--qualification']
    else:
        assert args[:5] == ['sudo', '--', 'python3', '-I', str(ROOT / 'scripts/setup/external_connection.py')]
    assert args[args.index('--target') + 1] == 'kaori-app-uat-example'
    assert '--customer-env' not in args
    assert args[args.index('--hostname') + 1] == 'kaori-app-uat-example.invalid'
    assert args[args.index('--local-port') + 1] == '5501'
    if profile == 'bundled':
        assert args[args.index(flag) + 1] == database_input
        assert args[args.index('--tls-dir') + 1] == 'auto'
    else:
        assert '"db_host": "db.internal"' in args[args.index(flag) + 1]
        assert '--external-postgres-input-dir' not in args
    monkeypatch.setattr(w, 'checks', lambda: [('fixture', True)])
    w.advance({'action': 'install'})
    assert w.confirmation_text == 'INSTALL example'
    assert w.confirmation_pending
    page = w.templates.get_template('setup/wizard.html').render(
        w=w,
        steps=web_wizard.STEPS,
        checks=[],
        error='',
        can_install=False,
    )
    assert 'INSTALL example' in page and 'CANCEL' in page
    answers = iter(['INSTALL kaori-app-uat-example', 'INSTALL example'])
    monkeypatch.setattr('builtins.input', lambda _prompt: next(answers))

    class Completed:
        returncode = 0

        def poll(self):
            return self.returncode

    spawned = []

    def spawn(command, **kwargs):
        spawned.append(command)
        return Completed()

    monkeypatch.setattr(web_wizard.subprocess, 'Popen', spawn)
    upstream_calls = []

    def observe(args, **kwargs):
        upstream_calls.append(args)
        if '--local-json' in args:
            return '{"ready":true,"fingerprint":"test"}'
        return '{"ip":"172.22.0.8","port":5000,"network":"kaori-app-uat-example"}'

    monkeypatch.setattr(web_wizard.subprocess, 'check_output', observe)
    w.poll()
    assert w.confirmation_pending and w.install_process is None and not w.verified
    assert not spawned
    w.poll()
    assert spawned == [args + ['--install-confirmation', 'INSTALL example']]
    output = capsys.readouterr().out
    assert 'Application instance: example' in output
    assert 'Type exactly: INSTALL example' in output
    assert 'kaori-app-uat-' not in output and 'Administrator command' not in output
    assert w.verified
    assert w.verification == 'Install and doctor completed'
    assert upstream_calls[0][-2:] == [w.project, '--json']
    assert w.upstream['ip'] == '172.22.0.8'
    page = w.templates.get_template('setup/wizard.html').render(
        w=w,
        steps=web_wizard.STEPS,
        checks=[],
        error='',
        can_install=False,
    )
    assert 'href="https://localhost:5501/"' in page
    assert 'Private Application Upstream' not in page


def test_global_wizard_blocks_missing_openssl(monkeypatch):
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: 'a' * 40)
    monkeypatch.setattr(web_wizard, 'local_docker', lambda _root: True)
    monkeypatch.setattr(web_wizard, 'run_ok', lambda *_args: True)
    monkeypatch.setattr(web_wizard.shutil, 'which', lambda name: None if name == 'openssl' else '/usr/bin/sudo')
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    image = 'registry.invalid/kaori@sha256:' + 'c' * 64
    w.advance({'action': 'next', 'project': 'kaori-app-uat-example', 'image': image, 'release': 'v1.2.3'})
    w.advance({'action': 'next', 'profile': 'bundled', 'database_input': image})
    w.advance(
        {
            'action': 'next',
            'redis_image': image,
            'provider_image': image,
            'admin_email': 'admin@example.org',
            'custody': 'yes',
        }
    )
    assert not dict(w.checks())['OpenSSL available for internal PKI']
    with pytest.raises(ValueError):
        w.advance({'action': 'install'})
    assert w.step == 4 and not w.install_requested


def test_pinned_bundle_wizard_uses_reviewed_images(monkeypatch):
    image = 'registry.invalid/kaori@sha256:' + 'a' * 64
    plan = dict(
        source='a' * 40,
        release='v1.2.3-rc.1',
        image=image,
        postgres_image='registry.invalid/postgres@sha256:' + 'b' * 64,
        redis_image='registry.invalid/redis@sha256:' + 'c' * 64,
        provider_image='registry.invalid/openbao@sha256:' + 'd' * 64,
    )
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: plan['source'])
    monkeypatch.setattr(web_wizard, 'bundle_release_plan', lambda _root: plan)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    assert w.plan['image'] == image
    with pytest.raises(ValueError, match='cannot be changed'):
        w.advance(
            dict(action='next', project='kaori-app-uat-example', image=plan['redis_image'], release=plan['release'])
        )
    w.advance(dict(action='next', project='kaori-app-uat-example', image=image, release=plan['release']))
    w.advance(dict(action='next', profile='bundled', database_input=''))
    w.advance(
        dict(
            action='next',
            redis_image=plan['redis_image'],
            provider_image=plan['provider_image'],
            admin_email='admin@example.org',
            custody='yes',
        )
    )
    args = w.command('install')
    assert args[args.index('--postgres-image') + 1] == plan['postgres_image']
    assert args[args.index('--image') + 1] == image


def test_global_wizard_rejects_hostname_and_env_fields(monkeypatch):
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: 'a' * 40)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    image = 'registry.invalid/kaori@sha256:' + 'c' * 64
    first = dict(action='next', project='kaori-app-uat-example', image=image, release='v1.2.3')
    for field in ('hostname', 'customer_env'):
        with pytest.raises(ValueError):
            w.advance({**first, field: 'unexpected'})
        assert w.step == 1
    page = w.templates.get_template('setup/wizard.html').render(
        w=w,
        steps=web_wizard.STEPS,
        checks=[],
        error='',
        can_install=False,
    )
    assert 'name="hostname"' not in page
    assert 'name="customer_env"' not in page
    assert 'Use an existing HTTPS endpoint instead' not in page
    with pytest.raises(ValueError):
        w.advance({**first, 'hostname': 'kaori.company.net'})
    w.advance({**first, 'local_port': '5502'})
    w.advance(dict(action='next', profile='bundled', database_input=image))
    w.advance(
        dict(action='next', redis_image=image, provider_image=image, admin_email='admin@example.org', custody='yes')
    )
    args = w.command('install')
    assert args[args.index('--hostname') + 1] == 'kaori-app-uat-example.invalid'
    assert args[args.index('--local-port') + 1] == '5502'
    assert w.application_url == 'https://localhost:5502/'
    assert '--customer-env' not in args


@pytest.mark.parametrize('step', range(1, 6))
@pytest.mark.parametrize('dark', [False, True])
def test_wizard_uses_one_shared_shell_for_all_stages(wizard, step, dark):
    wizard.step = step
    wizard.dark = dark
    page = wizard.templates.get_template('setup/wizard.html').render(
        w=wizard,
        steps=web_wizard.STEPS,
        checks=[],
        error='',
        can_install=False,
    )
    assert page.count('data-setup-shell') == 1
    assert page.count('aria-current="step"') == 1
    shell = page[page.index('data-setup-shell') :]
    assert shell.index('<header') < shell.index('<nav') < shell.index('<section') < shell.index('<footer')
    assert 'max-w-5xl' not in page and 'md:col-span-2' not in page
    assert f'Step {step} of 5' in page
    assert ('Switch to light mode' if dark else 'Switch to dark mode') in page


def test_external_profile_form_switch_and_secret_field_rejection(monkeypatch):
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: 'a' * 40)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    image = 'registry.invalid/kaori@sha256:' + 'c' * 64
    w.advance(dict(action='next', project='example', image=image, release='v1.2.3'))

    def render():
        return w.templates.get_template('setup/wizard.html').render(
            w=w, steps=web_wizard.STEPS, checks=[], error='', can_install=False
        )

    assert 'name="db_host"' not in render()
    w.advance(dict(action='select-external', profile='bundled', database_input=''))
    assert 'name="db_host"' in render()
    assert 'name="password"' not in render()
    values = dict(
        web_wizard.DEFAULTS, action='next', profile='external', db_host='db.internal', ca_path='/root/postgres-ca.pem'
    )
    with pytest.raises(ValueError):
        w.advance(dict(values, password='unexpected'))
    w.advance(dict(action='select-bundled', profile='external', **web_wizard.DEFAULTS))
    assert 'name="db_host"' not in render()
    w.advance(dict(action='select-external', profile='bundled', database_input=''))
    w.advance(values)
    assert w.step == 3


@pytest.mark.parametrize('dark', [False, True])
@pytest.mark.parametrize('profile', ['bundled', 'external'])
def test_pinned_security_stage_uses_compact_application_controls(monkeypatch, dark, profile):
    image = 'registry.invalid/kaori@sha256:' + 'a' * 64
    plan = dict(
        source='a' * 40, release='v1.2.3', image=image, postgres_image=image, redis_image=image, provider_image=image
    )
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: plan['source'])
    monkeypatch.setattr(web_wizard, 'bundle_release_plan', lambda _root: plan)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    w.step = 3
    w.dark = dark
    w.profile = profile
    page = w.templates.get_template('setup/wizard.html').render(
        w=w,
        steps=web_wizard.STEPS,
        checks=[],
        error='',
        can_install=False,
    )
    assert 'Infrastructure release details' not in page
    for field in ('redis_image', 'provider_image'):
        attrs = _element_attributes(page, 'input', name=field)
        assert attrs['type'] == 'hidden' and attrs['value'] == image
    assert _element_attributes(page, 'input', name='admin_email')['type'] == 'email'
    custody = _element_attributes(page, 'input', name='custody')
    assert custody['type'] == 'checkbox' and custody['value'] == 'yes' and 'required' in custody
    assert {'h-4', 'w-4', 'shrink-0', 'accent-kaori-primary'} <= set((custody.get('class') or '').split())
    assert 'Recovery Custody' in page and 'Three distinct shares' in page
    assert ('DBA-provided CA' in page) == (profile == 'external')
    assert 'rounded-2xl' in page and 'text-lg font-semibold' in page
    assert 'h-10 min-h-10' in page
    with pytest.raises(ValueError):
        w.advance(
            dict(action='next', redis_image=image, provider_image=image, admin_email='admin@example.org', custody='no')
        )
    assert w.step == 3
    w.advance(
        dict(action='next', redis_image=image, provider_image=image, admin_email='admin@example.org', custody='yes')
    )
    assert w.step == 4 and w.custody


@pytest.mark.parametrize('dark', [False, True])
def test_review_and_ready_distinguish_host_checks_from_runtime(wizard, dark):
    wizard.dark = dark
    wizard.step = 4
    template = wizard.templates.get_template('setup/wizard.html')

    def render(checks=(), can_install=False):
        return template.render(w=wizard, steps=web_wizard.STEPS, checks=checks, error='', can_install=can_install)

    page = render([('Docker', True), ('Custody', False)])
    assert '1 of 2 verified' in page and 'Action required' in page
    assert 'data-setup-summary' in page and 'data-setup-readiness' in page
    assert 'data-setup-runtime="verified"' not in page
    assert 'disabled' in _element_attributes(page, 'button', name='action', value='install')
    assert 'Not verified' in render()
    wizard.step = 5
    page = render()
    assert 'data-setup-runtime="unverified"' in page
    assert 'Open KAORI' not in page
    wizard.verified = True
    page = render()
    assert 'data-setup-runtime="verified"' in page
    assert 'Open KAORI' in page


@pytest.mark.parametrize('dark', [False, True])
def test_global_review_and_ready_preserve_private_upstream(monkeypatch, dark):
    image = 'registry.invalid/kaori@sha256:' + 'a' * 64
    plan = dict(
        source='a' * 40, release='v1.2.3', image=image, postgres_image=image, redis_image=image, provider_image=image
    )
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: plan['source'])
    monkeypatch.setattr(web_wizard, 'bundle_release_plan', lambda _root: plan)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    w.dark = dark
    w.advance(dict(action='next', project='example', image=image, release=plan['release']))
    w.advance(dict(action='next', profile='bundled', database_input=''))
    w.advance(
        dict(action='next', redis_image=image, provider_image=image, admin_email='admin@example.org', custody='yes')
    )
    template = w.templates.get_template('setup/wizard.html')

    def render():
        return template.render(w=w, steps=web_wizard.STEPS, checks=[('Docker', True)], error='', can_install=True)

    page = render()
    assert 'data-setup-advanced' in page and '<details open' not in page
    assert image in page and '1 of 1 verified' in page
    assert 'Internal instance identity' not in page
    assert 'Release artifacts' in page
    w.step = 5
    assert 'Private Application Upstream' not in render()
    w.verified = True
    w.upstream = {'ip': '172.22.0.8', 'port': 5000, 'network': w.project}
    page = render()
    assert 'Private Application Upstream' not in page and '172.22.0.8' not in page
    assert 'Local access not verified' in page and 'Open KAORI' not in page
    assert 'value="finish"' in page
    w.local_access = {'ready': True, 'fingerprint': 'a' * 64}
    page = render()
    assert 'href="https://localhost:5501/"' in page and 'Open KAORI' in page
    assert 'target="_blank"' in page
    w.install_process = Process()
    assert 'value="finish"' not in render()
    with pytest.raises(ValueError):
        w.advance({'action': 'finish'})
    w.install_process = None
    w.advance({'action': 'finish'})
    assert w.finished and 'value="finish"' not in render()


@pytest.mark.parametrize('dark', [False, True])
def test_local_https_plan_and_ready(monkeypatch, dark):
    monkeypatch.setattr(web_wizard, 'source_identity', lambda _root: 'a' * 40)
    w = web_wizard.Wizard(ROOT, global_qualification=True)
    w.dark = dark
    image = 'registry.invalid/kaori@sha256:' + 'c' * 64
    first = dict(action='next', project='local-test', image=image, release='v1.2.3')
    for port in ('', '80', '65536', '05501', 'bad'):
        with pytest.raises(ValueError):
            w.advance({**first, 'local_port': port})
    with pytest.raises(ValueError):
        w.advance({**first, 'hostname': 'kaori.company.net', 'local_port': '5501'})
    w.advance({**first, 'local_port': '5501'})
    w.advance(dict(action='next', profile='bundled', database_input=image))
    w.advance(
        dict(action='next', redis_image=image, provider_image=image, admin_email='admin@example.org', custody='yes')
    )
    assert w.command('install')[-2:] == ['--local-port', '5501']
    assert w.application_url == 'https://localhost:5501/'
    w.step = 5
    w.verified = True
    template = w.templates.get_template('setup/wizard.html')

    def render():
        return template.render(w=w, steps=web_wizard.STEPS, checks=[], error='', can_install=False)

    assert 'Local access not verified' in render() and 'Open KAORI' not in render()
    page = render()
    assert 'href="https://localhost:5501/"' not in page
    assert 'href="/local-ca.crt"' not in page
    assert 'data-setup-certificate' not in page
    w.local_access = {'ready': True, 'fingerprint': 'a' * 64}
    page = render()
    assert 'data-setup-local-endpoint' in page and 'Application URL' in page
    assert page.count('href="https://localhost:5501/"') == 2
    assert 'href="/local-ca.crt"' in page
    assert 'Trust the local CA before signing in.' in page
    assert 'SHA-256 fingerprint' in page and 'a' * 64 in page
    certificate = _element_attributes(page, 'details', **{'data-setup-certificate': None})
    assert {'mt-4', 'rounded-lg', 'border', 'border-outline-default', 'bg-surface-muted', 'p-3'} <= set(
        (certificate.get('class') or '').split()
    )
    assert page.index('Open KAORI') < page.index('Download local CA')
    assert 'Private Application Upstream' not in page
