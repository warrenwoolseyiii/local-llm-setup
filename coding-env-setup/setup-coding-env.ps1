# Run from the intended project, or pass --project PATH. Requires Python 3.8+.
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'project_rules.py'
Write-Output 'Developer machine: project rules only. For an Ollama host, follow llm-server-setup/windows-ollama-setup.md and use setup-windows-ollama.ps1.'
if (Get-Command py -ErrorAction SilentlyContinue) { & py -3 $script @args }
else { & python $script @args }
exit $LASTEXITCODE
