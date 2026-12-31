"""Synthetic native socket test: no product credentials or Docker access."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest


def test_native_private_socket_exact_stage_single_consumption(tmp_path):
    from scripts.devcontainer import fresh_installer_native_input as transport

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    request=transport.Request('kaori-dev-fresh-vscode-'+'a'*16, 'b'*40, 'c'*32,'d'*32,'admin-password',0)
    events=[]
    def qualify(peer, selected):
        assert peer.uid==os.getuid() and selected==request
        events.append('qualified')
    def collect(selected):
        assert selected==request
        events.append('collected')
        return bytearray(b'fixture-only-secret')
    with transport.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=2) as pool:
        future=pool.submit(server.serve,request,qualify,collect)
        received=transport.native_input(folder,request)
        assert received==bytearray(b'fixture-only-secret')
        received[:]=b'\0'*len(received)
        future.result(timeout=5)
        assert events==['qualified','collected','qualified']
        with pytest.raises(ValueError):
            server.serve(request,qualify,collect)
        assert {p.name for p in folder.iterdir()}=={'credential.sock'}


def test_wrong_request_never_collects(tmp_path):
    from scripts.devcontainer import fresh_installer_native_input as transport

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    expected=transport.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'admin-password',0)
    other=transport.Request(expected.project,expected.source,expected.session_nonce,'e'*32,'admin-password',0)
    with transport.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=2) as pool:
        future=pool.submit(server.serve,expected,lambda *_:pytest.fail('wrong request'),lambda *_:pytest.fail('no secret'))
        with pytest.raises(ValueError):
            transport.native_input(folder,other)
        with pytest.raises(ValueError):
            future.result(timeout=5)


def test_https_browser_to_native_typed_input_end_to_end(tmp_path):
    import re
    import ssl
    import time
    from http.client import HTTPConnection, HTTPSConnection
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_input_bridge as bridge
    from scripts.devcontainer import fresh_installer_native_input as transport
    from scripts.devcontainer import fresh_native_custody_installer_ui as ui

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    req=transport.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'admin-password',0)
    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))

    with ui.InstallerUI() as public, https.ProtectedInstallerUI(tls,tls.fingerprint,public.origin) as secure:
        public.phase='preparing'
        with transport.NativeInputServer(folder) as channel, ThreadPoolExecutor(max_workers=2) as pool:
            observed=[]
            def qualify(peer,request):
                assert peer.uid==os.getuid() and request==req
                observed.append(peer.pid)
            task=pool.submit(bridge.serve_protected_input,public,secure,channel,req,qualify=qualify,live=lambda:None,
                             deadline=time.monotonic()+15)
            native=pool.submit(transport.native_input,folder,req)
            pu=urlsplit(public.url)
            p=HTTPConnection(pu.hostname,pu.port,timeout=5)
            p.request('GET',pu.path)
            r=p.getresponse()
            cookie=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            p.request('GET','/',headers={'Cookie':cookie})
            r=p.getresponse()
            body=r.read()
            match=re.search(rb'name="claim" value="([^"]+)"',body)
            assert match and b'type="password"' not in body
            su=urlsplit(secure.origin)
            s=HTTPSConnection(su.hostname,su.port,context=ctx,timeout=5)
            s.request('POST','/pair',urlencode({'claim':match.group(1).decode()}),
                      {'Origin':public.origin,'Content-Type':'application/x-www-form-urlencoded'})
            r=s.getresponse()
            assert r.status==303
            sc=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            s.request('GET','/',headers={'Cookie':sc})
            r=s.getresponse()
            body=r.read()
            csrf=re.search(rb'name="csrf" value="([^"]+)"',body).group(1).decode()
            nonce=re.search(rb'name="prompt" value="([^"]+)"',body).group(1).decode()
            fake='UAT-synthetic-end-to-end-secret!'
            s.request('POST','/submit',urlencode({'csrf':csrf,'prompt':nonce,'value':fake,'confirmation':fake}),
                      {'Origin':secure.origin,'Cookie':sc,'Content-Type':'application/x-www-form-urlencoded'})
            r=s.getresponse()
            assert r.status==303 and fake.encode() not in r.read()
            value=native.result(timeout=5)
            task.result(timeout=5)
            assert value==bytearray(fake.encode()) and len(observed)==2
            value[:]=b'\0'*len(value)
            assert public.phase=='preparing' and secure.phase=='consumed'


def test_signed_server_identity_required_before_collecting(tmp_path):
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import fresh_installer_native_input as t
    from scripts.devcontainer import fresh_native_custody_public as public

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    req=t.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'admin-password',0)
    key=Ed25519PrivateKey.generate()
    other=Ed25519PrivateKey.generate()
    def sign(r):
        payload=t.server_proof_payload(r,datetime.now(UTC))
        return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    with t.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=2) as pool:
        future=pool.submit(server.serve,req,lambda *_:None,lambda *_:pytest.fail('input must not be collected'),
                           authenticate=sign)
        with pytest.raises(ValueError):
            t.native_input(folder,req,verify_server=lambda r,w:t.verify_server_proof(w,other.public_key().public_bytes_raw(),r,datetime.now(UTC)))
        with pytest.raises(ValueError):
            future.result(timeout=5)


def test_native_share_delivery_requires_explicit_ack_and_clears_host_buffer(tmp_path):
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import fresh_installer_native_input as t
    from scripts.devcontainer import fresh_native_custody_public as public

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    req=t.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'custodian-delivery',1)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    def sign(r):
        payload=t.server_proof_payload(r,datetime.now(UTC))
        return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    observed=[]
    synthetic=bytearray(b'VEVTVC1PTkxZLVNIQVJF')
    with t.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=2) as pool:
        def review(r,share):
            assert r==req and share==synthetic
            observed.append(share)
            return True
        future=pool.submit(server.serve_delivery,req,lambda *_:None,review,authenticate=sign)
        assert t.native_deliver(folder,req,synthetic,verify_server=lambda r,w:t.verify_server_proof(w,pin,r,datetime.now(UTC))) is True
        future.result(timeout=5)
        assert len(observed)==1 and not any(observed[0])
        assert bytes(synthetic)==b'VEVTVC1PTkxZLVNIQVJF'
        with pytest.raises(ValueError):
            server.serve_delivery(req,lambda *_:None,review,authenticate=sign)


def test_native_to_https_custodian_delivery_end_to_end(tmp_path):
    import re
    import ssl
    import time
    from datetime import UTC, datetime
    from http.client import HTTPConnection, HTTPSConnection
    from urllib.parse import urlencode, urlsplit

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_input_bridge as bridge
    from scripts.devcontainer import fresh_installer_native_input as t
    from scripts.devcontainer import fresh_native_custody_installer_ui as ui
    from scripts.devcontainer import fresh_native_custody_public as public

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    req=t.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'custodian-delivery',1)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    def sign(r):
        payload=t.server_proof_payload(r,datetime.now(UTC))
        return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
    share=bytearray(b'VEVTVC1PTkxZLVNIQVJF')
    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    with ui.InstallerUI() as wizard, https.ProtectedInstallerUI(tls,tls.fingerprint,wizard.origin) as protected:
        wizard.phase='preparing'
        with t.NativeInputServer(folder) as channel, ThreadPoolExecutor(max_workers=2) as pool:
            task=pool.submit(bridge.serve_protected_share,wizard,protected,channel,req,qualify=lambda *_:None,
                             live=lambda:None,deadline=time.monotonic()+20,authenticate=sign)
            native=pool.submit(t.native_deliver,folder,req,share,verify_server=lambda r,w:t.verify_server_proof(w,pin,r,datetime.now(UTC)))
            pu=urlsplit(wizard.url)
            p=HTTPConnection(pu.hostname,pu.port,timeout=5)
            p.request('GET',pu.path)
            res=p.getresponse()
            cookie=res.getheader('Set-Cookie').split(';')[0]
            res.read()
            p.request('GET','/',headers={'Cookie':cookie})
            res=p.getresponse()
            body=res.read()
            assert share not in body
            claim=re.search(rb'name="claim" value="([^"]+)"',body).group(1).decode()
            su=urlsplit(protected.origin)
            s=HTTPSConnection(su.hostname,su.port,context=ctx,timeout=5)
            s.request('POST','/pair',urlencode({'claim':claim}),{'Origin':wizard.origin,'Content-Type':'application/x-www-form-urlencoded'})
            res=s.getresponse()
            assert res.status==303
            sc=res.getheader('Set-Cookie').split(';')[0]
            res.read()
            s.request('GET','/',headers={'Cookie':sc})
            res=s.getresponse()
            body=res.read()
            assert share in body and not native.done()
            csrf=re.search(rb'name="csrf" value="([^"]+)"',body).group(1).decode()
            nonce=re.search(rb'name="prompt" value="([^"]+)"',body).group(1).decode()
            s.request('POST','/ack',urlencode({'csrf':csrf,'prompt':nonce,'action':'ack'}),
                      {'Origin':protected.origin,'Cookie':sc,'Content-Type':'application/x-www-form-urlencoded'})
            res=s.getresponse()
            assert res.status==303 and share not in res.read()
            assert native.result(timeout=5) is True
            task.result(timeout=5)
            assert wizard.phase=='preparing' and protected.phase=='consumed'


def test_real_sequence_refuses_unsigned_transport_even_in_same_namespace(tmp_path, monkeypatch):
    from scripts.devcontainer import fresh_installer_native_input as transport

    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    request=transport.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'admin-password',0,6)
    with transport.NativeInputServer(folder) as server:
        server.listener.settimeout(0.1)
        with pytest.raises(ValueError):
            server.serve(request,lambda *_:pytest.fail('no peer'),lambda *_:pytest.fail('no input'))
        assert not server.seen
        monkeypatch.setattr(transport.socket,'socket',lambda *_:pytest.fail('must refuse before connect'))
        with pytest.raises(ValueError):
            transport.native_input(folder,request)
