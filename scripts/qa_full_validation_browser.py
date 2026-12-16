"""Isolated Full Validation browser QA: fixture HTTP, real templates and client code."""

import os
from pathlib import Path
from threading import Thread
from time import sleep

from flask import Flask, Response, request
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

root = Path(__file__).resolve().parents[1] / 'app'
jinja = Environment(loader=FileSystemLoader(root / 'templates'), autoescape=True)
action = jinja.get_template('components/action_button.html').module
status = jinja.get_template('integrations/components/_provider_job_status.html').module
app = Flask(__name__, static_folder=str(root / 'static'))
css = next((root / 'static/css').glob('output-*.css')).name


def workspace(variant):
    return f"""<section id="workspace">
      <form method="post" hx-post="/result/{variant}" hx-target="#workspace"
        hx-swap="outerHTML" hx-disabled-elt="button" data-kaori-request-status="request-status"
        data-operational-progress-title="Ansible Source Validation"
        data-operational-progress-message="Verifying the registered Git source and version pins.">
        {action.validation_submit()}</form>
      {status.render_request('request-status', 'Validation running', 'Git source verification · In progress')}
      <p id="result" hidden></p></section>"""


@app.get('/')
def page():
    variant = request.args.get('variant')
    dark = 'dark' if request.args.get('theme') == 'dark' else ''
    return f'''<!doctype html><html class="{dark}"><head>
      <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <link rel="stylesheet" href="/static/css/{css}">
      </head><body><main class="p-4">{workspace(variant)}
      <section id="openbao-active">{action.validation_submit(active=True)}{status.strip('Observation in progress', 'Fixture task')}</section>
      <section id="openbao-refresh">{action.validation_submit(disabled=True)}</section></main>
      <script src="/static/vendor/htmx/htmx.min.js"></script>
      <script src="/static/vendor/lucide/lucide.min.js"></script>
      <script src="/static/js/application_shell.js"></script></body></html>'''


@app.post('/result/<variant>')
def validation(variant):
    sleep(0.9)
    if variant == 'error':
        return Response('fixture upstream error', status=500)
    return workspace(variant).replace('<p id="result" hidden></p>', '<p id="result">Fixture success</p>')


server = make_server('127.0.0.1', 0, app, threaded=True)
url = f'http://127.0.0.1:{server.server_port}'
thread = Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get('KAORI_QA_CHROMIUM_PATH'), headless=True, args=['--no-sandbox']
        )
        for name, window in [('desktop', {'width': 1440, 'height': 900}), ('mobile', {'width': 390, 'height': 844})]:
            for theme in ('light', 'dark'):
                for variant in ('success', 'error'):
                    ctx = browser.new_context(viewport=window)
                    errors = []
                    p = ctx.new_page()
                    p.on('pageerror', lambda err: errors.append(str(err)))
                    p.route(
                        '**/*',
                        lambda route: route.continue_() if route.request.url.startswith(url + '/') else route.abort(),
                    )
                    p.goto(f'{url}/?theme={theme}&variant={variant}', wait_until='networkidle')
                    button = p.locator('#workspace button')
                    strip = p.locator('#request-status')
                    expect(button).to_be_enabled()
                    expect(strip).to_be_hidden()
                    expect(p.locator('#openbao-active button')).to_be_disabled()
                    expect(p.locator('#openbao-active button')).to_have_attribute('aria-busy', 'true')
                    expect(p.locator('#openbao-refresh button')).to_be_disabled()
                    assert p.locator('#openbao-refresh button').get_attribute('aria-busy') is None
                    with p.expect_response(lambda res: '/result/' in res.url and res.request.method == 'POST') as resp:
                        button.click()
                        expect(button).to_have_attribute('aria-busy', 'true', timeout=800)
                        expect(button).to_be_disabled(timeout=800)
                        expect(strip).to_be_visible(timeout=800)
                        expect(strip).not_to_contain_text('Task')
                    assert resp.value.status == (200 if variant == 'success' else 500)
                    if variant == 'success':
                        expect(p.locator('#result')).to_have_text('Fixture success')
                    expect(button).to_be_enabled()
                    expect(button.locator('[data-kaori-request-idle]')).to_be_visible()
                    expect(button.locator('[data-kaori-request-busy]')).to_be_hidden()
                    expect(strip).to_be_hidden()
                    assert button.get_attribute('aria-busy') != 'true'
                    expect(p.locator('#openbao-active button')).to_have_attribute('aria-busy', 'true')
                    assert not errors, errors
                    print(f'PASS {name} {theme} {variant}', flush=True)
                    ctx.close()
        browser.close()
finally:
    server.shutdown()
