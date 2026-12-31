"""Explicit disposable fixture: real loopback HTTPS -> isolated Docker native IPC.

Run with a locally available exact test image ID. No real installer, signer,
provider, account, trust store, Docker socket mount or application is touched.
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import re
import secrets
import ssl
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlencode, urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_installer_https as https
from scripts.devcontainer import fresh_installer_input_bridge as bridge
from scripts.devcontainer import fresh_installer_native_input as transport
from scripts.devcontainer import fresh_installer_trust as trust
from scripts.devcontainer import fresh_native_custody_installer_ui as ui
from scripts.devcontainer import fresh_native_custody_public as public

ROOT = pathlib.Path(__file__).resolve().parents[2]


def qualify_fixture_browser(wizard,protected,tls,ctx,req):
    # Synthetic platform evidence and real certificate-pinned TLS browser
    # exchange. No actual CurrentUser trust store is changed or asserted.
    now=datetime.now(UTC)
    protected.prepare_browser_trust(trust.WindowsTLSReadback(protected.origin,tls.fingerprint,'Root',now),req.session_nonce,now)
    wizard.await_protected_input(protected)
    with ThreadPoolExecutor(max_workers=2) as pool:
        host=pool.submit(wizard.server.serve_forever)
        secure=pool.submit(protected.server.serve_forever)
        try:
            pu=urlsplit(wizard.url)
            p=HTTPConnection(pu.hostname,pu.port,timeout=10)
            p.request('GET',pu.path)
            r=p.getresponse()
            cookie=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            p.request('GET','/',headers={'Cookie':cookie})
            r=p.getresponse()
            body=r.read()
            assert r.status==200 and b'Verify Secure Connection' in body
            claim=re.search(rb'name="claim" value="([^"]+)"',body).group(1).decode()
            su=urlsplit(protected.origin)
            s=HTTPSConnection(su.hostname,su.port,context=ctx,timeout=10)
            s.request('POST','/pair',urlencode({'claim':claim}),{'Origin':wizard.origin,'Content-Type':'application/x-www-form-urlencoded'})
            r=s.getresponse()
            assert r.status==303
            sc=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            s.request('GET','/',headers={'Cookie':sc})
            r=s.getresponse()
            assert b'Verify Secure Connection' in r.read()
            s.request('POST','/trust-ack',urlencode({'csrf':protected.csrf,'prompt':protected.prompt_nonce,'action':'verify'}),
                {'Origin':protected.origin,'Cookie':sc,'Content-Type':'application/x-www-form-urlencoded'})
            r=s.getresponse()
            assert r.status==303
            r.read()
            protected.take_browser_trust(req.session_nonce)
            wizard.finish_protected_input(protected)
            p.close()
            s.close()
            return cookie
        finally:
            wizard.server.shutdown()
            protected.server.shutdown()
            host.result(timeout=5)
            secure.result(timeout=5)


def fixture_gate(req):
    keys=[Ed25519PrivateKey.generate() for _ in range(7)]
    principals=tuple(identity.Principal(role,slot,format(i+1,'064x'),key.public_key().public_bytes_raw().hex(),
                        format(i+100,'064x'))
                     for i,((role,slot),key) in enumerate(zip(identity.ROLES,keys,strict=True)))
    owner=Ed25519PrivateKey.generate()
    now=datetime.now(UTC)
    payload=identity.roster_payload(req.project,req.source,req.session_nonce,principals,(1,2,3),now)
    wire=public.canonical({'payload':payload,'signature':owner.sign(public.canonical(payload)).hex()})
    roster=identity.verify_roster(wire,owner.public_key().public_bytes_raw(),project=req.project,source=req.source,
        session_nonce=req.session_nonce,now=now,qualify_principal=lambda p:p)
    return identity.CustodianGate(roster),keys


def run(image, *, delivery=False):
    assert re.fullmatch(r'sha256:[a-f0-9]{64}',image)
    assert subprocess.check_output(['docker','image','inspect','--format','{{.Id}}',image],text=True).strip()==image
    nonce=secrets.token_hex(6)
    name='kaori-uat-https-native-'+nonce
    req=transport.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'custodian-delivery' if delivery else 'admin-password',1 if delivery else 0,1 if delivery else 6)
    key=Ed25519PrivateKey.generate()
    pin=key.public_key().public_bytes_raw()
    with tempfile.TemporaryDirectory(prefix='kaori-uat-https-native-') as tmp:
        root=pathlib.Path(tmp)
        folder=root/'channel'
        folder.mkdir(mode=0o700)
        tls=https.create_local_certificate(root/'tls')
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(tls.certificate))
        with ui.InstallerUI() as wizard, https.ProtectedInstallerUI(tls,tls.fingerprint,wizard.origin) as protected:
            wizard.phase='preparing'
            cookie=qualify_fixture_browser(wizard,protected,tls,ctx,req)
            gate,custodian_keys=fixture_gate(req)
            with transport.NativeInputServer(folder) as server, ThreadPoolExecutor(max_workers=1) as pool:
                test="""from pathlib import Path; from datetime import datetime,UTC; import sys,time; from scripts.devcontainer import fresh_installer_native_input as t; r=t.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'admin-password',0,6); p=bytes.fromhex(sys.argv[1]); v=t.native_input(Path('/run/kaori/credential-fixture'),r,verify_server=lambda r,w:t.verify_server_proof(w,p,r,datetime.now(UTC))); assert v==bytearray(b'UAT-synthetic-https-native-only!'); v[:]=b'\\0'*len(v); print('ACTUAL_TLS_NATIVE_FIXTURE_INPUT=PASS',flush=True);time.sleep(2)"""
                if delivery:
                    test="""from pathlib import Path; from datetime import datetime,UTC; import sys,time; from scripts.devcontainer import fresh_installer_native_input as t; r=t.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'custodian-delivery',1,1); p=bytes.fromhex(sys.argv[1]); v=bytearray(b'VEVTVC1PTkxZLVNIQVJF'); assert t.native_deliver(Path('/run/kaori/credential-fixture'),r,v,verify_server=lambda r,w:t.verify_server_proof(w,p,r,datetime.now(UTC))); v[:]=b'\\0'*len(v); print('ACTUAL_TLS_NATIVE_FIXTURE_SHARE=PASS',flush=True);time.sleep(2)"""
                cmd=['docker','run','--rm','--pull','never','--name',name,'--label','org.kaori.fixture='+nonce,
                     '--network','none','--read-only','--user','1000:1000','--cap-drop','ALL',
                     '--security-opt','no-new-privileges:true','--tmpfs','/tmp:rw,nosuid,nodev',
                     '--mount',f'type=bind,source={ROOT},target=/workspace/kaori,readonly',
                     '--mount',f'type=bind,source={folder},target=/run/kaori/credential-fixture',
                     '--workdir','/workspace/kaori','--entrypoint','python',image,'-B','-c',test,pin.hex()]
                child=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
                def live():
                    if child.poll() is not None:
                        raise ValueError('Disposable native fixture exited unexpectedly')
                def qualify(peer,request):
                    live()
                    info=json.loads(subprocess.check_output(['docker','inspect',name],text=True))[0]
                    cid=info['Id']
                    assert info['Image']==image and info['State']['Pid']==peer.pid and info['State']['Running']
                    assert info['Config']['Labels']['org.kaori.fixture']==nonce and info['Config']['User']=='1000:1000'
                    assert info['HostConfig']['NetworkMode']=='none' and info['HostConfig']['PidMode']==''
                    assert cid in pathlib.Path('/proc',str(peer.pid),'cgroup').read_text() and request==req
                    mounts=info['Mounts']
                    expected={'/workspace/kaori':(str(ROOT),False),'/run/kaori/credential-fixture':(str(folder),True)}
                    assert len(mounts)==2
                    for mount in mounts:
                        assert expected[mount['Destination']]==(mount['Source'],mount['RW'])
                def authenticate(request):
                    payload=transport.server_proof_payload(request,datetime.now(UTC))
                    return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
                future=pool.submit(bridge.serve_protected_share if delivery else bridge.serve_protected_input,wizard,protected,server,req,
                                   qualify=qualify,live=live,deadline=time.monotonic()+30,authenticate=authenticate,custodian_gate=gate)
                pu=urlsplit(wizard.url)
                p=HTTPConnection(pu.hostname,pu.port,timeout=10)
                p.request('GET','/',headers={'Cookie':cookie})
                r=p.getresponse()
                body=r.read()
                assert r.status==200 and b'type="password"' not in body
                claim=re.search(rb'name="claim" value="([^"]+)"',body).group(1).decode()
                su=urlsplit(protected.origin)
                s=HTTPSConnection(su.hostname,su.port,context=ctx,timeout=10)
                s.request('POST','/pair',urlencode({'claim':claim}),{'Origin':wizard.origin,'Content-Type':'application/x-www-form-urlencoded'})
                r=s.getresponse()
                assert r.status==303
                sc=r.getheader('Set-Cookie').split(';')[0]
                r.read()
                s.request('GET','/',headers={'Cookie':sc})
                r=s.getresponse()
                body=r.read()
                assert r.status==200 and b'Verify Designated Identity' in body
                synthetic='VEVTVC1PTkxZLVNIQVJF' if delivery else 'UAT-synthetic-https-native-only!'
                assert synthetic.encode() not in body and b'type="password"' not in body
                payload=gate.proof_payload(protected.identity_challenge,datetime.now(UTC))
                signer=custodian_keys[2 if delivery else 0]
                proof=public.canonical({'payload':payload,'signature':signer.sign(public.canonical(payload)).hex()})
                s.request('POST','/identity-proof',urlencode({'csrf':protected.csrf,'prompt':protected.prompt_nonce,
                    'proof':base64.b64encode(proof).decode()}),{'Origin':protected.origin,'Cookie':sc,'Content-Type':'application/x-www-form-urlencoded'})
                r=s.getresponse()
                assert r.status==303
                r.read()
                s.request('GET','/',headers={'Cookie':sc})
                r=s.getresponse()
                body=r.read()
                assert r.status==200
                csrf=re.search(rb'name="csrf" value="([^"]+)"',body).group(1).decode()
                prompt=re.search(rb'name="prompt" value="([^"]+)"',body).group(1).decode()
                synthetic='VEVTVC1PTkxZLVNIQVJF' if delivery else 'UAT-synthetic-https-native-only!'
                if delivery:
                    assert synthetic.encode() in body and child.poll() is None
                    s.request('GET','/',headers={'Cookie':sc})
                    r=s.getresponse()
                    assert synthetic.encode() not in r.read()
                    path='/ack'
                    fields={'csrf':csrf,'prompt':prompt,'action':'ack'}
                else:
                    path='/submit'
                    fields={'csrf':csrf,'prompt':prompt,'value':synthetic,'confirmation':synthetic}
                s.request('POST',path,urlencode(fields),
                          {'Origin':protected.origin,'Cookie':sc,'Content-Type':'application/x-www-form-urlencoded'})
                r=s.getresponse()
                assert r.status==303 and synthetic.encode() not in r.read()
                future.result(timeout=10)
                result,_=child.communicate(timeout=10)
                assert child.returncode==0 and result.strip()==('ACTUAL_TLS_NATIVE_FIXTURE_SHARE=PASS' if delivery else 'ACTUAL_TLS_NATIVE_FIXTURE_INPUT=PASS')
                print(result.strip())
                assert wizard.phase=='preparing' and protected.phase=='consumed'


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--image',required=True)
    image=parser.parse_args().image
    run(image)
    run(image,delivery=True)
