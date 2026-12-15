"""Run 'python monitor/compare_buffers.py' with Git and the .NET 9 SDK, entirely offline.

The historical monitor predates --benchmark. Compile its original audio code with the same
internal benchmark entry point. Neither version starts capture, playback, or a device query.
The result is CPU cost per buffer transfer, not end-to-end device latency.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
BASE = "a827c3d460f70a9a884f38ddf178280b20502f84"


def historical_source():
    source = subprocess.check_output(
        ["git", "show", BASE + ":monitor/Program.cs"], cwd=HERE, encoding="utf-8"
    )
    # Expose the original sizing statements to the synthetic fixture, just as Run() used them.
    initializers = [line for line in source.splitlines() if line.startswith(
        ("        minMargin =", "        ringFrames =", "        ring = new float[")
    )]
    if len(initializers) != 3:
        raise RuntimeError("Missing baseline ring initializers")
    init = "    void InitializeBuffer()\n    {\n" + "\n".join(initializers) + "\n    }\n\n"
    entry = '            if (Array.IndexOf(args, "--benchmark") >= 0) return Monitor.Benchmark();\n'
    source = source.replace("sealed class Monitor\n", "sealed partial class Monitor\n", 1)
    source = source.replace("    void Push(", init + "    void Push(", 1)
    return source.replace('            if (Arg(args, "--probe")', entry + '            if (Arg(args, "--probe")', 1)


def compare(root):
    # Match runtime options, packages and JIT mode. The monitor needs no third-party packages.
    empty = root / "empty"
    empty.mkdir()
    env = dict(os.environ, DOTNET_NOLOGO="1", DOTNET_CLI_TELEMETRY_OPTOUT="1",
               DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE="true", MSBuildEnableWorkloadResolver="false",
               DOTNET_CLI_HOME=str(root / "home"), NUGET_PACKAGES=str(root / "packages"))
    for name, program in [("baseline", historical_source()), ("current", (HERE / "Program.cs").read_text(encoding="utf-8"))]:
        folder = root / name
        folder.mkdir()
        shutil.copyfile(HERE / "MicMonitor.csproj", folder / "MicMonitor.csproj")
        # The historical source has neither output envelopes nor status counters.
        # Compile the identical ring benchmark without the new device-free signal tests.
        checks = (HERE / "Checks.cs").read_text(encoding="utf-8")
        if name == "baseline":
            checks = "#define ORIGINAL_MONITOR\n" + checks
        (folder / "Checks.cs").write_text(checks, encoding="utf-8")
        (folder / "Program.cs").write_text(program, encoding="utf-8")
        subprocess.run(["dotnet", "publish", "-c", "Release", "-o", "out", "--source", str(empty),
                        "-p:UseSharedCompilation=false", "-p:NuGetAudit=false", "-v:q"],
                       cwd=folder, env=env, check=True)

    runtime = dict(env, DOTNET_TieredCompilation="0")
    subprocess.run([root / "current/out/MicMonitor.exe", "--selftest"], env=runtime, check=True)
    for name in ("baseline", "current"):
        print(name, flush=True)
        subprocess.run([root / name / "out/MicMonitor.exe", "--benchmark"], env=runtime, check=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="mic-buffer-") as work:
        compare(Path(work))
