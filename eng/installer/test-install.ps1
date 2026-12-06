param([Parameter(Mandatory)][string]$Installer)
$ErrorActionPreference = 'Stop'
if (Test-Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{3B6B49F8-A312-4D32-A1E7-E071F351C935}_is1') {
    throw 'DAFT is already installed for this user. Run package tests in an isolated Windows account or VM.'
}
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('DAFT 설치 검증 ' + [guid]::NewGuid().ToString('N'))
$app = Join-Path $testRoot 'app'
New-Item -ItemType Directory -Force $testRoot | Out-Null
$process = Start-Process -FilePath $Installer -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS', "/DIR=`"$app`"", "/LOG=`"$testRoot/setup.log`"") -WindowStyle Hidden -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "Setup failed: $($process.ExitCode); log: $testRoot/setup.log" }
$oldPath = $env:PATH
$oldRepository = $env:CERBERUS_REPOSITORY
$oldConfig = $env:CERBERUS_ENGINE_CONFIG
try {
    $env:PATH = "$env:SystemRoot/system32;$env:SystemRoot"
    $env:CERBERUS_REPOSITORY = $null
    $env:CERBERUS_ENGINE_CONFIG = $null
    Push-Location $testRoot
    try {
        & (Join-Path $app 'runtime/python/python.exe') (Join-Path $app 'eng/verify-runtime.py')
        if ($LASTEXITCODE -ne 0) { throw 'Installed engine validation failed.' }
        $runtime = Get-Content (Join-Path $app 'Cerberus.Desktop.runtimeconfig.json') -Raw | ConvertFrom-Json
        if (-not $runtime.runtimeOptions.includedFrameworks) { throw '.NET runtime was not bundled.' }
        $report = Join-Path $testRoot 'installation-check.json'
        $check = Start-Process -FilePath (Join-Path $app 'Cerberus.Desktop.exe') -ArgumentList @('--verify-installation', "`"$report`"") -WindowStyle Hidden -Wait -PassThru
        if ($check.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $report)) { throw "Application dependency check failed. Report: $report" }
        if ((Get-Content -LiteralPath $report -Raw | ConvertFrom-Json).status -ne 'ok') { throw 'Application dependency check did not pass.' }
        $desktop = Start-Process -FilePath (Join-Path $app 'Cerberus.Desktop.exe') -WindowStyle Hidden -PassThru
        try {
            Start-Sleep -Seconds 8
            if ($desktop.HasExited) { throw "Installed desktop exited unexpectedly: $($desktop.ExitCode)" }
        } finally { if (-not $desktop.HasExited) { Stop-Process -Id $desktop.Id } }
    } finally { Pop-Location }
} finally {
    $env:PATH = $oldPath
    $env:CERBERUS_REPOSITORY = $oldRepository
    $env:CERBERUS_ENGINE_CONFIG = $oldConfig
    $uninstaller = Join-Path $app 'unins000.exe'
    if (Test-Path -LiteralPath $uninstaller) {
        $process = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') -WindowStyle Hidden -Wait -PassThru
        if ($process.ExitCode -ne 0) { throw "Uninstall failed: $($process.ExitCode)" }
    }
}
if (Test-Path -LiteralPath (Join-Path $app 'Cerberus.Desktop.exe')) { throw 'Uninstall left the application executable behind.' }
Write-Output "Installation, runtime, launch and uninstall checks passed. Logs: $testRoot"
