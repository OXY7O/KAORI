"""Real isolated Chromium qualification of the stock installer browser UI."""
from threading import Thread

from playwright.sync_api import sync_playwright

from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI


def main():
    with sync_playwright() as play:
        browser = play.chromium.launch(headless=True, args=['--no-sandbox'])
        for width, height in ((1280, 800), (390, 844)):
            for scheme in ('light', 'dark'):
                with InstallerUI() as wizard:
                    server = Thread(target=wizard.server.serve_forever, daemon=True)
                    server.start()
                    context = browser.new_context(viewport={'width': width, 'height': height}, color_scheme=scheme)
                    try:
                        page = context.new_page()
                        problems = []
                        page.on('pageerror', lambda error: problems.append(str(error)))
                        page.goto(wizard.url)
                        assert page.get_by_role('heading', name='Prepare Managed Infrastructure Automation').is_visible()
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        assert page.locator('.hero').evaluate("el => getComputedStyle(el).backgroundImage.includes('gradient')")
                        assert page.get_by_role('button', name='Prepare Automation').is_enabled()
                        page.get_by_role('button', name='Prepare Automation').click()
                        assert wizard.decision == 'prepare'
                        wizard.await_exact('a' * 64)
                        page.reload()
                        assert page.get_by_role('heading', name='Review Protected Setup').is_visible()
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        assert page.locator('.card').evaluate("el => getComputedStyle(el).borderRadius === '16px'")
                        approve = page.get_by_role('button', name='Approve Setup')
                        approve.focus()
                        page.keyboard.press('Enter')
                        page.get_by_role('heading', name='Setup Approved').wait_for(state='visible', timeout=5000)
                        assert wizard.approved == 'a' * 64
                        assert not problems
                        print(f'FRESH_INSTALLER_UI={width}x{height}; {scheme}; selection and exact approval PASS')
                    finally:
                        context.close()
                        wizard.server.shutdown()
                        server.join(timeout=3)
        with InstallerUI() as wizard:
            server = Thread(target=wizard.server.serve_forever, daemon=True)
            server.start()
            context = browser.new_context(viewport={'width': 390, 'height': 844})
            try:
                page = context.new_page()
                page.goto(wizard.url)
                page.get_by_role('button', name='Continue Without Automation').click()
                page.get_by_role('heading', name='Continue Without Automation').wait_for(state='visible', timeout=5000)
                assert wizard.decision == 'skip' and wizard.final_seen and wizard.approved is None
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                print('FRESH_INSTALLER_UI_SKIP=PASS; terminal page delivered without redirect dependency')
            finally:
                context.close()
                wizard.server.shutdown()
                server.join(timeout=3)
        browser.close()


if __name__ == '__main__':
    main()
