"""Offline player regressions. No capture, live APO config or output device."""
import array
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import player


class PlayerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source.wav"
        self.source.touch()
        self.cid = "abc123def456"
        self.folder = self.root / "player" / self.cid
        self.folder.mkdir(parents=True)
        self.entry = {"id": self.cid, "name": "Demo", "source": "source.wav", "start": 0, "length": 10}
        self.index = self.folder.parent / "clips.json"
        self.index.write_text(json.dumps([self.entry]))
        (self.folder / "job.json").write_text(json.dumps({"path": str(self.source), "start": 0, "length": 10}))
        (self.folder / "info.json").write_text(json.dumps({"recipes": player.chain.SOUND_VERSION}))
        (self.folder / "original.flac").write_bytes(b"good")
        # Run jobs explicitly so every failure and cancellation is deterministic.
        for stub in (patch.object(player.threading.Thread, "start"), patch.object(player, "probe", return_value=(60, "pcm"))):
            stub.start()
            self.addCleanup(stub.stop)
        self.engine = self.open()

    def open(self):
        return player.Player(player.APP_DIR, self.root, lambda message: None)

    def test_malformed_clip_data_cannot_break_startup(self):
        bad = [dict(self.entry, id=123456789012), dict(self.entry, length="nan")]
        self.index.write_text(json.dumps(bad + [self.entry, self.entry]))
        (self.folder / "info.json").write_text("[]")
        state = self.open().state()
        self.assertEqual(len(state["clips"]), 1)
        self.assertEqual(state["clips"][0]["length"], 10)
        self.assertFalse(state["clips"][0]["ready"])
        json.dumps(state, allow_nan=False)

    def test_bad_times_do_not_create_jobs(self):
        for value in ("nan", "inf", -1, True, 10 ** 400):
            for key in ("start", "length"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.engine.add({"path": self.source, key: value})
        self.assertFalse(self.engine.jobs)

    def test_measurement_damage_never_changes_file_location_or_gain(self):
        revision = "fedcba654321"
        target = self.folder / ("render-" + revision)
        target.mkdir()
        (target / "original.flac").write_bytes(b"correct")
        info = {"revision": revision, "versions": {"original": {"lufs": 1e99, "lra": 3, "peak": -4}},
                "curve": {"step": 0.5, "values": {"original": ["bad", None]}}}
        (self.folder / "info.json").write_text(json.dumps(info))
        clip = self.engine.state()["clips"][0]
        self.assertFalse(clip["versions"])
        self.assertFalse(clip["curve"]["values"])
        self.assertEqual(self.engine.file(self.cid, "original").read_bytes(), b"correct")

    def test_cancel_cannot_delete_a_completed_clip_or_dismiss_an_active_render(self):
        with self.assertRaises(ValueError):
            self.engine.handle("cancel", {"id": self.cid})
        self.assertTrue(self.folder.exists())
        added = self.engine.add({"path": self.source})
        cid = next(iter(added["jobs"]))
        self.assertIn(cid, self.engine.handle("dismiss", {"id": cid})["jobs"])
        self.assertNotIn(cid, self.engine.handle("cancel", {"id": cid})["jobs"])
        self.assertFalse((self.folder.parent / cid).exists())

    def test_max_clips_counts_pending_imports_but_not_errors_or_updates(self):
        self.engine.jobs["failed"] = {"error": "Disk full"}
        self.engine.jobs[self.cid] = {"error": None}
        with patch.object(player, "MAX_CLIPS", 2):
            self.engine.add({"path": self.source})
            with self.assertRaises(ValueError):
                self.engine.add({"path": self.source})

    def test_failed_enqueue_leaves_no_ghost_job(self):
        with patch.object(Path, "write_text", side_effect=OSError("Disk full")), self.assertRaises(OSError):
            self.engine.add({"path": self.source})
        self.assertFalse(self.engine.jobs)
        self.assertEqual(list(self.folder.parent.glob("*/")), [self.folder])

    def test_failed_delete_and_rename_leave_the_clip_playable(self):
        with patch.object(self.engine, "_save", side_effect=OSError("Disk full")):
            with self.assertRaises(OSError):
                self.engine.rename(self.cid, "New name")
            self.assertEqual(self.engine.clips, [self.entry])
            with self.assertRaises(OSError):
                self.engine.delete(self.cid)
        self.assertEqual(self.engine.clips, [self.entry])
        self.assertEqual(self.engine.file(self.cid, "original").read_bytes(), b"good")

    def test_failed_import_index_save_does_not_publish_an_unplayable_clip(self):
        self.engine.add({"path": self.source})
        clip, update = self.engine.queue.get_nowait()
        with patch.object(self.engine, "_save", side_effect=OSError("Disk full")), \
                patch.object(player.subprocess, "Popen", side_effect=self.renderer()):
            self.engine._render(clip, update)
        self.assertEqual(self.engine.clips, [self.entry])
        self.assertIn("Disk full", self.engine.jobs[clip["id"]]["error"])

    def renderer(self, fail=False):
        def launch(args, **kwargs):
            target = Path(args[-1])
            self.assertTrue((target / "job.json").exists())
            (target / "original.flac").write_bytes(b"broken" if fail else b"updated")
            if not fail:
                for v in player.VERSIONS[1:]:
                    (target / (v + ".flac")).touch()
                (target / "info.json").write_text(json.dumps({"recipes": player.chain.SOUND_VERSION}))
            return Mock(stdout=io.StringIO("progress 0.1 Rendering\n"), returncode=int(fail))
        return launch

    def test_update_publishes_only_complete_versions(self):
        for fail in (True, False):
            self.engine.jobs[self.cid] = {"error": None}
            with patch.object(player.subprocess, "Popen", side_effect=self.renderer(fail)):
                self.engine._render(self.entry, True)
            if fail:
                self.assertTrue(self.engine.jobs[self.cid]["error"])
            self.assertEqual(self.open().file(self.cid, "original").read_bytes(), b"good" if fail else b"updated")

    def test_plugin_latency_does_not_erase_clip_end(self):
        class Delay:
            latency, block, ins, outs, eff = 3, 4, 2, 2, None
            queues = [[0.] * 3 for _ in range(2)]

            def call(self, *args, **kwargs):
                pass

            def _proc(self, eff, inputs, outputs, count):
                for c, q in enumerate(self.queues):
                    for i in range(count):
                        q.append(inputs[c][i])
                        outputs[c][i] = q.pop(0)

        audio = array.array("f", range(1, 10))
        with patch("vsthost.Plugin", return_value=Delay()), patch.object(player.chain, "sound_source", return_value="test.dll"):
            left, right = player._run_stage(None, "test", {}, audio, audio)
        self.assertEqual(left, audio)
        self.assertEqual(right, audio)


if __name__ == "__main__":
    unittest.main()
