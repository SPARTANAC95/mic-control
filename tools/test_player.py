"""Offline player regressions. No capture, live APO config or output device."""
import array
import io
import json
import subprocess
import sys
import tempfile
import threading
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
        self.no_worker = patch.object(player.threading.Thread, "start")
        self.probe = patch.object(player, "probe", return_value=(60, "pcm"))
        for stub in (self.no_worker, self.probe):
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

    def test_cached_measurements_are_independent_and_refresh_after_replacement(self):
        info = self.folder / "info.json"
        info.write_text(json.dumps({"versions": {"original": {"lufs": -20, "lra": 3, "peak": -4}},
                                    "curve": {"step": 0.5, "values": {"original": [-19, -16]}}}))
        with patch.object(self.engine, "_read_info", wraps=self.engine._read_info) as read:
            state = self.engine.state()
            clip = state["clips"][0]
            clip["curve"]["values"]["original"].pop()
            clip["versions"]["original"]["lufs"] = 8
            cached = self.engine.state()["clips"][0]
            self.assertEqual(cached["versions"]["original"]["lufs"], -20)
            self.assertEqual(cached["curve"]["values"]["original"], [-19, -16])
            self.assertEqual(read.call_count, 1)
            replacement = info.with_suffix(".tmp")
            replacement.write_text(info.read_text().replace("-20", "-21"))
            replacement.replace(info)
            fresh = self.engine.state()
            self.assertEqual(fresh["clips"][0]["versions"]["original"]["lufs"], -21)
            self.assertNotEqual(fresh["libraryVersion"], state["libraryVersion"])
            self.assertEqual(read.call_count, 2)
            info.unlink()
            self.assertFalse(self.engine.info(self.cid))
            self.assertNotIn(self.cid, self.engine._metadata)

    def test_progress_sync_skips_metadata_until_the_library_changes(self):
        state = self.engine.state()
        known = {"libraryVersion": state["libraryVersion"]}
        self.engine.jobs["job"] = {"progress": 0.1, "step": "Importing"}
        with patch.object(self.engine, "_info", side_effect=AssertionError("unnecessary metadata lookup")):
            progress = self.engine.handle("sync", known)
        self.assertEqual(progress, dict(known, jobs=self.engine.jobs))
        progress["jobs"]["job"]["progress"] = 1
        self.assertEqual(self.engine.jobs["job"]["progress"], 0.1)
        self.engine.rename(self.cid, "Renamed")
        changed = self.engine.handle("sync", known)
        self.assertNotEqual(state["libraryVersion"], changed["libraryVersion"])
        self.assertEqual(changed["clips"][0]["name"], "Renamed")
        self.assertIn("clips", self.open().handle("sync", changed))
        self.engine.delete(self.cid)
        self.assertNotIn(self.cid, self.engine._metadata)
        self.assertEqual(self.engine.handle("sync", changed)["clips"], [])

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

    def test_busy_includes_admitted_requests_and_jobs_but_not_failed_imports(self):
        self.assertFalse(self.engine.busy())
        with self.engine.operation() as p:
            self.assertIs(p, self.engine)
            self.assertTrue(p.busy())
        self.assertFalse(p.busy())
        p.add({"path": self.source})
        self.assertTrue(p.busy())
        cid = next(iter(p.jobs))
        p.jobs[cid]["error"] = "Failed"
        self.assertFalse(p.busy())
        p.close()
        p.close()
        self.assertFalse((self.folder.parent / cid).exists())
        self.assertEqual((self.folder / "original.flac").read_bytes(), b"good")
        with self.assertRaisesRegex(ValueError, "shutting down"), p.operation():
            self.fail("Shutdown admitted another operation")

    def test_busy_does_not_wait_on_a_locked_library(self):
        self.no_worker.stop()
        locked, release = threading.Event(), threading.Event()

        def hold():
            with self.engine.lock:
                locked.set()
                release.wait(3)

        worker = threading.Thread(target=hold)
        worker.start()
        try:
            self.assertTrue(locked.wait(2))
            self.assertTrue(self.engine.busy())
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(self.engine.busy())

    def test_probe_finishing_during_shutdown_does_not_enqueue(self):
        def probe(path):
            self.engine.close()
            return 10, "pcm"

        with self.engine.operation(), patch.object(player, "probe", side_effect=probe):
            with self.assertRaisesRegex(ValueError, "shutting down"):
                self.engine.add({"path": self.source})
        self.assertFalse(self.engine.jobs)
        self.assertEqual(list(self.folder.parent.glob("*/")), [self.folder])

    def test_shutdown_can_stop_the_picker_while_library_io_is_stalled(self):
        self.no_worker.stop()
        locked, release = threading.Event(), threading.Event()
        proc = Mock()
        proc.poll.return_value = None
        proc.kill.side_effect = release.set
        with patch.object(player.subprocess, "Popen", return_value=proc):
            self.engine._launch(None, ["fake-picker"])

        def hold():
            with self.engine.lock:
                locked.set()
                release.wait(3)

        worker = threading.Thread(target=hold)
        worker.start()
        try:
            self.assertTrue(locked.wait(2))
            self.engine.close()
            proc.kill.assert_called_once()
        finally:
            release.set()
            worker.join(3)

    def test_shutdown_during_process_creation_cannot_orphan_a_child(self):
        proc = Mock()
        proc.poll.return_value = None

        def launch(*args, **kwargs):
            self.engine.close()
            return proc

        with patch.object(player.subprocess, "Popen", side_effect=launch), self.assertRaisesRegex(ValueError, "shutting down"):
            self.engine.pick_file()
        proc.kill.assert_called_once()
        self.assertFalse(self.engine.procs)
        self.assertFalse(self.engine.picking)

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
        item = self.engine.queue.get_nowait()
        clip = item[0]
        with patch.object(self.engine, "_save", side_effect=OSError("Disk full")), \
                patch.object(player.subprocess, "Popen", side_effect=self.renderer()):
            self.engine._render(*item)
        self.assertEqual(self.engine.clips, [self.entry])
        self.assertIn("Disk full", self.engine.jobs[clip["id"]]["error"])

    def renderer(self, fail=False, damage=None):
        def launch(args, **kwargs):
            target = Path(args[-1])
            self.assertTrue((target / "job.json").exists())
            (target / "original.flac").write_bytes(b"broken" if fail else b"updated")
            if not fail:
                for v in player.VERSIONS[1:]:
                    (target / (v + ".flac")).write_bytes(b"updated")
                levels = {v: {"lufs": -20, "lra": 3, "peak": -4} for v in player.VERSIONS}
                if damage == "audio":
                    (target / "movie.flac").write_bytes(b"")
                if damage == "measurement":
                    del levels["movie"]
                (target / "info.json").write_text(json.dumps({"recipes": player.chain.SOUND_VERSION,
                                                              "length": 10, "versions": levels}))
            return Mock(stdout=io.StringIO("progress 0.1 Rendering\n"), returncode=int(fail))
        return launch

    def test_empty_audio_and_damaged_metadata_do_not_replace_good_revision(self):
        version = self.engine.state()["libraryVersion"]
        for damage in ("audio", "measurement"):
            self.engine.jobs[self.cid] = {"error": None}
            with self.subTest(damage=damage), patch.object(player.subprocess, "Popen", side_effect=self.renderer(damage=damage)):
                self.engine._render(self.entry, True)
                self.assertIn("Incomplete", self.engine.jobs[self.cid]["error"])
                self.assertEqual(self.engine.state()["libraryVersion"], version)
                self.assertEqual(self.engine.file(self.cid, "original").read_bytes(), b"good")

    def test_timed_out_renderer_releases_the_worker_for_the_next_clip(self):
        self.no_worker.stop()
        self.engine.add({"path": self.source, "name": "Stuck"})
        self.engine.add({"path": self.source, "name": "Next"})
        first, second = self.engine.jobs
        hung = Mock(stdout=io.StringIO(), returncode=None)
        hung.poll.return_value = None
        hung.wait.side_effect = [subprocess.TimeoutExpired("renderer", player.RENDER_TIMEOUT), 1]
        complete = self.renderer()

        def launch(args, **kwargs):
            return hung if Path(args[-1]).name == first else complete(args, **kwargs)

        self.engine.queue.put(None)
        with patch.object(player.subprocess, "Popen", side_effect=launch):
            self.engine._thread.start()
            self.engine._thread.join(5)
        self.assertFalse(self.engine._thread.is_alive())
        hung.kill.assert_called_once()
        self.assertIn("timed out", self.engine.jobs[first]["error"])
        self.assertFalse((self.folder.parent / first).exists())
        self.assertEqual(self.engine.file(second, "original").read_bytes(), b"updated")
        self.assertFalse(self.engine.busy())

    def test_close_cancels_active_update_and_discards_only_queued_import(self):
        self.no_worker.stop()
        job = self.engine.jobs[self.cid] = {"error": None}
        self.engine.queue.put((self.entry, True, job))
        self.engine.add({"path": self.source})
        pending = next(cid for cid in self.engine.jobs if cid != self.cid)
        running, killed = threading.Event(), threading.Event()
        proc = Mock(stdout=io.StringIO(), returncode=1)
        proc.poll.return_value = None
        proc.kill.side_effect = killed.set

        def wait(timeout):
            running.set()
            if not killed.wait(min(timeout, 4)):
                raise subprocess.TimeoutExpired("renderer", timeout)

        proc.wait.side_effect = wait
        with patch.object(player.subprocess, "Popen", return_value=proc) as launch:
            self.engine._thread.start()
            self.assertTrue(running.wait(2))
            self.engine.close()
            self.engine.close()
        self.assertTrue(killed.is_set())
        self.assertEqual(launch.call_count, 1)
        self.assertFalse(self.engine._thread.is_alive())
        self.assertFalse((self.folder.parent / pending).exists())
        self.assertEqual(list(self.folder.glob("render-*")), [])
        self.assertEqual((self.folder / "original.flac").read_bytes(), b"good")

    def test_cancel_update_keeps_published_clip_even_when_child_exits_successfully(self):
        job = self.engine.jobs[self.cid] = {"error": None}
        launch = self.renderer()

        def cancel_while_waiting(args, **kwargs):
            proc = launch(args, **kwargs)

            def finish(timeout):
                proc.wait.side_effect = None
                self.engine.delete(self.cid, cancel=True)

            proc.wait.side_effect = finish
            return proc

        with patch.object(player.subprocess, "Popen", side_effect=cancel_while_waiting):
            self.engine._render(self.entry, True, job)
        self.assertFalse(self.engine.jobs)
        self.assertEqual(self.engine.file(self.cid, "original").read_bytes(), b"good")
        self.assertEqual(list(self.folder.glob("render-*")), [])

    def test_queued_job_cannot_replace_a_later_job_with_the_same_id(self):
        stale = {"error": None}
        current = self.engine.jobs[self.cid] = {"error": None}
        with patch.object(player.subprocess, "Popen") as launch:
            self.engine._render(self.entry, True, stale)
        launch.assert_not_called()
        self.assertIs(self.engine.jobs[self.cid], current)
        self.assertEqual(self.engine.file(self.cid, "original").read_bytes(), b"good")

    def test_colliding_revision_directory_cannot_be_removed_on_failed_update(self):
        revision = "123456789abc"
        current = self.folder / ("render-" + revision)
        current.mkdir()
        (current / "original.flac").write_bytes(b"keep")
        (self.folder / "info.json").write_text(json.dumps({"revision": revision}))
        self.engine.jobs[self.cid] = {"error": None}
        with patch.object(player.uuid, "uuid4", return_value=Mock(hex=revision)):
            self.engine._render(self.entry, True)
        self.assertTrue(self.engine.jobs[self.cid]["error"])
        self.assertEqual(self.engine.file(self.cid, "original").read_bytes(), b"keep")

    def test_unpublished_audio_is_never_served(self):
        self.engine.add({"path": self.source})
        clip, _, _ = self.engine.queue.get_nowait()
        (self.folder.parent / clip["id"] / "original.flac").write_bytes(b"partial")
        self.assertIsNone(self.engine.file(clip["id"], "original"))

    def test_measure_rejects_partial_results_from_failed_decoder(self):
        result = Mock(returncode=1, stderr="Summary: I: -20 LRA: 1 Peak: -3")
        with patch.object(player.subprocess, "run", return_value=result), self.assertRaisesRegex(ValueError, "measure"):
            player._measure(self.folder / "original.flac")

    def test_update_publishes_only_complete_versions(self):
        meta = self.folder / "info.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "sourceCRC": 1234}))
        initial = self.engine.state()
        self.assertEqual(self.engine.file(self.cid, "original", "").read_bytes(), b"good")
        self.assertIsNone(self.engine.file(self.cid, "original", "abcdef123456"))
        for fail in (True, False):
            self.engine.jobs[self.cid] = {"error": None}
            with patch.object(player.subprocess, "Popen", side_effect=self.renderer(fail)):
                self.engine._render(self.entry, True)
            if fail:
                self.assertTrue(self.engine.jobs[self.cid]["error"])
                self.assertEqual(self.engine.state()["libraryVersion"], initial["libraryVersion"])
            else:
                updated = self.engine.handle("sync", initial)
                revision = updated["clips"][0]["revision"]
                self.assertNotEqual(updated["libraryVersion"], initial["libraryVersion"])
                self.assertTrue(revision)
                self.assertIsNone(self.engine.file(self.cid, "original", ""))
                self.assertEqual(self.engine.file(self.cid, "original", revision).read_bytes(), b"updated")
                self.assertEqual(json.loads(meta.read_text())["sourceCRC"], 1234)
            self.assertEqual(self.open().file(self.cid, "original").read_bytes(), b"good" if fail else b"updated")

    def test_missing_source_uses_published_cut_once_without_rewriting_job(self):
        target = self.folder / "render-123456789abc"
        target.mkdir()
        revision = "fedcba654321"
        current = self.folder / ("render-" + revision)
        current.mkdir()
        audio = current / "original.flac"
        audio.write_bytes(b"flac")
        self.source.unlink()
        job_path = self.folder / "job.json"
        job = dict(path=str(self.source), start=250.5, length=10)
        job_path.write_text(json.dumps(job))
        frames = player.RATE * 10 - 1  # the actual cut need not end on a millisecond
        length = frames / player.RATE
        (self.folder / "info.json").write_text(json.dumps(dict(revision=revision, length=length)))
        pcm = bytes(frames * 8)
        with patch.object(player, "probe", return_value=(length, "flac")), \
                patch.object(player.subprocess, "run", return_value=Mock(returncode=0, stdout=pcm, stderr=b"")) as run:
            self.assertEqual(player._clip_pcm(target, job), pcm)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("-i") + 1], str(audio))
            self.assertNotIn("-ss", args)
        self.assertEqual(job, json.loads(job_path.read_text()))
        self.assertEqual(job["start"], 250.5)

    def test_reject_damaged_cache_even_with_an_intact_header(self):
        self.source.unlink()
        target = self.folder / "render-123456789abc"
        job = dict(path=str(self.source), start=40, length=10)
        with self.assertRaisesRegex(SystemExit, "duration"):
            player._clip_pcm(target, job)  # fixture probe reports a different length and codec
        with patch.object(player, "probe", return_value=(10, "flac")):
            for pcm, error in ((bytes(player.RATE * 80 - 8), b""), (bytes(player.RATE * 80), b"bad CRC")):
                result = Mock(returncode=0, stdout=pcm, stderr=error)
                with patch.object(player.subprocess, "run", return_value=result), self.assertRaisesRegex(SystemExit, "damaged"):
                    player._clip_pcm(target, job)
        with self.assertRaisesRegex(SystemExit, "could not be found"):
            player._clip_pcm(self.folder, job)  # initial imports never fall back

    def test_existing_external_file_cannot_replace_the_saved_cut(self):
        target = self.folder / "render-123456789abc"
        job = dict(path=str(self.source), start=35, length=10)
        self.source.write_bytes(b"replacement")
        original = self.folder / "original.flac"
        good = bytes(player.RATE * 80)
        for error in (b"", b"bad CRC"):
            with patch.object(player, "probe", return_value=(10, "flac")) as probe, \
                    patch.object(player.subprocess, "run", return_value=Mock(returncode=0, stdout=good, stderr=error)) as run:
                if error:
                    with self.assertRaisesRegex(SystemExit, "damaged"):
                        player._clip_pcm(target, job)
                else:
                    self.assertEqual(player._clip_pcm(target, job), good)
                probe.assert_called_once_with(original, cached=True)
                args = run.call_args.args[0]
                self.assertEqual(args[args.index("-i") + 1], str(original))
                self.assertNotIn("-ss", args)
                self.assertEqual(run.call_args.kwargs["timeout"], player.FFMPEG_TIMEOUT)

    def test_missing_saved_cut_can_use_the_complete_source_with_the_original_offset(self):
        (self.folder / "original.flac").unlink()
        job = dict(path=str(self.source), start=3.25, length=10)
        target = self.folder / "render-123456789abc"
        data = bytes(player.RATE * 80)
        with patch.object(player.subprocess, "run", return_value=Mock(returncode=0, stdout=data, stderr=b"")) as run:
            self.assertEqual(player._clip_pcm(target, job), data)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("-i") + 1], str(self.source))
            self.assertEqual(float(args[args.index("-ss") + 1]), job["start"])
        with patch.object(player, "probe", return_value=(8, "pcm")), self.assertRaisesRegex(SystemExit, "complete clip"):
            player._clip_pcm(target, job)
        (self.folder / "info.json").write_text(json.dumps(dict(sourceCRC=player.zlib.crc32(data))))
        with patch.object(player.subprocess, "run", return_value=Mock(returncode=0, stdout=data, stderr=b"")) as run:
            self.assertEqual(player._clip_pcm(target, job), data)
            run.return_value.stdout = b"x" + data[1:]
            with self.assertRaisesRegex(SystemExit, "changed"):
                player._clip_pcm(target, job)

    def test_partial_data_crc_and_codec_timeouts_never_publish(self):
        (self.folder / "original.flac").unlink()
        job = dict(path=str(self.source), start=2, length=10)
        full = bytes(player.RATE * 80)
        for target in (self.folder, self.folder / "render-123456789abc"):
            for data, error in ((full[:player.RATE * 8], b""), (full[:-1], b""), (full[:-8], b""), (full, b"bad CRC")):
                result = Mock(returncode=0, stdout=data, stderr=error)
                with self.subTest(target=target, size=len(data), error=error), \
                        patch.object(player.subprocess, "run", return_value=result), self.assertRaisesRegex(SystemExit, "incomplete"):
                    player._clip_pcm(target, job)
            with patch.object(player.subprocess, "run", side_effect=subprocess.TimeoutExpired("codec", 1)), \
                    self.assertRaisesRegex(ValueError, "too long"):
                player._clip_pcm(target, job)

    def test_loudness_measurement_requires_all_decoded_frames(self):
        result = Mock(returncode=0, stderr="Summary: I: -20 LRA: 1 Peak: -3", stdout="out_time_us=9000000\n")
        with patch.object(player.subprocess, "run", return_value=result), self.assertRaisesRegex(ValueError, "incomplete"):
            player._measure(self.folder / "original.flac", player.RATE * 10)

    def test_only_new_compressed_cuts_at_eof_allow_encoder_padding(self):
        (self.folder / "original.flac").unlink()
        job = dict(path=str(self.source), start=0, length=10)
        actual = bytes((player.RATE * 10 - 312) * 8)
        result = Mock(returncode=0, stderr=b"", stdout=actual)
        with patch.object(player.subprocess, "run", return_value=result):
            with patch.object(player, "probe", return_value=(10, "opus")):
                self.assertEqual(player._clip_pcm(self.folder, job), actual)
                with self.assertRaisesRegex(SystemExit, "incomplete"):
                    player._clip_pcm(self.folder / "render-123456789abc", job)
                result.stdout = actual[:-1]
                with self.assertRaisesRegex(SystemExit, "incomplete"):
                    player._clip_pcm(self.folder, job)
            result.stdout = actual
            with patch.object(player, "probe", return_value=(30, "opus")), self.assertRaisesRegex(SystemExit, "incomplete"):
                player._clip_pcm(self.folder, job)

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


