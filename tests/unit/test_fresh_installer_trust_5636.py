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
        assert 'Cert:\\CurrentUser\\' in script and 'Get-Item -LiteralPath' in script
        assert 'AuthenticateAsClient' in script and 'RemoteCertificate' in script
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
