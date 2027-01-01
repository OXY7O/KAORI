# Fixed read-only VMware Workstation topology observer. Input is an exact
# authenticated installer-selected three-asset cohort, never browser input.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Digest([string]$Value) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value))).Replace('-', '').ToLowerInvariant()
    } finally { $sha.Dispose() }
}
function Require($Condition) {
    if (-not $Condition) { throw 'Independent VMware topology capture refused' }
}
$stage='stock-native-modules'
try {
    $system = [Environment]::GetFolderPath('System')
    $moduleRoot = Join-Path $system 'WindowsPowerShell\v1.0\Modules'
    foreach ($module in @('Microsoft.PowerShell.Utility','Microsoft.PowerShell.Management','NetAdapter','NetTCPIP')) {
        Import-Module (Join-Path $moduleRoot $module) -ErrorAction Stop
    }
    $stage='input'
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    Require (@($request.assets).Count -eq 3)
    $assets = @{}
    foreach ($row in $request.assets) {
        Require ($row.asset_id -match '^[a-f0-9-]{36}$' -and $row.nic_sha256 -match '^[a-f0-9]{64}$')
        Require (-not $assets.ContainsKey($row.nic_sha256))
        $assets.Add($row.nic_sha256, $row)
    }
    $stage='vmware-runtime'
    $vmrun = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'VMware\VMware Workstation\vmrun.exe'
    Require (Test-Path -LiteralPath $vmrun -PathType Leaf)
    $vmrunHash = (Get-FileHash -LiteralPath $vmrun -Algorithm SHA256).Hash.ToLowerInvariant()
    $paths = @(& $vmrun list)
    Require ($LASTEXITCODE -eq 0 -and $paths.Count -le 129)
    $stage='native-nic-cohort'
    $matched = @{}
    foreach ($vmx in $paths) {
        if ($vmx -notmatch '\.vmx$') { continue }
        Require (Test-Path -LiteralPath $vmx -PathType Leaf)
        $lines = @(Select-String -LiteralPath $vmx -Pattern '^(ethernet\d+)\.(generatedAddress|address)\s*=\s*"([0-9a-fA-F:]{17})"')
        foreach ($line in $lines) {
            $m = $line.Matches[0]
            $ref = Digest $m.Groups[3].Value.ToLowerInvariant()
            if (-not $assets.ContainsKey($ref)) { continue }
            $row = $assets[$ref]
            Require (-not $matched.ContainsKey($row.asset_id))
            $prefix = $m.Groups[1].Value
            $nic = @{}
            foreach ($v in @(Select-String -LiteralPath $vmx -Pattern "^$prefix\.(present|connectionType|vnet)\s*=\s*""([^""]+)""")) {
                $field = $v.Matches[0].Groups[1].Value
                Require (-not $nic.ContainsKey($field))
                $nic.Add($field, $v.Matches[0].Groups[2].Value.ToLowerInvariant())
            }
            # Other VMware networking modes require a separately qualified adapter.
            Require ($nic.present -eq 'true' -and $nic.connectionType -eq 'nat' -and (-not $nic.vnet -or $nic.vnet -eq 'vmnet8'))
            $enabled = @(Select-String -LiteralPath $vmx -Pattern '^ethernet\d+\.present\s*=\s*"TRUE"')
            Require ($enabled.Count -eq 1)
            $matched.Add($row.asset_id, [ordered]@{asset_id=$row.asset_id;nic_sha256=$ref;mode='nat';network='VMnet8'})
        }
    }
    Require ($matched.Count -eq 3)
    $stage='vmnet8-adapter'
    $adapter = @(Get-NetAdapter | Where-Object {$_.InterfaceDescription -eq 'VMware Virtual Ethernet Adapter for VMnet8'})
    Require ($adapter.Count -eq 1 -and $adapter[0].Status -eq 'Up')
    $address = @(Get-NetIPAddress -InterfaceIndex $adapter[0].ifIndex -AddressFamily IPv4 | Where-Object {$_.AddressState -eq 'Preferred'})
    Require ($address.Count -eq 1)
    $stage='nat-service'
    $services = @(Get-Service -Name 'VMware NAT Service' -ErrorAction Stop)
    Require ($services.Count -eq 1 -and $services[0].Status -eq 'Running')
    $stage='native-adapter-binding'
    $bindings = @(Get-NetAdapterBinding -Name $adapter[0].Name | Sort-Object ComponentID | ForEach-Object {[ordered]@{component=$_.ComponentID;enabled=[bool]$_.Enabled}})
    Require ($bindings.Count -gt 0 -and $bindings.Count -le 128)
    $stage='native-host-identity'
    $hostGuid = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Cryptography' -Name MachineGuid).MachineGuid
    Require ($hostGuid -match '^[a-fA-F0-9-]{36}$')
    # Native topology identity only. WinNAT/VMware peer forwarding and all
    # enforcement layers are NOT proven by adapter, service or VMX metadata.
    [ordered]@{
        schema='kaori.native-vmware-network-observation.v1'
        host_ref=(Digest ('kaori-windows-native-host-v1:'+$hostGuid.ToLowerInvariant()))
        vmrun_sha256=$vmrunHash
        network='VMnet8'
        adapter_ref=(Digest $adapter[0].InterfaceGuid.ToString().ToLowerInvariant())
        ipv4=$address[0].IPAddress
        prefix=[int]$address[0].PrefixLength
        nat_service='running'
        bindings=$bindings
        assets=@($matched.Values | Sort-Object asset_id)
        forwarding='unknown'
        complete_enforcement=$false
    } | ConvertTo-Json -Compress -Depth 8
} catch {
    [Console]::Error.WriteLine('Independent VMware topology capture refused: '+$stage)
    exit 1
}
