# setup-git-hooks.ps1: configure git filters and hooks for gateway IP protection
# Usage: .\scripts\setup-git-hooks.ps1 [-IP <ip>]

param(
    [string]$IP
)

$ErrorActionPreference = "Stop"

$topLevel = git rev-parse --show-toplevel
Set-Location $topLevel

$ipFile = ".gateway-ip.local"

# Determine the IP
if (-not $IP) {
    if (Test-Path $ipFile) {
        $content = Get-Content $ipFile -Raw
        $IP = $content.Trim()
    } elseif (-not [Console]::IsInputRedirected) {
        $IP = Read-Host "Enter gateway IP"
    }
}

if (-not $IP) {
    Write-Error "No IP provided and no existing $ipFile."
    exit 1
}

# Write .gateway-ip.local
[System.IO.File]::WriteAllText((Join-Path $topLevel $ipFile), "$IP`n")

# Configure git filter
git config filter.gatewayip.clean "sh scripts/git-filters/gateway-ip-clean"
git config filter.gatewayip.smudge "sh scripts/git-filters/gateway-ip-smudge"
git config filter.gatewayip.required true

# Configure hooks path
git config core.hooksPath .githooks

Write-Host "Gateway IP filter configured."
Write-Host "  filter.gatewayip.clean: sh scripts/git-filters/gateway-ip-clean"
Write-Host "  filter.gatewayip.smudge: sh scripts/git-filters/gateway-ip-smudge"
Write-Host "  core.hooksPath: .githooks"
