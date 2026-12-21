# Shared setup and launcher for Windows PowerShell 5.1. Keep this file ASCII.
[CmdletBinding()]
param(
    [ValidateSet('Setup','Launch','Browser','Player','Engine')]
    [string]$Mode = 'Setup',
    [switch]$Check, [switch]$SkipPlugins, [switch]$Full,
    [switch]$NoInstall, [switch]$NoShortcuts
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
if ($arch -ne 'AMD64' -or [Environment]::OSVersion.Version.Major -lt 10) {
    throw 'Mic Control requires Windows 10 or 11 on an Intel or AMD x64 PC. The audio plugins are not ARM64 or x86 builds.'
}

function Find-Python {
    # Require a real interpreter, not a Store alias that just prints a message.
    # JSON keeps non-ASCII Windows account names intact across the console pipe.
    $probe = 'import json,sys;print(json.dumps(sys.executable)) if sys.version_info >= (3,11) and sys.maxsize > 2**32 else sys.exit(1)'
    $candidates = @('python.exe','py.exe')
    foreach ($base in @('HKCU:\Software\Python\PythonCore','HKLM:\Software\Python\PythonCore')) {
        foreach ($key in (Get-ChildItem -LiteralPath $base -ErrorAction SilentlyContinue | Sort-Object PSChildName -Descending)) {
            $dir = Get-Item -LiteralPath "$($key.PSPath)\InstallPath" -ErrorAction SilentlyContinue
            if ($dir -and $dir.GetValue('')) { $candidates += Join-Path $dir.GetValue('') 'python.exe' }
        }
    }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        $cmd = Get-Command $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (!$cmd) { continue }
        $options = if ($candidate -eq 'py.exe') { @('-3','-I','-c',$probe) } else { @('-I','-c',$probe) }
        try {
            $answer = & $cmd.Source @options 2>$null
            if ($LASTEXITCODE -ne 0 -or !$answer) { continue }
            $exe = $answer | ConvertFrom-Json
            $window = Join-Path (Split-Path -Parent $exe) 'pythonw.exe'
            if ((Test-Path -LiteralPath $exe) -and (Test-Path -LiteralPath $window)) {
                return @{ Console=$exe; Window=$window }
            }
        } catch { continue }
    }
}

function Has-DesktopRuntime {
    $dir = (Get-ItemProperty 'HKLM:\SOFTWARE\dotnet\Setup\InstalledVersions\x64' -ErrorAction SilentlyContinue).InstallLocation
    if (!$dir) { $dir = Join-Path $env:ProgramW6432 'dotnet' }
    $dotnet = Join-Path $dir 'dotnet.exe'
    if (Test-Path -LiteralPath $dotnet) {
        return [bool](& $dotnet --list-runtimes | Where-Object { $_ -match '^Microsoft.WindowsDesktop.App (9|10)\.\d+\.\d+ ' })
    }
    return $false
}
function Has-WebView {
    $id = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($base in @('HKLM:\SOFTWARE\WOW6432Node','HKCU:\SOFTWARE')) {
        $version = (Get-ItemProperty -LiteralPath "$base\Microsoft\EdgeUpdate\Clients\$id" -ErrorAction SilentlyContinue).pv
        if ($version -and $version -ne '0.0.0.0') { return $true }
    }
    return $false
}
function Install-PackageIfAllowed($id) {
    if ($Check -or $NoInstall -or !(Get-Command winget.exe -ErrorAction SilentlyContinue)) { return }
    Write-Host "Installing $id with Windows Package Manager..."
    & winget.exe install --exact --id $id --source winget --architecture x64
    if ($LASTEXITCODE) { Write-Warning "Windows Package Manager could not install $id. See the manual download below." }
}

$python = Find-Python
if ($Mode -ne 'Setup') {
    if (!$python) { throw 'No 64-bit Python 3.11+ with pythonw was found. Run setup.bat.' }
    $flags = @{Launch=''; Browser='--browser'; Player='--player'; Engine='--no-window'}
    $arguments = '"{0}" {1}' -f (Join-Path $root 'server.py'), $flags[$Mode]
    Start-Process -FilePath $python.Window -ArgumentList $arguments -WorkingDirectory $root
    exit 0
}

