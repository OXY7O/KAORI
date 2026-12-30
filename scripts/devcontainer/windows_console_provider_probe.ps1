# One-shot local Windows provider account probe. No guest operation,
# no account password, no trust activation, no persistent service or VM ACL change.
param(
    [Parameter(Mandatory=$true)][string]$CandidateExe,
    [Parameter(Mandatory=$true)][string]$CandidateSha256,
    [Parameter(Mandatory=$true)][string]$CandidateAssets,
    [Parameter(Mandatory=$true)][string]$CandidateAssetsSha256,
    [Parameter(Mandatory=$true)][string]$ExpectedInventoryRef,
    [Parameter(Mandatory=$true)][string]$RunId,
    [Parameter(Mandatory=$true)][string]$ReaderSid
)
$ErrorActionPreference = 'Stop'
$Name = 'KAORIConsoleProviderProbe'
if ($CandidateSha256 -notmatch '^[a-f0-9]{64}$' -or $CandidateAssetsSha256 -notmatch '^[a-f0-9]{64}$' -or $ExpectedInventoryRef -notmatch '^[a-f0-9]{64}$' -or
    $RunId -notmatch '^[a-f0-9]{32}$' -or $ReaderSid -notmatch '^S-1-5-21(-[0-9]+){4}$') { throw 'Invalid probe inputs.' }
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Elevation required.' }
$reader = [Security.Principal.SecurityIdentifier]::new($ReaderSid)
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$base = Get-Item -LiteralPath $env:ProgramData -Force
if (($base.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'ProgramData identity unavailable.' }
$root = Join-Path $base.FullName ('KAORIConsoleProviderProbe-'+$RunId)
if (Test-Path -LiteralPath $root) { throw 'Probe root already exists.' }
if (Get-Service -Name $Name -ErrorAction SilentlyContinue) { throw 'Probe service already exists.' }
$source = Get-Item -LiteralPath $CandidateExe
if ($source.PSIsContainer -or (($source.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or
    $source.Name -ne 'probe.exe' -or $source.Length -gt 1048576 -or
    (Get-FileHash -LiteralPath $source.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $CandidateSha256) {
    throw 'Probe package not qualified.'
}
$assetSource=Get-Item -LiteralPath $CandidateAssets
if ($assetSource.PSIsContainer -or (($assetSource.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or
    $assetSource.Name -ne 'assets.txt' -or $assetSource.Length -gt 8192 -or
    (Get-FileHash -LiteralPath $assetSource.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $CandidateAssetsSha256) {
    throw 'Probe asset manifest not qualified.'
}
# Create protected directory with explicit inherited ACL at creation time.
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$inherit=[Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
$prop=[Security.AccessControl.PropagationFlags]::None
foreach($sid in @($system,$admins)) {
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl',$inherit,$prop,'Allow'))
}
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($reader,'ReadAndExecute',$inherit,$prop,'Allow'))
[IO.Directory]::CreateDirectory($root,$acl) | Out-Null
$resolved = (Get-Item -LiteralPath $root).FullName
if ($resolved -ne $root -or ((Get-Item -LiteralPath $root).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Probe directory unavailable.' }
$exe=Join-Path $root 'probe.exe'
$assets=Join-Path $root 'assets.txt'
$outDir=Join-Path $root 'output'
$report=Join-Path $root 'bootstrap-result.txt'
$created=$false
$stage='PACKAGE'
$result='HELD'
$cleanup='NOT_STARTED'
$observations=@()
try {
    Copy-Item -LiteralPath $source.FullName -Destination $exe
    if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant() -ne $CandidateSha256) { throw 'Probe copied hash mismatch.' }
    Copy-Item -LiteralPath $assetSource.FullName -Destination $assets
    if ((Get-FileHash -LiteralPath $assets -Algorithm SHA256).Hash.ToLowerInvariant() -ne $CandidateAssetsSha256) { throw 'Probe asset manifest copied hash mismatch.' }
    $stage='SERVICE_CREATE'
    # Exact temporary service identity, demand start only. No password.
    & sc.exe create $Name binPath= $exe start= demand obj= "NT SERVICE\$Name" displayname= "KAORI Console Provider Qualification" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Probe service creation refused.' }
    $created=$true
    $serviceSid=([Security.Principal.NTAccount]::new('NT SERVICE',$Name)).Translate([Security.Principal.SecurityIdentifier])
    $stage='SERVICE_ACL'
    $serviceAcl=Get-Acl -LiteralPath $root
    $serviceAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($serviceSid,'ReadAndExecute',$inherit,$prop,'Allow'))
    Set-Acl -LiteralPath $root -AclObject $serviceAcl
    [IO.Directory]::CreateDirectory($outDir) | Out-Null
    $outAcl=Get-Acl -LiteralPath $outDir
    $outAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($serviceSid,'Modify',$inherit,$prop,'Allow'))
    Set-Acl -LiteralPath $outDir -AclObject $outAcl
    $stage='SERVICE_START'
    & sc.exe start $Name | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Probe service start refused.' }
    $stage='SERVICE_READBACK'
    $resultFile=Join-Path $outDir 'result.txt'
    $deadline=[DateTime]::UtcNow.AddSeconds(55)
    while ([DateTime]::UtcNow -lt $deadline) {
        $svc=Get-Service -Name $Name
        if ($svc.Status -eq 'Stopped') { break }
        Start-Sleep -Milliseconds 250
    }
    if ((Get-Service -Name $Name).Status -ne 'Stopped' -or -not (Test-Path -LiteralPath $resultFile)) { throw 'Probe did not finish.' }
    $stage='RESULT_FILE'
    $file=Get-Item -LiteralPath $resultFile
    if ($file.Length -gt 4096 -or (($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) { throw 'Probe result not qualified.' }
    $stage='RESULT_PARSE'
    $lines=@(Get-Content -LiteralPath $resultFile)
    $allowed=@('SCHEMA','MODE','SERVICE_IDENTITY_MATCH','ADMINISTRATOR','SDK_EXPORTS','INVENTORY_STATUS','RUNNING_VM_COUNT','READABLE_VMX_COUNT','INVENTORY_REF','GUEST_ACCESS','DIRECT_ASSET_READABLE','DIRECT_ASSET_OPEN','DIRECT_ASSET_READY')
    $values=@{}
    foreach($line in $lines) {
        if ($line -notmatch '^([A-Z_]+)=([0-9A-Za-z_/-]+)$' -or $allowed -notcontains $Matches[1] -or $values.ContainsKey($Matches[1])) { throw 'Probe result malformed.' }
        $values[$Matches[1]]=$Matches[2]
    }
    if($values.Count -ne $allowed.Count) { throw 'Probe result incomplete.' }
    if($values.DIRECT_ASSET_OPEN -notmatch '^[0-3]/3$' -or $values.DIRECT_ASSET_READY -notmatch '^[0-3]/3$' -or $values.DIRECT_ASSET_READABLE -notmatch '^[0-3]/3$'){throw 'Probe direct count malformed.'}
    $stage='RESULT_VERIFY'
    # Report only strictly validated bounded fields, not raw service output.
    $observations=@(
        'SERVICE_IDENTITY_MATCH='+($values.SERVICE_IDENTITY_MATCH -eq 'TRUE').ToString().ToUpperInvariant()
        'NON_ADMINISTRATOR='+($values.ADMINISTRATOR -eq 'FALSE').ToString().ToUpperInvariant()
        'SDK_EXPORTS_PASS='+($values.SDK_EXPORTS -eq '12/12').ToString().ToUpperInvariant()
        'RUNNING_COUNT_MATCH='+($values.RUNNING_VM_COUNT -eq '3').ToString().ToUpperInvariant()
        'READABLE_COUNT_MATCH='+($values.READABLE_VMX_COUNT -eq '3').ToString().ToUpperInvariant()
        'INVENTORY_REF_MATCH='+($values.INVENTORY_REF -eq $ExpectedInventoryRef).ToString().ToUpperInvariant()
        'DIRECT_ASSET_READABLE='+$values.DIRECT_ASSET_READABLE
        'DIRECT_ASSET_OPEN='+$values.DIRECT_ASSET_OPEN
        'DIRECT_ASSET_READY='+$values.DIRECT_ASSET_READY
        'GUEST_ACCESS=NONE'
    )
    if($values.SCHEMA -eq 'KAORI_CONSOLE_PROVIDER_PROBE_V1' -and $values.MODE -eq 'SERVICE' -and
       $values.SERVICE_IDENTITY_MATCH -eq 'TRUE' -and $values.ADMINISTRATOR -eq 'FALSE' -and
       $values.SDK_EXPORTS -eq '12/12' -and $values.DIRECT_ASSET_READABLE -eq '3/3' -and
       $values.DIRECT_ASSET_OPEN -eq '3/3' -and $values.DIRECT_ASSET_READY -eq '3/3' -and $values.GUEST_ACCESS -eq 'NONE') {
        $result='PASS'
    }
} catch {
    # Never print raw service errors, paths, or native material.
} finally {
    if ($created) {
        try {
            $svc=Get-Service -Name $Name -ErrorAction Stop
            if($svc.Status -ne 'Stopped') { Stop-Service -Name $Name -ErrorAction Stop; $svc.WaitForStatus('Stopped',[TimeSpan]::FromSeconds(10)) }
            & sc.exe delete $Name | Out-Null
            if($LASTEXITCODE -ne 0){throw 'Probe cleanup refused.'}
            $until=[DateTime]::UtcNow.AddSeconds(10)
            while ((Get-Service -Name $Name -ErrorAction SilentlyContinue) -and [DateTime]::UtcNow -lt $until) { Start-Sleep -Milliseconds 250 }
            if(Get-Service -Name $Name -ErrorAction SilentlyContinue){throw 'Probe service retained.'}
            $cleanup='PASS'
        } catch { $cleanup='HELD'; $result='HELD' }
    } else { $cleanup='NO_SERVICE_CREATED' }
    if ($cleanup -eq 'PASS' -or $cleanup -eq 'NO_SERVICE_CREATED') {
        # Delete only the named files under our verified protected root.
        if(Test-Path -LiteralPath $exe){Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue}
        if(Test-Path -LiteralPath $assets){Remove-Item -LiteralPath $assets -Force -ErrorAction SilentlyContinue}
        $resultFile=Join-Path $outDir 'result.txt'
        if(Test-Path -LiteralPath $resultFile){Remove-Item -LiteralPath $resultFile -Force -ErrorAction SilentlyContinue}
        if(Test-Path -LiteralPath $outDir){Remove-Item -LiteralPath $outDir -ErrorAction SilentlyContinue}
    }
    # A protected report, no password or guest material. Current owner has read-only access.
    @(('BOOTSTRAP_PROBE='+$result),('PROBE_STAGE='+$stage),('SERVICE_CLEANUP='+$cleanup))+$observations |
        Set-Content -LiteralPath $report -Encoding UTF8
}
