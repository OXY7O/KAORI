"""Read-only exact Windows leaf/TLS qualification; no trust-store mutation."""
import hashlib
import json
import ssl
from subprocess import CompletedProcess

import pytest

from scripts.devcontainer import fresh_installer_https as https


def fixture_tls(tmp_path):
    return https.create_local_certificate(tmp_path/'tls')


def test_windows_readonly_probe_requires_exact_leaf_and_strict_tls(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_trust as trust

    tls=fixture_tls(tmp_path)
    seen=[]
    real_run=trust.subprocess.run
    monkeypatch.setattr(trust,'_windows_executable',lambda:'powershell.exe')
    def run(args,**kwargs):
        if args[0]!='powershell.exe':
            return real_run(args,**kwargs)
        seen.append(args)
        script=args[-1]
        assert "$env:PSModulePath=Join-Path $PSHOME 'Modules'" in script
        assert "Modules\\Microsoft.PowerShell.Security\\Microsoft.PowerShell.Security.psd1" in script
        assert script.index('Import-Module') < script.index('Get-Item -LiteralPath')
        assert 'ExecutionPolicy' not in script and 'SetEnvironmentVariable' not in script
        assert 'Cert:\\CurrentUser\\' in script and 'Get-Item -LiteralPath' in script
        assert 'AuthenticateAsClient' in script and 'RemoteCertificate' in script
        # Windows PowerShell returns VoidTaskResult into stdout unless discarded.
        assert '$null = $connect.GetAwaiter().GetResult()' in script
        assert 'Import-Certificate' not in script and 'SkipCertificateCheck' not in script
        assert '127.0.0.1' in script and '54321' in script
        assert 'Remove-Item' not in script and 'ValidateServerCertificate' not in script
        return CompletedProcess(args,0,stdout=json.dumps({'store':'Root','peer_sha256':tls.fingerprint,
            'store_sha256':tls.fingerprint,'strict':True}),stderr='')
    monkeypatch.setattr(trust.subprocess,'run',run)
    result=trust.qualify_windows_tls(tls,'https://127.0.0.1:54321')
    assert result.fingerprint==tls.fingerprint and result.origin=='https://127.0.0.1:54321'
    assert len(seen)==1 and result.store=='Root'


@pytest.mark.parametrize('origin',[
    'http://127.0.0.1:54321','https://localhost:54321','https://127.0.0.1:54321/path',
    'https://127.0.0.1:54321?x=1','https://example.test:54321','https://127.0.0.1:443',
])
def test_noncanonical_origin_never_reaches_windows(monkeypatch,tmp_path,origin):
    from scripts.devcontainer import fresh_installer_trust as trust

    tls=fixture_tls(tmp_path)
    monkeypatch.setattr(trust,'_windows_executable',lambda:pytest.fail('unsupported origin dispatched'))
    with pytest.raises(ValueError):
        trust.qualify_windows_tls(tls,origin)


@pytest.mark.parametrize('change',[
    {'peer_sha256':'f'*64},{'store_sha256':'f'*64},{'strict':False},{'store':'LocalMachine'},
])
def test_wrong_pin_scope_or_failed_verification_refused(monkeypatch,tmp_path,change):
    from scripts.devcontainer import fresh_installer_trust as trust

    tls=fixture_tls(tmp_path)
    monkeypatch.setattr(trust,'_windows_executable',lambda:'powershell.exe')
    payload={'store':'TrustedPeople','peer_sha256':tls.fingerprint,'store_sha256':tls.fingerprint,'strict':True}|change
    real_run=trust.subprocess.run
    def run(args,**kwargs):
        if args[0]!='powershell.exe':
            return real_run(args,**kwargs)
        return CompletedProcess(args,0,stdout=json.dumps(payload),stderr='')
    monkeypatch.setattr(trust.subprocess,'run',run)
    with pytest.raises(ValueError):
        trust.qualify_windows_tls(tls,'https://127.0.0.1:54321')


def test_exact_certificate_pin_drift_refused_before_probe(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_installer_trust as trust

    tls=fixture_tls(tmp_path)
    second=https.create_local_certificate(tmp_path/'other')
    tls.certificate.write_bytes(second.certificate.read_bytes())
    monkeypatch.setattr(trust,'_windows_executable',lambda:pytest.fail('drift reached probe'))
    with pytest.raises(ValueError):
        trust.qualify_windows_tls(tls,'https://127.0.0.1:54321')
    assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(tls.certificate.read_text())).hexdigest()!=tls.fingerprint


def test_browser_trust_pair_requires_exact_secure_ack_and_session(tmp_path):
    from datetime import UTC, datetime
    from http.client import HTTPSConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_installer_trust as trust

    tls=fixture_tls(tmp_path)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(tls.certificate))
    with https.ProtectedInstallerUI(tls,tls.fingerprint,'http://127.0.0.1:54321') as ui:
        now=datetime.now(UTC)
        evidence=trust.WindowsTLSReadback(ui.origin,tls.fingerprint,'Root',now)
        session_nonce='a'*32
        with pytest.raises(ValueError):
            ui.require_browser_trust(session_nonce)
        ui.prepare_browser_trust(evidence,session_nonce,now)
        thread=Thread(target=ui.server.serve_forever,daemon=True)
        thread.start()
        try:
            u=urlsplit(ui.origin)
            connection=HTTPSConnection(u.hostname,u.port,context=ctx,timeout=3)
            connection.request('POST','/pair',urlencode({'claim':ui.claim}),
                {'Origin':ui.public_origin,'Content-Type':'application/x-www-form-urlencoded'})
            r=connection.getresponse()
            assert r.status==303
            cookie=r.getheader('Set-Cookie').split(';')[0]
            r.read()
            connection.request('GET','/',headers={'Cookie':cookie})
            r=connection.getresponse()
            body=r.read()
            assert r.status==200 and b'Verify Secure Connection' in body and b'type="password"' not in body
            headers={'Origin':ui.origin,'Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'}
            fields={'csrf':ui.csrf,'prompt':ui.prompt_nonce,'action':'verify'}
            connection.request('POST','/trust-ack',urlencode(fields|{'prompt':'forged'}),headers)
            r=connection.getresponse()
            assert r.status==403
            r.read()
            connection.request('POST','/trust-ack',urlencode(fields),headers)
            r=connection.getresponse()
            assert r.status==303
            r.read()
            ui.take_browser_trust(session_nonce)
            ui.require_browser_trust(session_nonce)
            with pytest.raises(ValueError):
                ui.require_browser_trust('b'*32)
            with pytest.raises(ValueError):
                ui.take_browser_trust(session_nonce)
            ui.abort()
            with pytest.raises(ValueError):
                ui.require_browser_trust(session_nonce)
        finally:
            ui.server.shutdown()
            thread.join(timeout=3)