Write-Host "Mic Control - Windows x64`n$root"
foreach ($file in @('server.py','index.html','MicControl.exe','plugins\catalog.json','tray\bin\MicTray.exe',
                    'monitor\bin\MicMonitor.exe','soundboard\bin\MicSoundboard.exe','tools\get_plugins.py')) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing $file. Extract the entire ZIP before running setup." }
}
$temp = Join-Path $root ([guid]::NewGuid().ToString()+'.tmp')
try { [IO.FileStream]::new($temp,'CreateNew','Write','None',4096,'DeleteOnClose').Dispose() }
catch { throw 'This folder is not writable. Extract Mic Control to a permanent folder under your user account.' }

if (!$python) { Install-PackageIfAllowed 'Python.Python.3.12'; $python = Find-Python }
if ($python) { Write-Host "Python x64: $($python.Console)" }
else { Write-Warning 'Install 64-bit Python 3.11+ with pythonw from https://www.python.org/downloads/windows/ and restart setup.' }
if (!(Has-DesktopRuntime)) { Install-PackageIfAllowed 'Microsoft.DotNet.DesktopRuntime.10' }
$desktop = Has-DesktopRuntime
if ($desktop) { Write-Host 'x64 .NET Desktop Runtime: ready' }
else { Write-Warning 'Install .NET 10 Desktop Runtime (Windows x64) from https://dotnet.microsoft.com/download/dotnet/10.0 then restart setup.' }
if (!(Has-WebView)) { Install-PackageIfAllowed 'Microsoft.EdgeWebView2Runtime' }
$web = Has-WebView
if ($web) { Write-Host 'WebView2: ready' }
else { Write-Warning 'Using browser Studio. For the embedded editor install https://developer.microsoft.com/microsoft-edge/webview2/' }
$apo = Get-ItemProperty 'HKLM:\SOFTWARE\EqualizerAPO' -ErrorAction SilentlyContinue
if (!$apo.InstallPath -or !$apo.ConfigPath) {
    Write-Warning 'For system-wide mic effects install https://sourceforge.net/projects/equalizerapo/ first.'
} else { Write-Host "Equalizer APO: $($apo.InstallPath)" }
Write-Host 'In Equalizer APO Device Selector, tick your microphone under Capture devices. Restart Windows after changes.'
if (!$python -or !$desktop) { throw 'Missing required runtimes. See the links above. Re-run setup after installation.' }
if ($Check) { exit 0 }
if (!$SkipPlugins) {
    $options = @('tools\get_plugins.py')
    if (!$Full) { $options += '--core' }
    & $python.Console @options
    if ($LASTEXITCODE) { Write-Warning 'Some effects are unavailable. Setup will continue. Run setup again to retry.' }
}
if (!$NoShortcuts) {
    $shell = New-Object -ComObject WScript.Shell
    $created = 0
    foreach ($folder in @('DesktopDirectory','Programs')) {
        try {
            $path = [Environment]::GetFolderPath($folder)
            if (!$path) { continue }
            $shortcut = $shell.CreateShortcut((Join-Path $path 'Mic Control.lnk'))
            $shortcut.TargetPath = $python.Window
            $shortcut.Arguments = '"{0}"' -f (Join-Path $root 'server.py')
            if (!$web) { $shortcut.Arguments += ' --browser' }
            $shortcut.IconLocation = "$(Join-Path $root 'MicControl.exe'),0"
            $shortcut.WorkingDirectory = $root
            $shortcut.Save()
            Write-Host "Shortcut: $path\Mic Control.lnk"
            $created++
        } catch { Write-Warning "Could not add the $folder shortcut: $_" }
    }
    if (!$created) { Write-Warning 'Open Mic Control.bat from this folder.' }
}
Write-Host 'Setup complete. Open Mic Control, then Studio > Settings to choose your mic. Guitar input is optional.'
