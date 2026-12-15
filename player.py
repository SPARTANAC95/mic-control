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
import math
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


def number(value):
    """Validate time fields before they reach the job queue or the JSON API."""
    try:
        if not isinstance(value, bool):
            n = float(value)
            if math.isfinite(n):
                return n
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError("Start and length must be numbers.")


def ffmpeg():
    return shutil.which("ffmpeg"), shutil.which("ffprobe")


def probe(path, *, cached=False):
    """Duration and first audio codec of a media file, or raise ValueError in plain words."""
    ff, ffprobe = ffmpeg()
    if not ff or not ffprobe:
        raise ValueError("ffmpeg isn't installed, so clips can't be imported. Install it (winget install Gyan.FFmpeg) and reopen.")
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_name,codec_type,sample_rate,channels",
                            "-of", "json", str(path)], capture_output=True, timeout=30, creationflags=NO_WINDOW)
        info = json.loads(r.stdout or "{}")
        audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        duration = number(info["format"]["duration"])
        if duration <= 0:
            raise ValueError
    except subprocess.TimeoutExpired:
        raise ValueError("Reading this file took too long. Try a local copy.") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("That file can't be read.") from None
    if not audio:
        raise ValueError("That file has no sound.")
    if cached and (audio[0].get("sample_rate") != str(RATE) or audio[0].get("channels") != 2):
        raise ValueError("The cached original must be 48 kHz stereo.")
    return duration, audio[0].get("codec_name", "")


