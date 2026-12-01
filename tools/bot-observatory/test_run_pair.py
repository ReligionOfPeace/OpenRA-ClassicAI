from argparse import Namespace
from contextlib import redirect_stdout
import io
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

runner = runpy.run_path(Path(__file__).with_name("run-pair.py"))
print_comparison = runner["print_comparison"]
prepare_profile = runner["prepare_profile"]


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
