param(
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$EngineRoot,
    [string]$AnalysisRoot,
    [string]$ExpectedAnalysisVersion
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$pythonPath = (Resolve-Path -LiteralPath $Python).Path
$enginePath = (Resolve-Path -LiteralPath $EngineRoot).Path
$analysisPath = if ($AnalysisRoot) { (Resolve-Path -LiteralPath $AnalysisRoot).Path } else { $enginePath }
foreach ($relative in @('engine/src/cerberus_engine/cases/session.py', 'engine/src/cerberus_engine/evidence/intake.py', 'database/common/migrations')) {
    if (-not (Test-Path -LiteralPath (Join-Path $enginePath $relative))) { throw "Engine checkout is missing: $relative" }
}
if (-not (Test-Path -LiteralPath (Join-Path $analysisPath 'engine/src/cerberus_engine/analysis/runner.py'))) { throw 'Analysis runner is missing.' }
& $pythonPath -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11+ is required"'
if ($LASTEXITCODE -ne 0) { throw 'Python validation failed.' }
$configuration = [ordered]@{ python = $pythonPath; engineRoot = $enginePath; analysisRoot = $analysisPath }
if ($ExpectedAnalysisVersion) { $configuration.expectedAnalysisVersion = $ExpectedAnalysisVersion }
$destination = Join-Path $repoRoot '.local/desktop-engine.json'
New-Item -ItemType Directory -Force -Path (Split-Path $destination) | Out-Null
if (Test-Path -LiteralPath $destination) { Copy-Item -LiteralPath $destination -Destination ($destination + '.' + [guid]::NewGuid().ToString('N') + '.bak') }
$configuration | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $destination -Encoding utf8
Write-Output "Saved engine configuration: $destination"
Write-Output 'HOVER, DJI PR168, Atom2 processing and FIMI prepared-input workflows are supported when their public plugins are installed. FIMI PR173 is recommended for current observation/UTC contracts. Result review supports schema 5-8. Include the PR175 Windows folder identity fix in the configured engine.'
