# Run from the intended project, or pass --project PATH. Requires Python 3.8+.
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'project_rules.py'
$forward = @($args)
Write-Output 'Project rules only.'
if (Get-Command py -ErrorAction SilentlyContinue) { & py -3 $script @forward }
else { & python $script @forward }
exit $LASTEXITCODE
