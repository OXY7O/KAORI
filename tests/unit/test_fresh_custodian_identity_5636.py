"""Independent identity gate with synthetic signer and custodian keys only."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_native_custody_public as public


def fixture():
    from scripts.devcontainer import fresh_custodian_identity as identity

    keys=[Ed25519PrivateKey.generate() for _ in range(7)]
    principals=tuple(identity.Principal(role,slot,format(i+1,'064x'),key.public_key().public_bytes_raw().hex(),
                        format(i+100,'064x'))
                     for i,((role,slot),key) in enumerate(zip((('owner',0),('recovery-operator',0),
                        *(('custodian',n) for n in range(1,6))),keys,strict=True)))
    request=native.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'custodian-share',1,8)
    owner=Ed25519PrivateKey.generate()
    pin=owner.public_key().public_bytes_raw()
    now=datetime.now(UTC)
    payload=identity.roster_payload(request.project,request.source,request.session_nonce,principals,(2,4,5),now)
    wire=public.canonical({'payload':payload,'signature':owner.sign(public.canonical(payload)).hex()})
    roster=identity.verify_roster(wire,pin,project=request.project,source=request.source,
        session_nonce=request.session_nonce,now=now,qualify_principal=lambda p:p)
    return identity,keys,principals,request,owner,pin,now,wire,roster


def test_exact_custodian_gate_refuses_wrong_holder_and_replays():
    identity,keys,principals,request,_,_,now,_,roster=fixture()
    gate=identity.CustodianGate(roster)
    challenge=gate.begin(request,origin='https://127.0.0.1:54321',browser_session_sha256='e'*64,
                         prompt_nonce='f'*32,now=now)
    # Quorum slot 1 maps expressly to original custodian 2, not custodian 1.
    assert challenge.principal==principals[3]
    payload=gate.proof_payload(challenge,now)
    wrong=public.canonical({'payload':payload,'signature':keys[2].sign(public.canonical(payload)).hex()})
    with pytest.raises(ValueError):
        gate.authorize(challenge,wrong,now=now)
    signed=public.canonical({'payload':payload,'signature':keys[3].sign(public.canonical(payload)).hex()})
    assert gate.authorize(challenge,signed,now=now)==challenge.fingerprint
    with pytest.raises(ValueError):
        gate.authorize(challenge,signed,now=now)
    with pytest.raises(ValueError):
        gate.begin(request,origin='https://127.0.0.1:54321',browser_session_sha256='e'*64,prompt_nonce='f'*32,now=now)


def test_roster_rejects_shared_identity_key_and_unqualified_enrollment():
    identity,_,principals,request,owner,pin,now,wire,_=fixture()
    for field in ('subject_ref','key_pin','enrollment_sha256'):
        duplicate=principals[:3]+(replace(principals[3],**{field:getattr(principals[2],field)}),)+principals[4:]
        with pytest.raises(ValueError):
            identity.roster_payload(request.project,request.source,request.session_nonce,duplicate,(2,4,5),now)
    with pytest.raises(ValueError):
        identity.verify_roster(wire,pin,project=request.project,source=request.source,
            session_nonce=request.session_nonce,now=now,qualify_principal=lambda _:True)
    with pytest.raises(ValueError):
        identity.roster_payload(request.project,request.source,request.session_nonce,principals,(2,2,5),now)


def test_proof_is_bound_to_browser_session_and_short_lifetime():
    identity,keys,_,request,_,_,now,_,roster=fixture()
    gate=identity.CustodianGate(roster)
    challenge=gate.begin(request,origin='https://127.0.0.1:54321',browser_session_sha256='e'*64,prompt_nonce='f'*32,now=now)
    payload=gate.proof_payload(challenge,now)
    altered=payload|{'browser_session_sha256':'1'*64}
    wire=public.canonical({'payload':altered,'signature':keys[3].sign(public.canonical(altered)).hex()})
    with pytest.raises(ValueError):
        gate.authorize(challenge,wire,now=now)
    wire=public.canonical({'payload':payload,'signature':keys[3].sign(public.canonical(payload)).hex()})
    with pytest.raises(ValueError):
        gate.authorize(challenge,wire,now=now+timedelta(seconds=90))


def test_admin_recovery_and_delivery_use_separate_pinned_principals():
    identity,_,principals,request,_,_,now,_,roster=fixture()
    for kind,ordinal,sequence,principal in (
        ('admin-password',0,6,principals[0]),('recovery-password',0,7,principals[1]),
        ('custodian-delivery',5,5,principals[6]),('recovery-proof-password',0,11,principals[1]),
        ('custodian-share',3,14,principals[6]),
    ):
        gate=identity.CustodianGate(roster)
        offered=replace(request,kind=kind,ordinal=ordinal,sequence=sequence)
        challenge=gate.begin(offered,origin='https://127.0.0.1:54321',browser_session_sha256='e'*64,prompt_nonce='f'*32,now=now)
        assert challenge.principal==principal


def test_protected_delivery_discloses_share_only_after_exact_identity_proof(tmp_path):
    import base64
    import ssl
    from http.client import HTTPSConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_trust as trust

    identity,keys,_,request,_,_,now,_,roster=fixture()
    request=replace(request,kind='custodian-delivery',ordinal=1,sequence=1)
    gate=identity.CustodianGate(roster)
    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    synthetic=bytearray(b'VEVTVC1PTkxZLVNIQVJF')
    with https.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321') as ui:
        evidence=trust.WindowsTLSReadback(ui.origin,tls.fingerprint,'Root',now)
        ui.prepare_browser_trust(evidence,request.session_nonce,now)
        thread=Thread(target=ui.server.serve_forever,daemon=True)
        thread.start()
        try:
            url=urlsplit(ui.origin)
            c=HTTPSConnection(url.hostname,url.port,context=ctx,timeout=3)
            def pair():
                c.request('POST','/pair',urlencode({'claim':ui.claim}),
                    {'Origin':ui.public_origin,'Content-Type':'application/x-www-form-urlencoded'})
                r=c.getresponse()
                assert r.status==303
                cookie=r.getheader('Set-Cookie').split(';')[0]
                r.read()
                return cookie
            def post(path,cookie,data):
                c.request('POST',path,urlencode(data),{'Origin':ui.origin,'Cookie':cookie,
                                                     'Content-Type':'application/x-www-form-urlencoded'})
                r=c.getresponse()
                return r.status,r.read()
            cookie=pair()
            assert post('/trust-ack',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,'action':'verify'})[0]==303
            ui.take_browser_trust(request.session_nonce)
            ui.prepare_bound(request,gate,share=synthetic)
            cookie=pair()
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            body=r.read()
            assert r.status==200 and b'Verify Designated Identity' in body
            assert bytes(synthetic) not in body and b'type="password"' not in body
            challenge=ui.identity_challenge
            payload=gate.proof_payload(challenge,datetime.now(UTC))
            def prove(key):
                wire=public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})
                return post('/identity-proof',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,
                    'proof':base64.b64encode(wire).decode()})[0]
            assert prove(keys[3])==403
            c.request('GET','/',headers={'Cookie':cookie})
            assert bytes(synthetic) not in c.getresponse().read()
            assert prove(keys[2])==303
            c.request('GET','/',headers={'Cookie':cookie})
            r=c.getresponse()
            assert r.status==200 and bytes(synthetic) in r.read()
            assert post('/ack',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,'action':'ack'})[0]==303
            assert ui.take_share_ack(1) is True
        finally:
            ui.server.shutdown()
            thread.join(timeout=3)


def test_nonzero_bridge_refuses_missing_custodian_gate_before_native_request(monkeypatch,tmp_path):
    import time

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_input_bridge as bridge
    from scripts.devcontainer import fresh_native_custody_installer_ui as wizard

    _,_,_,request,*_=fixture()
    tls=https.create_local_certificate(tmp_path/'tls')
    folder=tmp_path/'channel'
    folder.mkdir(mode=0o700)
    with wizard.InstallerUI() as ui, https.ProtectedInstallerUI(tls,tls.fingerprint,ui.origin) as secure, native.NativeInputServer(folder) as channel:
        monkeypatch.setattr(channel,'serve',lambda *_args,**_kwargs:pytest.fail('native request read'))
        with pytest.raises(ValueError):
            bridge.serve_protected_input(ui,secure,channel,request,qualify=lambda *_:pytest.fail('native request read'),
                                         live=lambda:None,deadline=time.monotonic()+1,authenticate=lambda *_:b'fixture')
        assert ui.phase=='failed' and secure.phase=='aborted'


@pytest.mark.parametrize('stale',['expired','revoked','expired-submit','revoked-ack'])
def test_authorized_share_never_disclosed_after_identity_becomes_stale(tmp_path,stale):
    import base64
    import ssl
    from http.client import HTTPSConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_trust as trust

    identity,keys,_,request,_,_,now,_,roster=fixture()
    revoked=[False]
    roster=replace(roster,qualify_principal=lambda p:None if revoked[0] else p)
    if stale=='expired-submit':
        request=replace(request,kind='admin-password',ordinal=0,sequence=6)
    else:
        request=replace(request,kind='custodian-delivery',ordinal=1,sequence=1)
    gate=identity.CustodianGate(roster)
    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    synthetic=bytearray(b'VEVTVC1PTkxZLVNIQVJF')
    with https.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321') as ui:
        ui.prepare_browser_trust(trust.WindowsTLSReadback(ui.origin,tls.fingerprint,'Root',now),request.session_nonce,now)
        thread=Thread(target=ui.server.serve_forever,daemon=True)
        thread.start()
        try:
            url=urlsplit(ui.origin)
            c=HTTPSConnection(url.hostname,url.port,context=ctx,timeout=3)
            def pair():
                c.request('POST','/pair',urlencode({'claim':ui.claim}),
                          {'Origin':ui.public_origin,'Content-Type':'application/x-www-form-urlencoded'})
                r=c.getresponse()
                cookie=r.getheader('Set-Cookie').split(';')[0]
                r.read()
                return cookie
            def post(path,cookie,data):
                c.request('POST',path,urlencode(data),{'Origin':ui.origin,'Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'})
                r=c.getresponse()
                return r.status,r.read()
            cookie=pair()
            assert post('/trust-ack',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,'action':'verify'})[0]==303
            ui.take_browser_trust(request.session_nonce)
            ui.prepare_bound(request,gate,share=None if stale=='expired-submit' else synthetic)
            cookie=pair()
            payload=gate.proof_payload(ui.identity_challenge,datetime.now(UTC))
            wire=public.canonical({'payload':payload,'signature':keys[0 if stale=='expired-submit' else 2].sign(public.canonical(payload)).hex()})
            assert post('/identity-proof',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,
                    'proof':base64.b64encode(wire).decode()})[0]==303
            if stale in {'expired-submit','revoked-ack'}:
                c.request('GET','/',headers={'Cookie':cookie})
                response=c.getresponse()
                assert response.status==200
                response.read()
            if stale.startswith('expired'):
                expired_at=ui.identity_challenge.issued+timedelta(seconds=90)
                ui._auth_clock=lambda:expired_at
            else:
                revoked[0]=True
            if stale=='expired-submit':
                status,body=post('/submit',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,
                    'value':'Synthetic-password-only-7!','confirmation':'Synthetic-password-only-7!'})
                assert status==403 and b'Synthetic-password-only-7!' not in body
                assert ui.value is None
            elif stale=='revoked-ack':
                status,_=post('/ack',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,'action':'ack'})
                assert status==403 and not any(synthetic)
            else:
                c.request('GET','/',headers={'Cookie':cookie})
                r=c.getresponse()
                assert r.status==403 and bytes(synthetic) not in r.read()
                assert not any(synthetic)
            assert ui.phase=='aborted'
        finally:
            ui.server.shutdown()
            thread.join(timeout=3)
