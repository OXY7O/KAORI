# One-time existing Development maintenance client. No App or fresh-install UI.
# The caller supplies four validated public/local connection descriptors only.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1')
Add-Type -TypeDefinition @'
using System;
using System.Net.Security;
using System.Security.Cryptography;
public static class KaoriExactLocalTls {
    public static RemoteCertificateValidationCallback Pin(string expected) {
        return (sender, certificate, chain, errors) => {
            if (errors != SslPolicyErrors.None || certificate == null) return false;
            using (SHA256 sha = SHA256.Create()) {
                string actual = BitConverter.ToString(sha.ComputeHash(certificate.GetRawCertData())).Replace("-", "").ToLowerInvariant();
                return String.Equals(actual, expected, StringComparison.Ordinal);
            }
        };
    }
}
'@
function Invoke-KaoriLocal($Url, $Method, $CookieJar, $Client, $Origin, $Fields) {
    $uri = [Uri]$Url
    if ($uri.Host -ne '127.0.0.1' -or $uri.UserInfo -or $uri.Fragment -or
        ($uri.GetLeftPart([UriPartial]::Authority) -notin @($PublicOrigin,$SecureOrigin))) { throw 'Unexpected endpoint' }
    $request = [Net.HttpWebRequest]::Create($uri)
    $request.Method = $Method
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.KeepAlive = $false
    $request.AllowWriteStreamBuffering = $false
    $request.SendChunked = $false
    $request.Timeout = 15000
    $request.ReadWriteTimeout = 15000
    $request.CookieContainer = $CookieJar
    if ($uri.Scheme -eq 'https') {
        $request.ServerCertificateValidationCallback = [KaoriExactLocalTls]::Pin($LeafSha256)
        if ($Client) { [void]$request.ClientCertificates.Add($Client) }
    }
    if ($Method -eq 'POST') {
        $request.Headers.Add('Origin',$Origin)
        $request.ContentType = 'application/x-www-form-urlencoded'
        $body = [Text.Encoding]::ASCII.GetBytes((($Fields.GetEnumerator() | ForEach-Object {
            [Uri]::EscapeDataString([string]$_.Key)+'='+[Uri]::EscapeDataString([string]$_.Value)
        }) -join '&'))
        try {
            $request.ContentLength = $body.Length
            $stream = $request.GetRequestStream()
            try { $stream.Write($body,0,$body.Length) } finally { $stream.Dispose() }
        } finally { [Array]::Clear($body,0,$body.Length) }
    }
    $response = $request.GetResponse()
    try {
        $reader = New-Object IO.StreamReader($response.GetResponseStream())
        try { $html=$reader.ReadToEnd() } finally { $reader.Dispose() }
        if ($html.Length -gt 65536) { throw 'Unexpected response' }
        return @{Status=[int]$response.StatusCode;Html=$html}
    } finally { $response.Dispose() }
}
function HiddenField($Html,$Name) {
    $m=[regex]::Matches($Html,'name="'+$Name+'" value="([A-Za-z0-9_-]+)"')
    if ($m.Count -lt 1 -or @($m | ForEach-Object {$_.Groups[1].Value} | Select-Object -Unique).Count -ne 1) { throw 'Unexpected form' }
    return $m[0].Groups[1].Value
}
function Wait-Pair($Label) {
    while ([DateTime]::UtcNow -lt $Deadline) {
        try { $page=Invoke-KaoriLocal ($PublicOrigin+'/') 'GET' $PublicCookies $null $null $null }
        catch [Net.WebException] {
            if ($_.Exception.Status -notin @([Net.WebExceptionStatus]::Timeout,[Net.WebExceptionStatus]::ConnectFailure,[Net.WebExceptionStatus]::ReceiveFailure)) { throw }
            Start-Sleep -Milliseconds 500
            continue
        }
        if ($page.Status -ne 200 -or $page.Html.Contains('Protected Key Setup Stopped')) { throw 'Setup stopped' }
        $exact='<form method="post" action="'+[regex]::Escape($SecureOrigin)+'/pair" target="_blank" rel="noopener"><input type="hidden" name="claim" value="([A-Za-z0-9_-]+)"><div class="actions"><button class="primary" type="submit">'+[regex]::Escape($Label)+'</button>'
        $pair=[regex]::Match($page.Html,$exact)
        if ($pair.Success) { return $pair.Groups[1].Value }
        Start-Sleep -Milliseconds 600
    }
    throw 'Operation ended'
}
function Open-PrivatePrompt($Label,$Client) {
    $claim=Wait-Pair $Label
    $script:PrivateCookies=New-Object Net.CookieContainer
    $paired=Invoke-KaoriLocal ($SecureOrigin+'/pair') 'POST' $PrivateCookies $Client $PublicOrigin @{claim=$claim}
    if ($paired.Status -ne 303) { throw 'Pair refused' }
    $page=Invoke-KaoriLocal ($SecureOrigin+'/') 'GET' $PrivateCookies $Client $null $null
    if ($page.Status -ne 200) { throw 'Prompt refused' }
    return $page.Html
}
try {
    if ($PublicUrl -notmatch '^http://127\.0\.0\.1:[1-9][0-9]{3,4}/open/[A-Za-z0-9_-]{43}$' -or
        $SecureOrigin -notmatch '^https://127\.0\.0\.1:[1-9][0-9]{3,4}$' -or
        $ClientThumbprint -notmatch '^[A-F0-9]{40}$' -or $LeafSha256 -notmatch '^[a-f0-9]{64}$') { throw 'Invalid local descriptors' }
    $PublicOrigin=([Uri]$PublicUrl).GetLeftPart([UriPartial]::Authority)
    $Deadline=[DateTime]::UtcNow.AddMinutes(30)
    $client=Get-Item -LiteralPath ('Cert:\CurrentUser\My\'+$ClientThumbprint)
    if ($client.Thumbprint -ne $ClientThumbprint -or -not $client.HasPrivateKey) { throw 'Wrong local client' }
    $PublicCookies=New-Object Net.CookieContainer
    Write-Host 'KAORI Development X300: one-time maintenance, no host execution.'
    Write-Host 'Wait for the four private prompts. Do not enter keys in chat.'
    $opened=Invoke-KaoriLocal $PublicUrl 'GET' $PublicCookies $null $null $null
    if ($opened.Status -ne 303) { throw 'Invalid setup entry' }
    $html=Open-PrivatePrompt 'Verify Secure Connection' $null
    if ($html -notmatch 'action="/trust-ack"') { throw 'Wrong trust prompt' }
    $verified=Invoke-KaoriLocal ($SecureOrigin+'/trust-ack') 'POST' $PrivateCookies $null $SecureOrigin @{csrf=(HiddenField $html 'csrf');prompt=(HiddenField $html 'prompt');action='verify'}
    if ($verified.Status -ne 303) { throw 'Trust refused' }
    for ($slot=1;$slot -le 4;$slot++) {
        Write-Host ("Preparing private input "+$slot+"/4...")
        $html=Open-PrivatePrompt 'Open Secure Input' $client
        $label=if($slot -lt 4){"Original Recovery Share $slot of 3"}else{'Confirm Existing Recovery Password'}
        if (-not $html.Contains('<h2>'+$label+'</h2>') -or $html -notmatch 'action="/submit"') { throw 'Wrong private prompt' }
        $secret=Read-Host $label -AsSecureString
        $bstr=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
        try {
            $value=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            $submitted=Invoke-KaoriLocal ($SecureOrigin+'/submit') 'POST' $PrivateCookies $client $SecureOrigin @{csrf=(HiddenField $html 'csrf');prompt=(HiddenField $html 'prompt');value=$value}
            if ($submitted.Status -ne 303) { throw 'Input refused' }
        } finally {
            $value=$null
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            $secret.Dispose()
        }
    }
    Write-Host 'Private inputs delivered; installer is verifying recovery and retirement.'
    # The host process owns authoritative final readback; never report success here.
    while ([DateTime]::UtcNow -lt $Deadline) {
        try { $page=Invoke-KaoriLocal ($PublicOrigin+'/') 'GET' $PublicCookies $null $null $null }
        catch [Net.WebException] { Start-Sleep -Seconds 2; continue }
        if ($page.Html -match 'Protected Key Setup Stopped') { throw 'Setup refused' }
        if ($page.Html -match 'Protected Key Setup Complete|Protected Keys Prepared' -or $page.Html -match 'temporary authority retirement were verified') {
            Write-Host 'Installer reported completion. Wait for KAORI verification.'; exit 0
        }
        Start-Sleep -Seconds 2
    }
    throw 'Operation ended'
} catch {
    # Never print exceptions from a private request or its values.
    Write-Host 'Protected maintenance stopped; no automatic retry.'
    exit 1
}
