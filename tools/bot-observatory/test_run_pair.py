from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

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
        "setup": {"timestepMs": 20},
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
            args = Namespace(benchmark=False, map=map_path.name, opponent="turtle",
                             engine=engine, dotnet="dotnet")
            map_uid = "a" * 40
            with patch("subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = map_uid + "\n"
                profile = prepare_profile(args, engine)
                self.assertEqual(run.call_args.args[0][-2:], ["--map-hash", str(map_path.resolve())])
            self.assertIn("\tMap: " + map_uid, profile.settings)
            self.assertIn("\t\tturtle: Multi1", profile.settings)
            self.assertEqual(profile.opponent, "turtle/russia/2")
            self.assertEqual(profile.map_uid, map_uid)


class MatrixTests(unittest.TestCase):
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
                benchmark=False, isolate_bot_random=True, platform=None, retry_timeout=None,
            )

            def run_case(pair, session):
                if pair.map == "blitz.oramap" and pair.seed == 42:
                    raise RuntimeError("test failure")
                first = match(100, 300)
                second = match(None if pair.map == "blitz.oramap" else 200, 300)
                for interval, run in zip(args.intervals, (first, second)):
                    run["setup"]["mapUid"] = "a" * 40
                    folder = session / f"interval-{interval}"
                    folder.mkdir()
                    (folder / "match-test.json").write_text(json.dumps(run), encoding="utf-8")
                return True, (first, second)

            with patch.dict(runner_matrix.__globals__, {"run_session": run_case}), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(runner_matrix(args), 1)

            manifest, = root.glob("matrix-*/viewer/summary.json")
            summary = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertIn("OpenRA.Game.dll", summary["buildSha256"])
            failed, no_attack, first, second = summary["pairs"]
            self.assertEqual(failed["status"], "failed")
            self.assertIn("test failure", failed["error"])
            self.assertEqual(no_attack["status"], "completed")
            self.assertIsNone(no_attack["commonFollowUpMs"])
            self.assertIsNone(no_attack["runs"][1]["firstAttackMs"])
            self.assertEqual([entry["seed"] for entry in (first, second)], [42, 43])
            self.assertEqual(first["commonFollowUpMs"], 2000)
            self.assertTrue((manifest.parent / first["runs"][0]["log"]).is_file())


    def test_matrix_retries_a_recorded_timeout_and_keeps_the_first_attempt(self):
        runner_matrix = runner["run_matrix"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = Namespace(
                engine=root, output=root, seeds=[42], seed=42, maps=None, map="warwind.oramap",
                intervals=[2, 4], max_ticks=300, timeout=120, retry_timeout=200,
                opponent="normal", benchmark=False, isolate_bot_random=True, platform=None,
            )
            calls = []

            def run_case(pair, session):
                calls.append(pair.timeout)
                first = match(100, 300)
                second = match(200, 290 if pair.timeout == 120 else 300)
                if pair.timeout == 120:
                    second["observation"]["stopReason"] = "wall_timeout"
                for interval, run in zip(args.intervals, (first, second)):
                    run["setup"]["mapUid"] = "a" * 40
                    folder = session / f"interval-{interval}"
                    folder.mkdir()
                    (folder / "match-test.json").write_text(json.dumps(run), encoding="utf-8")
                return pair.timeout == 200, (first, second)

            with patch.dict(runner_matrix.__globals__, {"run_session": run_case}), redirect_stdout(io.StringIO()):
                self.assertEqual(runner_matrix(args), 0)

            manifest, = root.glob("matrix-*/viewer/summary.json")
            result, = json.loads(manifest.read_text(encoding="utf-8"))["pairs"]
            self.assertEqual(calls, [120, 200])
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["firstAttempt"]["observations"][1]["stopReason"], "wall_timeout")
            self.assertEqual(result["commonFollowUpMs"], 2000)
            self.assertTrue((manifest.parents[1] / "pair-001/interval-4/match-test.json").is_file())
            self.assertTrue((manifest.parents[1] / "pair-001/retry/interval-4/match-test.json").is_file())
