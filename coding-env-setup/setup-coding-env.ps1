# Run from the intended project, or pass --project PATH. Requires Python 3.8+.
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'project_rules.py'
$forward = @($args)
if ($args.Count -gt 0 -and $args[0] -ceq '--hermes-worker') {
    $script = Join-Path $PSScriptRoot 'hermes-setup/configure_worker.py'
    $forward = @($args | Select-Object -Skip 1)
} else {
    Write-Output 'Project rules only. Use --hermes-worker for the separate interactive worker setup.'
}
if (Get-Command py -ErrorAction SilentlyContinue) { & py -3 $script @forward }
else { & python $script @forward }
exit $LASTEXITCODE
