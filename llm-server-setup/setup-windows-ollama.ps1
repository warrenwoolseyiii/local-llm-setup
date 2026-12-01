#requires -Version 5.1
<#
.SYNOPSIS
Check a Windows Ollama host. With -Apply and an explicit port, set one private TCP forward.
.EXAMPLE
.\setup-windows-ollama.ps1 -Check -ExternalPort 11435
.EXAMPLE
.\setup-windows-ollama.ps1 -Apply -ExternalPort 11435
.EXAMPLE
.\setup-windows-ollama.ps1 -Remove -ExternalPort 11435
#>
[CmdletBinding()]
param([switch]$Check, [switch]$Apply, [ValidateRange(1,65535)][int]$ExternalPort = 11434, [switch]$Remove)

# Classify only the background, plain TCP configurations this tool understands.
function Read-ForwardConfig([string]$Json, [int]$Port) {
    # The CLI serializes a nil ServeConfig as the JSON literal null.
    $snapshot = [pscustomobject]@{Json=$Json; State='Free'; OtherRoutes=''}
    if ($Json.Trim() -ceq 'null') { return $snapshot }
    if (-not $Json.TrimStart().StartsWith('{')) { throw 'Expected a Serve configuration object.' }
    try { $cfg = ConvertFrom-Json -InputObject $Json -ErrorAction Stop }
    catch { throw 'Unreadable Serve configuration.' }
    $other = @()
    foreach ($section in $cfg.PSObject.Properties) {
        if ($section.Name -cne 'TCP' -or $section.Value -isnot [pscustomobject]) {
            throw 'Unexpected Serve/Funnel section: review configuration privately; no automatic changes.'
        }
        foreach ($entry in $section.Value.PSObject.Properties) {
            $handler = $entry.Value
            if ($entry.Name -cnotmatch '^[1-9][0-9]{0,4}$' -or [int]$entry.Name -gt 65535 -or
                $handler -isnot [pscustomobject] -or @($handler.PSObject.Properties).Count -ne 1 -or
                $handler.PSObject.Properties.Name -cne 'TCPForward' -or $handler.TCPForward -isnot [string] -or
                $handler.TCPForward -cnotmatch '^(127\.0\.0\.1|localhost):([1-9][0-9]{0,4})$' -or [int]$Matches[2] -gt 65535) {
                throw 'Unrecognized TCP handler. Automatic changes are disabled.'
            }
            if ([int]$entry.Name -eq $Port) {
                if ([int]$Matches[2] -ne 11434) { throw 'Selected port already forwards another service. Choose another port.' }
                $snapshot.State = 'Matching'
            } else { $other += "$($entry.Name)=$($handler.TCPForward)" }
        }
    }
    $snapshot.OtherRoutes = ($other | Sort-Object) -join ','
    return $snapshot
}

function Assert-LoopbackListeners([string[]]$Addresses) {
    if ($Addresses -notcontains '127.0.0.1') { throw 'No Ollama listener on 127.0.0.1:11434. Start Ollama as the model owner.' }
    foreach ($address in $Addresses) {
        if (-not [Net.IPAddress]::IsLoopback([Net.IPAddress]::Parse($address))) {
            throw 'Ollama has a non-loopback listener. Review OLLAMA_HOST and restart it before sharing.'
        }
    }
}

function Confirm-LocalModelCatalog($Catalog) {
    foreach ($model in $Catalog.models) {
        if ($model.name -is [string] -and $model.name -and $model.name -notmatch '(:|-)cloud($|:)' -and
            -not $model.remote_model -and -not $model.remote_host -and $model.size -gt 0 -and $model.details.format) { return }
    }
    throw 'No installed local model with weight metadata in /api/tags. Choose a local model and pull it on the host.'
}

function Get-ToolPath([string]$Name) {
    $tool = Get-Command "$Name.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $tool) { throw "Missing $Name.exe on PATH. Use the official Windows installer in windows-ollama-setup.md, then open a new PowerShell." }
    return $tool.Source
}

function Invoke-Tailscale([string]$Path, [string[]]$Arguments) {
    # CLI output can contain private DNS names and IP addresses; never echo it.
    $failure = 'Tailscale command failed. Inspect status privately before retrying; check sign-in, CLI version and permissions.'
    try { $lines = & $Path @Arguments 2>$null } catch { throw $failure }
    if ($LASTEXITCODE -ne 0) { throw $failure }
    return ($lines -join "`n").Trim()
}

function Get-ConfigSnapshot($Cli, $Port) {
    $serve = Invoke-Tailscale $Cli @('serve','status','--json')
    $funnel = Invoke-Tailscale $Cli @('funnel','status','--json')
    if ($serve -cne $funnel) { throw 'Serve/Funnel snapshots differ. Stop and inspect both privately.' }
    return (Read-ForwardConfig $serve $Port)
}

