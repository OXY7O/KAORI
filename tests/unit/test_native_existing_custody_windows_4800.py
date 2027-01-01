"""Read-only Windows CurrentUser proof from a real certificate, shell is fixture-only."""

import base64
import json
from datetime import UTC, datetime
from hashlib import sha1
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from tests.unit.test_native_existing_development_custody_4800 import client_leaf


@pytest.mark.parametrize('fault', ['none', 'wrong-sid', 'other-cert', 'exportable', 'wrong-signature', 'machine-key'])
def test_exact_current_user_certificate_proof(monkeypatch, fault):
    from scripts.devcontainer import native_existing_custody_windows as windows

    now = datetime.now(UTC)
    pem, der, key = client_leaf(now)
    thumb = sha1(der, usedforsecurity=False).hexdigest().upper()
    challenge = b'x' * 32
    monkeypatch.setattr(windows, '_windows_executable', lambda: 'fixture-powershell')
    monkeypatch.setattr(windows.secrets, 'token_bytes', lambda size: challenge)
    row = dict(
        subject_ref='a' * 64,
        thumbprint=thumb,
        certificate=base64.b64encode(der).decode(),
        signature=base64.b64encode(key.sign(challenge, padding.PKCS1v15(), hashes.SHA256())).decode(),
        nonexportable=True,
        machine_key=False,
    )
    if fault == 'wrong-sid':
        row['subject_ref'] = 'b' * 64
    elif fault == 'other-cert':
        row['certificate'] = base64.b64encode(client_leaf(now)[1]).decode()
    elif fault == 'exportable':
        row['nonexportable'] = False
    elif fault == 'wrong-signature':
        row['signature'] = base64.b64encode(b'y' * 256).decode()
    elif fault == 'machine-key':
        row['machine_key'] = True
    monkeypatch.setattr(
        windows.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=json.dumps(row))
    )
    if fault == 'none':
        identity = windows.qualify_windows_client(thumb, 'a' * 64, now=now)
        assert identity.certificate == pem and identity.subject_ref == 'a' * 64
    else:
        with pytest.raises(ValueError):
            windows.qualify_windows_client(thumb, 'a' * 64, now=now)


def test_temporary_client_lifecycle_scoped_to_current_subject(monkeypatch):
    from scripts.devcontainer import native_existing_custody_windows as windows
    from scripts.devcontainer.native_existing_development_custody import qualify_client_identity

    now = datetime.now(UTC)
    pem, der, _ = client_leaf(now)
    thumb = sha1(der, usedforsecurity=False).hexdigest().upper()
    identity = qualify_client_identity(pem, 'a' * 64, now=now)
    actions = []

    def run(script):
        actions.append(script)
        if 'New-SelfSignedCertificate' in script:
            return json.dumps(dict(thumbprint=thumb, subject_ref='a' * 64))
        assert 'Remove-Item -LiteralPath' in script and thumb in script and identity.fingerprint in script
        return 'retired'

    monkeypatch.setattr(windows, '_run', run)
    monkeypatch.setattr(windows, 'current_windows_subject_ref', lambda: 'a' * 64)
    monkeypatch.setattr(windows, 'qualify_windows_client', lambda actual, subject, *, now: identity)
    prepared = windows.prepare_windows_client('f' * 64, 'a' * 64, clock=lambda: now, current=lambda: None)
    assert prepared.thumbprint == thumb and prepared.identity == identity
    assert len(actions) == 1 and 'CurrentUser\\My' in actions[0] and 'NonExportable' in actions[0]
    windows.retire_windows_client(prepared)
    assert len(actions) == 2
    monkeypatch.setattr(windows, 'current_windows_subject_ref', lambda: 'b' * 64)
    with pytest.raises(ValueError):
        windows.retire_windows_client(prepared)
    assert len(actions) == 2


def test_windows_native_process_uses_stock_certificate_provider_before_any_store_operation(monkeypatch):
    from scripts.devcontainer import native_existing_custody_windows as windows

    monkeypatch.setattr(windows, '_windows_executable', lambda: 'fixture-powershell')
    seen = []

    def run(args, **kwargs):
        seen.append(args)
        script = args[-1]
        assert "$env:PSModulePath=Join-Path $PSHOME 'Modules'" in script
        assert "Modules\\Microsoft.PowerShell.Security\\Microsoft.PowerShell.Security.psd1" in script
        assert 'Get-PSDrive -Name Cert -ErrorAction Stop' in script
        assert script.index('Import-Module') < script.index('New-SelfSignedCertificate')
        assert 'ExecutionPolicy' not in script and 'SetEnvironmentVariable' not in script
        return SimpleNamespace(returncode=0, stdout='fixture-ok')

    monkeypatch.setattr(windows.subprocess, 'run', run)
    assert windows._run(windows._prepare_script('a' * 64, 'b' * 64)) == 'fixture-ok'
    assert len(seen) == 1
    assert seen[0][1:4] == ['-NoProfile', '-NonInteractive', '-Command']
