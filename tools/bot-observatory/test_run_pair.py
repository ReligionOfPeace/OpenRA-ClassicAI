from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import csv
import errno
import hashlib
import io
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch

runner = runpy.run_path(Path(__file__).with_name("run-pair.py"))
print_comparison = runner["print_comparison"]
prepare_profile = runner["prepare_profile"]
main = runner["main"]


def match(attack, cutoff, loss=None):
    events = [] if attack is None else [{"type": "attack_order", "tick": attack}]
    combat = [] if loss is None else [
        {"tick": loss, "kind": "loss", "afterOpeningOrder": True,
         "openingContact": False, "openingUnit": True},
    ]
    return {
        "setup": {"timestepMs": 20, "difficulty": "classic-normal"},
        "observation": {"observedThroughTick": cutoff, "stopReason": "tick_limit"},
        "events": events,
        "combatTimeline": {"events": combat},
    }


class CombatComparisonTests(unittest.TestCase):
    def compare(self, a, b):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(print_comparison(a, b))
        return output.getvalue()

    def test_common_window_includes_boundary_excludes_later_event(self):
        text = self.compare(match(100, 300, 201), match(200, 300, 300))
        self.assertIn("Common follow-up window: +2.00 s", text)
        self.assertIn("A opening contact —, 0 losses", text)
        self.assertIn("B opening contact —, 1 losses", text)

    def test_unobserved_first_attack_has_no_common_window(self):
        text = self.compare(match(100, 300, 299), match(None, 300))
        self.assertIn("No common window", text)
        self.assertIn("A opening contact —, 1 losses", text)
        self.assertIn("B first attack unobserved through 6.00 s", text)


    def test_production_comparison_counts_events_at_the_exact_shared_endpoint(self):
        short = match(None, 101)
        long = match(None, 110)
        for run in (short, long):
            run["setup"]["timestepMs"] = 3
            run["observation"]["exact"] = True
            run["economy"] = {
                "samples": [{"tick": 99, "productionPaid": 200, "productionRefunded": 0}],
                "jobs": [{"queuedAt": 100, "completedAt": 101}],
            }
        long["economy"]["jobs"].append({"queuedAt": 102, "completedAt": 103})
        long["economy"]["samples"].append({"tick": 102, "productionPaid": 350, "productionRefunded": 0})

        text = self.compare(short, long)
        individual, shared = text.split("Production through the shared match cutoff at 0.303 s")
        self.assertIn("B   2 queued    2 completed", individual)
        self.assertIn("350 paid", individual)
        self.assertIn("A   1 queued    1 completed", shared)
        self.assertIn("B   1 queued    1 completed", shared)
        self.assertNotIn("350 paid", shared)
        self.assertEqual(shared.count("funds sampled at 0.297 s"), 2)


class SavedComparisonTests(unittest.TestCase):
    def test_saved_logs_are_compared_without_engine_or_content(self):
        with TemporaryDirectory() as directory:
            short = match(200, 300, 300)
            long = match(100, 300, 201)
            paths = [Path(directory) / name for name in ("a.json", "b.json")]
            for path, run, interval in zip(paths, (short, long), (2, 4)):
                run["version"] = 1
                run["setup"]["botTickInterval"] = interval
                path.write_text(json.dumps(run), encoding="utf-8")

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--compare-logs", *map(str, paths)]), 0)
            self.assertIn("A observed through tick 300 (6.00 s), tick_limit.", output.getvalue())
            self.assertIn("Common follow-up window: +2.00 s", output.getvalue())

            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit) as result:
                main(["--compare-logs", str(paths[0]), str(paths[0])])
            self.assertEqual(result.exception.code, 1)
            self.assertIn("different bot intervals", errors.getvalue())


