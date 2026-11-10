"""Sound Modes Player: hear every Sound mode next to the original sound, on clips from your own files.

A clip is cut from any video or audio file with ffmpeg and downmixed to stereo the way Windows does. Every
Sound mode is then rendered through the same plugin DLLs with the same settings the modes use inside
Equalizer APO (results match Equalizer APO's own engine to 0.1 dB), sample-aligned, so the page can switch
between versions mid-play without a gap. Each version's loudness is measured (EBU R128) so the page can
level-match them: a mode must never win just because it is louder.

Rendering runs in a child process (python player.py --render <clip folder>), so a misbehaving plugin can never
take the engine down. Needs ffmpeg on PATH.
"""

import array
import ctypes
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
import chain  # noqa: E402

RATE = 48000
MIN_LEN, MAX_LEN, MAX_CLIPS = 5, 180, 40
VERSIONS = ("original",) + tuple(m for m in chain.SOUND_ORDER if m != "off")
NO_WINDOW = 0x08000000
CLIP_ID = re.compile(r"^[0-9a-f]{12}$")


def ffmpeg():
    return shutil.which("ffmpeg"), shutil.which("ffprobe")


def probe(path):
    """Duration and first audio codec of a media file, or raise ValueError in plain words."""
    _, ffprobe = ffmpeg()
    if not ffprobe:
        raise ValueError("ffmpeg isn't installed, so clips can't be imported. Install it (winget install Gyan.FFmpeg) and reopen.")
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_name,codec_type",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
    try:
        info = json.loads(r.stdout or "{}")
        audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        duration = float(info["format"]["duration"])
    except (ValueError, KeyError):
        raise ValueError("That file can't be read.") from None
    if not audio:
        raise ValueError("That file has no sound.")
    return duration, audio[0].get("codec_name", "")


