"""Render-only Chromium fixture, with synthetic identity and no native mutation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from playwright.sync_api import sync_playwright

from scripts.devcontainer import fresh_preinit_decision as preinit
from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI


def main():
    with sync_playwright() as browser_api:
        browser=browser_api.chromium.launch(headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        try:
            for scheme in ('light','dark'):
                for width,height in ((1440,900),(1024,768),(390,844),(320,720)):
                    now=datetime.now(UTC)
                    binding=preinit.PreInitBinding(
                        'kaori-dev-fresh-vscode-'+'a'*16,'a'*64,'b'*40,'c'*64,'sha256:'+'d'*64,
                        'e'*64,'sha256:'+'f'*64,'1'*64,'sha256:'+'2'*64,'3'*64)
                    args=dict(binding=binding,session_nonce='4'*32,request_nonce='5'*32)
                    request=preinit.read_request(preinit.request_wire(issued=now,**args),now=now,**args)
                    with InstallerUI() as ui, ThreadPoolExecutor(max_workers=1) as pool:
                        server=pool.submit(ui.server.serve_forever)
                        page=browser.new_page(viewport={'width':width,'height':height},color_scheme=scheme)
                        try:
                            page.goto(ui.url)
                            page.get_by_role('button',name='Prepare Automation').click()
                            page.get_by_role('heading',name='Preparing Installation').wait_for(timeout=5000)
                            ui.await_preinit(request,now)
                            page.get_by_role('heading',name='Initialize Secret Store').wait_for(timeout=10000)
                            assert page.get_by_text('OpenBao · Not Initialized').is_visible()
                            assert page.locator('input[type=password]').count()==0
                            approve=page.get_by_role('button',name='Approve Initialization')
                            cancel=page.get_by_role('button',name='Cancel Setup')
                            assert approve.is_visible() and cancel.is_visible()
                            approve.focus()
                            assert approve.evaluate('(el) => el === document.activeElement')
                            a,b=approve.bounding_box(),cancel.bounding_box()
                            assert a and b and a['width']>0 and a['height']>=40
                            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                            if width>520:
                                assert abs(a['y']-b['y'])<=1 and a['x']>b['x']
                            else:
                                assert abs(a['x']-b['x'])<=1 and a['y']>b['y']
                            # Exercise exact browser response without a native signer or mutation.
                            approve.press('Enter')
                            page.get_by_role('heading',name='Initialization Decision Received').wait_for(timeout=5000)
                            assert ui.preinit_approval==request.fingerprint
                            print(f'PREINIT_RENDER={scheme}/{width}x{height}; PASS')
                        finally:
                            page.close()
                            ui.server.shutdown()
                            server.result(timeout=5)
        finally:
            browser.close()


if __name__=='__main__':
    main()
