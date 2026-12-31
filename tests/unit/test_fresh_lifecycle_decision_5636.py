import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_native_custody_public as public


def test_public_stage_contract_binds_exact_two_stage_choices():
    from scripts.devcontainer import fresh_lifecycle_decision as decision

    now = datetime(2026, 12, 31, 2, 0, tzinfo=UTC)
    binding = public.Binding('kaori-dev-fresh-vscode-' + 'a'*16, '12345678-1234-4234-8234-123456789abc', 'b'*40, 'sha256:'+'c'*64)
    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes_raw()
    session, nonce = 'd'*32, 'e'*32

    for stage in ('virgin-schema', 'internal-workers'):
        raw = decision.request_wire(binding, session, nonce, stage, now)
        request = decision.read_request(raw, binding=binding, session_nonce=session, request_nonce=nonce, stage=stage, now=now)
        assert request.stage == stage
        payload = decision.approval_payload(request, now)
        assert payload['request_sha256'] == request.fingerprint
        assert all(payload[k] is False for k in public.FLAGS)
        wire = public.canonical({'payload': payload, 'signature': key.sign(public.canonical(payload)).hex()})
        assert decision.verify_approval(wire, pin, request=request, now=now) == payload
        with pytest.raises(ValueError):
            decision.verify_approval(wire, pin, request=request, now=now+timedelta(minutes=5))
        for other in (replace(binding, source='f'*40), replace(binding, project='kaori-dev-fresh-vscode-'+'f'*16)):
            with pytest.raises(ValueError):
                decision.read_request(raw, binding=other, session_nonce=session, request_nonce=nonce, stage=stage, now=now)
        for overrides in ({'session_nonce':'f'*32}, {'request_nonce':'f'*32}, {'stage':'internal-workers' if stage=='virgin-schema' else 'virgin-schema'}, {'now':now-timedelta(seconds=1)}):
            kwargs=dict(binding=binding,session_nonce=session,request_nonce=nonce,stage=stage,now=now)
            kwargs.update(overrides)
            with pytest.raises(ValueError):
                decision.read_request(raw, **kwargs)
        tampered=payload|{'execution_authorized':True}
        forged=public.canonical({'payload':tampered,'signature':key.sign(public.canonical(tampered)).hex()})
        with pytest.raises(ValueError):
            decision.verify_approval(forged,pin,request=request,now=now)
        with pytest.raises(ValueError):
            decision.verify_approval(wire,Ed25519PrivateKey.generate().public_key().public_bytes_raw(),request=request,now=now)

    with pytest.raises(ValueError):
        decision.request_wire(binding,session,nonce,'apply',now)


def test_public_stage_contract_refuses_extra_secret_or_authority_fields():
    from scripts.devcontainer import fresh_lifecycle_decision as decision

    now=datetime(2026,12,31,2,0,tzinfo=UTC)
    binding=public.Binding('kaori-dev-fresh-vscode-'+'a'*16,'12345678-1234-4234-8234-123456789abc','b'*40,'sha256:'+'c'*64)
    raw=decision.request_wire(binding,'d'*32,'e'*32,'virgin-schema',now)
    args=dict(binding=binding,session_nonce='d'*32,request_nonce='e'*32,stage='virgin-schema',now=now)
    for extra in ({'password':'test-only'}, {'root_token':'test-only'}, {'provider_registration_authorized':True}, {'expires_at':(now+timedelta(minutes=6)).isoformat()}):
        with pytest.raises(ValueError):
            decision.read_request(public.canonical(json.loads(raw)|extra),**args)


def test_violet_public_stage_ui_requires_exact_one_time_browser_decision():
    from http.client import HTTPConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_lifecycle_decision as decision
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    now = datetime.now(UTC)
    binding = public.Binding('kaori-dev-fresh-vscode-'+'a'*16, '12345678-1234-4234-8234-123456789abc', 'b'*40, 'sha256:'+'c'*64)
    kwargs = dict(binding=binding, session_nonce='d'*32, request_nonce='e'*32, stage='virgin-schema')
    raw = decision.request_wire(issued=now, **kwargs)
    request = decision.read_request(raw, now=now, **kwargs)
    with InstallerUI() as wizard:
        thread = Thread(target=wizard.server.serve_forever, daemon=True)
        thread.start()
        try:
            u = urlsplit(wizard.url)
            conn = HTTPConnection(u.hostname, u.port, timeout=3)
            conn.request('GET', u.path)
            res = conn.getresponse()
            cookie = res.getheader('Set-Cookie').split(';')[0]
            res.read()
            headers = {'Cookie':cookie, 'Origin':wizard.origin,'Content-Type':'application/x-www-form-urlencoded'}

            def post(action, fingerprint=None):
                fields = {'csrf':wizard.csrf,'action':action}
                if fingerprint is not None:
                    fields['fingerprint']=fingerprint
                conn.request('POST','/',urlencode(fields),headers)
                r=conn.getresponse()
                return r.status,r.read()

            assert post('prepare')[0] == 303
            wizard.await_stage(request, now)
            conn.request('GET','/',headers={'Cookie':cookie})
            r=conn.getresponse()
            body=r.read()
            assert r.status == 200 and b'Prepare Application Database' in body
            assert b'Approve Stage' in body and b'password' not in body.lower()
            assert b'Step 3 of 5' in body and b'Application Setup' in body
            assert b'Public approvals only' in body
            assert post('approve-stage','f'*64)[0] == 409
            assert wizard.stage_approval is None
            assert post('approve-stage',request.fingerprint)[0] == 303
            assert wizard.stage_approval == request.fingerprint
            assert post('approve-stage',request.fingerprint)[0] == 409
            wizard.finish_stage(request, now)
            assert wizard.phase == 'preparing'
            with pytest.raises(ValueError):
                wizard.await_stage(request,now)
        finally:
            wizard.server.shutdown()
            thread.join(timeout=3)


def test_worker_stage_requires_schema_review_in_same_wizard():
    from scripts.devcontainer import fresh_lifecycle_decision as decision
    from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI

    now=datetime.now(UTC)
    binding=public.Binding('kaori-dev-fresh-vscode-'+'a'*16,'12345678-1234-4234-8234-123456789abc','b'*40,'sha256:'+'c'*64)
    with InstallerUI() as wizard:
        wizard.phase='approved'
        kwargs=dict(binding=binding,session_nonce='d'*32,request_nonce='f'*32,stage='internal-workers')
        request=decision.read_request(decision.request_wire(issued=now,**kwargs),now=now,**kwargs)
        with pytest.raises(ValueError):
            wizard.await_stage(request,now)
