<#
.SYNOPSIS
  Remove the ollama-gateway NSSM service and/or Scheduled Task (run from an elevated PowerShell).
#>
[CmdletBinding()]
param([string] $Name = 'ollama-gateway')
$ErrorActionPreference = 'Continue'

if (Get-Command nssm -ErrorAction SilentlyContinue) {
    if (Get-Service $Name -ErrorAction SilentlyContinue) {
        nssm stop $Name | Out-Null
        nssm remove $Name confirm
    }
}
if (Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $Name -Confirm:$false
}
Write-Host "Removed '$Name' service/task if present. Config and venv were left in place."
