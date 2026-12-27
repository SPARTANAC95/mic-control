"""Offline engine checks. Run this file with --benchmark to measure an idle minute."""
from contextlib import ExitStack, contextmanager, closing, nullcontext
import copy
import io
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


@contextmanager
def isolated():
    """Keep all configuration and devices private to the test."""
    with tempfile.TemporaryDirectory(prefix="mic-sync-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        endpoint = dict(id="usb", name="Mic", adapter="Example", rate=48000, channels=2, apo=True, apoKey="mic")
        captures = [endpoint]
        outputs = [dict(endpoint, id=f"device-{i}", name=f"Output {i}") for i in range(4)]
        for key, value in {
            "STATE_FILE": root / "settings.json", "LOG_FILE": root / "test.log",
            "apo_paths": lambda: (None, root / "apo"),
            "capture_devices": lambda: copy.deepcopy(captures),
            "playback_devices": lambda: copy.deepcopy(outputs),
            "autostart_enabled": lambda: False, "key_mtime": lambda _: None,
            "use_tray": False, "MONITOR_EXE": root / "unused", "RELOAD_GAP": 0,
        }.items():
            stack.enter_context(patch.object(server, key, value))
        engine = server.MicControl()
        engine.lib.files = set()
        engine.config_dir.mkdir()
        engine.hook()
        engine.write_mic(now=True)
        engine.monitor.outputs = [dict(d, default=i == 0) for i, d in enumerate(outputs)]
        stack.enter_context(patch.object(server, "app", engine))
        try:
            yield engine, captures, outputs
        finally:
            if engine.flush_timer:
                engine.flush_timer.cancel()
                engine.flush_timer.join(2)


class Probe:
    """Run the real GET path and JSON encoding without TCP, native drivers or browser timing."""
    _stream_clip = server.Handler._stream_clip
    wfile = SimpleNamespace(write=lambda data: len(data))

    def _headers(self, code, ctype, length, cache, headers=None):
        self.code, self.ctype, self.size, self.cache = code, ctype, length, cache

    def _send(self, status, payload, ctype="application/json", cache=False, headers=None):
        server.Handler._send(self, status, payload, ctype, cache, headers)
        return payload

    def get(self, url):
        return server.Handler._get(self, urlsplit(url))


def benchmark():
    with isolated() as (engine, _, _):
        for i in range(24):
            engine.presets[f"Sound {i}"] = dict(engine.current, gain=i)
        probe = Probe()
        original = Path.read_bytes
        clock = time.monotonic()
        digest = server.hashlib.file_digest

        def counted(path):
            nonlocal disk
            data = original(path)
            disk += len(data)
            return data

        def counted_digest(stream, *args, **kwargs):
            nonlocal disk
            disk += server.os.fstat(stream.fileno()).st_size
            return digest(stream, *args, **kwargs)

        # Exercise identical client requests on older builds that ignore client hints.
        # Start cold for 60 s. Then measure steady state for a full fallback interval.
        def measure(seconds, warm):
            nonlocal clock, disk
            server._code_cache.clear()
            watch = closing(server.CodeWatch(server.APP_DIR)) if hasattr(server, "CodeWatch") else nullcontext()
            with watch as engine.code_watch:
                poll = engine.code_watch.poll if engine.code_watch else lambda now: server.current_engine_version()
                if warm:
                    poll(clock)
                    probe.get("/api/state")
                disk = 0
                state_count = 1
                start = time.perf_counter()
                snapshot = probe.get("/api/state")
                traffic = probe.size
                for second in range(1, seconds + 1):
                    clock += 1
                    poll(clock)
                    engine.poll_devices(clock, False)
                    if second % 2 == 0:
                        probe.get("/api/ping?client=tray")
                        traffic += probe.size
                    if second % 3 == 0:
                        ping = probe.get("/api/ping?window=1&client=studio")
                        traffic += probe.size
                        if not ping.get("revision") or ping["revision"] != snapshot.get("revision"):
                            snapshot = probe.get("/api/state")
                            traffic += probe.size
                            state_count += 1
                return (time.perf_counter() - start) * 1000, state_count, traffic, disk

        disk = 0
        with patch.object(Path, "read_bytes", counted), patch.object(server.hashlib, "file_digest", counted_digest), \
                patch.object(server.time, "monotonic", lambda: clock):
            for duration, warm in ((60, False), (300, True)):
                results = [measure(duration, warm) for _ in range(5)]
                ms, count, traffic, read = map(statistics.median, zip(*results))
                print(f"Simulated {duration} s ({'warm' if warm else 'cold'}), 24 presets, Studio + tray. "
                      f"Median of 5 runs: {ms:.2f} ms, {count} full snapshot{'s' if count != 1 else ''}, "
                      f"{traffic:,} JSON bytes, {read:,} code bytes read.")



class StateSyncTests(unittest.TestCase):
    def test_main_window_cannot_close_the_minimized_player(self):
        with isolated() as (engine, _, _):
            Probe().get("/api/ping?player=1")
            self.assertIsNone(engine.last_window)
            engine.closing_at = engine.last_ping + 1
            self.assertFalse(engine.window_closed(engine.closing_at + 45))
            self.assertTrue(engine.window_closed(engine.closing_at + 91))

    def test_idle_ping_does_not_snapshot_or_enumerate(self):
        with isolated() as (engine, _, _), ExitStack() as stack:
            probe = Probe()
            probe.get("/api/ping")
            self.assertIsNone(engine.last_window)
            first = probe.get("/api/state")
            for obj, method in ((engine, "snapshot"), (engine, "refresh_devices"), (engine, "connection_state"),
                                (engine.monitor, "public"), (engine.monitor, "list_outputs")):
                stack.enter_context(patch.object(obj, method, side_effect=AssertionError(method)))
            engine.last_window = None
            for _ in range(10):
                ping = probe.get("/api/ping?window=1")
                self.assertEqual(first["revision"], ping["revision"])
                self.assertEqual(first["sound"]["latency"], ping["soundLatency"])
                self.assertNotIn("outputs", ping["monitor"])
            self.assertIsNotNone(engine.last_window)
            self.assertEqual(engine.last_ping, engine.last_window)

    def test_revisions_follow_live_actions_and_edits(self):
        with isolated() as (engine, _, _):
            previous = engine.snapshot()["revision"]
            for path, body in (
                ("preview", {"settings": dict(engine.current, gain=7)}),
                ("revert", {}),
                ("bypass", {"on": True}),
                ("mixer", {"micMute": "toggle", "guitarMute": True, "guitarOn": True}),
                ("hotkey/status", {"combo": engine.mute_hotkey, "ok": False}),
                ("monitor", {"volume": 0.5}),
                ("presets/save", {"name": "Studio test", "settings": engine.current}),
                ("presets/rename", {"name": "Studio test", "to": "Renamed"}),
                ("presets/delete", {"name": "Renamed"}),
                ("feature", {"feature": "sound", "on": True}),
                ("player/listen", {"on": True}),
                ("player/listen", {"on": False}),
            ):
                with self.subTest(path=path):
                    reply = engine.handle("/api/" + path, body)
                    ping = engine.ping()
                    self.assertNotEqual(previous, ping["revision"])
                    previous = ping["revision"]
                    self.assertEqual(previous, engine.snapshot()["revision"])
                    if "current" in reply:
                        self.assertEqual(previous, reply["revision"])
            self.assertTrue(ping["muted"] and ping["guitarMute"] and ping["guitarOn"])
            self.assertIs(ping["hotkeyOk"], False)
            with patch.object(server.tray, "alive", return_value=True):
                self.assertNotEqual(previous, engine.ping()["revision"])
            engine.monitor.on = True
            active = engine.ping()["revision"]
            self.assertNotEqual(previous, active)
            engine.monitor.proc = SimpleNamespace(poll=lambda: None)
            engine.monitor.status = {"peak": 0.7}
            self.assertEqual(active, engine.ping()["revision"])
            self.assertEqual(0.7, engine.ping()["monitor"]["status"]["peak"])

    def test_events_idle_recovery_and_fallback(self):
        with isolated() as (engine, captures, outputs), patch.object(server.time, "monotonic") as clock:
            start = engine._last_scan
            clock.return_value = start
            initial = Probe().get("/api/state")
            captures[0]["rate"] = 44100
            outputs.pop()
            clock.return_value = start + 1
            engine.poll_devices(clock(), False)
            self.assertEqual(engine.ping()["revision"], initial["revision"])
            engine.poll_devices(clock(), True)
            self.assertNotEqual(engine.ping()["revision"], initial["revision"])
            state = engine.snapshot()
            self.assertEqual(44100, state["devices"][0]["rate"])
            self.assertEqual(len(outputs), len(state["sound"]["outputs"]))

            # Missing notification support while the window is open uses a short fallback.
            with patch.object(server, "autostart_enabled", return_value=True):
                clock.return_value = start + 4
                engine.poll_devices(clock(), None)
                self.assertNotEqual(engine.ping()["revision"], state["revision"])
                self.assertTrue(engine.snapshot()["autostart"])
            # A tray-only session still follows unplugged devices on a missed event.
            captures.clear()
            clock.return_value = start + 16
            engine.poll_devices(clock(), None)
            self.assertTrue(engine.devices)
            clock.return_value = start + 19
            engine.poll_devices(clock(), False)
            self.assertFalse(engine.devices)

    def test_concurrent_first_output_queries_share_one_process(self):
        entered, finish = threading.Event(), threading.Event()

        def fake_list(*args, **kwargs):
            entered.set()
            finish.wait(2)
            return SimpleNamespace(stdout='[{"id":"headphones"}]')

        with isolated() as (engine, _, _), patch.object(server, "MONITOR_EXE", Path(__file__)), \
                patch.object(server.subprocess, "run", side_effect=fake_list) as launch:
            before = engine.revision()
            results = []
            threads = [threading.Thread(target=lambda: results.append(engine.monitor.list_outputs())) for _ in range(3)]
            for thread in threads:
                thread.start()
            self.assertTrue(entered.wait(2))
            finish.set()
            for thread in threads:
                thread.join(3)
            self.assertEqual([[{"id": "headphones"}]] * 3, results)
            launch.assert_called_once()
            self.assertNotEqual(before, engine.revision())

    def test_windows_notifications_rearm_and_release(self):
        with patch.object(server.winreg, "OpenKey", side_effect=OSError):
            self.assertIsNone(server.RegistrySignal("fake").changed())
        kernel, registry, key = Mock(), Mock(), Mock()
        kernel.CreateEventW.return_value = 22
        kernel.WaitForSingleObject.side_effect = [258, 0, 258]
        registry.RegNotifyChangeKeyValue.return_value = 0
        key.__int__ = Mock(return_value=33)
        with patch.object(server.winreg, "OpenKey", return_value=key), \
                patch.object(server.ctypes, "WinDLL", side_effect=[kernel, registry]):
            signal = server.RegistrySignal("fake")
            self.assertIs(signal.changed(), False)
            self.assertIs(signal.changed(), True)
            self.assertIs(signal.changed(), False)
            self.assertEqual(2, registry.RegNotifyChangeKeyValue.call_count)
            signal.close()
            signal.close()
            key.Close.assert_called_once()
            kernel.CloseHandle.assert_called_once()


class AssetTests(unittest.TestCase):
    def test_versions_cache_content_and_recheck_preserved_times(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "_code_cache", {}), \
                patch.object(server.time, "monotonic") as clock:
            path = Path(tmp) / "index.html"
            path.write_bytes(b"original")
            clock.return_value = 1
            stamp = path.stat()
            original = server.code_version(path, stamp)
            with patch.object(Path, "read_bytes", side_effect=AssertionError("read on cache hit")):
                self.assertEqual(original, server.code_version(path))
            path.write_bytes(b"modified")
            clock.return_value = 62
            self.assertNotEqual(original, server.code_version(path, stamp))
            path.unlink()
            self.assertIsNone(server.code_version(path))

    def test_new_assets_are_served_and_versioned(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "APP_DIR", Path(tmp)), \
                patch.object(server, "_code_cache", {}):
            probe = Probe()
            previous = server.page_version()
            for name in ("studio.js", "studio.css", "guide.js", "guide.css", "meter-engine.js", "meter-worklet.js",
                         "tuner.js", "tuner.css", "tuner-worker.js"):
                (Path(tmp) / name).write_bytes(b"/* test */")
                self.assertEqual(b"/* test */", probe.get("/" + name))
                self.assertEqual(200, probe.code)
                self.assertFalse(probe.cache)
                self.assertEqual("text/css" if name.endswith(".css") else "text/javascript", probe.ctype.split(";")[0])
                self.assertNotEqual(previous, server.page_version())
                previous = server.page_version()
            probe.get("/settings.json")
            self.assertEqual(404, probe.code)

    def test_only_current_versioned_clips_are_cacheable_and_reads_are_bounded(self):
        with isolated() as (engine, _, _), tempfile.TemporaryDirectory() as tmp, patch.object(server, "players") as player:
            engine.handle("/api/feature", {"feature": "sound", "on": True})
            path = Path(tmp) / "clip.flac"
            payload = b"fLaC" * 50000
            path.write_bytes(payload)
            player.file.side_effect = lambda cid, variant, rev: path if rev in (None, "active") else None
            probe = Probe()
            url = "/player/clip/012345abcdef/studio.flac"
            for suffix in ("?rev=active", "", "?rev=stale", "?rev="):
                probe.wfile = Mock(wraps=io.BytesIO())
                probe.get(url + suffix)
                self.assertEqual(suffix == "?rev=active", probe.cache)
                if suffix in ("?rev=stale", "?rev="):
                    self.assertEqual(404, probe.code)
                    continue
                chunks = [call.args[0] for call in probe.wfile.write.call_args_list]
                self.assertEqual(payload, b"".join(chunks))
                self.assertEqual(len(payload), probe.size)
                self.assertEqual("audio/flac", probe.ctype)
                self.assertLessEqual(max(map(len, chunks)), 64 * 1024)


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        benchmark()
    else:
        unittest.main()