function Get-ListenerRecords($Port) {
    try {
        foreach ($row in Get-NetTCPConnection -State Listen -ErrorAction Stop) {
            if ($row.LocalPort -notin @(11434,$Port)) { continue }
            $process = Get-Process -Id $row.OwningProcess -ErrorAction Stop
            [pscustomobject]@{LocalPort=$row.LocalPort; LocalAddress=$row.LocalAddress; ProcessName=$process.ProcessName}
        }
    } catch { throw 'Cannot inspect listener addresses/owners. Retry in Windows PowerShell with sufficient permissions.' }
}

function Read-OllamaCatalog {
    # Loopback only, no ambient proxy, no redirect, no model load or download.
    $req = [Net.HttpWebRequest]::Create('http://127.0.0.1:11434/api/tags')
    $req.Proxy = $null; $req.AllowAutoRedirect = $false; $req.Timeout = 5000; $req.ReadWriteTimeout = 5000
    $response = $null; $reader = $null
    try {
        $response = $req.GetResponse()
        if ([int]$response.StatusCode -ne 200) { throw 'Unexpected HTTP status.' }
        $reader = [IO.StreamReader]::new($response.GetResponseStream())
        return (ConvertFrom-Json -InputObject ($reader.ReadToEnd()) -ErrorAction Stop)
    } catch { throw 'Cannot read local Ollama /api/tags. Start Ollama and check http://127.0.0.1:11434/api/tags.' }
    finally { if ($reader) { $reader.Dispose() }; if ($response) { $response.Dispose() } }
}

function Invoke-HostSetup {
    param([switch]$Check, [switch]$Apply, [ValidateRange(1,65535)][int]$ExternalPort=11434, [switch]$Remove)
    $ErrorActionPreference = 'Stop'
    if ($Apply -and $Check) { throw 'Select -Check or -Apply, not both.' }
    if (($Apply -or $Remove) -and -not $PSBoundParameters.ContainsKey('ExternalPort')) { throw 'Specify -ExternalPort explicitly.' }
    if (-not $Apply) { Write-Output "CHECK ONLY: tailnet TCP $ExternalPort -> 127.0.0.1:11434. No changes." }
    $cli = Get-ToolPath 'tailscale'
    $status = Invoke-Tailscale $cli @('status','--json','--peers=false')
    try { $node = ConvertFrom-Json -InputObject $status -ErrorAction Stop } catch { throw 'Unreadable Tailscale status.' }
    if ($node.BackendState -cne 'Running' -or -not $node.TailscaleIPs) { throw 'Tailscale is not connected. Sign in on the host, then retry.' }
    $snapshot = Get-ConfigSnapshot $cli $ExternalPort
    if (-not $Remove) {
        $null = Get-ToolPath 'ollama'
        $addresses = foreach ($row in Get-ListenerRecords $ExternalPort) {
            # On Windows Serve itself can own sockets on this node's exact tailnet addresses.
            if ($row.ProcessName -eq 'tailscaled' -and $row.LocalAddress -in $node.TailscaleIPs -and
                ($row.LocalPort -ne $ExternalPort -or $snapshot.State -eq 'Matching')) { continue }
            if ($row.LocalPort -ne 11434 -or $row.ProcessName -ne 'ollama') { throw 'Unexpected listener on the local or selected external port. Inspect its owner; do not stop it blindly.' }
            $row.LocalAddress
        }
        Assert-LoopbackListeners $addresses
        Confirm-LocalModelCatalog (Read-OllamaCatalog)
        Write-Output 'Ready: Ollama listening on loopback; local model found; Tailscale connected.'
    }
    $wanted = if ($Remove) { 'Free' } else { 'Matching' }
    if ($snapshot.State -eq $wanted) { Write-Output "TCP ${ExternalPort}: already $wanted. No change."; return }
    $action = if ($Remove) { 'remove matching forward' } else { 'add private forward' }
    if (-not $Apply) { Write-Output "Would $action on TCP $ExternalPort. Review tailnet grants and port ownership before -Apply."; return }
    # Re-check immediately before the scoped CLI change. Operators must serialize other Serve/Funnel edits.
    if ((Get-ConfigSnapshot $cli $ExternalPort).Json -cne $snapshot.Json) { throw 'Configuration changed during checks. No change requested.' }
    if ($Remove) { $null = Invoke-Tailscale $cli @('serve',"--tcp=$ExternalPort",'off') }
    else { $null = Invoke-Tailscale $cli @('serve','--bg',"--tcp=$ExternalPort",'tcp://127.0.0.1:11434') }
    $after = Get-ConfigSnapshot $cli $ExternalPort
    if ($after.State -ne $wanted -or $after.OtherRoutes -cne $snapshot.OtherRoutes) {
        throw 'Write not verified or unrelated forwards changed. Inspect Serve and Funnel privately; do not reset or retry blindly.'
    }
    Write-Output "Verified TCP ${ExternalPort}: $wanted."
}

if ($MyInvocation.InvocationName -ne '.') { Invoke-HostSetup @PSBoundParameters }
