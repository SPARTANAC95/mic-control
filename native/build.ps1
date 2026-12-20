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
function Publish-MicBinary([string]$Source, [string]$Destination) {
    # An unchanged binary can still be in use by a preview or offline check.
    $exists = Test-Path -LiteralPath $Destination -PathType Leaf
    if ($exists -and (Get-FileHash -LiteralPath $Source).Hash -eq (Get-FileHash -LiteralPath $Destination).Hash) {
        return
    }
    $temporary = $Destination + '.' + [guid]::NewGuid() + '.tmp'
    try {
        [IO.File]::Copy($Source, $temporary)
        if ($exists) { [IO.File]::Replace($temporary, $Destination, [NullString]::Value) }
        else { [IO.File]::Move($temporary, $Destination) }
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
}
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
    # Same DF3 adapter, distinct plugin ID and file so in-use Windows filters stay intact.
    $deep = Join-Path $target 'release\mic_deep_filter.dll'
    $classic = Join-Path $target 'MicDeepFilter3.dll'
    [IO.File]::Copy($deep, $classic, $true)
    & $compiler test @flags --lib --features direct-gate -- @tests
    if ($LASTEXITCODE) { throw 'Direct Smart Gate tests failed.' }
    & $compiler build @flags --lib --features direct-gate
    if ($LASTEXITCODE) { throw 'Direct Smart Gate build failed.' }
    # Keep the previous engine installed if the enrolled voice changes.
    # The worker looks up plugins two directories above its own directory.
    if (Test-Path -LiteralPath (Join-Path $root '.voice-reference') -PathType Container) {
        $python = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
        $testDir = Join-Path $root 'output\voice-check'
        New-Item -Path $testDir -ItemType Directory -Force | Out-Null
        $candidate = Join-Path $testDir ('MicLive-' + [guid]::NewGuid() + '.exe')
        try {
            Copy-Item -LiteralPath (Join-Path $target 'release\mic-live.exe') -Destination $candidate
            & $python -B (Join-Path $root 'tools\test_voice_reference.py') --candidate $candidate
            if ($LASTEXITCODE) { throw 'Voice reference check failed. Installed engine unchanged.' }
        } finally {
            if (Test-Path -LiteralPath $candidate) { Remove-Item -LiteralPath $candidate }
        }
    }
    New-Item -Path $bin -ItemType Directory -Force | Out-Null
    Publish-MicBinary (Join-Path $target 'release\mic-live.exe') (Join-Path $bin 'MicLive.exe')
    Publish-MicBinary $classic (Join-Path $root 'plugins\MicDeepFilter3.dll')
    Publish-MicBinary $deep (Join-Path $root 'plugins\MicDeepGate2.dll')
} finally {
    $env:CARGO_ENCODED_RUSTFLAGS = $oldFlags
    $env:CARGO_TARGET_DIR = $oldTarget
    Pop-Location
}
