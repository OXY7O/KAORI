"""Native readback of the exact existing-Development local custody browser key.

Only the current Windows profile's pinned, non-exportable CNG client key is
eligible. No private key leaves Windows; a fresh challenge is signed and
verified. The explicit existing-Development installer may prepare and retire
its single temporary client leaf. No root/TrustedPeople trust changes or grants.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import subprocess
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha1

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from scripts.devcontainer.fresh_installer_trust import _windows_executable, stock_windows_certificate_script
from scripts.devcontainer.native_existing_development_custody import ClientIdentity, qualify_client_identity

_SUBJECT = r"""
$identity=[System.Security.Principal.WindowsIdentity]::GetCurrent()
if ($null -eq $identity.User) {throw 'No local user'}
$sha=[System.Security.Cryptography.SHA256]::Create()
try {
    $subject=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes('kaori-existing-custody-windows-v1:'+$identity.User.Value))).Replace('-','').ToLowerInvariant()
} finally {$sha.Dispose();$identity.Dispose()}
"""


def _deny():
    return ValueError('Exact local Windows custody client identity is unavailable')


def _script(thumbprint, challenge):
    if (
        type(thumbprint) is not str
        or re.fullmatch(r'[A-F0-9]{40}', thumbprint) is None
        or type(challenge) is not bytes
        or len(challenge) != 32
    ):
        raise _deny()
    encoded = base64.b64encode(challenge).decode('ascii')
    return (
        "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'\n"
        + _SUBJECT
        + rf"""
