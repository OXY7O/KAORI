"""Read-only exact Windows user trust and strict loopback TLS evidence.

The host certificate store is never modified here. An explicit platform/user
trust action must precede qualification; this does not assert browser settings,
custodian identity, or authorize the protected credential stage.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime

from scripts.devcontainer import fresh_installer_https as https


def _deny():
    return ValueError('Exact local HTTPS leaf trust not qualified; no protected input opened')


@dataclass(frozen=True, slots=True)
class WindowsTLSReadback:
    origin: str
    fingerprint: str
    store: str
    observed_at: datetime


def _windows_executable():
    # The current POSIX portable host may be WSL on the browser machine.
    # Never invoke a remote machine or infer trust from a Linux CA list.
    if os.name!='nt' and 'microsoft' not in platform.release().lower():
        raise _deny()
    path=shutil.which('powershell.exe')
    if path is None:
        raise _deny()
    return path



def stock_windows_certificate_script(script):
    """Use this Windows PowerShell process's stock certificate provider.

    WSL may inherit module search entries from a different PowerShell edition.
    Loading the wrong Security module fails before Cert: is mounted. Limit
    lookup to the running stock host and import its exact manifest, without
    modifying machine/user environment, execution policy or certificate trust.
    """
    return (
        "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'\n"
        "$env:PSModulePath=Join-Path $PSHOME 'Modules'\n"
        "Import-Module (Join-Path $PSHOME 'Modules\\Microsoft.PowerShell.Security\\Microsoft.PowerShell.Security.psd1') -ErrorAction Stop\n"
        "if (@(Get-PSDrive -Name Cert -ErrorAction Stop).Count -ne 1) {throw 'Certificate provider unavailable'}\n"
        + script
    )


def _script(thumb, fingerprint, port):
    # All interpolated values are validated hexadecimal or a numeric port.
    return rf"""$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$thumb='{thumb}'
$expected='{fingerprint}'
$port={port}
function Hex256($raw) {{
    $sha=[System.Security.Cryptography.SHA256]::Create()
    try {{ return [BitConverter]::ToString($sha.ComputeHash($raw)).Replace('-','').ToLowerInvariant() }}
    finally {{ $sha.Dispose() }}
}}
$matches=@()
foreach ($name in @('Root','TrustedPeople')) {{
    $path='Cert:\CurrentUser\'+$name+'\'+$thumb
    $cert=Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
    if ($null -ne $cert) {{
        if ((Hex256 $cert.RawData) -ne $expected) {{ throw 'Wrong leaf' }}
        if ($cert.NotBefore.ToUniversalTime() -gt [DateTime]::UtcNow -or $cert.NotAfter.ToUniversalTime() -le [DateTime]::UtcNow) {{ throw 'Expired leaf' }}
        $matches+=@($name)
    }}
}}
if ($matches.Count -ne 1) {{ throw 'Exact user leaf missing or ambiguous' }}
$client=[System.Net.Sockets.TcpClient]::new()
$stream=$null
try {{
    $connect=$client.ConnectAsync('127.0.0.1',$port)
    if (-not $connect.Wait(5000)) {{ throw 'TLS endpoint unavailable' }}
    $null = $connect.GetAwaiter().GetResult()
    # No custom certificate validation callback or trust override.
    $stream=[System.Net.Security.SslStream]::new($client.GetStream(),$false)
    $stream.ReadTimeout=5000
    $stream.WriteTimeout=5000
    $stream.AuthenticateAsClient('127.0.0.1')
    if (-not ($stream.IsAuthenticated -and $stream.IsEncrypted -and $stream.IsSigned)) {{ throw 'Unqualified TLS' }}
    $peer=[System.Security.Cryptography.X509Certificates.X509Certificate2]::new($stream.RemoteCertificate)
    $fingerprint=Hex256 $peer.RawData
    if ($fingerprint -ne $expected) {{ throw 'Wrong TLS leaf' }}
    @{{store=$matches[0];peer_sha256=$fingerprint;store_sha256=$expected;strict=$true}} | ConvertTo-Json -Compress
}} finally {{
    if ($null -ne $stream) {{ $stream.Dispose() }}
    $client.Dispose()
}}
"""


def qualify_windows_tls(tls,origin):
    """Strict default Windows TLS plus exact CurrentUser leaf lookup.

    The independent browser acceptance check is deliberately separate.
    """
    try:
        match=re.fullmatch(r'https://127\.0\.0\.1:([1-9][0-9]{3,4})',origin)
        if match is None or not 1024<=int(match.group(1))<=65535 or type(tls) is not https.LocalTLS:
            raise _deny()
        # Use the existing protected leaf/key identity fence; never trust an
        # arbitrary certificate path or a changed self-signed leaf.
        https._context(tls,tls.fingerprint)
        der=ssl.PEM_cert_to_DER_cert(tls.certificate.read_text(encoding='ascii'))
        fingerprint=hashlib.sha256(der).hexdigest()
        if fingerprint!=tls.fingerprint:
            raise _deny()
        thumb=hashlib.sha1(der,usedforsecurity=False).hexdigest().upper()
        command=[_windows_executable(),'-NoProfile','-NonInteractive','-Command',
                 stock_windows_certificate_script(_script(thumb,fingerprint,int(match.group(1))))]
        result=subprocess.run(command,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=25,check=False)
        if result.returncode or len(result.stdout)>1024:
            raise _deny()
        observed=json.loads(result.stdout)
        if (
            set(observed)!={'store','peer_sha256','store_sha256','strict'}
            or observed['store'] not in {'Root','TrustedPeople'}
            or observed['peer_sha256']!=fingerprint or observed['store_sha256']!=fingerprint
            or observed['strict'] is not True
        ):
            raise _deny()
        https._context(tls,fingerprint)
        return WindowsTLSReadback(origin,fingerprint,observed['store'],datetime.now(UTC))
    except Exception:
        raise _deny() from None
