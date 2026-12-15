# Dependency-free Rust build for the optional Windows x64 preview engine.
$ErrorActionPreference='Stop'
$compiler=Get-Command rustc -ErrorAction SilentlyContinue
if ($compiler) { $rustc=$compiler.Source } else { $rustc=Join-Path $HOME '.cargo\bin\rustc.exe' }
$source=Join-Path $PSScriptRoot 'core.rs'
$outDir=Join-Path $PSScriptRoot 'bin'
$testDir=Join-Path ([IO.Path]::GetTempPath()) ('voice-core-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $testDir|Out-Null
New-Item -ItemType Directory -Path $outDir -Force|Out-Null
$flags=@('--edition=2024','--crate-name','voice_core','--target','x86_64-pc-windows-msvc','-C','opt-level=3','-C','target-feature=+crt-static','-C','debuginfo=0','--remap-path-prefix',"$PSScriptRoot=voice")
try {
    & $rustc $source @flags --test -o "$testDir\check.exe"
    if($LASTEXITCODE -ne 0){throw 'Rust test build failed'}
    & "$testDir\check.exe"
    if($LASTEXITCODE -ne 0){throw 'DSP checks failed'}
    & $rustc $source @flags --crate-type cdylib -C panic=abort -C link-arg=/Brepro -o "$testDir\VoiceCore.dll"
    if($LASTEXITCODE -ne 0){throw 'Rust release build failed'}
    Copy-Item -LiteralPath "$testDir\VoiceCore.dll" -Destination (Join-Path $outDir 'VoiceCore.dll') -Force
} finally {
    # This invocation creates only these intermediate files.
    foreach($file in 'check.exe','check.pdb','VoiceCore.dll','VoiceCore.dll.lib','VoiceCore.dll.exp','VoiceCore.pdb'){
        $path=Join-Path $testDir $file
        if(Test-Path -LiteralPath $path){Remove-Item -LiteralPath $path -Force}
    }
    if(-not(Get-ChildItem -LiteralPath $testDir -Force)){Remove-Item -LiteralPath $testDir -Force}
}
