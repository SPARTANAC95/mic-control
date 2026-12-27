"""Exercise the actual desktop build against the synthetic Studio fixture."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "MicControl.exe"
    work = ROOT / "output" / "desktop-check"
    work.mkdir(exist_ok=True, parents=True)
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with subprocess.Popen([sys.executable, "-B", "-u", "tools/ui_fixture.py", "--desktop-test"], cwd=ROOT,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=hidden) as server:
        try:
            if server.stdout.readline().strip() != b"READY":
                raise RuntimeError("Could not start the isolated desktop fixture on 47828.")
            result = subprocess.run([str(target), "--desktop-test", *sys.argv[2:]], cwd=ROOT,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=100,
                                    env=dict(os.environ, DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(work / "dotnet")),
                                    creationflags=hidden)
            print(result.stdout.decode(errors="replace").strip())
            if result.returncode:
                print(result.stderr.decode(errors="replace").strip(), file=sys.stderr)
                raise SystemExit(result.returncode)
        finally:
            server.stdin.close()
            try:
                server.wait(12)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    main()
