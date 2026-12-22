<#
.SYNOPSIS
  Install ollama-gateway as a Windows service via NSSM (run from an elevated PowerShell).
.EXAMPLE
  .\install-nssm.ps1 -ServiceUser "$env:COMPUTERNAME\alice"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ServiceUser,
    [string] $GatewayDir,
    [string] $Config,
    [string] $ServiceName = 'ollama-gateway'
)
$ErrorActionPreference = 'Stop'

# Defaults are computed here (not in param()) because $PSScriptRoot can be empty in param defaults.
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $GatewayDir) { $GatewayDir = (Resolve-Path (Join-Path $scriptDir '..')).Path }
if (-not $Config) { $Config = Join-Path $GatewayDir 'gateway.yaml' }

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrator')) {
    throw 'Run this script from an elevated (Administrator) PowerShell.'
}
$nssm = (Get-Command nssm -ErrorAction SilentlyContinue).Source
if (-not $nssm) { throw 'nssm not found on PATH. Install with: winget install NSSM.NSSM' }
$exe = Join-Path $GatewayDir '.venv\Scripts\ollama-gateway.exe'
if (-not (Test-Path $exe)) { throw "Not found: $exe (create the venv and run 'pip install -e .' first)" }
if (-not (Test-Path $Config)) { throw "Config not found: $Config (copy gateway.example.yaml to gateway.yaml)" }

$logs = Join-Path $GatewayDir 'logs'
New-Item -ItemType Directory -Force $logs | Out-Null

$cred = Get-Credential -UserName $ServiceUser -Message 'Password for the service account'
$plain = $cred.GetNetworkCredential().Password

& $nssm install $ServiceName $exe '--config' $Config
& $nssm set $ServiceName AppDirectory $GatewayDir
& $nssm set $ServiceName DisplayName 'Ollama Gateway'
& $nssm set $ServiceName Description 'Fail-fast gateway in front of Ollama'
& $nssm set $ServiceName Start SERVICE_DELAYED_AUTO_START
& $nssm set $ServiceName ObjectName $ServiceUser $plain
& $nssm set $ServiceName AppExit Default Restart
& $nssm set $ServiceName AppRestartDelay 5000
& $nssm set $ServiceName AppStdout (Join-Path $logs 'gateway.out.log')
& $nssm set $ServiceName AppStderr (Join-Path $logs 'gateway.err.log')
& $nssm set $ServiceName AppRotateFiles 1
& $nssm set $ServiceName AppRotateOnline 1
& $nssm set $ServiceName AppRotateBytes 10485760

Write-Host "Installed service '$ServiceName'. Start it with: nssm start $ServiceName"
