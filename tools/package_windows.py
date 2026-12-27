"""Create a runtime-only Windows download from a Git tree, never the live folder."""
import argparse
import io
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "setup.bat", "Mic Control.bat", "Mic-Control-Browser.bat", "Sound Modes Player.bat",
    "MicControl.exe", "README.md", "docs/Studio.png", "tools/windows.ps1", "tools/get_plugins.py",
    "tools/compare_engines.py",
    "desktop/WebView2-LICENSE.txt", "desktop/WebView2-NOTICE.txt", "soundboard/lib/NAudio-LICENSE.txt",
    "native/DeepFilterNet-LICENSE-MIT.txt", "plugins/catalog.json", "plugins/SOURCE.txt",
    "plugins/MicDeepFilter3.dll", "plugins/MicDeepGate3.dll", "native/bin/MicLive.exe", "voice/bin/VoiceCore.dll",
    "server.py", "chain.py", "live_engine.py", "mic_watch.py", "player.py", "soundboard.py", "voice_render.py", "vsthost.py",
    "index.html", "player.html", "workspace.js", "workspace.css", "guide.js", "guide.css", "studio.js", "studio.css", "voice-history.js",
    "live.js", "live.css", "call-check.js", "cable-preview.js", "cable-preview.css",
    "meter-engine.js", "meter-worklet.js", "soundboard.js", "soundboard.css", "tuner.js", "tuner.css",
    "tuner-worker.js", "voice-analysis.js", "voice-capture.js", "voice-lab.css", "voice-lab.js", "voice-worker.js",
    "fonts/Inter-OFL.txt", "fonts/OFL.txt", "fonts/Lexend.ttf", "fonts/LexendExa.ttf",
    "fonts/inter-ext.woff2", "fonts/inter.woff2",
}
for module in ("tray/bin/MicTray", "monitor/bin/MicMonitor", "soundboard/bin/MicSoundboard"):
    FILES.update(module + suffix for suffix in (".exe", ".dll", ".deps.json", ".runtimeconfig.json"))
NAUDIO = {"soundboard/bin/NAudio" + part + ".dll" for part in ("", ".asio", ".core", ".midi", ".wasapi", ".winmm")}
FILES.update(NAUDIO)


def check_file(name, data):
    if name not in FILES or not data:
        raise ValueError(f"Unexpected or empty file: {name}")
    if name.endswith(".bat") and b"\r\n" not in data:
        raise ValueError(f"Incorrect Windows line endings: {name}")
    # Third-party NAudio contains its publisher's PDB path. Do not modify vendor binaries.
    if name not in NAUDIO:
        normalized = data.replace(b"\0", b"").replace(b"\\", b"/").lower()
        if re.search(rb"[a-z]:/+(users|workspace|documents and settings|ai/+codex-tasks)/+", normalized):
            raise ValueError(f"Local path embedded in {name}; rebuild without debug paths")


def build(destination, ref="HEAD"):
    archive = subprocess.check_output(["git", "archive", "--format=zip", ref, "--", *sorted(FILES)], cwd=ROOT)
    with zipfile.ZipFile(io.BytesIO(archive)) as source:
        for name in sorted(FILES):
            check_file(name, source.read(name))
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as package:
            for name in sorted(FILES):
                package.writestr("MicControl/" + name, source.read(name))
    print(f"Verified {len(FILES)} runtime files: {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args()
    build(args.destination, args.ref)
