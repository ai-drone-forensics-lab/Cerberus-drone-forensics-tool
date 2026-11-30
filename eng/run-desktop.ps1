param(
    [switch]$Check,
    [string]$OpenAnalysis,
    [ValidateSet('dashboard', 'files', 'timeline', 'flight', 'analysis')][string]$Page = 'dashboard'
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$workspaceRoot = Split-Path $repoRoot -Parent
$localSdk = Join-Path $workspaceRoot '.local/dotnet-sdk/dotnet.exe'
$dotnetCommand = if (Test-Path $localSdk) { $localSdk } else { 'dotnet' }
$env:DOTNET_CLI_HOME = Join-Path $repoRoot '.local/dotnet-home'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'
$env:CERBERUS_REPOSITORY = $repoRoot
if (-not $env:NUGET_PACKAGES) { $env:NUGET_PACKAGES = Join-Path $repoRoot '.local/nuget-packages' }
$project = if ($Check) { 'tests/desktop/Cerberus.Desktop.Smoke/Cerberus.Desktop.Smoke.csproj' } else { 'src/Cerberus.Desktop/Cerberus.Desktop.csproj' }
$arguments = @('run', '--project', (Join-Path $repoRoot $project), '--no-launch-profile')
if ($Check -and $OpenAnalysis) { throw '-Check and -OpenAnalysis cannot be combined.' }
if ($OpenAnalysis) { $arguments += @('--', '--open-analysis', (Resolve-Path -LiteralPath $OpenAnalysis).Path, '--page', $Page) }
& $dotnetCommand @arguments
exit $LASTEXITCODE
