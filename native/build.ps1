# Windows x64 MSVC toolchain with Rust 2024 support.
[CmdletBinding()]
param([switch]$Offline, [switch]$WithPlugins)
$ErrorActionPreference = 'Stop'
$cargo = Get-Command cargo -ErrorAction SilentlyContinue
if ($cargo) { $compiler = $cargo.Source }
else { $compiler = Join-Path $HOME '.cargo\bin\cargo.exe' }
$root = Split-Path -Parent $PSScriptRoot
$target = Join-Path $root 'output\cargo'
$bin = Join-Path $PSScriptRoot 'bin'
$oldFlags = $env:CARGO_ENCODED_RUSTFLAGS
$oldTarget = $env:CARGO_TARGET_DIR
Push-Location -LiteralPath $PSScriptRoot
try {
    $env:CARGO_TARGET_DIR = $target
    $env:CARGO_ENCODED_RUSTFLAGS = @('-Ctarget-feature=+crt-static', "--remap-path-prefix=$root=miccontrol",
                                     "--remap-path-prefix=$HOME=home") -join [char]31
    $flags = @('--release', '--locked')
    if ($Offline) { $flags += '--offline' }
    $tests = @('--test-threads=1')
    if ($WithPlugins) { $tests += '--include-ignored' }
    & $compiler test @flags -- @tests
    if ($LASTEXITCODE) { throw 'Native tests failed.' }
    & $compiler build @flags
    if ($LASTEXITCODE) { throw 'Native build failed.' }
    New-Item -Path $bin -ItemType Directory -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $target 'release\mic_deep_filter.dll') -Destination (Join-Path $root 'plugins\MicDeepFilter3.dll') -Force
    Copy-Item -LiteralPath (Join-Path $target 'release\mic-live.exe') -Destination (Join-Path $bin 'MicLive.exe') -Force
} finally {
    $env:CARGO_ENCODED_RUSTFLAGS = $oldFlags
    $env:CARGO_TARGET_DIR = $oldTarget
    Pop-Location
}
