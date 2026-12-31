"""Actual TLS wire tests with synthetic credentials only."""
import hashlib
import ssl
from http.client import HTTPSConnection
from threading import Thread
from urllib.parse import urlencode, urlsplit

import pytest


def test_protected_https_uses_post_pairing_and_single_use_credential(tmp_path):
    from scripts.devcontainer import fresh_installer_https as wizard

    tls = wizard.create_local_certificate(tmp_path / 'tls')
    assert tls.certificate.is_file() and tls.key.stat().st_mode & 0o077 == 0
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    with wizard.ProtectedInstallerUI(tls, tls.fingerprint, 'http://127.0.0.1:54321') as ui:
        ui.prepare('admin-password', 0)
        thread = Thread(target=ui.server.serve_forever, daemon=True)
        thread.start()
        try:
            url = urlsplit(ui.origin)
            assert url.scheme == 'https' and url.path == ''
            conn = HTTPSConnection(url.hostname, url.port, context=ctx, timeout=4)
            def request(method, path, fields=None, cookie='', origin=None):
                headers = {}
                if cookie:
                    headers['Cookie'] = cookie
                if origin:
                    headers['Origin'] = origin
                if fields is not None:
                    headers['Content-Type'] = 'application/x-www-form-urlencoded'
                conn.request(method,path,urlencode(fields) if fields is not None else None,headers)
                res=conn.getresponse()
                return res.status, dict(res.getheaders()), res.read()
            assert request('GET','/')[0] == 403
            claim=ui.claim
            assert claim not in ui.origin
            assert request('POST','/pair',{'claim':claim},origin='http://localhost:54321')[0] == 403
            status, headers, body = request('POST','/pair',{'claim':claim},origin=ui.public_origin)
            assert status==303 and 'Secure' in headers['Set-Cookie'] and 'HttpOnly' in headers['Set-Cookie']
            cookie=headers['Set-Cookie'].split(';')[0]
            assert claim.encode() not in body
            assert request('POST','/pair',{'claim':claim},origin=ui.public_origin)[0] == 403
            status,headers,body=request('GET','/',cookie=cookie)
            assert status==200 and b'Create Administrator Password' in body
            assert headers['Cache-Control']=='no-store'
            assert b'type="password"' in body
            fake='UAT-synthetic-credential-1234!'
            fields={'csrf':ui.csrf,'prompt':ui.prompt_nonce,'value':fake,'confirmation':fake}
            assert request('POST','/submit',fields,cookie=cookie,origin=ui.public_origin)[0]==403
            assert request('POST','/submit',fields|{'confirmation':'mismatch'},cookie=cookie,origin=ui.origin)[0]==400
            assert request('POST','/submit',fields,cookie=cookie,origin=ui.origin)[0]==303
            assert request('POST','/submit',fields,cookie=cookie,origin=ui.origin)[0]==409
            assert fake.encode() not in request('GET','/',cookie=cookie)[2]
            value=ui.take('admin-password',0)
            assert value==bytearray(fake.encode())
            value[:]=b'\0'*len(value)
            with pytest.raises(ValueError):
                ui.take('admin-password',0)
            ui.prepare('custodian-share',1)
            assert request('GET','/',cookie=cookie)[0]==403
        finally:
            ui.server.shutdown()
            thread.join(timeout=3)


def test_certificate_exact_pin_and_private_key_mode(tmp_path):
    from scripts.devcontainer import fresh_installer_https as wizard

    tls=wizard.create_local_certificate(tmp_path/'tls')
    assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(tls.certificate.read_text())).hexdigest()==tls.fingerprint
    with pytest.raises(ValueError):
        wizard.ProtectedInstallerUI(tls,'f'*64,'http://127.0.0.1:54321')
    tls.key.chmod(0o644)
    with pytest.raises(ValueError):
        wizard.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321')