def benchmark(repeats=20):
    """Use realistic, generated three-minute curves. Does not open an audio device."""
    from statistics import median
    from time import perf_counter
    with tempfile.TemporaryDirectory() as tmp, patch.object(player.threading.Thread, "start"):
        folder = Path(tmp) / 'player'
        folder.mkdir()
        entries = []
        meta = json.dumps({
            'recipes': player.chain.SOUND_VERSION,
            'versions': {v: dict(lufs=-17, peak=-1, lra=5) for v in player.VERSIONS},
            'curve': {'step': .5, 'values': {v: [round(-26 + .1*(i % 90), 1) for i in range(360)]
                                            for v in player.VERSIONS}}
        })
        for i in range(player.MAX_CLIPS):
            cid = f'{i:012x}'
            entries.append(dict(id=cid, name=f'Clip {i}', length=180, start=0, source='example.wav'))
            (folder / cid).mkdir()
            (folder / cid / 'info.json').write_text(meta)
        (folder / 'clips.json').write_text(json.dumps(entries))
        engine = player.Player(player.APP_DIR, tmp, print)
        engine.jobs['abcd12345678'] = dict(name='Import', progress=.5, step='Rendering', error=None)
        version = engine.state().get('libraryVersion')
        cases = [('state', engine.state)]
        if version:
            cases.append(('progress', lambda: engine.handle('sync', {'libraryVersion': version})))
        for name, read in cases:
            data = []
            for _ in range(repeats):
                t = perf_counter()
                response = read()
                ready = perf_counter()
                payload = json.dumps(response).encode()
                data.append(((ready - t) * 1000, (perf_counter() - t) * 1000))
            print(f'{name}: {median(x for x, _ in data):.3f} ms state, '
                  f'{median(x for _, x in data):.3f} ms incl. JSON, {len(payload)} bytes')



