#!/usr/bin/env python3
"""Run two local OpenRA skirmishes with one changed bot cadence."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from benchmark_map import MAP_NAME, wave_schedule, write_benchmark_map

MILESTONES = ("production_building", "combat_unit", "attack_order", "enemy_contact")
PROFILE = Path(__file__).with_name("blitz.settings.yaml")


@dataclass(frozen=True)
class MatchProfile:
    settings: str
    map_name: str
    opponent: str
    map_uid: str = None
    archive: Path = None
    map_version: str = None
    wave_ticks: tuple = ()


def prepare_profile(args, session):
    settings = PROFILE.read_text(encoding="utf-8")
    if not args.benchmark:
        map_name = args.map or "blitz.oramap"
        opponent = args.opponent or "normal"
        map_uid = None
        if args.map:
            archive = args.engine / "mods" / "ra" / "maps" / map_name
            utility = args.engine / "bin" / "OpenRA.Utility.dll"
            if not archive.is_file() or not utility.is_file():
                raise RuntimeError("The selected stock map and a built OpenRA.Utility.dll are required.")
            result = subprocess.run(
                [args.dotnet, str(utility.resolve()), "ra-classic", "--map-hash", str(archive.resolve())],
                cwd=args.engine, env=dict(os.environ, ENGINE_DIR=".."), check=False,
                capture_output=True, text=True, timeout=30,
            )
            map_uid = result.stdout.strip()
            if result.returncode or not re.fullmatch(r"[0-9a-f]{40}", map_uid):
                raise RuntimeError(f"Could not read the OpenRA map UID for {map_name}.")
            settings = re.sub(r"(?m)^\tMap: [0-9a-f]{40}$", f"\tMap: {map_uid}", settings, count=1)
        settings = settings.replace("normal: Multi1", f"{opponent}: Multi1")
        return MatchProfile(settings, map_name, f"{opponent}/russia/2", map_uid)

    archive = session / MAP_NAME
    waves = wave_schedule()
    uid = write_benchmark_map(archive, waves)
    settings = "\n".join(
        f"\tMap: {uid}" if line.startswith("\tMap: ") else line
        for line in settings.splitlines()
    ) + "\n"
    settings = settings.replace("normal: Multi1", "observatory-fixed: Multi1")
    version = (args.engine / "VERSION").read_text(encoding="utf-8").strip()
    return MatchProfile(settings, MAP_NAME, "observatory-fixed/russia/2",
                        uid, archive, version, tuple(sorted(waves)))


def mark_interrupted(path, match, reason):
    observation = match.get("observation", {})
    if observation.get("stopReason") not in (None, "in_progress"):
        return match
    last_event = max((event["tick"] for event in match["events"]), default=0)
    match["observation"] = {
        **observation,
        "observedThroughTick": observation.get("observedThroughTick", last_event),
        "stopReason": reason,
        "exact": False,
    }
    temp = path.with_suffix(".runner-tmp")
    temp.write_text(json.dumps(match, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)
    return match


def check_wave_schedule(log_path, tick_limit, wave_ticks):
    prefix = "Lua debug: Observatory scheduled wave at tick "
    lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.is_file() else []
    observed = [int(line[len(prefix):]) for line in lines if line.startswith(prefix)]
    expected = [tick for tick in wave_ticks if tick <= tick_limit]
    if observed != expected:
        raise RuntimeError(f"Unexpected wave schedule in {log_path}. Expected {expected} and observed {observed}.")


def run_match(args, session, interval, profile):
    run = session / f"interval-{interval}"
    support = run / "support"
    support.mkdir(parents=True)
    if profile.archive is not None:
        map_dir = support / "maps" / "ra" / profile.map_version
        map_dir.mkdir(parents=True)
        shutil.copyfile(profile.archive, map_dir / profile.map_name)
    (support / "settings.yaml").write_text(profile.settings, encoding="utf-8")
    (support / "Content").symlink_to(args.content.resolve(), target_is_directory=True)
    isolate_bot_random = args.benchmark or args.isolate_bot_random
    env = dict(os.environ, OPENRA_OBSERVATORY_DIR=str(run), OPENRA_OBSERVATORY_SEED=str(args.seed),
               OPENRA_OBSERVATORY_SPAWN="1", OPENRA_OBSERVATORY_INTERVAL=str(interval),
               OPENRA_OBSERVATORY_AUTOSTOP="1", OPENRA_OBSERVATORY_MAX_TICKS=str(args.max_ticks),
               OPENRA_OBSERVATORY_BOT_RANDOM="isolated" if isolate_bot_random else "shared")
    command = [
        args.dotnet, str(args.engine.resolve() / "bin/OpenRA.dll"), "Engine.EngineDir=..",
        f"Engine.SupportDir={support}", "Game.Mod=ra-classic", f"Launch.Map={profile.map_name}",
        "Launch.ObservatorySkirmish=True", "Graphics.Mode=Windowed", "Sound.Mute=True",
    ]
    if args.platform:
        command.append(f"Game.Platform={args.platform}")

    log_file = run / "openra.log"
    print(f"Starting interval {interval}. Logs will appear in {run}", flush=True)
    with log_file.open("w", encoding="utf-8") as output, subprocess.Popen(
        command, cwd=args.engine, env=env, stdout=output, stderr=subprocess.STDOUT
    ) as process:
        interrupted = "client_exited"
        try:
            process.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            interrupted = "wall_timeout"
        except KeyboardInterrupt:
            interrupted = "interrupted"
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            files = list(run.glob("match-*.json"))
            if len(files) == 1:
                path = files[0]
                match = mark_interrupted(path, json.loads(path.read_text(encoding="utf-8")), interrupted)

    if len(files) != 1:
        raise RuntimeError(f"Expected one match log (OpenRA exit {process.returncode}). See {log_file}.")
    if interrupted == "client_exited" and process.returncode != 0:
        raise RuntimeError(f"OpenRA exited with status {process.returncode}. See {log_file}.")
    setup = match["setup"]
    actual = (setup["seed"], setup.get("localSeed"), setup.get("botRandomSeed"), setup["botTickInterval"],
              setup["spawn"], setup["difficulty"], setup["opponent"])
    bot_seed = ~args.seed if isolate_bot_random else None
    expected = (args.seed, ~args.seed, bot_seed, interval, "1", "classic-normal", profile.opponent)
    if actual != expected or (profile.map_uid is not None and setup["mapUid"] != profile.map_uid):
        raise RuntimeError(f"Unexpected match settings in {path}.")
    observation = match["observation"]
    if args.benchmark and observation["stopReason"] == "tick_limit":
        check_wave_schedule(log_file, args.max_ticks, profile.wave_ticks)
    print(f"Interval {interval} stopped at tick {observation['observedThroughTick']} "
          f"with reason {observation['stopReason']}.", flush=True)
    return match


def combat_window(matches):
    attacks = [
        min((event["tick"] for event in match["events"] if event["type"] == "attack_order"), default=None)
        for match in matches
    ]
    follow_ups = [
        None if attack is None else
        (match["observation"]["observedThroughTick"] - attack) * match["setup"]["timestepMs"]
        for match, attack in zip(matches, attacks)
    ]
    common_ms = min(follow_ups) if None not in follow_ups and all(match.get("combatTimeline") for match in matches) else None
    return attacks, follow_ups, common_ms


def print_comparison(a, b, benchmark_limit=None):
    controls = [
        ({k: v for k, v in match["setup"].items() if k != "botTickInterval"},
         match["observation"].get("tickLimit"))
        for match in (a, b)
    ]
    if controls[0] != controls[1]:
        raise RuntimeError("The exported control settings differ. Inspect the two JSON logs.")

    observations = [match["observation"] for match in (a, b)]
    if benchmark_limit is None:
        stopped_as_planned = all(observation["stopReason"] in
                                 {"match_ended", "milestones_complete", "tick_limit"} for observation in observations)
    else:
        stopped_as_planned = all(observation["stopReason"] == "tick_limit" and observation["exact"] and
                                 observation["observedThroughTick"] == benchmark_limit for observation in observations)
        if not stopped_as_planned:
            print(f"Both benchmark runs must reach simulation tick {benchmark_limit}.")
    for milestone in MILESTONES:
        values = []
        for match in (a, b):
            ticks = [event["tick"] for event in match["events"] if event["type"] == milestone]
            values.append(min(ticks) * match["setup"]["timestepMs"] / 1000 if ticks else None)
        first, second = values
        first_text = "—" if first is None else f"{first:.2f} s"
        second_text = "—" if second is None else f"{second:.2f} s"
        delta = "—" if None in values else f"{second - first:+.2f} s"
        print(f"{milestone:>20}  A {first_text:>9}  B {second_text:>9}  Δ {delta:>9}")
    if a.get("economy") and b.get("economy"):
        print("Production through each recorded cutoff")
        for label, match in zip(("A", "B"), (a, b)):
            economy = match["economy"]
            sample = economy["samples"][-1]
            jobs = economy["jobs"]
            completed = sum(job.get("completedAt") is not None for job in jobs)
            print(f"  {label} {len(jobs):>3} queued  {completed:>3} completed  "
                  f"{sample['productionPaid']:>6,} paid  {sample['productionRefunded']:>5,} refunded")
    if a.get("squadTimeline") and b.get("squadTimeline"):
        print("Squads through each recorded cutoff")
        for label, match in zip(("A", "B"), (a, b)):
            squads = match["squadTimeline"]["squads"]
            formed = [squad for squad in squads if squad["reason"] != "existing_squad"
                      and any(change["action"] == "joined" for change in squad["membershipChanges"])]
            first = min((squad for squad in squads if "firstAttack" in squad),
                        key=lambda squad: squad["firstAttack"]["sequence"], default=None)
            if first is None:
                attack = "no squad attack recorded"
            else:
                order = first["firstAttack"]
                time = order["issuedAt"] * match["setup"]["timestepMs"] / 1000
                count = len(order["units"])
                noun = "unit" if count == 1 else "units"
                attack = f"{first['kind']} #{first['id']} at {time:.2f} s, {count} {noun}"
            print(f"  {label} {len(formed):>3} formed  {attack}")
    if a.get("combatTimeline") and b.get("combatTimeline"):
        print("Combat after each run's first attack order")
        matches = (a, b)
        attacks, follow_ups, common_ms = combat_window(matches)
        if common_ms is not None:
            print(f"  Common follow-up window: +{common_ms / 1000:.2f} s")
        else:
            print("  No common window until both first attack orders are observed.")
        for label, match, attack, follow_up_ms in zip(("A", "B"), matches, attacks, follow_ups):
            cutoff = match["observation"]["observedThroughTick"]
            timestep_ms = match["setup"]["timestepMs"]
            tick_seconds = timestep_ms / 1000
            if attack is None:
                print(f"  {label} first attack unobserved through {cutoff * tick_seconds:.2f} s match time")
                continue
            window_ms = common_ms if common_ms is not None else follow_up_ms
            combat = [event for event in match["combatTimeline"]["events"]
                      if event["afterOpeningOrder"] and (event["tick"] - attack) * timestep_ms <= window_ms]
            contact = next((e["tick"] for e in combat if e["openingContact"]), None)
            elapsed = "—" if contact is None else f"+{(contact - attack) * tick_seconds:.2f} s"
            losses = [e for e in combat if e["kind"] == "loss"]
            opening_losses = sum(e["openingUnit"] for e in losses)
            retreat_decisions = [e for e in combat if e["kind"] == "retreat_decided"]
            retreat_orders = [e for e in combat if e["kind"] == "retreat_order"]
            follow_up = window_ms / 1000
            print(f"  {label} opening contact {elapsed}, {len(losses)} losses ({opening_losses} opening), "
                  f"{len(retreat_decisions)} retreat decisions, {len(retreat_orders)} unit orders through +{follow_up:.2f} s")
            retreat = next((e for e in retreat_decisions if e["openingUnit"]), None)
            if retreat is not None:
                decision_time = (retreat["tick"] - attack) * tick_seconds
                dispatch = next((e for e in retreat_orders if e["retreatId"] == retreat["retreatId"]), None)
                issued = "unobserved" if dispatch is None else f"+{(dispatch['tick'] - attack) * tick_seconds:.2f} s"
                print(f"    Opening-unit retreat decided +{decision_time:.2f} s, first command {issued}")
    return stopped_as_planned


def compare_logs(argv):
    parser = argparse.ArgumentParser(description="Compare two saved Bot Observatory match logs.")
    parser.add_argument("--compare-logs", type=Path, nargs=2, required=True, metavar=("A.json", "B.json"))
    args = parser.parse_args(argv)
    matches = []
    for path in args.compare_logs:
        try:
            match = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(match, dict) or match.get("version") != 1:
                raise ValueError("expected a version 1 Bot Observatory match log")
            if not isinstance(match.get("observation"), dict):
                raise ValueError("no observation endpoint recorded")
            matches.append(match)
        except (OSError, ValueError) as error:
            parser.exit(1, f"{path}: {error}\n")

    try:
        if matches[0]["setup"]["botTickInterval"] == matches[1]["setup"]["botTickInterval"]:
            raise ValueError("Provide two logs recorded at different bot intervals.")
        for label, match in zip(("A", "B"), matches):
            observation = match["observation"]
            tick = observation["observedThroughTick"]
            seconds = tick * match["setup"]["timestepMs"] / 1000
            print(f"{label} observed through tick {tick} ({seconds:.2f} s), {observation['stopReason']}.")
        return 0 if print_comparison(*matches) else 1
    except (KeyError, IndexError, TypeError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Could not compare the logs: {error}\n")


def run_session(args, session):
    profile = prepare_profile(args, session)
    matches = tuple(run_match(args, session, interval, profile) for interval in args.intervals)
    benchmark_limit = args.max_ticks if args.benchmark else None
    return print_comparison(*matches, benchmark_limit), matches


def write_matrix_summary(viewer, summary):
    temporary = viewer / "summary.json.tmp"
    temporary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    temporary.replace(viewer / "summary.json")


def run_matrix(args):
    root = Path(tempfile.mkdtemp(prefix="matrix-", dir=args.output.resolve()))
    viewer = root / "viewer"
    viewer.mkdir()
    print(f"Matrix output: {root}", flush=True)
    launches = [
        (map_name, seed) for map_name in (args.maps or [args.map])
        for seed in (args.seeds or [args.seed])
    ]
    summary = {
        "version": 1,
        "buildSha256": {
            name: hashlib.sha256((args.engine / "bin" / name).read_bytes()).hexdigest()
            for name in ("OpenRA.dll", "OpenRA.Game.dll", "OpenRA.Mods.Common.dll", "OpenRA.Mods.Cnc.dll",
                         "OpenRA.Utility.dll", f"OpenRA.Platforms.{args.platform or 'Default'}.dll")
            if (args.engine / "bin" / name).is_file()
        },
        "intervals": args.intervals, "maxTicks": args.max_ticks, "timeoutSeconds": args.timeout,
        "retryTimeoutSeconds": args.retry_timeout,
        "opponent": "observatory-fixed" if args.benchmark else args.opponent or "normal",
        "isolatedBotRandom": args.benchmark or args.isolate_bot_random,
        "pairs": [
            {"map": map_name or (MAP_NAME if args.benchmark else "blitz.oramap"),
             "seed": seed, "directory": f"pair-{index:03}", "status": "pending"}
            for index, (map_name, seed) in enumerate(launches, 1)
        ],
    }
    write_matrix_summary(viewer, summary)
    for entry, (map_name, seed) in zip(summary["pairs"], launches):
        session = root / entry["directory"]
        session.mkdir()
        entry["status"] = "running"
        write_matrix_summary(viewer, summary)
        print(f"Recording {entry['map']} with seed {seed}.", flush=True)
        pair_args = argparse.Namespace(**(vars(args) | {"map": map_name, "seed": seed}))
        try:
            passed, matches = run_session(pair_args, session)
            if args.retry_timeout and any(match["observation"]["stopReason"] == "wall_timeout" for match in matches):
                entry["firstAttempt"] = {
                    "directory": entry["directory"],
                    "observations": [match["observation"] for match in matches],
                }
                session = session / "retry"
                session.mkdir()
                write_matrix_summary(viewer, summary)
                print(f"Retrying {entry['map']} seed {seed} with a {args.retry_timeout}s timeout.", flush=True)
                pair_args.timeout = args.retry_timeout
                passed, matches = run_session(pair_args, session)
            attacks, _, common_ms = combat_window(matches)
            entry["status"] = "completed" if passed else "incomplete"
            entry["commonFollowUpMs"] = common_ms
            entry["runs"] = [
                {
                    "interval": interval, "firstAttackTick": attack,
                    "firstAttackMs": None if attack is None else attack * match["setup"]["timestepMs"],
                    "observation": match["observation"], "mapUid": match["setup"]["mapUid"],
                    "log": f"{entry['directory']}/interval-{interval}.json",
                }
                for interval, attack, match in zip(args.intervals, attacks, matches)
            ]
            for run in entry["runs"]:
                source, = (session / f"interval-{run['interval']}").glob("match-*.json")
                destination = viewer / run["log"]
                destination.parent.mkdir(exist_ok=True)
                shutil.copyfile(source, destination)
                run["sha256"] = hashlib.sha256(destination.read_bytes()).hexdigest()
        except KeyboardInterrupt:
            entry["status"] = "interrupted"
            write_matrix_summary(viewer, summary)
            print(f"Matrix interrupted. See {viewer / 'summary.json'}.", file=sys.stderr)
            return 130
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            entry["status"] = "failed"
            entry["error"] = str(error)
            print(f"{entry['map']} seed {seed}: {error}", file=sys.stderr, flush=True)
        write_matrix_summary(viewer, summary)
    completed = sum(entry["status"] == "completed" for entry in summary["pairs"])
    comparable = sum(
        entry["status"] == "completed" and entry["commonFollowUpMs"] is not None for entry in summary["pairs"]
    )
    print(f"{completed}/{len(launches)} pairs completed, {comparable} with a shared cutoff. "
          f"See {viewer / 'summary.json'}.")
    return 0 if completed == len(launches) else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--compare-logs" in argv:
        return compare_logs(argv)

    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="To compare saved matches without running OpenRA, use --compare-logs A.json B.json.",
    )
    parser.add_argument("engine", type=Path, help="Path to the built OpenRA-ClassicAI checkout")
    parser.add_argument("--content", type=Path, required=True, help="OpenRA Content directory containing ra/v2")
    parser.add_argument("--output", type=Path, required=True, help="Parent directory for the two runs")
    seeds = parser.add_mutually_exclusive_group()
    seeds.add_argument("--seed", type=int, default=42)
    seeds.add_argument("--seeds", nargs="+", type=int, metavar="SEED", help="Record a pair for each listed seed")
    parser.add_argument("--intervals", nargs=2, type=int, default=[2, 4], metavar=("A", "B"))
    parser.add_argument("--timeout", type=int, default=360, help="Maximum wall-clock seconds per match")
    parser.add_argument("--retry-timeout", type=int, metavar="SECONDS",
                        help="Retry a matrix pair once after a recorded timeout, using a longer limit")
    parser.add_argument("--benchmark", action="store_true", help="Use the fixed opponent on Observatory Range")
    parser.add_argument("--isolate-bot-random", action="store_true",
                        help="Use a seeded bot random stream separate from presentation draws")
    maps = parser.add_mutually_exclusive_group()
    maps.add_argument("--map", metavar="MAP.oramap", help="Use a stock Red Alert map instead of Blitz")
    maps.add_argument("--maps", nargs="+", metavar="MAP.oramap", help="Record a pair on each listed stock map")
    parser.add_argument("--opponent", choices=("rush", "normal", "turtle", "naval"),
                        help="Change the Soviet opponent profile for both skirmishes")
    parser.add_argument("--max-ticks", type=int,
                        help="Stop at this simulation tick. Defaults to 12000 for the benchmark and matrix, or zero otherwise.")
    parser.add_argument("--dotnet", default="dotnet", help="Path to the .NET executable")
    parser.add_argument("--platform", help="Optional OpenRA platform assembly name")
    args = parser.parse_args(argv)
    if args.retry_timeout is not None and (not (args.seeds or args.maps) or args.retry_timeout <= args.timeout):
        parser.error("--retry-timeout requires matrix mode and a limit greater than --timeout.")
    if args.benchmark and (args.map or args.maps or args.opponent):
        parser.error("The fixed benchmark has its own map and opponent.")
    selected_maps = args.maps or ([args.map] if args.map else [])
    if any(not re.fullmatch(r"[a-z0-9-]+\.oramap", name) for name in selected_maps):
        parser.error("Use a stock map filename such as warwind.oramap.")
    if args.max_ticks is None:
        args.max_ticks = 12000 if args.benchmark or args.maps or args.seeds else 0
    if args.benchmark and args.max_ticks == 0:
        parser.error("The fixed benchmark requires a positive simulation tick limit.")
    if not 0 <= args.max_ticks < 2 ** 31:
        parser.error("The tick limit must be zero or a positive signed 32-bit integer.")
    if not (args.engine / "bin/OpenRA.dll").is_file():
        parser.error("OpenRA.dll is missing under the engine checkout's bin directory.")
    if not (args.content / "ra/v2").is_dir():
        parser.error("The content directory must contain ra/v2.")
    if not all(1 <= interval < 2 ** 31 for interval in args.intervals) or len(set(args.intervals)) != 2 or args.timeout < 1:
        parser.error("Provide two distinct positive intervals and a positive timeout.")
    selected_seeds = args.seeds or [args.seed]
    if any(not -(2 ** 31) <= seed < 2 ** 31 for seed in selected_seeds):
        parser.error("Every seed must fit a signed 32-bit integer.")
    if len(set(selected_seeds)) != len(selected_seeds) or len(set(selected_maps)) != len(selected_maps):
        parser.error("List each seed and stock map only once.")
    dotnet = shutil.which(args.dotnet)
    if dotnet is None:
        parser.error(f"Could not find the .NET executable {args.dotnet}.")
    args.dotnet = str(Path(dotnet).resolve())

    args.output.mkdir(parents=True, exist_ok=True)
    if args.seeds or args.maps:
        return run_matrix(args)
    session = Path(tempfile.mkdtemp(prefix=f"seed-{args.seed}-", dir=args.output.resolve()))
    try:
        passed, _ = run_session(args, session)
        return 0 if passed else 1
    except KeyboardInterrupt:
        parser.exit(130, f"Run interrupted. Partial output is in {session}\n")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\nPartial output is in {session}\n")


if __name__ == "__main__":
    raise SystemExit(main())