def test_public_wizard_can_pair_only_exact_protected_origin_by_post(tmp_path):
    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    tls=https.create_local_certificate(tmp_path/'tls')
    with InstallerUI() as public:
        public.phase='preparing'
        with https.ProtectedInstallerUI(tls,tls.fingerprint,public.origin) as protected:
            protected.prepare('admin-password',0)
            public.await_protected_input(protected)
            thread=Thread(target=public.server.serve_forever,daemon=True)
            thread.start()
            try:
                from http.client import HTTPConnection
                pu=urlsplit(public.url)
                conn=HTTPConnection(pu.hostname,pu.port,timeout=4)
                conn.request('GET',pu.path)
                r=conn.getresponse()
                cookie=r.getheader('Set-Cookie').split(';')[0]
                r.read()
                conn.request('GET','/',headers={'Cookie':cookie})
                r=conn.getresponse()
                body=r.read()
                assert r.status==200 and b'Open Secure Input' in body
                assert f'action="{protected.origin}/pair"'.encode() in body
                assert f'form-action \'self\' {protected.origin}' in r.getheader('Content-Security-Policy')
                assert b'name="claim"' in body and b'type="password"' not in body
                assert protected.claim not in protected.origin
            finally:
                public.server.shutdown()
                thread.join(timeout=3)


def test_each_generated_share_is_shown_once_and_acknowledged_via_https(tmp_path):
    from scripts.devcontainer import fresh_installer_https as https

    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    synthetic=bytearray(b'VEVTVC1PTkxZLVNIQVJF')
    with https.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321') as wizard:
        wizard.prepare_share_delivery(1,synthetic)
        thread=Thread(target=wizard.server.serve_forever,daemon=True)
        thread.start()
        try:
            u=urlsplit(wizard.origin)
            c=HTTPSConnection(u.hostname,u.port,context=ctx,timeout=5)
            c.request('POST','/pair',urlencode({'claim':wizard.claim}),
                      {'Origin':wizard.public_origin,'Content-Type':'application/x-www-form-urlencoded'})
            r=c.getresponse()
            cookie=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            assert r.status==200 and bytes(synthetic) in r.read()
            assert r.getheader('Cache-Control')=='no-store'
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            assert bytes(synthetic) not in r.read()
            fields={'csrf':wizard.csrf,'prompt':wizard.prompt_nonce,'action':'ack'}
            c.request('POST','/ack',urlencode(fields),{'Origin':wizard.origin,'Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'})
            r=c.getresponse()
            assert r.status==303
            r.read()
            assert wizard.take_share_ack(1) is True
            assert not any(synthetic)
            with pytest.raises(ValueError):
                wizard.take_share_ack(1)
            wizard.prepare_share_delivery(2,bytearray(b'QU5PVEhFUi1TSEFSRQ=='))
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            assert r.status==403
            r.read()
        finally:
            wizard.server.shutdown()
            thread.join(timeout=3)


def test_cancel_secure_input_refuses_without_secret_or_reuse(tmp_path):
    from scripts.devcontainer import fresh_installer_https as https

    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    with https.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321') as wizard:
        wizard.prepare('admin-password',0)
        thread=Thread(target=wizard.server.serve_forever,daemon=True)
        thread.start()
        try:
            u=urlsplit(wizard.origin)
            c=HTTPSConnection(u.hostname,u.port,context=ctx,timeout=5)
            c.request('POST','/pair',urlencode({'claim':wizard.claim}),
                      {'Origin':wizard.public_origin,'Content-Type':'application/x-www-form-urlencoded'})
            r=c.getresponse()
            cookie=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            assert b'Cancel Setup' in r.read()
            fields={'csrf':wizard.csrf,'prompt':wizard.prompt_nonce}
            c.request('POST','/cancel',urlencode(fields),{'Origin':wizard.origin,'Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'})
            r=c.getresponse()
            assert r.status==200 and b'Setup Stopped' in r.read()
            assert wizard.phase=='aborted' and wizard.value is None
            with pytest.raises(ValueError):
                wizard.take('admin-password',0)
        finally:
            wizard.server.shutdown()
            thread.join(timeout=3)