# ----------------------------------------------------------------------------- the engine side
class Player:
    def __init__(self, app_dir, data_dir, log):
        self.app_dir, self.dir, self.log = Path(app_dir), Path(data_dir) / "player", log
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_file = self.dir / "clips.json"
        self.lock = threading.RLock()
        self._metadata = {}  # clip id -> (on-disk identity, validated measurements)
        self._library_version = uuid.uuid4().hex
        self._ffmpeg_present = self._ffmpeg_checked = None
        self.jobs = {}  # clip id -> {"progress": 0..1, "step": text, "error": text or None}
        self.procs = {}  # clip id -> the render process working on it
        self.picking = False
        # one render at a time: several at once would load the PC (maybe in the middle of a game)
        self.queue = queue.Queue()
        try:
            entries = json.loads(self.index_file.read_text(encoding="utf-8-sig"))
            if not isinstance(entries, list):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            entries = self._recover()
        self.clips = []
        seen = set()
        for c in entries:
            try:
                cid = c["id"]
                start, length = number(c["start"]), number(c["length"])
                if (not isinstance(cid, str) or not CLIP_ID.fullmatch(cid) or cid in seen
                        or start < 0 or not 0 < length <= MAX_LEN or not (self.dir / cid / "info.json").is_file()
                        or not all(isinstance(c[k], str) for k in ("name", "source"))):
                    continue
                entry = {"id": cid, "name": c["name"][:80], "source": c["source"], "start": start, "length": length}
                if "added" in c:
                    entry["added"] = str(c["added"])
                self.clips.append(entry)
                seen.add(cid)
            except (KeyError, ValueError, TypeError, OSError):
                continue
        threading.Thread(target=self._worker, daemon=True, name="player-render").start()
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
                found.append({"id": folder.name, "name": source.stem[:80], "source": source.name, "start": number(job["start"]),
                              "length": round(number(job["length"]), 2),
                              "added": time.strftime("%Y-%m-%d %H:%M", time.localtime(folder.stat().st_mtime))})
            except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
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

    def _replace_clips(self, clips):
        previous, self.clips = self.clips, clips
        try:
            self._save()
        except OSError:
            self.clips = previous
            raise
        self._library_version = uuid.uuid4().hex

    def _progress(self):
        return {"libraryVersion": self._library_version, "jobs": {k: dict(v) for k, v in self.jobs.items()}}

    def state(self, known_version=None):
        with self.lock:
            # A progress tick is independent of clip count. Publish complete measurements
            # only on initial load, list mutation, successful render, or a new engine instance.
            if known_version == self._library_version:
                return self._progress()
            if self._ffmpeg_checked is None or time.monotonic() - self._ffmpeg_checked > 60:
                self._ffmpeg_present = all(ffmpeg())
                self._ffmpeg_checked = time.monotonic()
            clips = []
            for c in self.clips:
                info = self.info(c["id"])
                clips.append({**c, "versions": info.get("versions", {}), "curve": info.get("curve"),
                              "revision": info.get("revision", ""), "ready": bool(info)})
            names = {m: chain.SOUND_MODES[m]["name"] for m in VERSIONS if m in chain.SOUND_MODES}
            names["original"] = "Original"
            return {"ffmpeg": self._ffmpeg_present, "clips": clips, **self._progress(),
                    "versions": list(VERSIONS), "names": names,
                    "effects": {m: chain.SOUND_MODES[m]["effect"] for m in VERSIONS if m in chain.SOUND_MODES}}

    def info(self, cid):
        """Independent API snapshot. Mutating a returned curve cannot corrupt later reads."""
        with self.lock:
            info = self._info(cid)
            if not info:
                return {}
            result = dict(info, versions={k: dict(v) for k, v in info["versions"].items()})
            if "curve" in info:
                result["curve"] = {"step": 0.5, "values": {k: list(v) for k, v in info["curve"]["values"].items()}}
            return result

    def _info(self, cid):
        # Never hand a mutable cached object to an external caller.
        path = self.dir / cid / "info.json"
        try:
            st = path.stat()
        except OSError:
            if self._metadata.pop(cid, None):
                self._library_version = uuid.uuid4().hex
            return {}
        stamp = st.st_mtime_ns, st.st_size, st.st_ino
        cached = self._metadata.get(cid)
        if cached and cached[0] == stamp:
            return cached[1]
        info = self._read_info(path)
        if cached:
            self._library_version = uuid.uuid4().hex
        if info:
            self._metadata[cid] = (stamp, info)
        else:
            self._metadata.pop(cid, None)  # a transient read failure must be retryable
        return info

    @staticmethod
    def _read_info(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {}
        except (OSError, ValueError, RecursionError):
            return {}
        # Keep the audio pointer even if a power loss damaged a measurement. Never use
        # malformed loudness values to compute playback gain or draw the graph.
        info = {"recipes": data.get("recipes") if isinstance(data.get("recipes"), (int, str)) else None, "versions": {}}
        revision = data.get("revision")
        if isinstance(revision, str) and CLIP_ID.fullmatch(revision):
            info["revision"] = revision
        for version in VERSIONS:
            try:
                values = data["versions"][version]
                levels = {key: number(values[key]) for key in ("lufs", "lra", "peak")}
                if -100 <= levels["lufs"] <= 10 and 0 <= levels["lra"] <= 120:
                    info["versions"][version] = levels
            except (KeyError, ValueError, TypeError):
                continue
        try:
            curve = data["curve"]
            lines = {k: values for k, values in curve["values"].items() if k in VERSIONS
                     and isinstance(values, list) and len(values) <= MAX_LEN * 2 + 1
                     and all(type(x) in (int, float) and -120 <= x <= 20 for x in values)}
            if curve["step"] == 0.5:
                info["curve"] = {"step": 0.5, "values": lines}
        except (KeyError, AttributeError, TypeError):
            pass
        return info

    def _audio_dir(self, cid, revision=None):
        folder = self.dir / cid
        current = self._info(cid).get("revision", "")
        if revision is not None and revision != current:
            return None  # never mix versions from different renders
        return folder / ("render-" + current) if current else folder

    def file(self, cid, version, revision=None):
        if not CLIP_ID.fullmatch(cid) or version not in VERSIONS:
            return None
        with self.lock:
            # A background import may have written audio before its index commits.
            if not any(c["id"] == cid for c in self.clips):
                return None
            folder = self._audio_dir(cid, revision)
            if folder is None:
                return None
            f = folder / f"{version}.flac"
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
        if r.returncode:
            raise ValueError("Windows couldn't open the file picker. Try again.")
        path = r.stdout.decode("utf-8-sig", "replace").strip()
        if not path:
            return {"path": None}
        duration, codec = probe(path)
        return {"path": path, "name": Path(path).stem[:80], "duration": duration, "codec": codec}

    def add(self, body):
        path = Path(str(body.get("path") or ""))
        if not path.is_file():
            raise ValueError("That file is gone. Choose it again.")
        start, length = number(body.get("start", 0)), number(body.get("length", 60))
        if start < 0 or not MIN_LEN <= length <= MAX_LEN:
            raise ValueError(f"Start at zero or later and choose a length from {MIN_LEN} to {MAX_LEN} seconds.")
        duration, _ = probe(path)
        if start > duration - 1:
            raise ValueError(f"The file is only {int(duration // 60)}:{int(duration % 60):02d} long.")
        length = min(length, duration - start)
        with self.lock:
            ids = {c["id"] for c in self.clips}
            ids.update(cid for cid, job in self.jobs.items() if not job.get("error"))
            if len(ids) >= MAX_CLIPS:
                raise ValueError("That's a lot of clips. Delete a few first.")
            cid = uuid.uuid4().hex[:12]
            name = (str(body.get("name") or "").strip() or path.stem)[:80]
            folder = self.dir / cid
            folder.mkdir()
            try:
                job = {"path": str(path), "start": start, "length": length}
                (folder / "job.json").write_text(json.dumps(job), encoding="utf-8")
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self.jobs[cid] = {"progress": 0.0, "step": "Waiting", "error": None, "name": name}
        clip = {"id": cid, "name": name, "source": path.name, "start": start, "length": round(length, 2), "added": time.strftime("%Y-%m-%d %H:%M")}
        self.queue.put((clip, False))
        return self.state()

    def _render(self, clip, update=False):
        cid, folder = clip["id"], self.dir / clip["id"]
        target = folder
        try:
            with self.lock:
                if cid not in self.jobs:
                    return
                if update:
                    # Never overwrite a playable set of files while rendering its replacement.
                    revision = uuid.uuid4().hex[:12]
                    target = folder / ("render-" + revision)
                    target.mkdir()
                    shutil.copyfile(folder / "job.json", target / "job.json")
                proc = subprocess.Popen([sys.executable, str(self.app_dir / "player.py"), "--render", str(target)],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                        errors="replace", creationflags=NO_WINDOW)
                self.procs[cid] = proc
            last = ""
            with proc.stdout:
                for line in proc.stdout:
                    last = line.strip() or last
                    m = re.match(r"progress (\d+\.\d+) (.*)", line)
                    if m:
                        with self.lock:
                            if cid in self.jobs:
                                self.jobs[cid].update(progress=float(m.group(1)), step=m.group(2).strip())
            proc.wait()
            with self.lock:
                self.procs.pop(cid, None)
                if cid not in self.jobs:  # deleted while it rendered
                    return
                if proc.returncode:
                    raise RuntimeError(last[-200:] or f"render exited with {proc.returncode}")
                # A successful process exit alone cannot validate a replacement.
                # Keep the previous revision intact if any output is incomplete.
                measured = self._read_info(target / "info.json")
                if (measured.get("recipes") != chain.SOUND_VERSION
                        or set(measured.get("versions", {})) != set(VERSIONS)
                        or any(not file.is_file() or not file.stat().st_size
                               for file in (target / f"{v}.flac" for v in VERSIONS))):
                    raise RuntimeError("Incomplete audio or measurements. Render the clip again.")
                if update:
                    previous = self._audio_dir(cid)
                    info = json.loads((target / "info.json").read_text(encoding="utf-8"))
                    info["revision"] = revision
                    tmp = target / "info.json"
                    tmp.write_text(json.dumps(info, allow_nan=False), encoding="utf-8")
                    tmp.replace(folder / "info.json")  # one atomic switch for all seven versions
                    self._metadata.pop(cid, None)
                    self._library_version = uuid.uuid4().hex
                else:
                    self._replace_clips(self.clips + [clip])
                self.jobs.pop(cid, None)
        except Exception as e:  # noqa: BLE001 - show it in the page
            self.log(f"player: clip {clip['name']!r} failed: {e}")
            if not update or target != folder:
                shutil.rmtree(target, ignore_errors=True)
            with self.lock:
                self.procs.pop(cid, None)
                if cid in self.jobs:
                    self.jobs[cid].update(error=str(e)[:200], progress=1.0)
            return
        if update:
            if previous != folder:
                shutil.rmtree(previous, ignore_errors=True)
            else:
                for version in VERSIONS:
                    try:
                        (folder / f"{version}.flac").unlink(missing_ok=True)
                    except OSError:
                        pass  # the old clip is still being read
        self.log(f"player: clip {clip['name']!r} ready")

    def delete(self, cid, cancel=False):
        with self.lock:
            remaining = [c for c in self.clips if c["id"] != cid]
            if len(remaining) != len(self.clips):
                if cancel:
                    raise ValueError("This clip has already finished importing.")
                self._replace_clips(remaining)
            elif cid not in self.jobs:
                raise ValueError("That clip is no longer in the player.")
            self.jobs.pop(cid, None)
            self._metadata.pop(cid, None)
            proc = self.procs.pop(cid, None)
        if proc and proc.poll() is None:  # stop its render first, it holds the files open
            proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        if CLIP_ID.fullmatch(cid):
            shutil.rmtree(self.dir / cid, ignore_errors=True)
        return self.state()

    def rename(self, cid, name):
        with self.lock:
            name = str(name or "").strip()[:80]
            if not name:
                raise ValueError("Give the clip a name.")
            if not any(c["id"] == cid for c in self.clips):
                raise ValueError("That clip is no longer in the player.")
            self._replace_clips([dict(c, name=name) if c["id"] == cid else c for c in self.clips])
        return self.state()

    def handle(self, action, body):
        if action == "sync":
            return self.state(body.get("libraryVersion"))
        if action == "pick":
            return self.pick_file()
        if action == "add":
            return self.add(body)
        if action in ("delete", "cancel"):
            return self.delete(str(body.get("id", "")), cancel=action == "cancel")
        if action == "rename":
            return self.rename(str(body.get("id", "")), body.get("name"))
        if action == "dismiss":
            with self.lock:
                cid = str(body.get("id", ""))
                if self.jobs.get(cid, {}).get("error"):
                    self.jobs.pop(cid)
            return self.state()
        return None


# ----------------------------------------------------------------------------- the render process
FP = ctypes.POINTER(ctypes.c_float)


def _run_stage(lib, pid, values, left, right):
    """One plugin over the whole clip, block by block, latency removed so every version lines up."""
    from vsthost import Plugin
    source = chain.sound_source(lib, pid)
    if not source:
        raise ValueError(f"The {pid} plugin is missing. Run setup.bat to restore it.")
    p = Plugin(str(APP_DIR / "plugins" / source))
    for name, v in values.items():
        index = p.index(name) if pid == "reacomp" else lib.plugins[pid]["byname"][name]["index"]
        p.set(index, chain._sound_norm(lib, pid, name, v))
    # Feed the processor extra silence to flush its lookahead. Padding the *output*
    # instead loses the last few milliseconds at every stage of the chain.
    d = p.latency
    n, blk = len(left) + d, p.block
    out_l, out_r = array.array("f", [0.]) * n, array.array("f", [0.]) * n
    nin, nout = max(p.ins, 2), max(p.outs, 2)
    spare_in = [(ctypes.c_float * blk)() for _ in range(nin - 2)]
    spare_out = [(ctypes.c_float * blk)() for _ in range(nout - 2)]
    al, ar = left.buffer_info()[0], right.buffer_info()[0]
    bl, br = out_l.buffer_info()[0], out_r.buffer_info()[0]
    spares_in = [ctypes.cast(b, FP) for b in spare_in]
    spares_out = [ctypes.cast(b, FP) for b in spare_out]
    silence = (ctypes.c_float * blk)()
    for start, end in ((0, len(left)), (len(left), n)):
        for s in range(start, end, blk):
            m = min(blk, end - s)
            if s < len(left):
                pin = (FP * nin)(ctypes.cast(al + 4 * s, FP), ctypes.cast(ar + 4 * s, FP), *spares_in)
            else:
                pin = (FP * nin)(silence, silence, *spares_in)
            pout = (FP * nout)(ctypes.cast(bl + 4 * s, FP), ctypes.cast(br + 4 * s, FP), *spares_out)
            p._proc(p.eff, pin, pout, m)
    p.call(12, value=0)  # effMainsChanged off
    p.call(1)            # effClose
    return (out_l[d:], out_r[d:]) if d else (out_l, out_r)


def _measure(path):
    """Integrated loudness, loudness range, true peak and the short-term loudness curve (every 0.5 s)."""
    ff, _ = ffmpeg()
    result = subprocess.run([ff, "-hide_banner", "-nostats", "-xerror", "-v", "verbose", "-i", str(path),
                             "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                            capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
    out = result.stderr
    if result.returncode or "Summary:" not in out:
        raise ValueError(f"Could not measure {path.name}. The rendered audio may be incomplete.")
    curve = []
    for m in re.finditer(r"t:\s*([\d.]+)\s+TARGET.*?S:\s*(-?[\d.]+|-inf)", out):
        t = float(m.group(1))
        if abs(t * 2 - round(t * 2)) < 0.01:
            curve.append(round(max(-70.0, float(m.group(2)) if m.group(2) != "-inf" else -70.0), 1))
    s = out[out.rfind("Summary:"):]
    g = lambda k: float(re.search(k + r":\s*(-?[\d.]+|-inf)", s).group(1).replace("-inf", "-70"))
    return {"lufs": g("I"), "lra": g("LRA"), "peak": g("Peak")}, curve


def _clip_pcm(folder, job):
    """Decode a cut once. An update can reuse the published, already-cut lossless original."""
    source = Path(job["path"])
    start, length = number(job["start"]), number(job["length"])
    if start < 0 or not 0 < length <= MAX_LEN:
        raise SystemExit("The saved clip timing is invalid. Add the clip again.")
    ff, _ = ffmpeg()
    cached = not source.is_file()
    if cached:
        if not re.fullmatch(r"render-[0-9a-f]{12}", folder.name):
            raise SystemExit("The original file could not be found.")
        published = json.loads((folder.parent / "info.json").read_text(encoding="utf-8"))
        revision = published.get("revision", "")
        if not isinstance(revision, str) or (revision and not CLIP_ID.fullmatch(revision)):
            raise SystemExit("The saved clip revision is invalid.")
        current = folder.parent / ("render-" + revision) if revision else folder.parent
        source = current / "original.flac"
        if not source.is_file():
            raise SystemExit("The original file and cached audio are missing. Restore the original to update this clip.")
        saved_length = number(published.get("length", length))
        duration, codec = probe(source, cached=True)
        if codec != "flac" or not 1 <= saved_length <= MAX_LEN or abs(duration - saved_length) > .5 / RATE:
            raise SystemExit("The cached original has the wrong format or duration. Restore the source file.")
        frames = round(saved_length * RATE)
        # No seeking or millisecond rounding. Check decoded frames too, as a truncated
        # FLAC can still advertise its full duration. Keep output bounded for bad files.
        pre = ["-xerror", "-err_detect", "crccheck+explode", "-t", str(MAX_LEN + 1)]
    else:
        _, codec = probe(source)
        pre = ["-drc_scale", "0"] if codec in ("ac3", "eac3") else []  # disable Dolby's own night mode
        pre += ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
    raw = subprocess.run([ff, "-v", "error", *pre, "-i", str(source),
                          "-map", "0:a:0", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"],
                         capture_output=True, creationflags=NO_WINDOW)
    if cached and (raw.returncode or raw.stderr or len(raw.stdout) != frames * 8):
        raise SystemExit("The cached original is damaged or incomplete. Restore the source file.")
    if raw.returncode != 0 or len(raw.stdout) < RATE * 8:
        raise SystemExit("Couldn't read the sound from that file: " + raw.stderr.decode("utf-8", "replace")[-200:])
    return raw.stdout


def render(folder):
    folder = Path(folder)
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    say = lambda p, step: print(f"progress {p:.3f} {step}", flush=True)
    say(0.02, "Cutting the clip")
    raw = _clip_pcm(folder, job)
    ff, _ = ffmpeg()
    both = array.array("f")
    both.frombytes(raw[:len(raw) // 8 * 8])
    del raw
    left, right = both[0::2], both[1::2]
    del both  # release temporary interleaved copies before any plugin is loaded
    lib = chain.Library()
    versions, curves = {}, {}
    todo = list(VERSIONS)
    for k, version in enumerate(todo):
        say(0.05 + 0.9 * k / len(todo), f"Rendering {('the original' if version == 'original' else chain.SOUND_MODES[version]['name'])}")
        l, r = left, right
        if version != "original":
            for pid, values in chain.SOUND_MODES[version]["stages"]:
                l, r = _run_stage(lib, pid, values, l, r)
        inter = array.array("f", [0.]) * (2 * len(l))
        inter[0::2], inter[1::2] = l, r
        dst = folder / f"{version}.flac"
        enc = subprocess.run([ff, "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", "-",
                              "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", str(dst)],
                             input=memoryview(inter).cast("B"), capture_output=True, creationflags=NO_WINDOW)
        del inter, l, r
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
