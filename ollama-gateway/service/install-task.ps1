<#
.SYNOPSIS
  Register ollama-gateway as a Scheduled Task that starts at boot (run from an elevated PowerShell).
.EXAMPLE
  .\install-task.ps1 -User "$env:COMPUTERNAME\alice"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $User,
    [string] $GatewayDir,
    [string] $Config,
    [string] $TaskName = 'ollama-gateway'
)
$ErrorActionPreference = 'Stop'

# Defaults are computed here (not in param()) because $PSScriptRoot can be empty in param defaults.
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $GatewayDir) { $GatewayDir = (Resolve-Path (Join-Path $scriptDir '..')).Path }
if (-not $Config) { $Config = Join-Path $GatewayDir 'gateway.yaml' }

$exe = Join-Path $GatewayDir '.venv\Scripts\ollama-gateway.exe'
if (-not (Test-Path $exe)) { throw "Not found: $exe (create the venv and run 'pip install -e .' first)" }
if (-not (Test-Path $Config)) { throw "Config not found: $Config (copy gateway.example.yaml to gateway.yaml)" }

$action = New-ScheduledTaskAction -Execute $exe -Argument "--config `"$Config`"" -WorkingDirectory $GatewayDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = 'PT30S'
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew

$cred = Get-Credential -UserName $User -Message 'Password for the task account'
# -Principal cannot be combined with -User/-Password (ambiguous parameter set); use -RunLevel instead.
# -User + -Password registers the task as "run whether user is logged on or not".
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -User $User -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force | Out-Null

Write-Host "Registered task '$TaskName'. Start now with: Start-ScheduledTask -TaskName $TaskName"
Write-Host 'Note: set logging.file in gateway.yaml to keep logs (Task Scheduler does not capture stdout).'
