"""Offline Voice Lab regression tests. No hardware, native renderer or real settings."""
import base64
import copy
import io
import json
import struct
import sys
import threading
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server


class VoiceSessionTests(unittest.TestCase):
    def setUp(self):
        ctx = isolated()
        self.engine, self.devices, self.outputs = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.handle = self.engine.handle

    def begin(self, **changes):
        return self.handle("/api/voice/begin", dict({"duration": 20, "deviceId": "usb"}, **changes))

    def end(self, lease):
        return self.handle("/api/voice/end", {"token": lease["token"]})

    def test_begin_and_end_restore_the_exact_preview_without_saving(self):
        e = self.engine
        self.handle("/api/preview", {"settings": dict(e.current, gain=7)})
        for previous in (False, True):
            self.handle("/api/bypass", {"on": previous})
            original, revision = e.mic_file.read_bytes(), e.revision()
            lease = self.begin()
            self.assertIs(lease["previousBypass"], previous)
            self.assertNotIn("Preamp:", e.mic_file.read_text())
            self.assertTrue(e.bypass and e.ping()["voiceMeasuring"])
            self.assertNotEqual(e.revision(), revision)
            for reply in [e.ping(), e.snapshot(), e.export()]:
                self.assertNotIn(lease["token"], json.dumps(reply))
            reply = self.end(lease)
            self.assertTrue(reply["restored"])
            self.assertIs(reply["bypass"], previous)
            self.assertEqual(reply["latency"], e.snapshot()["latency"])
            self.assertEqual(reply["guitarLatency"], 0)
            self.assertEqual(original, e.mic_file.read_bytes())
            self.assertFalse(e.ping()["voiceMeasuring"])
            self.assertFalse(self.end(lease)["restored"])
            self.assertEqual(7, e.current["gain"])
            self.assertEqual(0, e.applied["gain"])
            self.assertFalse(server.STATE_FILE.exists())

    def test_reject_invalid_requests_before_touching_config(self):
        original = self.engine.mic_file.read_bytes()
        for change in [{"deviceId": "wrong"}, {"deviceId": None}, {"duration": True},
                       {"duration": 0}, {"duration": 22.1}, {"duration": float("nan")}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.begin(**change)
        self.assertEqual(original, self.engine.mic_file.read_bytes())

    def test_only_connected_unmuted_mic_without_monitor_or_live_guitar(self):
        self.devices[0]["apo"] = False
        with self.assertRaisesRegex(ValueError, "Equalizer APO"):
            self.begin()
        self.devices[0]["apo"] = True
        self.handle("/api/mixer", {"micMute": True})
        with self.assertRaisesRegex(ValueError, "Unmute"):
            self.begin()
        self.handle("/api/mixer", {"micMute": False, "guitarOn": True})
        with self.assertRaisesRegex(ValueError, "guitar"):
            self.begin()
        self.handle("/api/mixer", {"guitarMute": True})
        self.engine.monitor.on = True
        with self.assertRaisesRegex(ValueError, "monitor"):
            self.begin()
        self.engine.monitor.on = False
        self.assertTrue(self.end(self.begin())["restored"])
        self.handle("/api/detach", {})
        with self.assertRaisesRegex(ValueError, "Equalizer APO"):
            self.begin()

    def test_lease_cannot_be_stolen_or_ended_by_invalid_token(self):
        lease = self.begin()
        with self.assertRaisesRegex(ValueError, "already"):
            self.begin()
        for token in ["", "bad", "\u00f6", None, {}, 123]:
            self.assertFalse(self.end({"token": token})["restored"])
            self.assertTrue(self.engine.bypass and self.engine.voice_hold)
        self.assertTrue(self.end(lease)["restored"])
        replacement = self.begin()
        self.assertNotEqual(lease, replacement)
        self.assertFalse(self.end(lease)["restored"])
        self.assertTrue(self.end(replacement)["restored"])

    def test_expiry_restores_both_ab_states_and_late_end_is_ignored(self):
        for previous in [False, True]:
            with patch.object(server.time, "monotonic", return_value=100) as clock:
                self.handle("/api/bypass", {"on": previous})
                before = self.engine.mic_file.read_bytes()
                lease = self.begin()
                clock.return_value = 129.9
                self.engine.check_hold()
                self.assertTrue(self.engine.voice_hold)
                clock.return_value = 130
                self.engine.check_hold()
                self.assertIsNone(self.engine.voice_hold)
                self.assertIs(self.engine.bypass, previous)
                self.assertEqual(self.engine.mic_file.read_bytes(), before)
                self.assertFalse(self.end(lease)["restored"])

    def test_auto_level_and_voice_lab_cannot_undo_each_other(self):
        self.handle("/api/bypass", {"on": True, "autoLevel": True})
        with self.assertRaisesRegex(ValueError, "Auto level"):
            self.begin()
        self.handle("/api/bypass", {"on": False, "autoLevelEnd": True})
        lease = self.begin()
        with self.assertRaisesRegex(ValueError, "Voice Lab"):
            self.handle("/api/bypass", {"on": True, "autoLevel": True})
        self.handle("/api/bypass", {"on": False, "autoLevelEnd": True})
        self.assertTrue(self.engine.bypass and self.engine.voice_hold)
        self.assertTrue(self.end(lease)["restored"])
        self.assertFalse(self.engine.bypass)

    def test_late_restores_do_not_overwrite_newer_mic_actions(self):
        for path, body in [
            ("mixer", {"micMute": "toggle"}), ("mixer", {"guitarOn": True}),
            ("preview", {"settings": {"gain": 6}}), ("apply", {}), ("revert", {}),
            ("bypass", {"on": True}), ("bypass", {"on": False}),
            ("restore", {"data": {"applied": {"gain": 4}}}),
            ("monitor", {"on": True}), ("detach", {}), ("quit", {}),
        ]:
            with self.subTest(path=path, body=body), isolated() as (engine, _, _):
                lease = engine.handle("/api/voice/begin", {"duration": 20, "deviceId": "usb"})
                engine.handle("/api/" + path, body)
                self.assertIsNone(engine.voice_hold)
                prior = engine.bypass, engine.mic_file.read_bytes(), copy.deepcopy(engine.current)
                result = engine.handle("/api/voice/end", lease)
                self.assertFalse(result["restored"])
                self.assertEqual(prior, (engine.bypass, engine.mic_file.read_bytes(), engine.current))
                if path == "mixer" and "micMute" in body:
                    self.assertIn("Copy: L=0.0", engine.mic_file.read_text())
                    self.assertTrue(engine.applied["mute"])

    def test_input_change_and_unplug_cancel_the_take(self):
        self.devices.append(dict(self.devices[0], id="second", name="Other"))
        lease = self.begin()
        self.handle("/api/device", {"id": "second"})
        self.assertFalse(self.end(lease)["restored"])
        self.assertIn("Other", self.engine.mic_file.read_text())
        second = self.begin(deviceId="second")
        self.devices.pop()
        self.engine.refresh_devices()
        self.assertFalse(self.engine.ping()["voiceMeasuring"])
        self.assertFalse(self.end(second)["restored"])
        self.assertFalse(self.engine.bypass)

    def test_explicit_end_rechecks_changed_sample_rate_and_config(self):
        lease = self.begin()
        self.devices[0]["rate"] = 44100
        self.assertFalse(self.end(lease)["restored"])
        lease = self.begin()
        self.engine.mic_file.write_text("external edit")
        self.assertFalse(self.end(lease)["restored"])
        self.assertFalse(self.engine.bypass)

    def test_write_failures_never_claim_a_take_is_ready(self):
        before = self.engine.mic_file.read_bytes()
        with patch.object(server, "write_atomic", side_effect=OSError("locked")), self.assertRaises(ValueError):
            self.begin()
        self.assertFalse(self.engine.bypass or self.engine.voice_hold)
        self.assertEqual(before, self.engine.mic_file.read_bytes())
        self.engine.write_mic(now=True)
        lease = self.begin()
        with patch.object(server, "write_atomic", side_effect=OSError("locked")):
            self.assertFalse(self.end(lease)["restored"])
        self.assertTrue(self.engine.mic_error)
        self.engine.heal()
        self.assertEqual(before, self.engine.mic_file.read_bytes())

    def test_create_only_never_overwrites_a_saved_or_builtin_preset(self):
        save = "/api/presets/save"
        name = "V" * 40
        body = {"name": name, "createOnly": True, "settings": {"gain": 5}}
        self.handle(save, body)
        original = server.STATE_FILE.read_bytes()
        for collision in [name, "  " + name + " ", name + "truncated", next(iter(self.engine.builtin))]:
            with self.assertRaisesRegex(ValueError, "already exists"):
                self.handle(save, dict(body, name=collision, settings={"gain": 9}))
        with self.assertRaises(ValueError):
            self.handle(save, dict(body, createOnly="true"))
        self.assertEqual(5, self.engine.presets[name]["gain"])
        self.assertEqual(original, server.STATE_FILE.read_bytes())
        self.handle(save, dict(body, createOnly=False, settings={"gain": 7}))
        self.assertEqual(7, self.engine.presets[name]["gain"])
        self.handle(save, {"name": name, "settings": {"gain": 3}})
        self.assertEqual(3, self.engine.presets[name]["gain"])

    def test_quit_reverts_unapplied_edits_and_clears_the_lease(self):
        self.handle("/api/preview", {"settings": {"gain": 9}})
        self.begin()
        self.engine.finalize()
        self.assertFalse(self.engine.bypass or self.engine.voice_hold)
        self.assertIn("Preamp: 0", self.engine.mic_file.read_text())


class VoiceRenderTests(unittest.TestCase):
    def setUp(self):
        ctx = isolated()
        self.engine, self.devices, _ = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.pcm = struct.pack("<f", .125) * 19200
        self.render = Mock(return_value=(self.pcm, ["Noise control skipped \u2013 44.1 kHz"]))
        substitute = patch.dict(sys.modules, {"voice_render": SimpleNamespace(render=self.render)})
        substitute.start()
        self.addCleanup(substitute.stop)

    def post(self, pcm=None, settings=None, path="/api/voice/render", **headers):
        # Exercise the HTTP handler without binding TCP or invoking native effects.
        handler = object.__new__(server.Handler)
        pcm = self.pcm if pcm is None else pcm
        handler.path = path
        handler.rfile = io.BytesIO(pcm)
        handler.headers = Message()
        raw = json.dumps({} if settings is None else settings, ensure_ascii=False).encode("utf-8")
        defaults = {"Host": "127.0.0.1:47820", "X-Mic-Control": "1", "Content-Length": str(len(pcm)),
                    "X-Voice-Settings": base64.b64encode(raw).decode("ascii")}
        for k, v in {**defaults, **headers}.items():
            if v is not None:
                handler.headers[k] = v
        handler._send = Mock()
        handler.do_POST()
        handler._send.assert_called_once()
        return handler._send.call_args

    def test_direct_preview_uses_only_the_physical_gate_preference(self):
        lib = self.engine.lib
        lib.files.update({"MicDeepFilter3.dll", server.chain.SMART_DLL})
        lib.direct_smart = lib.smart_installed = True
        self.assertEqual(self.post().args[0], 200)
        self.assertTrue(self.render.call_args.kwargs["direct_smart"])
        lib.disabled.add("smartgate")
        self.assertEqual(self.post().args[0], 200)
        self.assertFalse(self.render.call_args.kwargs["direct_smart"])

    def test_reference_is_explicit_local_and_complete(self):
        folder = server.STATE_FILE.parent / ".voice-reference"
        folder.mkdir()
        path = "/api/voice/reference"
        headers = {"Origin": "http://127.0.0.1:47820", "Sec-Fetch-Site": "same-origin"}
        self.assertFalse(server.voice_reference_size())
        self.assertEqual(self.post(b"", path=path, **headers).args[0], 404)
        (folder / "input.f32").write_bytes(self.pcm)
        (folder / "approved.f32").write_bytes(self.pcm[:-4])
        self.assertFalse(server.voice_reference_size())
        saved = struct.pack("<f", -.25) * 19200
        (folder / "approved.f32").write_bytes(saved)
        self.assertTrue(self.engine.snapshot()["voiceReference"])
        self.assertNotIn("voiceReference", self.engine.export())
        for extra in ({"Origin": None}, {"X-Mic-Control": None}, {"Sec-Fetch-Site": "cross-site"},
                      {"Origin": "http://localhost:47820"}):
            self.assertEqual(self.post(b"", path=path, **{**headers, **extra}).args[0], 403)
        self.assertEqual(self.post(b"{}", path=path, **headers).args[0], 400)
        result = self.post(b"", path=path, **headers)
        self.assertEqual(result.args, (200, self.pcm + saved, "application/octet-stream"))
        self.assertEqual(result.kwargs["headers"]["Cross-Origin-Resource-Policy"], "same-origin")
        self.render.assert_not_called()

    def test_render_without_lease_uses_voice_only_and_no_state_lock(self):
        e = self.engine
        self.devices[0]["rate"] = 44100
        e.refresh_devices()
        e.lib.disabled.add("rnnoise")
        original = e.mic_file.read_bytes(), copy.deepcopy(e.current), e.revision()

        def render(payload, settings, disabled, rate, *, direct_smart):
            self.assertFalse(direct_smart)
            self.assertFalse(e.lock.locked())
            self.assertEqual(payload, self.pcm)
            self.assertEqual(disabled, ["rnnoise"])
            self.assertEqual(rate, 44100)
            self.assertEqual(settings["route"], "in1")
            self.assertFalse(settings["mute"] or settings["guitar"]["on"])
            self.assertEqual(settings["gain"], 24)
            self.assertEqual(settings["rack"], [])
            self.assertNotIn("path", settings)
            return self.render.return_value

        self.render.side_effect = render
        reply = self.post(settings={"route": "guitar", "mute": True, "gain": 800, "path": "other.dll",
                                    "rack": [{"plugin": "other.dll"}], "rate": 12000, "disabled": []})
        self.assertEqual(reply.args, (200, self.pcm, "application/octet-stream"))
        warnings = json.loads(base64.b64decode(reply.kwargs["headers"]["X-Voice-Warnings"]))
        self.assertEqual(warnings, self.render.return_value[1])
        self.assertEqual(original, (e.mic_file.read_bytes(), e.current, e.revision()))

    def test_rust_preview_uses_local_gate_without_starting_live_audio(self):
        self.engine.live.smart = True
        self.devices.clear()
        self.engine.refresh_devices()
        with patch.object(server.live_engine, "preview", return_value=(self.pcm, [])) as preview:
            reply = self.post(settings={"route": "guitar", "mute": True}, **{"X-Mic-Engine": "rust"})
        self.assertEqual(reply.args, (200, self.pcm, "application/octet-stream"))
        self.render.assert_not_called()
        self.assertEqual(preview.call_args.args[1]["route"], "in1")
        self.assertIs(preview.call_args.args[-1], True)
        self.assertFalse(self.engine.live.active)

    def test_rust_profile_audition_is_explicit_and_keeps_live_choice(self):
        self.engine.live.adaptive = True
        revision = self.engine.revision()
        with patch.object(server.live_engine, "preview", return_value=(self.pcm, [])) as preview:
            for profile, expected in (("adaptive", True), ("standard", False), ("current", True)):
                self.assertEqual(self.post(**{"X-Mic-Engine": "rust", "X-Mic-Profile": profile}).args[0], 200)
                self.assertIs(preview.call_args.kwargs["adaptive"], expected)
            self.assertEqual(self.post(**{"X-Mic-Profile": "adaptive"}).args[0], 400)
            self.assertEqual(self.post(**{"X-Mic-Engine": "rust", "X-Mic-Profile": "bad"}).args[0], 400)
            self.assertEqual(preview.call_count, 3)
        self.assertEqual(revision, self.engine.revision())
        self.assertTrue(self.engine.live.adaptive)
        self.assertFalse(self.engine.live.active)

    def test_focus_audition_is_independent_and_requires_noise_suppression(self):
        self.engine.live.adaptive = self.engine.live.focus = True
        original = self.engine.revision()
        with patch.object(server.live_engine, "preview", return_value=(self.pcm, [])) as preview:
            for name, focus in (("focus", True), ("adaptive", False), ("current", True), ("standard", False)):
                result = self.post(settings={"denoise": {"on": True}},
                                   **{"X-Mic-Engine": "rust", "X-Mic-Profile": name})
                self.assertEqual(result.args[0], 200)
                self.assertIs(preview.call_args.kwargs["focus"], focus)
            self.assertEqual(self.post(**{"X-Mic-Engine": "rust", "X-Mic-Profile": "focus"}).args[0], 400)
            self.assertEqual(preview.call_count, 4)
        self.assertEqual(self.engine.revision(), original)
        self.assertFalse(self.engine.live.active)

    def test_approved_import_still_renders_without_hardware(self):
        self.devices.clear()
        self.engine.refresh_devices()
        self.assertEqual(self.post().args[0], 200)
        self.assertEqual(self.render.call_args.kwargs["rate"], 48000)
        self.assertIsNone(self.engine.voice_hold)

    def test_trust_and_length_checks_run_before_render(self):
        for headers in [{"X-Mic-Control": None}, {"Host": "bad"}, {"Origin": "https://other.invalid"}]:
            self.assertEqual(self.post(**headers).args[0], 403)
        self.assertEqual(self.post(**{"Content-Length": str(22 * 192000 + 4)}).args[0], 413)
        self.assertEqual(self.post(**{"Content-Length": str(len(self.pcm) + 4)}).args[0], 400)
        self.assertEqual(self.post(**{"Transfer-Encoding": "chunked"}).args[0], 400)
        self.assertEqual(self.post(self.pcm[:-4]).args[0], 400)
        self.assertEqual(self.post(self.pcm + b"\x00").args[0], 400)
        for value in [float("nan"), float("inf")]:
            self.assertEqual(self.post(struct.pack("<f", value) + self.pcm[4:]).args[0], 400)
        self.render.assert_not_called()

    def test_malformed_headers_do_not_leak_worker_slots(self):
        for value in [None, "", "bad-base64", "a" * (48 * 1024 + 1), "W10=", "bnVsbA==", "/w=="]:
            self.assertEqual(self.post(**{"X-Voice-Settings": value}).args[0], 400)
        self.render.assert_not_called()
        self.assertEqual(self.post().args[0], 200)

    def test_renderer_error_and_short_output(self):
        self.render.side_effect = ValueError("Try a shorter clip.")
        self.assertEqual(self.post().args, (400, {"error": "Try a shorter clip."}))
        self.render.side_effect = None
        self.render.return_value = b"short", []
        self.assertEqual(self.post().args[0], 400)

    def test_timeout_holds_capacity_until_the_worker_really_exits(self):
        gate, started = threading.Event(), threading.Event()
        slots = threading.BoundedSemaphore(1)

        def render(*args, **kwargs):
            started.set()
            gate.wait(3)
            return self.pcm, []

        self.render.side_effect = render
        with patch.object(server, "VOICE_RENDER_TIMEOUT", 0.05), patch.object(server, "VOICE_SLOTS", slots):
            try:
                self.assertEqual(self.post().args[0], 504)
                self.assertTrue(started.wait(1))
                self.assertEqual(self.post().args[0], 429)
                self.assertFalse(self.engine.lock.locked())
                self.assertTrue(self.engine.handle("/api/mixer", {"micMute": True})["current"]["mute"])
            finally:
                gate.set()
            self.assertTrue(slots.acquire(timeout=2))
            slots.release()

    def test_voice_assets_have_explicit_routes_and_mime_types(self):
        for name in ["voice-lab.js", "voice-lab.css", "voice-analysis.js", "voice-capture.js", "voice-worker.js"]:
            path, kind = server.PAGES["/" + name]
            self.assertEqual(path, name)
            self.assertTrue(kind.startswith("text/css" if name.endswith(".css") else "text/javascript"))
        self.assertNotIn("/voice_render.py", server.PAGES)


if __name__ == "__main__":
    unittest.main()
