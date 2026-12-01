# Offline tests: real parser and orchestration, simulated host/CLI boundaries only.
$ErrorActionPreference = 'Stop'
$script:passed = 0
function Check($name, [scriptblock]$test) {
    & $test
    $script:passed++
    Write-Output "PASS $name"
}
function Equal($actual, $expected) {
    if ($actual -cne $expected) { throw "Expected [$expected], got [$actual]" }
}
function Refuses([scriptblock]$action) {
    $blocked = $false
    try { $null = & $action } catch { $blocked = $true }
    if (-not $blocked) { throw 'Expected refusal' }
}
$scriptPath = Join-Path $PSScriptRoot '../llm-server-setup/setup-windows-ollama.ps1'
Check 'host script is present' { Equal (Test-Path -LiteralPath $scriptPath) $true }
. $scriptPath
function Get-ForwardState($Json, $Port) { return (Read-ForwardConfig $Json $Port).State }
$exact = '{"TCP":{"11435":{"TCPForward":"127.0.0.1:11434"}}}'
Check 'empty Serve config leaves chosen port free' { Equal (Get-ForwardState '{}' 11435) 'Free' }
Check 'exact private raw TCP forward is recognized' { Equal (Get-ForwardState $exact 11435) 'Matching' }
foreach ($bad in @(
    '', 'garbage', '[]', '[{}]', 'true', '{"SomethingNew":{}}', '{"TCP":[]}',
    '{"TCP":{"11435":{"TCPForward":"localhost:3000"}}}',
    '{"TCP":{"11435":{"TCPForward":"localhost:11434","TerminateTLS":"example.invalid"}}}',
    '{"TCP":{"11435":{"TCPForward":"localhost:11434","ProxyProtocol":2}}}',
    '{"TCP":{"443":{"HTTPS":true}},"Web":{}}',
    '{"TCP":{"11435":{"TCPForward":"127.0.0.1:11434"}},"AllowFunnel":{"example.invalid:11435":true}}',
    '{"AllowFunnel":{"example.invalid:443":true}}', '{"Foreground":{"session":{}}}',
    '{"Services":{"svc:demo":{}}}'
)) {
    Check 'conflicting, unknown or publicly enabled state is rejected' { Refuses { Get-ForwardState $bad 11435 } }
}
Check 'nil JSON is empty; not the same as missing stdout' { Equal (Get-ForwardState 'null' 11435) 'Free' }
Check 'unrelated recognized private forward is preserved' { Equal (Get-ForwardState '{"TCP":{"12345":{"TCPForward":"127.0.0.1:5000"}}}' 11435) 'Free' }
Check 'IPv4 loopback listener required' { Refuses { Assert-LoopbackListeners @('::1') } }
Check 'any wildcard alongside loopback blocks' { Refuses { Assert-LoopbackListeners @('127.0.0.1', '::') } }
Check 'a LAN listener blocks' { Refuses { Assert-LoopbackListeners @('127.0.0.1', '192.0.2.1') } }
Check 'IPv4 and IPv6 loopback together allowed' { Assert-LoopbackListeners @('127.0.0.1', '::1') }
Check 'empty model catalog is not sufficient' { Refuses { Confirm-LocalModelCatalog (ConvertFrom-Json '{"models":[]}') } }
Check 'remote-backed and cloud model tags are insufficient' { Refuses { Confirm-LocalModelCatalog (ConvertFrom-Json '{"models":[{"name":"alias:latest","remote_model":"other"},{"name":"m:cloud"}]}') } }
Check 'at least one installed non-cloud model is sufficient' { Confirm-LocalModelCatalog (ConvertFrom-Json '{"models":[{"name":"m:local","size":4096,"details":{"format":"gguf"}}]}') }
Check 'native CLI failure does not print private stderr' {
    try { $null = Invoke-Tailscale $env:ComSpec @('/d','/c','echo PRIVATE_FIXTURE 1>&2 & exit /b 42'); throw 'Expected failure' }
    catch { if ($_.Exception.Message -notlike 'Tailscale command failed*') { throw 'Expected sanitized Tailscale failure' } }
}
# Every boundary that can touch the machine is replaced BEFORE the workflow is called.
function Get-ToolPath($Name) { return $Name }
function Get-ListenerRecords($Port) { return $script:records }
function Read-OllamaCatalog { return $script:catalog }
function Invoke-Tailscale($Path, [string[]]$Arguments) {
    $cmd = $Arguments -join ' '
    $script:calls += $cmd
    switch ($cmd) {
        'status --json --peers=false' { return '{"BackendState":"Running","TailscaleIPs":["100.64.0.10"]}' }
        'serve status --json' { return $script:config }
        'funnel status --json' { if ($script:disagree) { return '{"AllowFunnel":{"test.invalid:443":true}}' }; return $script:config }
        'serve --bg --tcp=11435 tcp://127.0.0.1:11434' { $script:writes++; if (-not $script:dropWrite) { $script:config = $exact }; return }
        'serve --tcp=11435 off' { $script:writes++; $script:config = '{}'; return }
        default { throw "Unexpected command in test: $cmd" }
    }
}
function Fixture {
    $script:calls = @(); $script:writes = 0; $script:config = '{}'; $script:disagree = $false; $script:dropWrite = $false
    $script:records = @([pscustomobject]@{LocalPort=11434; LocalAddress='127.0.0.1'; ProcessName='ollama'})
    $script:catalog = ConvertFrom-Json '{"models":[{"name":"local:latest","size":4096,"details":{"format":"gguf"}}]}'
}
Check 'default and selected-port previews never write' {
    Fixture; Invoke-HostSetup; Invoke-HostSetup -Check -ExternalPort 11435; Equal $script:writes 0
}
Check 'Apply requires an explicitly selected port' { Fixture; Refuses { Invoke-HostSetup -Apply }; Equal $script:calls.Count 0 }
Check 'Check and Apply cannot be combined' { Fixture; Refuses { Invoke-HostSetup -Check -Apply -ExternalPort 11435 }; Equal $script:writes 0 }
Check 'missing or conflicting port on rollback is refused' { Fixture; Refuses { Invoke-HostSetup -Remove }; $script:config='{"TCP":{"11435":{"TCPForward":"127.0.0.1:5000"}}}'; Refuses { Invoke-HostSetup -Remove -Apply -ExternalPort 11435 }; Equal $script:writes 0 }
Check 'different Serve and Funnel statuses block publication' { Fixture; $script:disagree=$true; Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 0 }
Check 'unknown OS listener blocks new external port' {
    Fixture; $script:records += [pscustomobject]@{LocalPort=11435; LocalAddress='0.0.0.0'; ProcessName='other'}
    Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 0
}
Check 'unrelated process responding like Ollama cannot be shared' {
    Fixture; $script:records[0].ProcessName = 'other'; Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 0
}
Check 'tailnet daemon on own IP can coexist with loopback Ollama on 11434' {
    Fixture; $script:config='{"TCP":{"11434":{"TCPForward":"localhost:11434"}}}'
    $script:records += [pscustomobject]@{LocalPort=11434; LocalAddress='100.64.0.10'; ProcessName='tailscaled'}
    Invoke-HostSetup -Apply -ExternalPort 11434; Equal $script:writes 0
}
Check 'wildcard daemon listener is not accepted' {
    Fixture; $script:records += [pscustomobject]@{LocalPort=11434; LocalAddress='0.0.0.0'; ProcessName='tailscaled'}
    Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 0
}
Check 'missing models block Apply' { Fixture; $script:catalog=ConvertFrom-Json '{"models":[]}'; Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 0 }
Check 'Apply issues one scoped forward and retry is idempotent' {
    Fixture; Invoke-HostSetup -Apply -ExternalPort 11435; Invoke-HostSetup -Apply -ExternalPort 11435; Equal $script:writes 1
}
Check 'post-write readback must confirm target' { Fixture; $script:dropWrite=$true; Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 1 }
Check 'post-write readback checks unrelated forwards too' {
    Fixture; $script:config='{"TCP":{"18000":{"TCPForward":"127.0.0.1:8080"}}}'
    # The fixture write above intentionally drops the other route. The operation must not report success.
    Refuses { Invoke-HostSetup -Apply -ExternalPort 11435 }; Equal $script:writes 1
}
Check 'rollback preview and scoped off work even if Ollama is down' {
    Fixture; $script:config=$exact; $script:records=@(); $script:catalog=$null
    Invoke-HostSetup -Remove -ExternalPort 11435; Equal $script:writes 0
    Invoke-HostSetup -Apply -Remove -ExternalPort 11435; Invoke-HostSetup -Apply -Remove -ExternalPort 11435; Equal $script:writes 1
}
Write-Output "$script:passed checks passed"