def render_test():
    """Optional integration test with local ffmpeg and installed VSTs, entirely offline."""
    import math
    import time
    import wave
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "test.wav"
        seconds = 5
        frames = seconds * player.RATE
        with wave.open(str(src), "wb") as wav:
            wav.setparams((2, 2, player.RATE, frames, "NONE", ""))
            tone = array.array("h", (int(4000 * math.sin(440 * math.tau * (i // 2) / player.RATE))
                                     for i in range(frames * 2)))
            wav.writeframes(tone.tobytes())
        engine = player.Player(player.APP_DIR, tmp, print)
        try:
            engine.add({"path": str(src), "start": 0, "length": seconds})
            deadline = time.monotonic() + 120
            while engine.busy() and time.monotonic() < deadline:
                time.sleep(.05)
            state = engine.state()
            assert not state["jobs"], state["jobs"]
            assert len(state["clips"]) == 1
            folder = engine.dir / state["clips"][0]["id"]
        finally:
            engine.close()
        assert not engine._thread.is_alive(), "Render worker was not stopped"
        info = json.loads((folder / "info.json").read_text())
        for version in player.VERSIONS:
            assert info["curve"]["values"][version], version
            dst = folder / (version + ".flac")
            pcm = subprocess.run([player.ffmpeg()[0], "-v", "error", "-i", str(dst), "-f", "f32le", "-"],
                                 capture_output=True, timeout=30, check=True, creationflags=player.NO_WINDOW)
            assert len(pcm.stdout) == frames * 8, version
            assert any(pcm.stdout), version
            if version == "original":
                decoded = array.array("f", pcm.stdout)
                assert all(abs(x / 32768 - y) < 1e-6 for x, y in zip(tone, decoded)), version
        # Simulate a moved movie with an offset. Reuse every frame from its cached cut.
        original = folder / "original.flac"
        update = folder / "render-abcabcabcabc"
        update.mkdir()
        job = dict(path=str(folder / "missing.wav"), start=123, length=seconds)
        restored = array.array("f", player._clip_pcm(update, job))
        assert restored == decoded
        # Restore a missing cache only from the identical source audio.
        saved = original.read_bytes()
        original.unlink()
        job.update(path=str(src), start=0)
        assert array.array("f", player._clip_pcm(update, job)) == decoded
        with wave.open(str(src), "wb") as wav:
            wav.setparams((2, 2, player.RATE, frames, "NONE", ""))
            wav.writeframes(bytes(frames * 4))
        with unittest.TestCase().assertRaisesRegex(SystemExit, "changed"):
            player._clip_pcm(update, job)
        original.write_bytes(saved)
        # Reusing the movie's old path must never replace the published audio.
        src.write_bytes(b"unrelated file")
        job["path"] = str(src)
        assert array.array("f", player._clip_pcm(update, job)) == decoded
        original.write_bytes(original.read_bytes()[:-100])
        with unittest.TestCase().assertRaises((SystemExit, ValueError)):
            player._clip_pcm(update, job)
        print(f"{len(player.VERSIONS)} stereo renders verified, each {frames} frames. "
              "Worker shutdown, cached recovery, replaced source and damaged cache verified.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    elif sys.argv[1:] == ["--render-test"]:
        render_test()
    else:
        unittest.main()