# ----------------------------------------------------------------------------- the engine side
class Player:
    def __init__(self, app_dir, data_dir, log):
        self.app_dir, self.dir, self.log = Path(app_dir), Path(data_dir) / "player", log
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_file = self.dir / "clips.json"
        self.lock = threading.Lock()
        self.jobs = {}  # clip id -> {"progress": 0..1, "step": text, "error": text or None}
        self.procs = {}  # clip id -> the render process working on it
        self.picking = False
        # one render at a time: several at once would load the PC (maybe in the middle of a game)
        self.queue = queue.Queue()
        threading.Thread(target=self._worker, daemon=True, name="player-render").start()
        try:
            self.clips = json.loads(self.index_file.read_text(encoding="utf-8-sig"))
            if not isinstance(self.clips, list):
                raise ValueError
        except (OSError, ValueError):
            self.clips = self._recover()
        # a clip whose render never finished (PC off mid-render) is dropped, and so is an entry that lost a field
        self.clips = [c for c in self.clips if isinstance(c, dict) and CLIP_ID.match(str(c.get("id")))
                      and all(k in c for k in ("name", "source", "start", "length"))
                      and (self.dir / c["id"] / "info.json").exists()]
        # Sound mode recipes changed since a clip was rendered: render it again (in the background), so what the
        # player plays is always exactly what the live modes do.
        stale = [c for c in self.clips if self.info(c["id"]).get("recipes") != chain.SOUND_VERSION
                 and (self.dir / c["id"] / "job.json").exists()]
        for clip in stale:
            self.jobs[clip["id"]] = {"progress": 0.0, "step": "Waiting to update to the new Sound modes", "error": None, "name": clip["name"]}
            self.queue.put((clip, True))

    def _recover(self):
        """clips.json is missing or damaged: list the clips again from their own folders. Rendered clips are
        large; without this they would sit on the disk forever, invisible."""
        found = []
        try:
            folders = sorted((p for p in self.dir.iterdir() if p.is_dir() and CLIP_ID.match(p.name)), key=lambda p: p.stat().st_mtime)
        except OSError:
            return found
        for folder in folders:
            try:
                if not (folder / "info.json").exists():
                    continue
                job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
                source = Path(str(job["path"]))
                found.append({"id": folder.name, "name": source.stem[:80], "source": source.name, "start": float(job["start"]),
                              "length": round(float(job["length"]), 2),
                              "added": time.strftime("%Y-%m-%d %H:%M", time.localtime(folder.stat().st_mtime))})
            except (OSError, ValueError, KeyError, TypeError):
                continue
        found = found[-MAX_CLIPS:]
        if found:
            self.log(f"player: the clip list was unreadable; found {len(found)} clip(s) again from their folders")
            self.clips = found
            try:
                self._save()
            except OSError:
                pass
        return found

    def _worker(self):
        while True:
            clip, update = self.queue.get()
            with self.lock:
                cancelled = clip["id"] not in self.jobs
            if not cancelled:
                self._render(clip, update)

    def _save(self):
        tmp = self.index_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.clips, indent=1), encoding="utf-8")
        tmp.replace(self.index_file)

    def state(self):
        with self.lock:
            clips = []
            for c in self.clips:
                info = self.info(c["id"])
                clips.append({**c, "versions": info.get("versions", {}), "curve": info.get("curve"), "ready": bool(info)})
            names = {m: chain.SOUND_MODES[m]["name"] for m in VERSIONS if m in chain.SOUND_MODES}
            names["original"] = "Original"
            return {"ffmpeg": bool(ffmpeg()[0]), "clips": clips, "jobs": dict(self.jobs), "versions": list(VERSIONS), "names": names,
                    "effects": {m: chain.SOUND_MODES[m]["effect"] for m in VERSIONS if m in chain.SOUND_MODES}}

    def info(self, cid):
        try:
            return json.loads((self.dir / cid / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def file(self, cid, version):
        if not CLIP_ID.match(cid) or version not in VERSIONS:
            return None
        f = self.dir / cid / f"{version}.flac"
        return f if f.is_file() else None

    PICK_TIMEOUT = 300

    def pick_file(self):
        """Windows' own Open dialog, shown by the engine (a web page can't hand over file paths).

        Windows won't let a background program take the foreground, so a plain dialog opens *behind* the player.
        It is owned by an invisible always-on-top window instead: owned windows sit above their owner, so the
        dialog shows up in front of everything."""
        with self.lock:
            if self.picking:
                raise ValueError("The Open window is already up. It may be on the taskbar.")
            self.picking = True
        script = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "[System.Windows.Forms.Application]::EnableVisualStyles();"
                  "$f = New-Object System.Windows.Forms.OpenFileDialog;"
                  "$f.Title = 'Choose a movie, episode, game recording or song';"
                  "$f.Filter = 'Video and audio|*.mkv;*.mp4;*.m4v;*.mov;*.avi;*.ts;*.webm;*.wmv;*.mp3;*.flac;*.wav;*.m4a;*.aac;*.ogg;*.opus;*.wma|All files|*.*';"
                  "$w = New-Object System.Windows.Forms.Form -Property @{TopMost=$true; ShowInTaskbar=$false; FormBorderStyle='None';"
                  " Opacity=0; StartPosition='CenterScreen'; Width=1; Height=1};"
                  "$w.Show(); $w.Activate();"
                  "$ok = $f.ShowDialog($w) -eq 'OK'; $w.Close();"
                  "if ($ok) { [Console]::OutputEncoding=[Text.Encoding]::UTF8; $f.FileName }")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True,
                               timeout=self.PICK_TIMEOUT, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return {"path": None, "timedOut": True}
        finally:
            with self.lock:
                self.picking = False
        path = r.stdout.decode("utf-8", "replace").strip()
        if not path:
            return {"path": None}
        duration, codec = probe(path)
        return {"path": path, "name": Path(path).stem[:80], "duration": duration, "codec": codec}

    def add(self, body):
        path = Path(str(body.get("path") or ""))
        if not path.is_file():
            raise ValueError("That file is gone. Choose it again.")
        duration, _ = probe(path)
        try:
            start = max(0.0, float(body.get("start", 0)))
            length = min(MAX_LEN, max(MIN_LEN, float(body.get("length", 60))))
        except (TypeError, ValueError):
            raise ValueError("Start and length must be numbers.") from None
        if start >= duration - 1:
            raise ValueError(f"The file is only {int(duration // 60)}:{int(duration % 60):02d} long.")
        length = min(length, duration - start)
        with self.lock:
            if len(self.clips) >= MAX_CLIPS:
                raise ValueError("That's a lot of clips. Delete a few first.")
            cid = uuid.uuid4().hex[:12]
            name = str(body.get("name") or path.stem)[:80]
            self.jobs[cid] = {"progress": 0.0, "step": "Waiting", "error": None, "name": name}
        folder = self.dir / cid
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(json.dumps({"path": str(path), "start": start, "length": length}), encoding="utf-8")
        clip = {"id": cid, "name": name, "source": path.name, "start": start, "length": round(length, 2), "added": time.strftime("%Y-%m-%d %H:%M")}
        self.queue.put((clip, False))
        return self.state()

    def _render(self, clip, update=False):
        cid, folder = clip["id"], self.dir / clip["id"]
        try:
            proc = subprocess.Popen([sys.executable, str(self.app_dir / "player.py"), "--render", str(folder)],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=NO_WINDOW)
            with self.lock:
                self.procs[cid] = proc
            last = ""
            for line in proc.stdout:
                last = line.strip() or last
                m = re.match(r"progress ([\d.]+) (.*)", line)
                if m:
                    with self.lock:
                        if cid in self.jobs:
                            self.jobs[cid].update(progress=float(m.group(1)), step=m.group(2).strip())
            proc.wait()
            with self.lock:
                self.procs.pop(cid, None)
                if cid not in self.jobs:  # deleted while it rendered
                    return
            if proc.returncode != 0 or not (folder / "info.json").exists():
                raise RuntimeError(last[-200:] or f"render exited with {proc.returncode}")
            with self.lock:
                if not update:
                    self.clips.append(clip)
                self._save()
                self.jobs.pop(cid, None)
            self.log(f"player: clip {clip['name']!r} ready")
        except Exception as e:  # noqa: BLE001 - show it in the page
            self.log(f"player: clip {clip['name']!r} failed: {e}")
            if not update:  # a failed update keeps the old versions playable
                shutil.rmtree(folder, ignore_errors=True)
            with self.lock:
                if cid in self.jobs:
                    self.jobs[cid].update(error=str(e)[:200], progress=1.0)

    def delete(self, cid):
        with self.lock:
            self.clips = [c for c in self.clips if c["id"] != cid]
            self.jobs.pop(cid, None)
            proc = self.procs.pop(cid, None)
            self._save()
        if proc and proc.poll() is None:  # stop its render first, it holds the files open
            proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        if CLIP_ID.match(cid):
            shutil.rmtree(self.dir / cid, ignore_errors=True)
        return self.state()

    def rename(self, cid, name):
        with self.lock:
            for c in self.clips:
                if c["id"] == cid:
                    c["name"] = str(name or c["name"]).strip()[:80] or c["name"]
            self._save()
        return self.state()

    def handle(self, action, body):
        if action == "pick":
            return self.pick_file()
        if action == "add":
            return self.add(body)
        if action == "delete":
            return self.delete(str(body.get("id", "")))
        if action == "rename":
            return self.rename(str(body.get("id", "")), body.get("name"))
        if action == "dismiss":
            with self.lock:
                self.jobs.pop(str(body.get("id", "")), None)
            return self.state()
        return None


# ----------------------------------------------------------------------------- the render process
FP = ctypes.POINTER(ctypes.c_float)


def _run_stage(lib, pid, values, left, right):
    """One plugin over the whole clip, block by block, latency removed so every version lines up."""
    from vsthost import Plugin
    p = Plugin(str(APP_DIR / "plugins" / chain.sound_source(lib, pid)))
    for name, v in values.items():
        index = p.index(name) if pid == "reacomp" else lib.plugins[pid]["byname"][name]["index"]
        p.set(index, chain._sound_norm(lib, pid, name, v))
    n, blk = len(left), p.block
    out_l, out_r = array.array("f", bytes(4 * n)), array.array("f", bytes(4 * n))
    nin, nout = max(p.ins, 2), max(p.outs, 2)
    spare_in = [(ctypes.c_float * blk)() for _ in range(nin - 2)]
    spare_out = [(ctypes.c_float * blk)() for _ in range(nout - 2)]
    al, ar = left.buffer_info()[0], right.buffer_info()[0]
    bl, br = out_l.buffer_info()[0], out_r.buffer_info()[0]
    spares_in = [ctypes.cast(b, FP) for b in spare_in]
    spares_out = [ctypes.cast(b, FP) for b in spare_out]
    for s in range(0, n, blk):
        m = min(blk, n - s)
        pin = (FP * nin)(ctypes.cast(al + 4 * s, FP), ctypes.cast(ar + 4 * s, FP), *spares_in)
        pout = (FP * nout)(ctypes.cast(bl + 4 * s, FP), ctypes.cast(br + 4 * s, FP), *spares_out)
        p._proc(p.eff, pin, pout, m)
    d = p.latency
    p.call(12, value=0)  # effMainsChanged off
    p.call(1)            # effClose
    pad = array.array("f", bytes(4 * d))
    return out_l[d:] + pad, out_r[d:] + pad


def _measure(path):
    """Integrated loudness, loudness range, true peak and the short-term loudness curve (every 0.5 s)."""
    ff, _ = ffmpeg()
    out = subprocess.run([ff, "-hide_banner", "-nostats", "-v", "verbose", "-i", str(path), "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW).stderr
    curve = []
    for m in re.finditer(r"t:\s*([\d.]+)\s+TARGET.*?S:\s*(-?[\d.]+|-inf)", out):
        t = float(m.group(1))
        if abs(t * 2 - round(t * 2)) < 0.01:
            curve.append(round(max(-70.0, float(m.group(2)) if m.group(2) != "-inf" else -70.0), 1))
    s = out[out.rfind("Summary:"):]
    g = lambda k: float(re.search(k + r":\s*(-?[\d.]+|-inf)", s).group(1).replace("-inf", "-70"))
    return {"lufs": g("I"), "lra": g("LRA"), "peak": g("Peak")}, curve


def render(folder):
    folder = Path(folder)
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    ff, _ = ffmpeg()
    _, codec = probe(job["path"])
    say = lambda p, step: print(f"progress {p:.3f} {step}", flush=True)
    say(0.02, "Cutting the clip")
    pre = ["-drc_scale", "0"] if codec in ("ac3", "eac3") else []  # Dolby's own night mode off: the original is the original
    raw = subprocess.run([ff, "-v", "error", *pre, "-ss", f"{job['start']:.3f}", "-t", f"{job['length']:.3f}", "-i", job["path"],
                          "-map", "0:a:0", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"],
                         capture_output=True, creationflags=NO_WINDOW)
    if raw.returncode != 0 or len(raw.stdout) < RATE * 8:
        raise SystemExit("Couldn't read the sound from that file: " + raw.stderr.decode("utf-8", "replace")[-200:])
    both = array.array("f")
    both.frombytes(raw.stdout[:len(raw.stdout) // 8 * 8])
    left, right = both[0::2], both[1::2]
    lib = chain.Library()
    versions, curves = {}, {}
    todo = list(VERSIONS)
    for k, version in enumerate(todo):
        say(0.05 + 0.9 * k / len(todo), f"Rendering {('the original' if version == 'original' else chain.SOUND_MODES[version]['name'])}")
        l, r = left, right
        if version != "original":
            for pid, values in chain.SOUND_MODES[version]["stages"]:
                l, r = _run_stage(lib, pid, values, l, r)
        inter = array.array("f", bytes(8 * len(l)))
        inter[0::2], inter[1::2] = l, r
        dst = folder / f"{version}.flac"
        enc = subprocess.run([ff, "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", "-",
                              "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", str(dst)],
                             input=inter.tobytes(), capture_output=True, creationflags=NO_WINDOW)
        if enc.returncode != 0:
            raise SystemExit("Couldn't save the clip: " + enc.stderr.decode("utf-8", "replace")[-200:])
        versions[version], curves[version] = _measure(dst)
    say(0.97, "Measuring")
    info = {"versions": versions, "curve": {"step": 0.5, "values": curves}, "length": len(left) / RATE, "recipes": chain.SOUND_VERSION}
    tmp = folder / "info.json.tmp"
    tmp.write_text(json.dumps(info), encoding="utf-8")
    tmp.replace(folder / "info.json")
    say(1.0, "Ready")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--render":
        render(sys.argv[2])
