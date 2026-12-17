"""Browser smoke of the shared provider setup references; no app data or provider I/O."""

import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PROVIDERS = {
    'kubernetes': 'orchestration/container_orchestrator/providers/kubernetes/partials/_minimum_validation_rbac.html',
    'metrics': 'observability/metrics_source/partials/_minimum_validation_metrics.html',
    'harbor': 'registry/providers/harbor/partials/_minimum_validation_access.html',
    'github': 'source_control/github/partials/_minimum_validation_permissions.html',
    'minio': 'storage/object_storage/providers/minio/partials/_minimum_validation_access.html',
    'vault': 'secrets_management/vault/partials/_minimum_validation_policy.html',
}


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass


def prepare(directory):
    (directory / 'static').symlink_to(ROOT / 'app/static', target_is_directory=True)
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=select_autoescape(('html',)))
    (css,) = sorted((ROOT / 'app/static/css').glob('output-*.css'))
    for provider, path in PROVIDERS.items():
        content = env.get_template(f'integrations/{path}').render()
        (directory / f'{provider}.html').write_text(
            '<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<link rel="stylesheet" href="/static/css/{css.name}"><style>[x-cloak]{{display:none!important}}</style>'
            '<script defer src="/static/js/native_dialogs.js"></script>'
            '<script defer src="/static/vendor/alpine/alpine.min.js"></script>'
            f'</head><body>{content}</body></html>',
            encoding='utf-8',
        )


def verify(page, origin, provider, theme):
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(f'{origin}/{provider}.html')
    page.locator('html').evaluate('(element, theme) => element.classList.toggle("dark", theme === "dark")', theme)
    opener = page.locator('[data-kaori-dialog-open]')
    opener.focus()
    page.keyboard.press('Enter')
    dialog = page.get_by_role('dialog')
    expect(dialog).to_be_visible()
    box = dialog.bounding_box()
    assert box and box['x'] >= -1 and box['x'] + box['width'] <= page.viewport_size['width'] + 1
    tabs = dialog.get_by_role('tab')
    count = tabs.count()
    assert count in (2, 3)
    panels = dialog.locator('[role=tabpanel]')
    expect(panels).to_have_count(count)

    def selected(index):
        for tab_index in range(count):
            expect(tabs.nth(tab_index)).to_have_attribute('aria-selected', str(tab_index == index).lower())
            expect(tabs.nth(tab_index)).to_have_attribute('tabindex', '0' if tab_index == index else '-1')
            panel = dialog.locator(f'#{tabs.nth(tab_index).get_attribute("aria-controls")}')
            if tab_index == index:
                expect(panel).to_be_visible()
            else:
                expect(panel).to_be_hidden()

    selected(0)
    tabs.first.focus()
    page.keyboard.press('ArrowLeft')
    selected(count - 1)
    expect(tabs.last).to_be_focused()
    page.keyboard.press('Home')
    selected(0)
    expect(tabs.first).to_be_focused()
    page.keyboard.press('ArrowRight')
    selected(1)
    expect(tabs.nth(1)).to_be_focused()
    page.keyboard.press('End')
    selected(count - 1)
    expect(tabs.last).to_be_focused()
    example = dialog.locator('[role=tabpanel]:visible [data-kaori-provider-setup-example]')
    copy = example.locator('button')
    copy.focus()
    page.keyboard.press('Enter')
    expect(copy).to_have_text('Copied')
    assert page.evaluate('navigator.clipboard.readText()') == example.locator('pre code').text_content().strip()
    page.keyboard.press('Escape')
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    page.keyboard.press('Enter')
    expect(dialog).to_be_visible()
    close = dialog.locator('[data-kaori-dialog-close]').first
    close.focus()
    page.keyboard.press('Enter')
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as playwright:
        directory = Path(tmp)
        prepare(directory)
        with ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=directory)) as server:
            origin = f'http://127.0.0.1:{server.server_port}'
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                browser = playwright.chromium.launch(
                    executable_path=os.environ.get('KAORI_QA_CHROMIUM_PATH'),
                    args=['--no-sandbox', '--disable-dev-shm-usage'],
                )
                for width, height in ((1440, 900), (390, 844)):
                    for theme in ('light', 'dark'):
                        for provider in PROVIDERS:
                            page = browser.new_page(viewport={'width': width, 'height': height})
                            page.context.grant_permissions(['clipboard-read', 'clipboard-write'], origin=origin)
                            page.route(
                                '**/*',
                                lambda route: (
                                    route.continue_() if route.request.url.startswith(origin + '/') else route.abort()
                                ),
                            )
                            verify(page, origin, provider, theme)
                            print(f'PASS {provider} {width} {theme}', flush=True)
                            page.close()
                browser.close()
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    main()