class MapProfileTests(unittest.TestCase):
    def test_stock_map_and_opponent_are_applied_together(self):
        with TemporaryDirectory() as directory:
            engine = Path(directory)
            map_path = engine / "mods/ra/maps/ore-gardens.oramap"
            map_path.parent.mkdir(parents=True)
            map_path.touch()
            utility = engine / "bin/OpenRA.Utility.dll"
            utility.parent.mkdir()
            utility.touch()
            args = Namespace(benchmark=False, map=map_path.name, opponent="turtle", bot="turtle", difficulty="classic-hard",
                             engine=engine, dotnet="dotnet")
            map_uid = "a" * 40
            with patch("subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = map_uid + "\n"
                profile = prepare_profile(args, engine)
                self.assertEqual(run.call_args.args[0][-2:], ["--map-hash", str(map_path.resolve())])
            self.assertIn("\tMap: " + map_uid, profile.settings)
            self.assertIn("\t\tturtle: Multi0", profile.settings)
            self.assertIn("\t\tturtle: Multi1", profile.settings)
            self.assertIn("custom-difficulty: classic-hard", profile.settings)
            self.assertEqual(profile.opponent, "turtle/russia/2")
            self.assertEqual(profile.map_uid, map_uid)


def write_test_recording(folder, run):
    folder.mkdir()
    data = json.dumps(run).encode("utf-8")
    (folder / "match-test.json").write_bytes(data)
    return run, data


class MatrixTests(unittest.TestCase):
    def test_matrix_entry_point_reports_an_interrupt_during_summary_publication(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            (root / "bin/OpenRA.dll").touch()
            (root / "content/ra/v2").mkdir(parents=True)
            args = [str(root), "--content", str(root / "content"), "--output", str(root / "output"),
                    "--dotnet", sys.executable, "--seeds", "42"]
            interrupted = Mock(side_effect=KeyboardInterrupt)
            with patch.dict(main.__globals__, {"run_matrix": interrupted}), redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as stopped:
                    main(args)
            self.assertEqual(stopped.exception.code, 130)
            self.assertIn("Resume from the last published viewer summary", errors.getvalue())

    def test_publication_retries_only_file_contention(self):
        class SharingViolation(PermissionError):
            winerror = 32

        class LockViolation(PermissionError):
            winerror = 33

        summary = runner["write_matrix_summary"]
        initial = {"pairs": [{"status": "running"}]}
        complete = {"pairs": [{"status": "completed"}]}
        errors = (
            OSError(errno.EBUSY, "file busy"),
            BlockingIOError(errno.EAGAIN, "try again"),
            SharingViolation(errno.EACCES, "shared file"),
            LockViolation(errno.EACCES, "locked file"),
        )
        original = Path.replace
        with TemporaryDirectory() as directory:
            viewer = Path(directory)
            published = viewer / "summary.json"
            for error in errors:
                with self.subTest(error=type(error).__name__, errno=error.errno):
                    summary(viewer, initial)
                    attempts = []

                    def release_after_second_attempt(staged, destination):
                        attempts.append(staged)
                        self.assertEqual(json.loads(published.read_bytes()), initial)
                        self.assertEqual(json.loads(staged.read_bytes()), complete)
                        if len(attempts) <= 2:
                            raise error
                        return original(staged, destination)

                    with patch.object(Path, "replace", release_after_second_attempt), patch("time.sleep") as sleep:
                        summary(viewer, complete)
                    self.assertEqual(len(attempts), 3)
                    self.assertEqual(len(set(attempts)), 1)
                    self.assertEqual(sleep.call_count, 2)
                    self.assertEqual(json.loads(published.read_bytes()), complete)
                    self.assertEqual(list(viewer.iterdir()), [published])

            for error, expected_attempts in ((errors[0], 5), (PermissionError(errno.EACCES, "denied"), 1),
                                             (OSError(errno.ENOSPC, "disk full"), 1)):
                with self.subTest(error=error):
                    summary(viewer, initial)
                    with patch.object(Path, "replace", side_effect=error) as promote, patch("time.sleep") as sleep:
                        with self.assertRaises(OSError) as raised:
                            summary(viewer, complete)
                    self.assertIs(raised.exception, error)
                    self.assertEqual(promote.call_count, expected_attempts)
                    self.assertEqual(sleep.call_count, expected_attempts - 1)
                    self.assertEqual(json.loads(published.read_bytes()), initial)
                    self.assertEqual(list(viewer.iterdir()), [published])

    def test_staged_summary_restarts_a_partial_write_and_preserves_published_bytes(self):
        class SharingViolation(PermissionError):
            winerror = 32

        summary = runner["write_matrix_summary"]
        initial = {"pairs": [{"status": "running"}]}
        complete = {"pairs": [{"status": "completed"}]}
        original_write = Path.write_bytes
        scenarios = (
            (SharingViolation(errno.EACCES, "shared file"), 2, True),
            (OSError(errno.EBUSY, "file busy"), 5, False),
            (OSError(errno.ENOSPC, "disk full"), 1, False),
        )
        with TemporaryDirectory() as directory:
            viewer = Path(directory)
            published = viewer / "summary.json"
            for error, failed_attempts, succeeds in scenarios:
                with self.subTest(error=error, succeeds=succeeds):
                    summary(viewer, initial)
                    previous = published.read_bytes()
                    attempts = []

                    def interrupt_write(staged, data):
                        attempts.append((staged, data))
                        self.assertEqual(published.read_bytes(), previous)
                        if len(attempts) > 1:
                            self.assertEqual(staged.read_bytes(), data[:len(data) // 2])
                        if len(attempts) <= failed_attempts:
                            original_write(staged, data[:len(data) // 2])
                            raise error
                        return original_write(staged, data)

                    with patch.object(Path, "write_bytes", interrupt_write), patch("time.sleep") as sleep:
                        if succeeds:
                            summary(viewer, complete)
                        else:
                            with self.assertRaises(OSError) as raised:
                                summary(viewer, complete)
                            self.assertIs(raised.exception, error)
                    self.assertEqual(len(attempts), failed_attempts + succeeds)
                    self.assertEqual(len(set(attempts)), 1)
                    expected_waits = failed_attempts if succeeds else failed_attempts - 1
                    self.assertEqual(sleep.call_count, expected_waits)
                    self.assertEqual(published.read_bytes(), attempts[0][1] if succeeds else previous)
                    self.assertEqual(list(viewer.iterdir()), [published])

    def test_failed_checkpoint_promotion_preserves_original_bytes(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "match-test.json"
            payload = match(100, 300)
            payload["version"] = 1
            payload["observation"].update(stopReason="in_progress", exact=True, tickLimit=300)
            original = json.dumps(payload).encode()
            path.write_bytes(original)
            with patch.object(Path, "replace", side_effect=PermissionError(errno.EACCES, "denied")), \
                    self.assertRaises(PermissionError):
                runner["read_stopped_match"](path, "wall_timeout", 300)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(folder.iterdir()), [path])

    def test_stopped_match_recovers_from_a_transient_source_read_hold(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "match-test.json"
            completed = match(100, 300)
            completed["version"] = 1
            completed["observation"].update(exact=True, tickLimit=300)
            raw = (json.dumps(completed) + "\r\n").encode()
            path.write_bytes(raw)
            busy = OSError(errno.EBUSY, "file busy")
            with patch.object(Path, "read_bytes", side_effect=[busy, busy, raw]) as read, patch("time.sleep"):
                self.assertEqual(runner["read_stopped_match"](path, "client_exited", 300), (completed, raw))
            self.assertEqual(read.call_count, 3)
            self.assertEqual(path.read_bytes(), raw)

    def test_match_files_ignore_only_numbered_copies_of_the_same_recording(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            original = folder / ("match-" + "a" * 32 + ".json")
            original.touch()
            (folder / (original.stem + " 2.json")).touch()
            (folder / (original.stem + " 12.json")).touch()
            find = runner["recorded_match_files"]
            self.assertEqual(find(folder), [original])

            unrelated = folder / ("match-" + "b" * 32 + " 2.json")
            unrelated.touch()
            self.assertEqual(len(find(folder)), 4)
            unrelated.unlink()

            second = folder / ("match-" + "b" * 32 + ".json")
            second.touch()
            self.assertEqual(len(find(folder)), 4)

            second.unlink()
            original.unlink()
            (folder / (original.stem + " 12.json")).unlink()
            self.assertEqual(find(folder), [])

    def test_stopped_log_snapshot_preserves_terminal_bytes_and_marks_a_checkpoint(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "match-test.json"
            completed = match(100, 300)
            completed["version"] = 1
            completed["observation"].update(exact=True, tickLimit=300)
            terminal = (json.dumps(completed, indent=4) + "\r\n").encode("utf-8")
            path.write_bytes(terminal)
            self.assertEqual(runner["read_stopped_match"](path, "client_exited", 300), (completed, terminal))

            completed["observation"]["stopReason"] = "in_progress"
            path.write_text(json.dumps(completed), encoding="utf-8")
            observed, data = runner["read_stopped_match"](path, "wall_timeout", 300)
            self.assertEqual(observed["observation"]["stopReason"], "wall_timeout")
            self.assertEqual(observed["observation"]["observedThroughTick"], 300)
            self.assertFalse(observed["observation"]["exact"])
            self.assertEqual(json.loads(data), observed)
            self.assertEqual(path.read_bytes(), data)

    def test_invalid_recordings_are_reported_without_rewriting_the_source(self):
        complete = match(100, 300)
        complete["version"] = 1
        complete["observation"].update(exact=True, tickLimit=300)
        cases = (
            (b'{"version":1}', "setup object"),
            (b'{"version":1', "Expecting"),
            (json.dumps({**complete, "version": True}).encode(), "version 1 match data"),
            (json.dumps({**complete, "events": ["attack"]}).encode(), "Invalid match milestones"),
            (json.dumps({**complete, "observation": {"stopReason": "in_progress",
                                                     "observedThroughTick": -1}}).encode(), "observation tick"),
            (json.dumps({**complete, "observation": {**complete["observation"], "exact": False}}).encode(),
             "endpoint is not exact"),
            (json.dumps({**complete, "observation": {**complete["observation"], "tickLimit": 300.0}}).encode(),
             "configured tick limit"),
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "match-test.json"
            for raw, message in cases:
                with self.subTest(message=message):
                    path.write_bytes(raw)
                    with self.assertRaisesRegex(ValueError, f"match-test.json: .*{message}"):
                        runner["read_stopped_match"](path, "wall_timeout", 300)
                    self.assertEqual(path.read_bytes(), raw)

    def test_invalid_checkpoint_does_not_mask_a_user_interrupt(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = Namespace(benchmark=False, content=root, engine=root, seed=42, max_ticks=300,
                             isolate_bot_random=False, stop_at_objectives=False, checkpoint_ticks=None,
                             dotnet="dotnet", platform=None, timeout=1)
            profile = runner["MatchProfile"]("", "blitz.oramap", "normal/russia/2")
            process = MagicMock()
            process.wait.side_effect = [KeyboardInterrupt, 0]
            process.poll.return_value = None
            checkpoint = root / "interval-2/match-test.json"

            def open_engine(*unused_args, **unused_kwargs):
                checkpoint.write_bytes(b'{"version": 1')
                process.__enter__.return_value = process
                return process

            with patch("subprocess.Popen", side_effect=open_engine) as spawn, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(KeyboardInterrupt):
                    runner["run_match"](args, root, 2, profile)
            spawn.assert_called_once()
            process.terminate.assert_called_once()
            self.assertIn("Could not finalize interrupted checkpoint", errors.getvalue())
            self.assertEqual(checkpoint.read_bytes(), b'{"version": 1')

    def test_failed_publication_leaves_no_final_logs_and_preserves_the_archive(self):
        export = runner["export_matrix_pair"]
        recordings = []
        for attack in (100, 200):
            run = match(attack, 300)
            run["setup"]["mapUid"] = "a" * 40
            recordings.append((run, json.dumps(run).encode()))
        with TemporaryDirectory() as directory:
            viewer = Path(directory)
            first = export(viewer, "pair-001/first-attempt", (2, 4), recordings, False)
            pair_directory = viewer / "pair-001"
            archive = {viewer / record["log"]: data for record, (_, data) in zip(first["runs"], recordings)}
            for method in ("write_bytes", "replace"):
                original = getattr(Path, method)

                def fail_second_log(path, argument):
                    if path.name == "interval-4.json":
                        raise OSError("injected publication failure")
                    return original(path, argument)

                with self.subTest(method=method), patch.object(Path, method, fail_second_log):
                    with self.assertRaisesRegex(OSError, "injected publication failure"):
                        export(viewer, "pair-001", (2, 4), recordings, True)
                self.assertEqual(list(pair_directory.iterdir()), [pair_directory / "first-attempt"])
                for path, data in archive.items():
                    self.assertEqual(path.read_bytes(), data)

            replace = Path.replace

            def interrupt_after_promotion(path, destination):
                replace(path, destination)
                raise KeyboardInterrupt

            with patch.object(Path, "replace", interrupt_after_promotion):
                with self.assertRaises(KeyboardInterrupt):
                    export(viewer, "pair-001", (2, 4), recordings, True)
            self.assertEqual(list(pair_directory.iterdir()), [pair_directory / "first-attempt"])

            finished = export(viewer, "pair-001", (2, 4), recordings, True)
            self.assertEqual(finished["status"], "completed")
            for record, (_, data) in zip(finished["runs"], recordings):
                self.assertEqual((viewer / record["log"]).read_bytes(), data)
                self.assertEqual(record["sha256"], hashlib.sha256(data).hexdigest())

    def test_pair_rollback_retries_a_temporarily_held_promoted_log(self):
        export = runner["export_matrix_pair"]
        run = match(100, 300)
        run["setup"]["mapUid"] = "a" * 40
        data = json.dumps(run).encode()
        original_replace = Path.replace
        original_unlink = Path.unlink
        failure = PermissionError(errno.EACCES, "publication denied")
        cleanup_attempts = []

        with TemporaryDirectory() as directory:
            viewer = Path(directory)
            pair_directory = viewer / "pair-001"
            first_log = pair_directory / "interval-2.json"

            def fail_second_promotion(path, destination):
                if path.name == "interval-4.json":
                    raise failure
                return original_replace(path, destination)

            def hold_promoted_log(path, *args, **options):
                if path == first_log:
                    self.assertEqual(path.read_bytes(), data)
                    cleanup_attempts.append(path)
                    if len(cleanup_attempts) <= 2:
                        raise OSError(errno.EBUSY, "promoted log temporarily busy")
                return original_unlink(path, *args, **options)

            with patch.object(Path, "replace", fail_second_promotion), \
                    patch.object(Path, "unlink", hold_promoted_log), patch("time.sleep") as sleep:
                with self.assertRaises(OSError) as raised:
                    export(viewer, "pair-001", (2, 4), [(run, data)] * 2, True)

            self.assertIs(raised.exception, failure)
            self.assertEqual(len(cleanup_attempts), 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(list(pair_directory.iterdir()), [])

    def test_pair_rollback_keeps_interrupt_and_removes_other_promoted_log(self):
        export = runner["export_matrix_pair"]
        run = match(100, 300)
        run["setup"]["mapUid"] = "a" * 40
        data = json.dumps(run).encode()
        original_replace = Path.replace
        original_unlink = Path.unlink
        with TemporaryDirectory() as directory:
            viewer = Path(directory)
            pair_directory = viewer / "pair-001"
            first_log = pair_directory / "interval-2.json"
            second_log = pair_directory / "interval-4.json"

            def interrupt_second_promotion(path, destination):
                original_replace(path, destination)
                if destination == second_log:
                    raise KeyboardInterrupt

            def hold_first_log(path, *args, **options):
                if path == first_log:
                    raise OSError(errno.EBUSY, "first log is still busy")
                return original_unlink(path, *args, **options)

            with patch.object(Path, "replace", interrupt_second_promotion), \
                    patch.object(Path, "unlink", hold_first_log), patch("time.sleep"), \
                    redirect_stderr(io.StringIO()) as errors, self.assertRaises(KeyboardInterrupt):
                export(viewer, "pair-001", (2, 4), [(run, data)] * 2, True)

            self.assertIn(str(first_log), errors.getvalue())
            self.assertIn("first log is still busy", errors.getvalue())
            self.assertEqual(list(pair_directory.iterdir()), [first_log])

    def test_matrix_saves_each_pair_and_continues_after_failure(self):
        runner_matrix = runner["run_matrix"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "bin" / "OpenRA.Game.dll"
            binary.parent.mkdir()
            binary.write_bytes(b"test engine")
            args = Namespace(
                engine=root, output=root, seeds=[42, 43], seed=42,
                maps=["blitz.oramap", "warwind.oramap"], map=None,
                intervals=[2, 4], max_ticks=300, timeout=120, opponent="normal",
                benchmark=False, bot="rush", difficulty="classic-normal", isolate_bot_random=True, stop_at_objectives=False, platform=None, retry_timeout=None, checkpoint_ticks=250,
            )

            def run_case(pair, session):
                if pair.map == "blitz.oramap" and pair.seed == 42:
                    raise RuntimeError("test failure")
                first = match(100, 300)
                second = match(None if pair.map == "blitz.oramap" else 200, 300)
                recordings = []
                for interval, run in zip(args.intervals, (first, second)):
                    if pair.map == "blitz.oramap":
                        run["economy"] = {"samples": [], "jobs": []}
                    run["setup"]["mapUid"] = "a" * 40
                    folder = session / f"interval-{interval}"
                    recordings.append(write_test_recording(folder, run))
                    if interval == 2 and pair.map == "warwind.oramap":
                        (folder / "match-test 2.json").write_text("copy added by folder sync", encoding="utf-8")
                return True, recordings

            output = io.StringIO()
            with patch.dict(runner_matrix.__globals__, {"run_session": run_case}), \
                    redirect_stdout(output), redirect_stderr(io.StringIO()):
                self.assertEqual(runner_matrix(args), 1)
            self.assertIn("3/4 pairs completed, 2 with a shared combat cutoff and "
                          "1 with a shared production cutoff.", output.getvalue())

            manifest, = root.glob("matrix-*/viewer/summary.json")
            summary = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertIn("OpenRA.Game.dll", summary["buildSha256"])
            self.assertRegex(summary["batchId"], r"^[0-9a-f]{32}$")
            self.assertEqual(summary["requestedCheckpointTicks"], 250)
            failed, no_attack, first, second = summary["pairs"]
            self.assertEqual(failed["status"], "failed")
            self.assertIn("test failure", failed["error"])
            self.assertEqual(no_attack["status"], "completed")
            self.assertIsNone(no_attack["commonFollowUpMs"])
            self.assertEqual(no_attack["commonProductionMs"], 6000)
            self.assertIsNone(no_attack["runs"][1]["firstAttackMs"])
            self.assertEqual([entry["seed"] for entry in (first, second)], [42, 43])
            self.assertEqual(first["commonFollowUpMs"], 2000)
            for record in first["runs"]:
                source = manifest.parents[1] / f"{first['directory']}/interval-{record['interval']}/match-test.json"
                exported = (manifest.parent / record["log"]).read_bytes()
                self.assertEqual(exported, source.read_bytes())
                self.assertEqual(record["sha256"], hashlib.sha256(exported).hexdigest())


    def test_matrix_retries_a_recorded_timeout_and_keeps_the_first_attempt(self):
        runner_matrix = runner["run_matrix"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = Namespace(
                engine=root, output=root, seeds=[42], seed=42, maps=None, map="warwind.oramap",
                intervals=[2, 4], max_ticks=300, timeout=120, retry_timeout=200,
                opponent="normal", benchmark=False, bot="rush", difficulty="classic-normal", isolate_bot_random=True, stop_at_objectives=False, platform=None, checkpoint_ticks=None,
            )
            calls = []

            def run_case(pair, session):
                calls.append(pair.timeout)
                first = match(100, 300)
                second = match(200, 290 if pair.timeout == 120 else 300)
                if pair.timeout == 120:
                    second["observation"]["stopReason"] = "wall_timeout"
                recordings = []
                for interval, run in zip(args.intervals, (first, second)):
                    run["setup"]["mapUid"] = "a" * 40
                    folder = session / f"interval-{interval}"
                    recordings.append(write_test_recording(folder, run))
                return pair.timeout == 200, recordings

            with patch.dict(runner_matrix.__globals__, {"run_session": run_case}), redirect_stdout(io.StringIO()):
                self.assertEqual(runner_matrix(args), 0)

            manifest, = root.glob("matrix-*/viewer/summary.json")
            result, = json.loads(manifest.read_text(encoding="utf-8"))["pairs"]
            self.assertEqual(calls, [120, 200])
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["firstAttempt"]["observations"][1]["stopReason"], "wall_timeout")
            self.assertEqual(result["commonFollowUpMs"], 2000)
            attempt = result["firstAttempt"]
            self.assertEqual((attempt["status"], attempt["commonFollowUpMs"]), ("incomplete", 1800))
            for record in attempt["runs"]:
                archived = (manifest.parent / record["log"]).read_bytes()
                original = manifest.parents[1] / f"pair-001/interval-{record['interval']}/match-test.json"
                self.assertEqual(archived, original.read_bytes())
                self.assertEqual(record["sha256"], hashlib.sha256(archived).hexdigest())
            self.assertTrue((manifest.parents[1] / "pair-001/interval-4/match-test.json").is_file())
            self.assertTrue((manifest.parents[1] / "pair-001/retry/interval-4/match-test.json").is_file())

    def test_wall_timeout_without_checkpoint_is_distinct_from_bad_recordings(self):
        timeout_error = runner["MissingCheckpointTimeout"]
        cases = (
            (True, (), timeout_error),
            (False, (), RuntimeError),
            (True, ("match-" + "a" * 32 + " 1.json",), RuntimeError),
            (True, ("match-a.json", "match-b.json"), RuntimeError),
            (True, ("match-a.json",), ValueError),
        )
        for timed_out, names, expected in cases:
            with self.subTest(timed_out=timed_out, names=names), TemporaryDirectory() as directory:
                root = Path(directory)
                args = Namespace(benchmark=False, content=root, engine=root, seed=42, max_ticks=300,
                                 isolate_bot_random=False, stop_at_objectives=False, checkpoint_ticks=250,
                                 dotnet="dotnet", platform=None, timeout=1)
                profile = runner["MatchProfile"]("", "blitz.oramap", "normal/russia/2")
                process = MagicMock()
                process.__enter__.return_value = process
                process.returncode = -15 if timed_out else 0
                process.poll.return_value = process.returncode
                if timed_out:
                    process.wait.side_effect = subprocess.TimeoutExpired("OpenRA", 1)

                def open_engine(*unused_args, **unused_kwargs):
                    for name in names:
                        (root / "interval-2" / name).write_bytes(b"invalid JSON")
                    return process

                with patch("subprocess.Popen", side_effect=open_engine), redirect_stdout(io.StringIO()):
                    with self.assertRaises(expected) as error:
                        runner["run_match"](args, root, 2, profile)
                self.assertIs(type(error.exception), expected)

    def test_matrix_retries_without_a_checkpoint_and_records_both_outcomes(self):
        runner_matrix = runner["run_matrix"]
        for retry_timeout, retry_fails in ((None, False), (200, False), (200, True)):
            with self.subTest(retry_timeout=retry_timeout, retry_fails=retry_fails), TemporaryDirectory() as directory:
                root = Path(directory)
                args = Namespace(
                    engine=root, output=root, seed=42, seeds=[42], maps=["warwind.oramap"], map=None,
                    intervals=[2, 4], max_ticks=300, timeout=120, retry_timeout=retry_timeout,
                    opponent="normal", benchmark=False, bot="rush", difficulty="classic-normal",
                    isolate_bot_random=True, stop_at_objectives=False, platform=None, checkpoint_ticks=250,
                )
                calls = []

                def run_case(pair, session):
                    calls.append(pair.timeout)
                    if session.name != "retry":
                        raise runner["MissingCheckpointTimeout"](2, session / "interval-2/openra.log")

                    manifest, = root.glob("matrix-*/viewer/summary.json")
                    published, = json.loads(manifest.read_bytes())["pairs"]
                    self.assertEqual(published["status"], "running")
                    self.assertEqual(published["firstAttempt"], {
                        "status": "failed", "error": "The 2-tick run timed out before writing a checkpoint.",
                    })
                    self.assertNotIn("runs", published)
                    if retry_fails:
                        raise runner["MissingCheckpointTimeout"](4, session / "interval-4/openra.log")

                    recordings = []
                    for interval, attack in ((2, 100), (4, 200)):
                        run = match(attack, 300)
                        run["setup"].update(mapUid="a" * 40, seed=42, botTickInterval=interval,
                                            botRandomSeed=-43, opponent="normal/russia/2")
                        run["observation"].update(exact=True, tickLimit=300)
                        recordings.append(write_test_recording(session / f"interval-{interval}", run))
                    return True, recordings

                with patch.dict(runner_matrix.__globals__, {"run_session": run_case}), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(runner_matrix(args), int(not retry_timeout or retry_fails))
                manifest, = root.glob("matrix-*/viewer/summary.json")
                result, = json.loads(manifest.read_bytes())["pairs"]
                self.assertEqual(calls, [120, 200] if retry_timeout else [120])
                self.assertEqual("firstAttempt" in result, bool(retry_timeout))
                self.assertFalse(list(manifest.parent.glob("pair-001/first-attempt/*")))
                if retry_timeout and not retry_fails:
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(len(result["runs"]), 2)
                else:
                    self.assertEqual(result["status"], "failed")
                    self.assertNotIn("runs", result)
                    self.assertIn("4-tick run timed out" if retry_fails else "2-tick run timed out", result["error"])

    def test_failed_retry_keeps_the_first_attempt_available_in_the_viewer(self):
        runner_matrix = runner["run_matrix"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = Namespace(
                engine=root, output=root, seed=42, seeds=[42], maps=["warwind.oramap"], map=None,
                intervals=[2, 4], max_ticks=300, timeout=120, retry_timeout=200, opponent="normal",
                benchmark=False, bot="rush", difficulty="classic-normal", isolate_bot_random=True, stop_at_objectives=False,
                platform=None, checkpoint_ticks=250,
            )

            def run_case(pair, session):
                if session.name == "retry":
                    raise RuntimeError("Client failed to start.")
                a, b = match(100, 300), match(200, 290)
                b["observation"].update(stopReason="wall_timeout", exact=False)
                a["observation"]["exact"] = True
                recordings = []
                for interval, run in zip(pair.intervals, (a, b)):
                    run["version"] = 1
                    run["setup"].update(mapUid="a" * 40, seed=42, botTickInterval=interval,
                                        botRandomSeed=-43, opponent="normal/russia/2")
                    run["observation"]["tickLimit"] = 300
                    folder = session / f"interval-{interval}"
                    recordings.append(write_test_recording(folder, run))
                return False, recordings

            with patch.dict(runner_matrix.__globals__, {"run_session": run_case}), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(runner_matrix(args), 1)
            self.assertIn("retaining first-attempt logs", errors.getvalue())

            manifest, = root.glob("matrix-*/viewer/summary.json")
            result, = json.loads(manifest.read_bytes())["pairs"]
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(result["retryError"], "Client failed to start.")
            self.assertEqual(result["commonFollowUpMs"], 1800)
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main(["--verify-matrix", str(manifest.parent), "--csv"]), 1)
            self.assertIn(",incomplete,verified,2,4,2000,4000,1800", output.getvalue())
            self.assertEqual(errors.getvalue(), "")


class CheckpointOptionTests(unittest.TestCase):
    def test_explicit_checkpoint_option_takes_precedence_over_environment(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "ra/v2").mkdir(parents=True)
            (root / "bin").mkdir()
            (root / "bin/OpenRA.dll").touch()
            args = [str(root), "--content", str(root), "--output", str(root), "--seeds", "42"]
            with patch.dict(os.environ, {"OPENRA_OBSERVATORY_CHECKPOINT_TICKS": "+000250"}), \
                    patch.dict(main.__globals__, {"run_matrix": lambda config: config.checkpoint_ticks}), \
                    patch("shutil.which", return_value="/dotnet"):
                self.assertEqual(main(args), 250)
                self.assertEqual(main(args + ["--checkpoint-ticks", "125"]), 125)
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                    main(args + ["--checkpoint-ticks", "24"])
                self.assertEqual(result.exception.code, 2)


class MatrixVerificationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.viewer = Path(folder.name)
        self.summary = {"version": 1, "intervals": [2, 4], "maxTicks": 300,
                        "buildSha256": {"OpenRA.dll": "a" * 64}, "timeoutSeconds": 120,
                        "opponent": "normal", "isolatedBotRandom": True,
                        "pairs": [{"map": "warwind.oramap", "seed": 42, "status": "completed",
                                   "commonFollowUpMs": 2000, "runs": []}]}
        self.pair = self.summary["pairs"][0]
        for interval, attack in ((2, 100), (4, 200)):
            run = match(attack, 300)
            run["version"] = 1
            run["setup"].update(seed=42, mapUid="a" * 40, opponent="normal/russia/2",
                                botRandomSeed=-43, botTickInterval=interval)
            run["observation"].update(exact=True, tickLimit=300)
            record = {"interval": interval, "mapUid": run["setup"]["mapUid"],
                      "firstAttackTick": attack, "firstAttackMs": attack * 20,
                      "observation": run["observation"], "log": f"pair-001/interval-{interval}.json"}
            self.pair["runs"].append(record)
            self.write_log(record, run)

    def write_log(self, record, run):
        path = self.viewer / record["log"]
        path.parent.mkdir(exist_ok=True)
        data = json.dumps(run).encode("utf-8")
        path.write_bytes(data)
        record["sha256"] = hashlib.sha256(data).hexdigest()

    def verify(self, *flags):
        (self.viewer / "summary.json").write_text(json.dumps(self.summary), encoding="utf-8")
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(["--verify-matrix", str(self.viewer), *flags])
        return code, output.getvalue(), errors.getvalue()

    def test_verifies_portable_matrix_and_exports_csv(self):
        code, output, errors = self.verify("--csv")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("warwind.oramap,42,completed,verified,2,4,2000,4000,2000", output)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([f"--verify-matrix={self.viewer}"]), 0)

    def test_production_csv_uses_each_attempts_own_shared_endpoint(self):
        first = self.timeout_attempt("first", 290)
        first["observations"] = [record["observation"] for record in first["runs"]]
        self.pair["firstAttempt"] = first
        for record in [*first["runs"], *self.pair["runs"]]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            end = run["observation"]["observedThroughTick"]
            run["economy"] = {
                "samples": [{"tick": 100, "productionPaid": 400, "productionRefunded": 0},
                            {"tick": end, "productionPaid": 600, "productionRefunded": 50}],
                "jobs": [{"queuedAt": 100, "completedAt": 290 if end == 290 else 300}],
            }
            self.write_log(record, run)

        first["commonProductionMs"] = 5800
        self.pair["commonProductionMs"] = 6000
        code, output, errors = self.verify("--production-csv")
        self.assertEqual((code, errors), (0, ""))
        archived_a, archived_b, final_a, final_b = list(csv.DictReader(io.StringIO(output)))
        self.assertEqual((archived_a["attempt"], archived_b["attempt_status"]), ("First attempt", "incomplete"))
        self.assertEqual((archived_a["shared_production_ms"], archived_b["shared_provisional"]), ("5800", "True"))
        self.assertEqual((archived_a["recorded_sample_ms"], archived_a["shared_sample_ms"]), ("6000", "2000"))
        self.assertEqual((archived_a["shared_completed"], archived_b["shared_completed"]), ("0", "1"))
        self.assertEqual((final_a["attempt"], final_b["attempt_status"]), ("Current", "completed"))
        self.assertEqual((final_a["shared_production_ms"], final_b["shared_provisional"]), ("6000", "False"))
        self.assertEqual((final_a["shared_completed"], final_b["shared_completed"]), ("1", "1"))

        first["commonProductionMs"] = 6000
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("First attempt: Shared production cutoff differs", errors)

    def test_production_csv_uses_blanks_for_unrecorded_production(self):
        record = self.pair["runs"][0]
        run = json.loads((self.viewer / record["log"]).read_bytes())
        run["economy"] = {"samples": [{"tick": 100, "productionPaid": 0, "productionRefunded": 0}], "jobs": []}
        self.write_log(record, run)
        code, output, errors = self.verify("--production-csv")
        self.assertEqual((code, errors), (0, ""))
        a, b = list(csv.DictReader(io.StringIO(output)))
        self.assertEqual((a["recorded_queued"], b["recorded_queued"]), ("0", ""))
        self.assertEqual((a["shared_production_ms"], b["shared_paid"]), ("", ""))

        run["economy"]["samples"].append({"tick": 90, "productionPaid": 0, "productionRefunded": 0})
        self.write_log(record, run)
        code, output, errors = self.verify("--production-csv")
        self.assertEqual(code, 1)
        self.assertIn("Invalid production checkpoint", errors)
        self.assertEqual(list(csv.DictReader(io.StringIO(output))), [])

    def test_production_csv_reports_fallback_only_once(self):
        first = self.timeout_attempt("first", 290)
        first["observations"] = [record["observation"] for record in first["runs"]]
        retry_error = r"Client failed to start. See C:\OpenRA runs\retry\openra.log."
        self.pair.update(first, firstAttempt=first, retryError=retry_error)
        code, output, errors = self.verify()
        self.assertEqual((code, errors), (1, ""))
        self.assertIn("  Retry failed. Client failed to start.\n", output)
        self.assertNotIn("OpenRA runs", output)
        code, output, errors = self.verify("--production-csv")
        self.assertEqual((code, errors), (1, ""))
        self.assertEqual([row["attempt"] for row in csv.DictReader(io.StringIO(output))],
                         ["First attempt", "First attempt"])

    def test_verifies_difficulty_against_both_logs(self):
        self.summary["difficulty"] = "classic-hard"
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("Match setup or endpoint differs", errors)

        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            run["setup"]["difficulty"] = "classic-hard"
            self.write_log(record, run)
        self.assertEqual(self.verify()[0], 0)

        self.summary["difficulty"] = None
        with self.assertRaisesRegex(ValueError, "invalid Classic difficulty"):
            runner["parse_matrix_summary"](json.dumps(self.summary))

    def test_verifies_recorded_bot_profile_against_both_logs(self):
        self.summary["bot"] = "turtle"
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("Match setup or endpoint differs", errors)

        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            run["setup"]["botType"] = "turtle"
            self.write_log(record, run)
        self.assertEqual(self.verify()[0], 0)

        self.summary["bot"] = "unknown"
        with self.assertRaisesRegex(ValueError, "invalid recorded bot profile"):
            runner["parse_matrix_summary"](json.dumps(self.summary))

    def test_rejects_modified_log_and_stale_cutoff(self):
        self.pair["commonFollowUpMs"] += 20
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("First attack or shared cutoff differs", errors)

        record = self.pair["runs"][0]
        path = self.viewer / record["log"]
        path.write_bytes(path.read_bytes() + b" ")
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("SHA-256 mismatch", errors)

    def test_verify_checks_archived_first_attempt_even_while_retry_runs(self):
        attempt = {"status": "incomplete", "commonFollowUpMs": 1800, "runs": []}
        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            archived = {**record, "log": "first-attempt/" + Path(record["log"]).name}
            if archived["interval"] == 4:
                run["observation"].update(stopReason="wall_timeout", exact=False, observedThroughTick=290)
            archived["observation"] = run["observation"]
            self.write_log(archived, run)
            attempt["runs"].append(archived)
        attempt["observations"] = [record["observation"] for record in attempt["runs"]]
        self.pair["firstAttempt"] = attempt
        self.assertEqual(self.verify()[0], 0)
        self.pair["status"] = "running"
        self.assertEqual(self.verify()[2], "")

        log = self.viewer / attempt["runs"][1]["log"]
        log.write_bytes(log.read_bytes() + b" ")
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("First attempt: SHA-256 mismatch", errors)

    def test_reports_valid_partial_log_and_pending_pair(self):
        record = self.pair["runs"][1]
        run = json.loads((self.viewer / record["log"]).read_bytes())
        run["events"] = []
        run["observation"].update(stopReason="wall_timeout", exact=False, observedThroughTick=170)
        record.update(observation=run["observation"], firstAttackTick=None, firstAttackMs=None)
        self.write_log(record, run)
        self.pair.update(status="incomplete", commonFollowUpMs=None)
        self.summary["pairs"].append({"map": "blitz.oramap", "seed": 43, "status": "pending"})
        code, output, errors = self.verify()
        self.assertEqual((code, errors), (1, ""))
        self.assertIn("incomplete (verified, no shared cutoff)", output)
        self.assertIn("pending (no pair)", output)

        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            run["economy"] = {"samples": [], "jobs": []}
            self.write_log(record, run)
        self.pair["commonProductionMs"] = 3400
        source = {**self.pair, "runs": []}
        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            archive_record = {**record, "log": "source/" + Path(record["log"]).name}
            self.write_log(archive_record, run)
            source["runs"].append(archive_record)
        self.pair["sourceAttempt"] = source
        code, output, errors = self.verify()
        self.assertEqual((code, errors), (1, ""))
        self.assertIn("incomplete (verified, 3.40 s shared production cutoff (provisional))", output)
        self.assertIn("Source attempt: verified, 3.40 s shared production cutoff (provisional)", output)

    def test_natural_ending_verifies_at_its_exact_observation_endpoint(self):
        record = self.pair["runs"][0]
        run = json.loads((self.viewer / record["log"]).read_bytes())
        run["observation"].update(stopReason="match_ended", observedThroughTick=150)
        record["observation"] = run["observation"]
        self.pair["commonFollowUpMs"] = 1000
        self.write_log(record, run)
        code, output, errors = self.verify()
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("1.00 s shared cutoff", output)

        run["observation"]["exact"] = False
        self.write_log(record, run)
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("Completed match endpoint is not exact", errors)

    def test_verifies_objective_stop_and_requires_matching_opt_in(self):
        self.summary["stopAtObjectives"] = True
        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            run["setup"]["stopAtObjectives"] = True
            if record["interval"] == 2:
                run["observation"].update(stopReason="objectives_resolved", observedThroughTick=150)
                record["observation"] = run["observation"]
            self.write_log(record, run)

        self.pair["commonFollowUpMs"] = 1000
        code, output, errors = self.verify()
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("1.00 s shared cutoff", output)

        self.summary["stopAtObjectives"] = False
        self.assertIn("Match setup or endpoint differs", self.verify()[2])
        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            del run["setup"]["stopAtObjectives"]
            self.write_log(record, run)
        self.assertIn("Objective endpoint requires objective stopping", self.verify()[2])

    def test_rejects_tick_limit_stop_when_no_limit_was_configured(self):
        self.summary["maxTicks"] = 0
        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            run["observation"].pop("tickLimit")
            record["observation"] = run["observation"]
            self.write_log(record, run)
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("endpoint is inconsistent with the configured tick limit", errors)

    def test_rejects_an_external_log_path_before_reading(self):
        self.pair["runs"][0]["log"] = "../interval-2.json"
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("Log path must be relative to the viewer folder", errors)

    def test_compares_verified_bytes_despite_different_checkpoint_requests(self):
        self.summary["requestedCheckpointTicks"] = 25
        self.assertEqual(self.verify()[0], 0)
        with TemporaryDirectory() as directory:
            candidate = Path(directory) / "viewer"
            shutil.copytree(self.viewer, candidate)
            manifest_path = candidate / "summary.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["requestedCheckpointTicks"] = 250
            manifest["difficulty"] = "classic-normal"
            manifest["bot"] = "rush"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            flags = ["--compare-matrices", str(self.viewer), str(candidate)]
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(flags), 0)
            self.assertIn("2/2 match logs byte-identical.", output.getvalue())

            record = manifest["pairs"][0]["runs"][1]
            log = candidate / record["log"]
            data = log.read_bytes() + b" "
            log.write_bytes(data)
            record["sha256"] = hashlib.sha256(data).hexdigest()
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(flags), 1)
            self.assertIn("interval 4: different JSON", output.getvalue())
            self.assertIn("1/2 match logs byte-identical.", output.getvalue())

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([*flags, "--details"]), 1)
            self.assertIn("JSON values match. The original bytes differ.", output.getvalue())

            decoded = json.loads(data)
            decoded["label"] = "Changed match label"
            decoded["testMarker"] = None
            data = json.dumps(decoded).encode("utf-8")
            log.write_bytes(data)
            record["sha256"] = hashlib.sha256(data).hexdigest()
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([*flags, "--details"]), 1)
            self.assertIn("Changed fields: label, testMarker", output.getvalue())

            manifest["difficulty"] = "classic-hard"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit) as result:
                main(flags)
            self.assertEqual(result.exception.code, 1)
            self.assertIn("Matrix settings differ: difficulty", errors.getvalue())

            manifest.update(difficulty="classic-normal", bot="naval")
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit) as result:
                main(flags)
            self.assertEqual(result.exception.code, 1)
            self.assertIn("Matrix settings differ: bot", errors.getvalue())

    def test_verifies_and_exports_only_requested_pairs(self):
        self.summary["pairs"].append({"map": "blitz.oramap", "seed": 7, "status": "running"})
        code, output, errors = self.verify("--pair", "warwind.oramap", "42", "--production-csv")
        self.assertEqual((code, errors), (0, ""))
        rows = list(csv.DictReader(io.StringIO(output)))
        self.assertEqual([(row["map"], row["seed"]) for row in rows], [("warwind.oramap", "42")] * 2)

        code, output, errors = self.verify("--pair", "blitz.oramap", "7")
        self.assertEqual((code, errors), (1, ""))
        self.assertEqual(output.strip(), "blitz.oramap seed 7: running (no pair)")

        code, output, errors = self.verify("--pair", "ore-gardens.oramap", "43")
        self.assertEqual((code, output), (1, ""))
        self.assertIn("Missing requested pairs: ore-gardens.oramap seed 43", errors)

    def test_compares_selected_pairs_in_different_or_unfinished_matrices(self):
        self.assertEqual(self.verify()[0], 0)
        with TemporaryDirectory() as directory:
            candidate = Path(directory) / "viewer"
            shutil.copytree(self.viewer, candidate)
            manifest = candidate / "summary.json"
            summary = json.loads(manifest.read_bytes())
            extra = {"map": "blitz.oramap", "seed": 7, "status": "running"}
            summary["pairs"].append(extra)
            manifest.write_text(json.dumps(summary), encoding="utf-8")
            flags = ["--compare-matrices", str(self.viewer), str(candidate)]
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([*flags, "--pair", "warwind.oramap", "42"]), 0)
            self.assertIn("2/2 match logs byte-identical.", output.getvalue())
            for options, expected in [
                ([], "must occur once and be completed"),
                (["--pair", "blitz.oramap", "7"], "Missing requested pairs"),
                (["--pair", "blitz.oramap", "invalid"], "Invalid --pair selection"),
                (["--pair", "warwind.oramap", "42"] * 2, "must be unique"),
            ]:
                errors = io.StringIO()
                with redirect_stderr(errors), self.assertRaises(SystemExit):
                    main([*flags, *options])
                self.assertIn(expected, errors.getvalue())

            summary["pairs"].append(summary["pairs"][0])
            manifest.write_text(json.dumps(summary), encoding="utf-8")
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit):
                main([*flags, "--pair", "warwind.oramap", "42"])
            self.assertIn("must occur once and be completed", errors.getvalue())

    def test_retry_archives_verified_source_logs_and_reruns_damaged_sources(self):
        record = self.pair["runs"][1]
        run = json.loads((self.viewer / record["log"]).read_bytes())
        run["observation"].update(stopReason="wall_timeout", exact=False, observedThroughTick=290)
        record["observation"] = run["observation"]
        self.write_log(record, run)
        self.pair.update(status="incomplete", commonFollowUpMs=1800, commonProductionMs=None)
        self.assertEqual(self.verify()[2], "")
        retry_input = runner["prepare_matrix_retry"]
        options = Namespace(retry_matrix=self.viewer, timeout=120, platform=None, checkpoint_ticks=None)
        launches, _, attempts = retry_input(options)
        self.assertEqual(launches, [("warwind.oramap", 42)])
        self.assertEqual(set(attempts), set(launches))

        with TemporaryDirectory() as directory:
            output = Path(directory)
            archived = runner["copy_source_attempt"](output, "pair-001", self.viewer.resolve(), attempts[launches[0]][0])
            self.assertEqual(archived["commonFollowUpMs"], 1800)
            self.assertIsNone(archived["commonProductionMs"])
            for previous, copied in zip(self.pair["runs"], archived["runs"]):
                self.assertEqual((output / copied["log"]).read_bytes(), (self.viewer / previous["log"]).read_bytes())
            runner["verify_archived_attempts"](output.resolve(), self.summary, {"seed": 42, "sourceAttempt": archived})

        with TemporaryDirectory() as directory:
            output = Path(directory)
            write_bytes = Path.write_bytes

            def fail_second_log(path, data):
                if path.name == "interval-4.json":
                    raise OSError("Could not write second log.")
                return write_bytes(path, data)

            with patch.object(Path, "write_bytes", fail_second_log), self.assertRaises(OSError):
                runner["copy_source_attempt"](output, "pair-001", self.viewer.resolve(), attempts[launches[0]][0])
            self.assertEqual(list((output / "pair-001").iterdir()), [])

            retries = []

            def hold_second_log(path, data):
                if path.name == "interval-4.json":
                    retries.append(path)
                    self.assertFalse((output / "pair-001/source-attempt").exists())
                    if len(retries) == 1:
                        write_bytes(path, data[:1])
                        raise BlockingIOError(errno.EAGAIN, "archive log temporarily busy")
                    self.assertEqual(path.read_bytes(), data[:1])
                return write_bytes(path, data)

            with patch.object(Path, "write_bytes", hold_second_log), patch("time.sleep") as sleep:
                archived = runner["copy_source_attempt"](output, "pair-001", self.viewer.resolve(),
                                                         attempts[launches[0]][0])
            self.assertEqual(len(retries), 2)
            sleep.assert_called_once()
            runner["verify_archived_attempts"](output.resolve(), self.summary, {"seed": 42, "sourceAttempt": archived})
            self.assertEqual(list((output / "pair-001").iterdir()), [output / "pair-001/source-attempt"])

        changed = self.viewer / record["log"]
        changed.write_bytes(changed.read_bytes() + b" ")
        with redirect_stderr(io.StringIO()) as errors:
            retry_launches, _, retry_attempts = retry_input(options)
        self.assertEqual(retry_launches, launches)
        self.assertEqual(retry_attempts, {})
        self.assertIn("source logs could not be archived", errors.getvalue())

    def test_resume_uses_archived_logs_when_the_retry_was_interrupted(self):
        record = self.pair["runs"][1]
        run = json.loads((self.viewer / record["log"]).read_bytes())
        run["observation"].update(stopReason="wall_timeout", exact=False, observedThroughTick=290)
        record["observation"] = run["observation"]
        self.write_log(record, run)
        records = self.pair.pop("runs")
        self.pair.update(status="interrupted", firstAttempt={
            "status": "incomplete", "runs": records, "commonFollowUpMs": 1800,
            "observations": [r["observation"] for r in records],
        })
        self.assertEqual(self.verify()[2], "")
        options = Namespace(retry_matrix=self.viewer, timeout=120, platform=None, checkpoint_ticks=None)
        launches, _, attempts = runner["prepare_matrix_retry"](options)
        self.assertEqual(launches, [("warwind.oramap", 42)])
        self.assertEqual(attempts[launches[0]], [self.pair["firstAttempt"]])

    def timeout_attempt(self, directory, tick):
        attempt = {"status": "incomplete", "commonFollowUpMs": (tick - 200) * 20, "runs": []}
        for record in self.pair["runs"]:
            match_log = json.loads((self.viewer / record["log"]).read_bytes())
            archived = {**record, "log": f"{directory}/{Path(record['log']).name}"}
            if archived["interval"] == 4:
                match_log["observation"].update(stopReason="wall_timeout", exact=False, observedThroughTick=tick)
            archived["observation"] = match_log["observation"]
            self.write_log(archived, match_log)
            attempt["runs"].append(archived)
        return attempt

    def arrange_retry_history(self):
        older = self.timeout_attempt("oldest", 280)
        source = self.timeout_attempt("source", 285)
        first = self.timeout_attempt("first", 290)
        first["observations"] = [run["observation"] for run in first["runs"]]
        self.pair.update(status="interrupted", earlierAttempts=[older], sourceAttempt=source, firstAttempt=first)
        del self.pair["runs"]
        (self.viewer / "summary.json").write_text(json.dumps(self.summary), encoding="utf-8")
        return older, source, first

    def interrupt_retry(self, **replacements):
        engine = self.viewer / "engine"
        (engine / "ra/v2").mkdir(parents=True)
        (engine / "bin").mkdir()
        (engine / "bin/OpenRA.dll").touch()
        output = self.viewer / "output"
        args = [str(engine), "--content", str(engine), "--output", str(output),
                "--retry-matrix", str(self.viewer)]
        with patch.dict(main.__globals__, replacements), patch("shutil.which", return_value="/dotnet"), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 130)
        manifest, = output.glob("matrix-*/viewer/summary.json")
        return manifest.parent.resolve(), json.loads(manifest.read_bytes())

    def test_repeated_retry_preserves_and_reports_each_earlier_attempt(self):
        original = self.arrange_retry_history()
        code, output, errors = self.verify()
        self.assertEqual((code, errors), (1, ""))
        self.assertEqual(output.splitlines()[1:], [
            "  Earlier attempt 1: verified, 1.60 s shared cutoff (provisional)",
            "  Source attempt: verified, 1.70 s shared cutoff (provisional)",
            "  First attempt: verified, 1.80 s shared cutoff (provisional)",
        ])
        self.assertEqual(len(self.verify("--csv")[1].splitlines()), 2)

        viewer, summary = self.interrupt_retry(run_session=Mock(side_effect=KeyboardInterrupt))
        entry, = summary["pairs"]
        copied_history = [*entry["earlierAttempts"], entry["sourceAttempt"]]
        self.assertEqual([item["commonFollowUpMs"] for item in copied_history], [1600, 1700, 1800])
        self.assertEqual(len({run["log"] for item in copied_history for run in item["runs"]}), 6)
        runner["verify_archived_attempts"](viewer, summary, entry)
        self.assertEqual(len(original), len(copied_history))
        for before, after in zip(original, copied_history):
            self.assertEqual(len(before["runs"]), len(after["runs"]))
            for original_log, copied_log in zip(before["runs"], after["runs"]):
                self.assertEqual((self.viewer / original_log["log"]).read_bytes(),
                                 (viewer / copied_log["log"]).read_bytes())

    def test_manual_resume_keeps_logless_failures_through_the_retry_chain(self):
        first = "The 2-tick run timed out before writing a checkpoint."
        second = "Retry failed. The 4-tick run timed out before writing a checkpoint."
        self.pair.update(status="failed", firstAttempt={"status": "failed", "error": first},
                         error=second + r" See C:\OpenRA runs\interval-4\openra.log.")
        del self.pair["runs"]
        manifest = self.viewer / "summary.json"
        manifest.write_text(json.dumps(self.summary), encoding="utf-8")
        original = manifest.read_bytes()

        viewer, summary = self.interrupt_retry(run_session=Mock(side_effect=KeyboardInterrupt))
        entry, = summary["pairs"]
        self.assertEqual(entry["priorFailures"], [first, second])
        self.assertNotIn("sourceAttempt", entry)
        self.assertEqual(list(viewer.iterdir()), [viewer / "summary.json"])
        self.assertEqual(manifest.read_bytes(), original)

        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--verify-matrix", str(viewer)]), 1)
        self.assertEqual(output.getvalue().splitlines()[1:], [
            f"  Prior failure 1: {first}",
            f"  Prior failure 2: {second}",
        ])
        options = Namespace(retry_matrix=viewer, timeout=None, platform=None, checkpoint_ticks=None)
        launches, _, histories = runner["prepare_matrix_retry"](options)
        self.assertEqual(histories[launches[0]], [first, second])

    def test_interruption_during_archiving_keeps_a_readable_manifest(self):
        self.arrange_retry_history()
        self.summary["pairs"].append({
            "map": "warwind.oramap", "seed": 43, "status": "failed",
            "error": "The 4-tick run timed out before writing a checkpoint.",
        })
        (self.viewer / "summary.json").write_text(json.dumps(self.summary), encoding="utf-8")
        copy_attempt = runner["copy_source_attempt"]

        def copy_until_interrupted(viewer, directory, source, attempt, folder):
            snapshot = runner["read_matrix_summary"](viewer)
            first, second = snapshot["pairs"]
            self.assertEqual(second["priorFailures"], [self.summary["pairs"][1]["error"]])
            if folder == "earlier-attempt-002":
                self.assertEqual(first["sourceAttempt"]["commonFollowUpMs"], 1600)
                self.assertNotIn("earlierAttempts", first)
                runner["verify_archived_attempts"](viewer, snapshot, first)
                raise KeyboardInterrupt
            return copy_attempt(viewer, directory, source, attempt, folder)

        viewer, summary = self.interrupt_retry(copy_source_attempt=copy_until_interrupted)
        entry, untouched = summary["pairs"]
        self.assertEqual(untouched["status"], "pending")
        self.assertEqual(untouched["priorFailures"], [self.summary["pairs"][1]["error"]])
        self.assertEqual(entry["status"], "interrupted")
        self.assertNotIn("earlierAttempts", entry)
        self.assertEqual(entry["sourceAttempt"]["commonFollowUpMs"], 1600)
        runner["verify_archived_attempts"](viewer, summary, entry)
        options = Namespace(retry_matrix=viewer, timeout=None, platform=None, checkpoint_ticks=None)
        launches, _, histories = runner["prepare_matrix_retry"](options)
        self.assertEqual(histories[launches[0]], [entry["sourceAttempt"]])
        self.assertEqual(histories[launches[1]], untouched["priorFailures"])

    def test_retry_recovers_an_archive_copied_before_the_summary_was_updated(self):
        self.arrange_retry_history()
        copy_attempt = runner["copy_source_attempt"]

        def interrupt_after_copy(viewer, directory, source, attempt, folder):
            archived = copy_attempt(viewer, directory, source, attempt, folder)
            if folder == "earlier-attempt-002":
                snapshot = runner["read_matrix_summary"](viewer)
                self.assertEqual(snapshot["pairs"][0]["pendingArchive"], archived)
                raise KeyboardInterrupt
            return archived

        viewer, summary = self.interrupt_retry(copy_source_attempt=interrupt_after_copy)
        entry, = summary["pairs"]
        published = entry["sourceAttempt"]
        pending = entry["pendingArchive"]
        self.assertEqual(published["commonFollowUpMs"], 1600)
        self.assertEqual(pending["commonFollowUpMs"], 1700)
        self.assertEqual(len(runner["verify_archived_attempts"](viewer, summary, entry)), 1)

        def verify_interrupted():
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--verify-matrix", str(viewer)]), 1)
            return output.getvalue()

        self.assertIn("Pending archive: verified, 1.70 s shared cutoff (provisional).", verify_interrupted())
        options = Namespace(retry_matrix=viewer, timeout=None, platform=None, checkpoint_ticks=None)
        launches, _, histories = runner["prepare_matrix_retry"](options)
        self.assertEqual(histories[launches[0]], [published, pending])

        log = viewer / pending["runs"][0]["log"]
        log.write_bytes(log.read_bytes() + b" ")
        with redirect_stderr(io.StringIO()) as errors:
            launches, _, histories = runner["prepare_matrix_retry"](options)
        self.assertEqual(histories[launches[0]], [published])
        self.assertIn("pending archive could not be recovered", errors.getvalue())
        self.assertIn("SHA-256 mismatch", errors.getvalue())
        output = verify_interrupted()
        self.assertIn("Pending archive: could not verify the copied logs.", output)
        self.assertIn("SHA-256 mismatch", output)

        entry["pendingArchive"] = {
            **pending, "runs": [{**record, "log": record["log"].replace("pair-001/", "pair-002/")}
                                for record in pending["runs"]],
        }
        runner["write_matrix_summary"](viewer, summary)
        with redirect_stderr(io.StringIO()) as errors:
            launches, _, histories = runner["prepare_matrix_retry"](options)
        self.assertEqual(histories[launches[0]], [published])
        self.assertIn("Pending archive paths do not match the pair and intervals", errors.getvalue())

        entry["pendingArchive"] = published
        runner["write_matrix_summary"](viewer, summary)
        launches, _, histories = runner["prepare_matrix_retry"](options)
        self.assertEqual(histories[launches[0]], [published])

    def test_retry_omits_a_corrupt_older_attempt_and_a_duplicate_fallback(self):
        older, source, first = self.arrange_retry_history()
        options = Namespace(retry_matrix=self.viewer, timeout=None, platform=None, checkpoint_ticks=None)
        corrupted = self.viewer / older["runs"][1]["log"]
        corrupted.write_bytes(corrupted.read_bytes() + b" ")
        code, _, errors = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("Earlier attempt 1: SHA-256 mismatch", errors)
        with redirect_stderr(io.StringIO()) as retry_errors:
            launches, _, recovered = runner["prepare_matrix_retry"](options)
        self.assertEqual(recovered[launches[0]], [source, first])
        self.assertIn("source logs could not be archived", retry_errors.getvalue())

        # A failed automatic retry publishes a second copy of its first attempt.
        fallback = {"status": "incomplete", "runs": [], "commonFollowUpMs": first["commonFollowUpMs"]}
        for record in first["runs"]:
            original_log = json.loads((self.viewer / record["log"]).read_bytes())
            copied = {**record, "log": "fallback/" + Path(record["log"]).name}
            self.write_log(copied, original_log)
            fallback["runs"].append(copied)
        retry_error = r"Client failed to start. See C:\OpenRA runs\retry\openra.log."
        self.pair.update(fallback, retryError=retry_error)
        self.assertEqual(self.verify()[0], 1)
        with redirect_stderr(io.StringIO()):
            _, _, recovered = runner["prepare_matrix_retry"](options)
        self.assertEqual(recovered[launches[0]], ["Retry failed. Client failed to start.", source, first])

    def test_rejects_invalid_optional_batch_identifier(self):
        self.assertEqual(self.verify()[0], 0)
        for identifier in (None, "f" * 31, "z" * 32, "f" * 32 + "\n"):
            with self.subTest(identifier=identifier):
                self.summary["batchId"] = identifier
                path = self.viewer / "summary.json"
                path.write_text(json.dumps(self.summary), encoding="utf-8")
                errors = io.StringIO()
                with redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
                    main(["--verify-matrix", str(self.viewer)])
                self.assertEqual(raised.exception.code, 1)
                self.assertIn("invalid batch identifier", errors.getvalue())

    def test_retries_only_unfinished_pairs_with_original_settings(self):
        self.summary["batchId"] = "a" * 32
        self.summary["requestedCheckpointTicks"] = 250
        self.summary["platform"] = "Default"
        self.summary["stopAtObjectives"] = True
        self.summary["difficulty"] = "classic-hard"
        self.summary["bot"] = "turtle"
        for record in self.pair["runs"]:
            run = json.loads((self.viewer / record["log"]).read_bytes())
            run["setup"].update(stopAtObjectives=True, difficulty="classic-hard", botType="turtle")
            self.write_log(record, run)
        self.summary["pairs"].extend((
            {"map": "warwind.oramap", "seed": 43, "status": "failed"},
            {"map": "blitz.oramap", "seed": 42, "status": "pending"},
        ))
        self.verify()
        source = self.viewer / "summary.json"
        metadata = source.read_bytes()

        with TemporaryDirectory() as directory:
            engine = Path(directory)
            (engine / "ra/v2").mkdir(parents=True)
            (engine / "bin").mkdir()
            (engine / "bin/OpenRA.dll").touch()
            args = [str(engine), "--content", str(engine), "--output", str(engine),
                    "--retry-matrix", str(self.viewer), "--timeout", "90"]
            with patch.dict(main.__globals__, {"run_matrix": Mock(return_value=0)}) as context, \
                    patch("shutil.which", return_value="/dotnet"):
                self.assertEqual(main(args), 0)
                config, pairs, source_hash, attempts = context["run_matrix"].call_args.args
                self.assertEqual(attempts, {})
                self.assertEqual(main(args[:-2]), 0)
                inherited, _, _, _ = context["run_matrix"].call_args.args
            self.assertEqual((inherited.timeout, inherited.platform), (120, "Default"))
            self.assertEqual(config.batch_id, "a" * 32)
            self.assertEqual(pairs, [("warwind.oramap", 43), ("blitz.oramap", 42)])
            self.assertEqual(source_hash, hashlib.sha256(metadata).hexdigest())
            self.assertEqual((config.intervals, config.opponent, config.max_ticks, config.timeout),
                             ([2, 4], "normal", 300, 90))
            self.assertTrue(config.isolate_bot_random)
            self.assertTrue(config.stop_at_objectives)
            self.assertEqual((config.difficulty, config.bot), ("classic-hard", "turtle"))
            self.assertEqual(config.checkpoint_ticks, 250)
            self.assertEqual(source.read_bytes(), metadata)

            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit) as error:
                main(args + ["--difficulty", "classic-easy"])
            self.assertEqual(error.exception.code, 2)
            self.assertIn("inherits match controls", errors.getvalue())

            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(args + ["--bot", "naval"])
            self.assertEqual(error.exception.code, 2)

            self.pair["runs"][0]["sha256"] = "0" * 64
            source.write_text(json.dumps(self.summary), encoding="utf-8")
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit) as error:
                main(args)
            self.assertEqual(error.exception.code, 1)
            self.assertIn("warwind.oramap seed 42 cannot be skipped: SHA-256 mismatch", errors.getvalue())
