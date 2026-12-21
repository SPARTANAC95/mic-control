# Shared setup and launcher for Windows PowerShell 5.1. Keep this file ASCII.
[CmdletBinding()]
param(
    [ValidateSet('Setup','Launch','Browser','Player','Engine')]
    [string]$Mode = 'Setup',
    [switch]$Check, [switch]$SkipPlugins, [switch]$Full, [switch]$Core,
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
function Install-Verified($name, $url, $publisher, $arguments, $digest) {
    if ($Check -or $NoInstall) { return }
    $file = Join-Path ([IO.Path]::GetTempPath()) ("MicControl-"+[guid]::NewGuid()+".exe")
    try {
        Write-Host "Downloading $name from the publisher..."
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $file -TimeoutSec 180
        if ($digest) {
            if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $digest) {
                throw 'Download failed its checksum. The installer was not run.'
            }
        } else {
            $signature = Get-AuthenticodeSignature -LiteralPath $file
            if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike "CN=$publisher,*") {
                throw 'Cannot verify the installer publisher. The installer was not run.'
            }
        }
        $opts = @{FilePath=$file; Wait=$true; PassThru=$true}
        if ($arguments) { $opts.ArgumentList=$arguments }
        $process = Start-Process @opts
        if ($process.ExitCode -eq 3010) { Write-Warning "$name requires a restart." }
        elseif ($process.ExitCode) { throw "Installer returned $($process.ExitCode)." }
    } catch {
        Write-Warning "$name installation did not finish: $($_.Exception.Message)"
    } finally {
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
    }
}
function Install-PackageIfAllowed($id) {
    if ($Check -or $NoInstall) { return }
    if (Get-Command winget.exe -ErrorAction SilentlyContinue) {
        Write-Host "Installing $id with Windows Package Manager..."
        & winget.exe install --exact --id $id --source winget --architecture x64 --silent
        if ($LASTEXITCODE) { Write-Warning "Windows Package Manager could not install $id. See the manual download below." }
        return
    }
    switch ($id) {
        'Python.Python.3.12' {
            Install-Verified 'Python' 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' 'Python Software Foundation' '/passive InstallAllUsers=0 Include_test=0' $null
        }
        'Microsoft.DotNet.DesktopRuntime.10' {
            Install-Verified '.NET Desktop 10' 'https://aka.ms/dotnet/10.0/windowsdesktop-runtime-win-x64.exe' 'Microsoft Corporation' '/install /passive /norestart' $null
        }
        'Microsoft.EdgeWebView2Runtime' {
            Install-Verified 'WebView2' 'https://go.microsoft.com/fwlink/p/?LinkId=2124703' 'Microsoft Corporation' '/silent /install' $null
        }
    }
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
                    'plugins\MicDeepFilter3.dll','plugins\MicDeepGate3.dll','voice\bin\VoiceCore.dll',
                    'monitor\bin\MicMonitor.exe','tools\get_plugins.py')) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing $file. Extract the entire ZIP before running setup." }
}
$temp = Join-Path $root ([guid]::NewGuid().ToString()+'.tmp')
try { [IO.FileStream]::new($temp,'CreateNew','Write','None',4096,'DeleteOnClose').Dispose() }
catch { throw 'This folder is not writable. Extract Mic Control to a permanent folder under your user account.' }

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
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
if (!$python -or !$desktop) { throw 'Missing required runtimes. See the links above. Re-run setup after installation.' }
$apo = Get-ItemProperty 'HKLM:\SOFTWARE\EqualizerAPO' -ErrorAction SilentlyContinue
$incomplete = $false
if (!$apo.InstallPath -and !$NoInstall -and !$Check) {
    # The official installer must keep device selection and restart under the user's control.
    Write-Host 'Approve Equalizer APO, select your microphone under Capture devices, and choose restart later until setup finishes.'
    Install-Verified 'Equalizer APO 1.4.2' 'https://downloads.sourceforge.net/project/equalizerapo/1.4.2/EqualizerAPO-x64-1.4.2.exe' $null $null '7403be7427bbe1936a40dded082829b6e217fc4f5990fee5cba501f0ae055afa'
    $apo = Get-ItemProperty 'HKLM:\SOFTWARE\EqualizerAPO' -ErrorAction SilentlyContinue
}
if (!$apo.InstallPath -or !$apo.ConfigPath -or !(Test-Path -LiteralPath (Join-Path $apo.InstallPath 'DeviceSelector.exe'))) {
    Write-Warning 'System-wide effects need Equalizer APO. Install or repair it at https://sourceforge.net/projects/equalizerapo/'
    $incomplete = $true
} else { Write-Host "Equalizer APO: $($apo.InstallPath)" }
if ($Full -and (!(Get-Command ffmpeg.exe -ErrorAction SilentlyContinue) -or !(Get-Command ffprobe.exe -ErrorAction SilentlyContinue))) {
    Install-PackageIfAllowed 'Gyan.FFmpeg'
    Write-Host 'Optional player imports need FFmpeg and FFprobe. Reopen Mic Control after installing them.'
}
if (!$SkipPlugins) {
    $options = @('tools\get_plugins.py')
    if ($Core) { $options += '--core' }
    if ($Check) { $options += '--check' }
    & $python.Console @options
    if ($LASTEXITCODE) {
        Write-Warning 'Some effects are unavailable. Quit Mic Control and run setup.bat again to retry.'
        $incomplete = $true
    }
}
if ($Check) { if ($incomplete) { exit 2 }; exit 0 }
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
Write-Host 'In Equalizer APO Device Selector, tick your microphone under Capture devices. Restart Windows after changes.'
if ($incomplete) { Write-Warning 'Setup incomplete. See the repair instructions above. Your settings have not been reset.'; exit 2 }
Write-Host 'Setup complete. Open Mic Control from the desktop. Choose your mic in Studio > Settings.'
