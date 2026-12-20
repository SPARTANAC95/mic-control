# Build the native overview and its on-demand Studio view as a single app host.
[CmdletBinding()]
param([switch]$Offline, [switch]$Check)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $root 'output\desktop-release'
$source = Join-Path $build 'MicControl.exe'
$destination = Join-Path $root 'MicControl.exe'
$project = Join-Path $PSScriptRoot 'MicControl.csproj'
$options = @('publish', $project, '-c', 'Release', '-o', $build, '-p:UseSharedCompilation=false')
if ($Offline) {
    $cache = if ($env:NUGET_PACKAGES) { $env:NUGET_PACKAGES } else { Join-Path $HOME '.nuget\packages' }
    $options += @('--source', $cache, '-p:NuGetAudit=false')
}
& dotnet @options
if ($LASTEXITCODE) { throw 'Desktop build failed.' }
if ($Check) {
    $python = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
    & $python -B (Join-Path $root 'tools\desktop_smoke.py') $source
    if ($LASTEXITCODE) { throw 'Desktop checks failed. Keeping the installed version.' }
}
$temporary = $destination + '.' + [guid]::NewGuid() + '.tmp'
try {
    [IO.File]::Copy($source, $temporary)
    if ([IO.File]::Exists($destination)) {
        [IO.File]::Replace($temporary, $destination, [NullString]::Value)
    } else {
        [IO.File]::Move($temporary, $destination)
    }
} finally {
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
}