$cert=Get-Item -LiteralPath 'Cert:\CurrentUser\My\{thumbprint}' -ErrorAction Stop
if ($cert.Thumbprint -ne '{thumbprint}' -or -not $cert.HasPrivateKey) {{throw 'Wrong local client leaf'}}
$rsa=[System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
try {{
    if ($rsa -isnot [System.Security.Cryptography.RSACng] -or $rsa.Key.IsMachineKey -or $rsa.Key.IsEphemeral -or [int]$rsa.Key.ExportPolicy -ne 0) {{throw 'Unqualified native client key'}}
    $challenge=[Convert]::FromBase64String('{encoded}')
    $signature=$rsa.SignData($challenge,[System.Security.Cryptography.HashAlgorithmName]::SHA256,[System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
    @{{subject_ref=$subject;thumbprint=$cert.Thumbprint;certificate=[Convert]::ToBase64String($cert.RawData);signature=[Convert]::ToBase64String($signature);nonexportable=$true;machine_key=$false}} | ConvertTo-Json -Compress
}} finally {{if ($null -ne $rsa) {{$rsa.Dispose()}}}}
"""
    )


def _run(script):
    result = subprocess.run(
        [_windows_executable(), '-NoProfile', '-NonInteractive', '-Command', stock_windows_certificate_script(script)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if result.returncode or type(result.stdout) is not str or not 0 < len(result.stdout) <= 16000:
        raise _deny()
    return result.stdout.strip()


def current_windows_subject_ref():
    """Privacy-preserving stable current-profile subject for this local transition."""
    try:
        value = _run("$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'\n" + _SUBJECT + '\n$subject')
        if re.fullmatch(r'[a-f0-9]{64}', value) is None:
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def qualify_windows_client(thumbprint, expected_subject_ref, *, now: datetime):
    """Read only, bound to exact prepared public thumbprint and local OS subject."""
    try:
        if type(expected_subject_ref) is not str or re.fullmatch(r'[a-f0-9]{64}', expected_subject_ref) is None:
            raise _deny()
        challenge = secrets.token_bytes(32)
        row = json.loads(_run(_script(thumbprint, challenge)))
        if (
            set(row) != {'subject_ref', 'thumbprint', 'certificate', 'signature', 'nonexportable', 'machine_key'}
            or row['subject_ref'] != expected_subject_ref
            or row['thumbprint'] != thumbprint
            or row['nonexportable'] is not True
            or row['machine_key'] is not False
        ):
            raise _deny()
        der = base64.b64decode(row['certificate'], validate=True)
        proof = base64.b64decode(row['signature'], validate=True)
        if not 0 < len(der) <= 8192 or sha1(der, usedforsecurity=False).hexdigest().upper() != thumbprint:
            raise _deny()
        cert = x509.load_der_x509_certificate(der)
        identity = qualify_client_identity(cert.public_bytes(serialization.Encoding.PEM), expected_subject_ref, now=now)
        key = cert.public_key()
        if len(proof) != key.key_size // 8:
            raise _deny()
        key.verify(proof, challenge, padding.PKCS1v15(), hashes.SHA256())
        return identity
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class PreparedWindowsClient:
    ref: str
    thumbprint: str
    identity: ClientIdentity


def _client_name(ref):
    if type(ref) is not str or re.fullmatch(r'[a-f0-9]{64}', ref) is None:
        raise _deny()
    return 'KAORI Dev Custody ' + ref[:32]


def _prepare_script(ref, subject_ref):
    name = _client_name(ref)
    if type(subject_ref) is not str or re.fullmatch(r'[a-f0-9]{64}', subject_ref) is None:
        raise _deny()
    return (
        "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'\n"
        + _SUBJECT
        + rf"""
if ($subject -ne '{subject_ref}') {{throw 'Wrong local user'}}
$existing=@(Get-ChildItem -LiteralPath 'Cert:\CurrentUser\My' | Where-Object {{$_.FriendlyName -like 'KAORI Dev Custody *'}})
if ($existing.Count -ne 0) {{throw 'Existing temporary custody client requires inspection'}}
$cert=New-SelfSignedCertificate -Type Custom -Subject 'CN={name}' -FriendlyName '{name}' -CertStoreLocation 'Cert:\CurrentUser\My' -Provider 'Microsoft Software Key Storage Provider' -KeyAlgorithm RSA -KeyLength 2048 -KeyExportPolicy NonExportable -KeyUsage DigitalSignature -HashAlgorithm SHA256 -NotAfter (Get-Date).AddMinutes(45) -TextExtension @('2.5.29.19={{critical}}{{text}}ca=false','2.5.29.37={{text}}1.3.6.1.5.5.7.3.2')
if ($null -eq $cert -or $cert.Subject -ne 'CN={name}' -or $cert.FriendlyName -ne '{name}' -or -not $cert.HasPrivateKey) {{throw 'Temporary client not prepared'}}
@{{thumbprint=$cert.Thumbprint;subject_ref=$subject}} | ConvertTo-Json -Compress
"""
    )


def prepare_windows_client(ref, subject_ref, *, clock, current):
    """Called only by the exact installer after its real installed dual-review gate."""
    if not callable(current) or not callable(clock) or current_windows_subject_ref() != subject_ref:
        raise _deny()
    current()
    row = json.loads(_run(_prepare_script(ref, subject_ref)))
    if (
        set(row) != {'thumbprint', 'subject_ref'}
        or row['subject_ref'] != subject_ref
        or type(row['thumbprint']) is not str
        or re.fullmatch(r'[A-F0-9]{40}', row['thumbprint']) is None
    ):
        raise _deny()
    # If native proof or process state is ambiguous, do not create another
    # leaf; the exact name is fenced until local inspection.
    identity = qualify_windows_client(row['thumbprint'], subject_ref, now=clock())
    prepared = PreparedWindowsClient(ref, row['thumbprint'], identity)
    try:
        current()
    except Exception:
        retire_windows_client(prepared)
        raise _deny() from None
    return prepared


def _retire_script(prepared):
    if type(prepared) is not PreparedWindowsClient or type(prepared.identity) is not ClientIdentity:
        raise _deny()
    name = _client_name(prepared.ref)
    if (
        re.fullmatch(r'[A-F0-9]{40}', prepared.thumbprint) is None
        or re.fullmatch(r'[a-f0-9]{64}', prepared.identity.subject_ref) is None
        or re.fullmatch(r'[a-f0-9]{64}', prepared.identity.fingerprint) is None
    ):
        raise _deny()
    return (
        "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'\n"
        + _SUBJECT
        + rf"""
if ($subject -ne '{prepared.identity.subject_ref}') {{throw 'Wrong local user'}}
$path='Cert:\CurrentUser\My\{prepared.thumbprint}'
$cert=Get-Item -LiteralPath $path -ErrorAction Stop
$sha=[System.Security.Cryptography.SHA256]::Create()
try {{$fingerprint=[BitConverter]::ToString($sha.ComputeHash($cert.RawData)).Replace('-','').ToLowerInvariant()}} finally {{$sha.Dispose()}}
if ($cert.Thumbprint -ne '{prepared.thumbprint}' -or $cert.Subject -ne 'CN={name}' -or $cert.FriendlyName -ne '{name}' -or $fingerprint -ne '{prepared.identity.fingerprint}') {{throw 'Wrong temporary leaf'}}
$rsa=[System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
try {{
    if ($rsa -isnot [System.Security.Cryptography.RSACng] -or $rsa.Key.IsMachineKey -or $rsa.Key.IsEphemeral -or [int]$rsa.Key.ExportPolicy -ne 0 -or [string]::IsNullOrWhiteSpace($rsa.Key.KeyName)) {{throw 'Wrong temporary key'}}
    $keyName=$rsa.Key.KeyName
    $keyProvider=$rsa.Key.Provider
}} finally {{if ($null -ne $rsa) {{$rsa.Dispose()}}}}
Remove-Item -LiteralPath $path -DeleteKey -ErrorAction Stop
if (Test-Path -LiteralPath $path) {{throw 'Temporary leaf still present'}}
if ([System.Security.Cryptography.CngKey]::Exists($keyName,$keyProvider,[System.Security.Cryptography.CngKeyOpenOptions]::None)) {{throw 'Temporary native key still present'}}
'retired'
"""
    )


def retire_windows_client(prepared):
    """Remove only the exact temporary leaf/key created by this installer."""
    if type(prepared) is not PreparedWindowsClient or current_windows_subject_ref() != prepared.identity.subject_ref:
        raise _deny()
    if _run(_retire_script(prepared)) != 'retired':
        raise _deny()
