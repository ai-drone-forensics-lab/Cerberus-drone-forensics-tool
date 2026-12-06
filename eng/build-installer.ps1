param(
    [Parameter(Mandatory)][ValidatePattern('^\d+\.\d+\.\d+$')][string]$Version,
    [string]$DotNet = 'dotnet',
    [string]$Uv = 'uv',
    [Parameter(Mandatory)][string]$Iscc
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repo = Split-Path $PSScriptRoot -Parent
$build = Join-Path $repo ('.local/installer/' + $Version + '-' + [guid]::NewGuid().ToString('N'))
$payload = Join-Path $build 'payload'
$downloads = Join-Path $repo '.local/installer-tools'
New-Item -ItemType Directory -Force $payload, $downloads | Out-Null

function Get-Download([string]$Url, [string]$Name, [string]$Sha256 = '') {
    $path = Join-Path $downloads $Name
    if (-not (Test-Path -LiteralPath $path)) { Invoke-WebRequest $Url -OutFile $path }
    if ($Sha256 -and (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $Sha256) {
        throw "Download checksum mismatch: $Name"
    }
    return $path
}

Push-Location $repo
try {
    & $DotNet publish src/Cerberus.Desktop/Cerberus.Desktop.csproj -c Release -r win-x64 --self-contained true `
        -p:PublishSingleFile=false -p:PublishTrimmed=false "-p:Version=$Version" -o $payload
    if ($LASTEXITCODE -ne 0) { throw 'Desktop publish failed.' }

    # Copy tracked runtime resources only; never include evidence or local workspaces.
    $files = & git ls-files -- engine/src plugins database contracts
    if ($LASTEXITCODE -ne 0) { throw 'Runtime file inventory failed.' }
    foreach ($relative in $files) {
        if ($relative -match '(^|/)(tests?|fixtures|__pycache__)(/|$)' -or $relative -match '\.py[co]$') { continue }
        $destination = Join-Path $payload $relative
        New-Item -ItemType Directory -Force (Split-Path $destination) | Out-Null
        Copy-Item -LiteralPath (Join-Path $repo $relative) -Destination $destination
    }
    New-Item -ItemType Directory -Force (Join-Path $payload 'eng') | Out-Null
    Get-ChildItem -LiteralPath $PSScriptRoot -Filter 'desktop_*.py' | Copy-Item -Destination (Join-Path $payload 'eng')
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'installer/verify-runtime.py') -Destination (Join-Path $payload 'eng')

    $pythonZip = Get-Download 'https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip' `
        'python-3.14.10-embed-amd64.zip' '90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159'
    $pythonRoot = Join-Path $payload 'runtime/python'
    Expand-Archive -LiteralPath $pythonZip -DestinationPath $pythonRoot
    # Isolated Python ignores machine Python/PYTHONPATH and has no end-user pip.
    @('python314.zip', '.', 'Lib/site-packages', '../../eng', '../../engine/src', '../../.', 'import site') |
        Set-Content -LiteralPath (Join-Path $pythonRoot 'python314._pth') -Encoding ascii
    $python = Join-Path $pythonRoot 'python.exe'
    $requirements = Join-Path $payload 'python-requirements.txt'
    & $Uv export --project engine --frozen --no-dev --no-emit-project --format requirements-txt --output-file $requirements | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Locked Python dependency export failed.' }
    & $Uv pip sync --python $python --target (Join-Path $pythonRoot 'Lib/site-packages') --require-hashes --only-binary :all: --no-binary dtfabric $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Bundled Python dependency installation failed.' }
    @{ python = 'runtime/python/python.exe'; engineRoot = '.'; analysisRoot = '.' } |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $payload 'desktop-engine.json') -Encoding utf8
    & $python (Join-Path $payload 'eng/verify-runtime.py')
    if ($LASTEXITCODE -ne 0) { throw 'Bundled engine validation failed.' }

    $webview = Get-Download 'https://go.microsoft.com/fwlink/?linkid=2124701' 'webview2-evergreen-x64-offline.exe'
    if ((Get-Item -LiteralPath $webview).Length -lt 50MB) { throw 'Expected the full offline WebView2 installer, not the online bootstrapper.' }
    $signature = Get-AuthenticodeSignature -LiteralPath $webview
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
        throw 'WebView2 installer must have a valid Microsoft signature.'
    }
    New-Item -ItemType Directory -Force (Join-Path $payload 'prerequisites') | Out-Null
    Copy-Item -LiteralPath $webview -Destination (Join-Path $payload 'prerequisites/MicrosoftEdgeWebView2RuntimeInstallerX64.exe')
    @{
        version = $Version
        commit = (& git rev-parse HEAD)
        python = '3.14.10'
        webView2Sha256 = (Get-FileHash -LiteralPath $webview -Algorithm SHA256).Hash
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $payload 'build-info.json') -Encoding utf8
    $output = Join-Path $build 'output'
    & $Iscc "/DAppVersion=$Version" "/DPayloadDir=$payload" "/DOutputDir=$output" (Join-Path $PSScriptRoot 'installer/daft.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }
    $installer = Join-Path $output "DAFT-$Version-windows-x64-setup.exe"
    $hash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $(Split-Path $installer -Leaf)" | Set-Content -LiteralPath (Join-Path $output 'SHA256SUMS.txt') -Encoding ascii
    Write-Output "Installer: $installer"
} finally { Pop-Location }
