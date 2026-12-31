"""Synthetic UI recipient proofs authorize only their own encrypted envelope."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_native_custody_public as public
from tests.unit.test_fresh_custodian_identity_5636 import fixture as identity_fixture
from tests.unit.test_fresh_encrypted_custody_5636 import context
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory


def setup(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_encrypted_recipient as recipient

    _,keys,principals,request,owner,pin,now,_,_=identity_fixture()
    request=replace(request,session_nonce='4'*32)
    payload=identity.roster_payload(request.project,request.source,request.session_nonce,principals,(2,4,5),now)
    wire=public.canonical({'payload':payload,'signature':owner.sign(public.canonical(payload)).hex()})
    roster=identity.verify_roster(wire,pin,project=request.project,source=request.source,
        session_nonce=request.session_nonce,now=now,qualify_principal=lambda p:p)
    custody,dispatch,state,target,encrypted=context(tmp_path,monkeypatch,external_directory,roster.fingerprint)
    saved=custody.preserve_ciphertext(state,dispatch,target,encrypted,
        qualify_target=lambda:target,qualify_dispatch=lambda:dispatch)
    def enrollment(slot):
        principal=principals[slot+1] if slot<6 else principals[0]
        digests=(*target.readiness.share_recipient_sha256,target.readiness.root_recipient_sha256)
        return recipient.RecipientEnrollment(principal,target.recipient_fingerprints[slot-1],digests[slot-1],
            target.readiness.independent_escrow_receipt_sha256)
    clock=[datetime.now(UTC)]
    gate=recipient.RecipientGate(state,dispatch,target,saved,roster,clock=lambda:clock[0],
        qualify_target=lambda:target,qualify_dispatch=lambda:dispatch,qualify_enrollment=enrollment)
    return recipient,gate,keys,encrypted,state,target,clock


def begin(gate,slot):
    return gate.begin(slot,origin='https://127.0.0.1:54321',browser_session_sha256='a'*64,prompt_nonce='b'*32)


def proof(gate,challenge,key):
    payload=gate.proof_payload(challenge)
    return public.canonical({'payload':payload,'signature':key.sign(public.canonical(payload)).hex()})


def test_recipient_only_releases_own_ciphertext_after_exact_proof(tmp_path,monkeypatch,external_directory):
    recipient,gate,keys,encrypted,state,_,_=setup(tmp_path,monkeypatch,external_directory)
    challenge=begin(gate,2)
    assert challenge.enrollment.principal.slot==2
    with pytest.raises(ValueError):
        gate.release(challenge,proof(gate,challenge,keys[2]),origin=challenge.origin,
            browser_session_sha256=challenge.browser_session_sha256,prompt_nonce=challenge.prompt_nonce)
    wire=proof(gate,challenge,keys[3])
    assert gate.release(challenge,wire,origin=challenge.origin,
        browser_session_sha256=challenge.browser_session_sha256,prompt_nonce=challenge.prompt_nonce)==encrypted[1]
    assert (state/recipient.release_name(2)).is_file()
    assert encrypted[1] not in (state/recipient.release_name(2)).read_bytes()
    with pytest.raises(ValueError):
        begin(gate,2)


@pytest.mark.parametrize('fault',['browser','expired','tampered-envelope','tampered-completion'])
def test_recipient_drift_refuses_before_ciphertext_release(tmp_path,monkeypatch,external_directory,fault):
    recipient,gate,keys,_,state,target,clock=setup(tmp_path,monkeypatch,external_directory)
    challenge=begin(gate,6)
    assert challenge.enrollment.principal.role=='owner'
    wire=proof(gate,challenge,keys[0])
    browser=challenge.browser_session_sha256
    if fault=='browser':
        browser='c'*64
    elif fault=='expired':
        clock[0]+=timedelta(seconds=91)
    elif fault=='tampered-envelope':
        (target.directory/'initial-root.pgp.json').write_bytes(b'foreign')
    else:
        from scripts.devcontainer import fresh_encrypted_custody as custody
        (state/custody.COMPLETE).write_bytes(b'foreign')
    with pytest.raises(ValueError):
        gate.release(challenge,wire,origin=challenge.origin,browser_session_sha256=browser,prompt_nonce=challenge.prompt_nonce)
    assert not (state/recipient.release_name(6)).exists()


@pytest.mark.parametrize("expire_browser",[False,True])
def test_wizard_handoffs_ciphertext_without_rendering_or_manual_input(tmp_path,monkeypatch,external_directory,expire_browser):
    import base64
    import ssl
    from http.client import HTTPSConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_installer_https as https
    from scripts.devcontainer import fresh_installer_trust as trust

    recipient,gate,keys,encrypted,_,_,clock=setup(tmp_path,monkeypatch,external_directory)
    tls=https.create_local_certificate(tmp_path/'tls')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    delivered=[]
    def handoff(challenge,raw):
        assert raw==encrypted[1]
        result=recipient.RecipientHandoff(challenge.fingerprint,gate.saved.ciphertext_sha256[1])
        delivered.append(result)
        return result
    with https.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321') as ui:
        now=clock[0]
        ui.prepare_browser_trust(trust.WindowsTLSReadback(ui.origin,tls.fingerprint,'Root',now),gate.roster.session_nonce,now)
        thread=Thread(target=ui.server.serve_forever,daemon=True)
        thread.start()
        try:
            url=urlsplit(ui.origin)
            conn=HTTPSConnection(url.hostname,url.port,context=ctx,timeout=3)
            def pair():
                conn.request('POST','/pair',urlencode({'claim':ui.claim}),
                    {'Origin':ui.public_origin,'Content-Type':'application/x-www-form-urlencoded'})
                response=conn.getresponse()
                assert response.status==303
                cookie=response.getheader('Set-Cookie').split(';')[0]
                response.read()
                return cookie
            def post(path,cookie,data):
                conn.request('POST',path,urlencode(data),{'Origin':ui.origin,'Cookie':cookie,
                    'Content-Type':'application/x-www-form-urlencoded'})
                response=conn.getresponse()
                return response.status,response.read()
            cookie=pair()
            assert post('/trust-ack',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,'action':'verify'})[0]==303
            ui.take_browser_trust(gate.roster.session_nonce)
            ui.prepare_encrypted_recipient(2,gate,deliver=handoff,qualify_handoff=lambda _:delivered[-1])
            cookie=pair()
            conn.request('GET','/',headers={'Cookie':cookie})
            response=conn.getresponse()
            body=response.read()
            assert response.status==200 and b'Verify Designated Identity' in body
            assert b'type="password"' not in body and encrypted[1] not in body
            challenge=ui.identity_challenge
            def prove(key):
                return post('/identity-proof',cookie,{'csrf':ui.csrf,'prompt':ui.prompt_nonce,
                    'proof':base64.b64encode(proof(gate,challenge,key)).decode()})
            assert prove(keys[2])[0]==403 and not delivered
            if expire_browser:
                original=gate._records
                def delayed(fd):
                    result=original(fd)
                    if gate._last_release is not None:
                        ui._browser_expires=0
                    return result
                monkeypatch.setattr(gate,'_records',delayed)
                assert prove(keys[3])[0]==403
                assert not delivered
                return
            assert prove(keys[3])[0]==303 and len(delivered)==1
            conn.request('GET','/',headers={'Cookie':cookie})
            response=conn.getresponse()
            body=response.read()
            assert response.status==200 and b'Decryption Not Yet Verified' in body and encrypted[1] not in body
            assert ui.take_encrypted_handoff(2)==delivered[0]
        finally:
            ui.server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize('fault',['tampered-ciphertext','wrong-receipt','expired'])
def test_handoff_never_reports_success_if_external_adapter_drifted(tmp_path,monkeypatch,external_directory,fault):
    recipient,gate,keys,encrypted,state,target,clock=setup(tmp_path,monkeypatch,external_directory)
    challenge=begin(gate,2)
    wire=proof(gate,challenge,keys[3])
    expected=recipient.RecipientHandoff(challenge.fingerprint,gate.saved.ciphertext_sha256[1])
    def deliver(_challenge,raw):
        assert raw==encrypted[1]
        if fault=='tampered-ciphertext':
            (target.directory/'custodian-2.pgp.json').write_bytes(b'foreign')
        elif fault=='expired':
            clock[0]+=timedelta(seconds=91)
        return replace(expected,ciphertext_sha256='f'*64) if fault=='wrong-receipt' else expected
    with pytest.raises(ValueError):
        gate.handoff(challenge,wire,origin=challenge.origin,browser_session_sha256=challenge.browser_session_sha256,
            prompt_nonce=challenge.prompt_nonce,deliver=deliver,qualify_handoff=lambda _:expected,require_browser_current=lambda _:None)
    assert (state/recipient.release_name(2)).is_file()
    with pytest.raises(ValueError):
        begin(gate,2)


def test_expiry_during_handoff_readback_prevents_delivery(tmp_path,monkeypatch,external_directory):
    recipient,gate,keys,_,state,_,clock=setup(tmp_path,monkeypatch,external_directory)
    challenge=begin(gate,2)
    wire=proof(gate,challenge,keys[3])
    original=gate._records
    def delayed(fd):
        result=original(fd)
        if gate._last_release is not None:
            clock[0]+=timedelta(seconds=91)
        return result
    monkeypatch.setattr(gate,'_records',delayed)
    expected=recipient.RecipientHandoff(challenge.fingerprint,gate.saved.ciphertext_sha256[1])
    called=[]
    with pytest.raises(ValueError):
        gate.handoff(challenge,wire,origin=challenge.origin,browser_session_sha256=challenge.browser_session_sha256,
            prompt_nonce=challenge.prompt_nonce,deliver=lambda *_:called.append(1) or expected,qualify_handoff=lambda _:expected,require_browser_current=lambda _:None)
    assert not called
    assert (state/recipient.release_name(2)).is_file()
