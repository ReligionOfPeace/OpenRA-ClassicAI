#!/usr/bin/env python3
"""Run two local OpenRA skirmishes with one changed bot cadence."""

import argparse
import csv
from dataclasses import dataclass
import errno
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Optional
from uuid import uuid4

from benchmark_map import MAP_NAME, wave_schedule, write_benchmark_map

MILESTONES = ("production_building", "combat_unit", "attack_order", "enemy_contact")
PROFILE = Path(__file__).with_name("blitz.settings.yaml")
CHECKPOINT_ENV = "OPENRA_OBSERVATORY_CHECKPOINT_TICKS"
DEFAULT_DIFFICULTY = "classic-normal"
DIFFICULTIES = ("classic-easy", DEFAULT_DIFFICULTY, "classic-hard")
DEFAULT_BOT = "rush"
BOT_PROFILES = (DEFAULT_BOT, "normal", "turtle", "naval")
RECORDING_ERRORS = (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired)
MATRIX_DATA_ERRORS = (OSError, KeyError, TypeError, AttributeError, ValueError, RuntimeError)
PLANNED_STOPS = {"match_ended", "milestones_complete", "tick_limit", "objectives_resolved"}
INTERRUPTED_STOPS = {"wall_timeout", "client_exited", "interrupted", "client_closed", "world_closed",
                    "out_of_sync", "script_error", "in_progress"}


@dataclass(frozen=True)
class MatchProfile:
    settings: str
    map_name: str
    opponent: str
    map_uid: str = None
    archive: Path = None
    map_version: str = None
    wave_ticks: tuple = ()


@dataclass(frozen=True)
class VerifiedPair:
    attack_ms: list
    cutoff: Optional[int]
    production_cutoff: Optional[int] = None
    production_rows: tuple = ()


class MissingCheckpointTimeout(RuntimeError):
    def __init__(self, interval, log_file):
        self.description = f"The {interval}-tick run timed out before writing a checkpoint."
        super().__init__(f"{self.description} See {log_file}.")


def prepare_profile(args, session):
    settings = PROFILE.read_text(encoding="utf-8")
    settings = settings.replace(
        f"custom-difficulty: {DEFAULT_DIFFICULTY}", f"custom-difficulty: {args.difficulty}", 1,
    )
    if not args.benchmark:
        settings = settings.replace(f"{DEFAULT_BOT}: Multi0", f"{args.bot}: Multi0", 1)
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


def recorded_match_files(directory):
    files = list(directory.glob("match-*.json"))
    recording_name = r"match-[0-9a-f]{32}"
    copy_suffix = r" [1-9][0-9]*\.json"
    if len(files) == 1 and re.fullmatch(recording_name + copy_suffix, files[0].name):
        return []
    if len(files) < 2:
        return files
    originals = [path for path in files if re.fullmatch(recording_name + r"\.json", path.name)]
    if len(originals) == 1:
        original, = originals
        copy = re.compile(re.escape(original.stem) + copy_suffix)
        if all(path == original or copy.fullmatch(path.name) for path in files):
            return originals
    return files


def retry_file_contention(operation):
    for delay in (0.05, 0.1, 0.2, 0.4, 0):
        try:
            return operation()
        except OSError as error:
            busy = error.errno in (errno.EBUSY, errno.EAGAIN, errno.EWOULDBLOCK)
            sharing_violation = getattr(error, "winerror", None) in (32, 33)
            if not delay or not (busy or sharing_violation):
                raise
            time.sleep(delay)


def write_staged_bytes(path, data):
    # Each attempt truncates the private file, including any partial preceding write.
    retry_file_contention(lambda: path.write_bytes(data))


def publish_bytes(destination, data):
    with tempfile.TemporaryDirectory(prefix=".publish-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "contents.tmp"
        write_staged_bytes(staged, data)
        retry_file_contention(lambda: staged.replace(destination))


def validate_match_endpoint(match, expected_limit):
    setup, observation = match["setup"], match["observation"]
    end = observation.get("observedThroughTick")
    timestep = setup.get("timestepMs")
    if (type(end) is not int or end < 0 or type(timestep) is not int or timestep < 1 or
            any(event["tick"] > end for event in match["events"])):
        raise ValueError("Invalid match timestep, milestone, or observation tick.")
    reason = observation.get("stopReason")
    exact = observation.get("exact")
    if not isinstance(reason, str) or reason not in PLANNED_STOPS | INTERRUPTED_STOPS or type(exact) is not bool:
        raise ValueError("Invalid observation stop reason or precision.")
    if reason == "objectives_resolved" and setup.get("stopAtObjectives") is not True:
        raise ValueError("Objective endpoint requires objective stopping to be enabled.")
    if reason in PLANNED_STOPS and not exact:
        raise ValueError("Completed match endpoint is not exact.")
    tick_limit = observation.get("tickLimit")
    if ((tick_limit is not None and type(tick_limit) is not int) or tick_limit != expected_limit or
            (expected_limit is not None and end > expected_limit) or
            (reason == "tick_limit" and end != expected_limit)):
        raise ValueError("The endpoint is inconsistent with the configured tick limit.")


def validate_match_events(events):
    if not isinstance(events, list) or any(
            not isinstance(event, dict) or not isinstance(event.get("type"), str) or
            type(event.get("tick")) is not int or event["tick"] < 0 for event in events):
        raise ValueError("Invalid match milestones.")


def read_stopped_match(path, reason, expected_limit):
    data = retry_file_contention(path.read_bytes)
    try:
        match = json.loads(data)
        if (not isinstance(match, dict) or type(match.get("version")) is not int or match["version"] != 1 or
                not isinstance(match.get("setup"), dict)):
            raise ValueError("Expected version 1 match data with a setup object.")
        validate_match_events(match.get("events"))
        observation = match.get("observation", {})
        if not isinstance(observation, dict):
            raise ValueError("Invalid match observation.")
        needs_stop_reason = observation.get("stopReason") in (None, "in_progress")
        if needs_stop_reason:
            last_event = max((event["tick"] for event in match["events"]), default=0)
            match["observation"] = {
                **observation,
                "observedThroughTick": observation.get("observedThroughTick", last_event),
                "stopReason": reason,
                "exact": False,
            }
        validate_match_endpoint(match, expected_limit)
    except ValueError as error:
        raise ValueError(f"Invalid match recording in {path}: {error}") from error
    if needs_stop_reason:
        data = (json.dumps(match, indent=2, ensure_ascii=False) + "\n").replace("\n", os.linesep).encode("utf-8")
        publish_bytes(path, data)
    return match, data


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
               OPENRA_OBSERVATORY_BOT_RANDOM="isolated" if isolate_bot_random else "shared",
               OPENRA_OBSERVATORY_STOP_AT_OBJECTIVES="1" if args.stop_at_objectives else "0")
    if args.checkpoint_ticks is not None:
        env[CHECKPOINT_ENV] = str(args.checkpoint_ticks)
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
            try:
                files = recorded_match_files(run)
                if len(files) == 1:
                    path = files[0]
                    match, data = read_stopped_match(path, interrupted, args.max_ticks or None)
            except (OSError, ValueError) as error:
                if interrupted != "interrupted":
                    raise
                print(f"Could not finalize interrupted checkpoint in {run}: {error}", file=sys.stderr)

    if len(files) != 1:
        if interrupted == "wall_timeout" and not files and not any(run.glob("match-*.json")):
            raise MissingCheckpointTimeout(interval, log_file)
        raise RuntimeError(f"Expected one match log (OpenRA exit {process.returncode}). See {log_file}.")
    if interrupted == "client_exited" and process.returncode != 0:
        raise RuntimeError(f"OpenRA exited with status {process.returncode}. See {log_file}.")
    setup = match["setup"]
    actual = (setup.get("seed"), setup.get("localSeed"), setup.get("botRandomSeed"), setup.get("botTickInterval"),
              setup.get("spawn"), setup.get("botType"), setup.get("difficulty"), setup.get("opponent"),
              setup.get("stopAtObjectives", False))
    bot_seed = ~args.seed if isolate_bot_random else None
    expected = (args.seed, ~args.seed, bot_seed, interval, "1", args.bot, args.difficulty,
                profile.opponent, args.stop_at_objectives)
    if (type(setup.get("stopAtObjectives", False)) is not bool or actual != expected or
            not isinstance(setup.get("mapUid"), str) or
            (profile.map_uid is not None and setup["mapUid"] != profile.map_uid)):
        raise RuntimeError(f"Unexpected match settings in {path}.")
    observation = match["observation"]
    if args.benchmark and observation["stopReason"] == "tick_limit":
        check_wave_schedule(log_file, args.max_ticks, profile.wave_ticks)
    print(f"Interval {interval} stopped at tick {observation['observedThroughTick']} "
          f"with reason {observation['stopReason']}.", flush=True)
    return match, data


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


def validate_pair_controls(a, b):
    controls = [
        ({k: v for k, v in match["setup"].items() if k != "botTickInterval"},
         match["observation"].get("tickLimit"))
        for match in (a, b)
    ]
    if controls[0] != controls[1]:
        raise RuntimeError("The exported control settings differ. Inspect the two JSON logs.")


def pair_completed(matches, benchmark_limit=None):
    observations = [match["observation"] for match in matches]
    if benchmark_limit is None:
        return all(observation["stopReason"] in PLANNED_STOPS for observation in observations)
    return all(observation["stopReason"] == "tick_limit" and observation["exact"] and
               observation["observedThroughTick"] == benchmark_limit for observation in observations)


def production_at(match, tick):
    economy = match["economy"]
    jobs = [job for job in economy["jobs"] if job["queuedAt"] <= tick]
    completed = sum(job.get("completedAt") is not None and job["completedAt"] <= tick for job in jobs)
    sample = next((sample for sample in reversed(economy["samples"]) if sample["tick"] <= tick), None)
    return len(jobs), completed, sample


def format_match_time(milliseconds):
    decimals = 3 if milliseconds % 10 else 2
    return f"{milliseconds / 1000:.{decimals}f} s"


def print_production(matches):
    timesteps = [match["setup"]["timestepMs"] for match in matches]
    endpoints = [match["observation"]["observedThroughTick"] * timestep
                 for match, timestep in zip(matches, timesteps)]

    def print_rows(end_times, show_sample_time=False):
        for label, match, timestep, end_ms in zip(("A", "B"), matches, timesteps, end_times):
            queued, completed, sample = production_at(match, end_ms // timestep)
            finance = "funds unobserved"
            if sample is not None:
                finance = f"{sample['productionPaid']:>6,} paid  {sample['productionRefunded']:>5,} refunded"
                if show_sample_time:
                    finance += f"  funds sampled at {format_match_time(sample['tick'] * timestep)}"
            print(f"  {label} {queued:>3} queued  {completed:>3} completed  {finance}")

    print("Production through each recorded cutoff")
    print_rows(endpoints)
    if endpoints[0] != endpoints[1]:
        end_ms = min(endpoints)
        provisional = not pair_completed(matches) or any(match["observation"].get("exact") is not True for match in matches)
        qualifier = "provisional " if provisional else ""
        print(f"Production through the {qualifier}shared match cutoff at {format_match_time(end_ms)}")
        print_rows((end_ms, end_ms), show_sample_time=True)


def print_comparison(a, b, benchmark_limit=None):
    validate_pair_controls(a, b)
    stopped_as_planned = pair_completed((a, b), benchmark_limit)
    if benchmark_limit is not None and not stopped_as_planned:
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
        print_production((a, b))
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
    recordings = tuple(run_match(args, session, interval, profile) for interval in args.intervals)
    matches = [match for match, _ in recordings]
    benchmark_limit = args.max_ticks if args.benchmark else None
    try:
        passed = print_comparison(*matches, benchmark_limit)
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError(f"Invalid comparison data in {session}: {error}") from error
    return passed, recordings


def read_matrix_log_bytes(viewer, record):
    relative = record["log"]
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative or ":" in relative:
        raise ValueError(f"Log path must be relative to the viewer folder ({relative!r}).")
    log = (viewer / path).resolve()
    if not log.is_relative_to(viewer):
        raise ValueError(f"Log path leaves the viewer folder ({relative!r}).")
    data = retry_file_contention(log.read_bytes)
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise ValueError(f"SHA-256 mismatch for {relative!r}.")
    return data


def read_matrix_log(viewer, record):
    match = json.loads(read_matrix_log_bytes(viewer, record))
    if not isinstance(match, dict) or match.get("version") != 1:
        raise ValueError(f"Expected a version 1 match log in {record['log']!r}.")
    return match


def shared_production_ms(matches):
    if any(match.get("economy") is None for match in matches):
        return None
    return min(match["observation"]["observedThroughTick"] * match["setup"]["timestepMs"]
               for match in matches)


def production_csv_rows(records, matches, status):
    observations = [match["observation"] for match in matches]
    for observation in observations:
        if (observation["stopReason"] not in PLANNED_STOPS | INTERRUPTED_STOPS or
                type(observation["exact"]) is not bool):
            raise ValueError("Invalid production observation.")
    end_ticks = [observation["observedThroughTick"] for observation in observations]
    steps = [match["setup"]["timestepMs"] for match in matches]
    ends = [tick * step for tick, step in zip(end_ticks, steps)]
    shared_ms = shared_production_ms(matches)
    provisional = status != "completed" or not all(observation["exact"] for observation in observations)

    for record, match, observation, end_tick, step, end_ms in zip(records, matches, observations, end_ticks, steps, ends):
        trace = match.get("economy")
        if trace is not None:
            def valid_tick(tick):
                return type(tick) is int and 0 <= tick <= end_tick

            if not isinstance(trace["samples"], list) or not trace["samples"] or not isinstance(trace["jobs"], list):
                raise ValueError("Invalid production trace.")
            previous = -1
            for sample in trace["samples"]:
                tick = sample["tick"]
                if (not valid_tick(tick) or tick <= previous or
                        any(type(sample[key]) is not int or sample[key] < 0 for key in ("productionPaid", "productionRefunded"))):
                    raise ValueError("Invalid production checkpoint.")
                previous = tick
            for job in trace["jobs"]:
                queued, completed = job["queuedAt"], job.get("completedAt")
                if not valid_tick(queued) or (completed is not None and (not valid_tick(completed) or completed < queued)):
                    raise ValueError("Invalid production job timing.")
        end_totals = production_csv_totals(match, end_tick) if trace is not None else (None,) * 5
        shared_totals = (production_csv_totals(match, shared_ms // step)
                         if shared_ms is not None else (None,) * 5)
        yield (record["interval"], end_ms, observation["stopReason"], observation["exact"],
               shared_ms, provisional if shared_ms is not None else None, *end_totals, *shared_totals)


def production_csv_totals(match, tick):
    queued, completed, sample = production_at(match, tick)
    if sample is None:
        return queued, completed, None, None, None
    return (queued, completed, sample["productionPaid"], sample["productionRefunded"],
            sample["tick"] * match["setup"]["timestepMs"])


def verify_matrix_pair(viewer, summary, pair, include_production=False):
    records = pair["runs"]
    intervals = summary["intervals"]
    if len(records) != 2 or [record["interval"] for record in records] != intervals:
        raise ValueError("The pair does not contain the matrix's two bot intervals in order.")
    matches = [read_matrix_log(viewer, record) for record in records]
    validate_pair_controls(*matches)

    expected_limit = summary["maxTicks"] or None
    opponent = summary["opponent"]
    bot_seed = ~pair["seed"] if summary["isolatedBotRandom"] else None
    for record, match in zip(records, matches):
        setup, observation = match["setup"], match["observation"]
        actual = (setup["seed"], setup["botTickInterval"], setup["mapUid"], setup.get("botRandomSeed"),
                  setup.get("botType", DEFAULT_BOT), setup.get("difficulty"), setup["opponent"],
                  observation.get("tickLimit"),
                  setup.get("stopAtObjectives", False))
        expected = (pair["seed"], record["interval"], record["mapUid"], bot_seed,
                    summary.get("bot", DEFAULT_BOT), summary.get("difficulty", DEFAULT_DIFFICULTY),
                    f"{opponent}/russia/2", expected_limit,
                    summary.get("stopAtObjectives", False))
        if (type(setup.get("stopAtObjectives", False)) is not bool or actual != expected or
                observation != record["observation"]):
            raise ValueError("Match setup or endpoint differs from the matrix summary.")
        validate_match_events(match.get("events"))
        validate_match_endpoint(match, expected_limit)

    benchmark_limit = expected_limit if opponent == "observatory-fixed" else None
    expected_status = "completed" if pair_completed(matches, benchmark_limit) else "incomplete"
    if pair["status"] != expected_status:
        raise ValueError("Pair status differs from the recorded stop reasons.")
    attacks, _, cutoff = combat_window(matches)
    attack_ms = [None if attack is None else attack * match["setup"]["timestepMs"]
                 for attack, match in zip(attacks, matches)]
    if (attacks != [record["firstAttackTick"] for record in records] or
            attack_ms != [record["firstAttackMs"] for record in records] or cutoff != pair["commonFollowUpMs"]):
        raise ValueError("First attack or shared cutoff differs from the recorded endpoint.")
    production_cutoff = shared_production_ms(matches)
    if "commonProductionMs" in pair:
        recorded = pair["commonProductionMs"]
        if (recorded is not None and type(recorded) is not int) or recorded != production_cutoff:
            raise ValueError("Shared production cutoff differs from the recorded endpoint.")
    rows = tuple(production_csv_rows(records, matches, expected_status)) if include_production else ()
    return VerifiedPair(attack_ms, cutoff, production_cutoff, rows)


def verify_archived_attempt(viewer, summary, seed, attempt, first=False, include_production=False):
    if attempt["status"] != "incomplete":
        raise ValueError("Archived attempt must be incomplete.")
    if first:
        observations = [record["observation"] for record in attempt["runs"]]
        if (attempt["observations"] != observations or
                not any(observation["stopReason"] == "wall_timeout" for observation in observations)):
            raise ValueError("Invalid archived timeout endpoints.")
    return verify_matrix_pair(viewer, summary, {**attempt, "seed": seed}, include_production)


def verify_archived_attempts(viewer, summary, pair, include_production=False):
    earlier = pair.get("earlierAttempts", [])
    if not isinstance(earlier, list):
        raise ValueError("Earlier attempts must be an array.")
    archives = [(f"Earlier attempt {index}", attempt, False)
                for index, attempt in enumerate(earlier, 1)]
    for key, label in (("sourceAttempt", "Source attempt"), ("firstAttempt", "First attempt")):
        attempt = pair.get(key)
        if isinstance(attempt, dict) and "runs" in attempt:
            archives.append((label, attempt, key == "firstAttempt"))
    verified = []
    for label, attempt, first in archives:
        try:
            result = verify_archived_attempt(viewer, summary, pair["seed"], attempt, first, include_production)
        except MATRIX_DATA_ERRORS as error:
            raise ValueError(f"{label}: {error}") from error
        verified.append((label, result))
    return verified


def prior_failures(pair):
    failures = pair.get("priorFailures", [])
    if not isinstance(failures, list):
        return []
    return [error for error in failures if isinstance(error, str) and error.strip()]


def portable_failure(error):
    if not isinstance(error, str) or not error.strip():
        return ""
    # Original engine log paths belong to the source manifest.
    return re.sub(r" See .+[\\/]openra\.log\.\Z", "", error.strip())


def pending_archive(viewer, summary, pair):
    attempt = pair.get("pendingArchive")
    if attempt is None:
        return None
    if attempt["status"] != "incomplete" or len(attempt["runs"]) != len(summary["intervals"]):
        raise ValueError("Invalid pending archive status or log count.")
    directory = pair.get("directory", "")
    paths = [record["log"] for record in attempt["runs"]]
    folder = PurePosixPath(paths[0]).parent.name
    if (not re.fullmatch(r"pair-[0-9]{3,}", directory) or
            not re.fullmatch(r"source-attempt|earlier-attempt-[0-9]{3,}", folder) or
            paths != [f"{directory}/{folder}/interval-{interval}.json" for interval in summary["intervals"]]):
        raise ValueError("Pending archive paths do not match the pair and intervals.")
    # No files have been published if the archive directory is still absent.
    return attempt if (viewer / directory / folder).exists() else None


def retry_history(viewer, summary, pair):
    earlier = pair.get("earlierAttempts", [])
    if not isinstance(earlier, list):
        print(f"{pair['map']} seed {pair['seed']}: earlier attempts must be an array.",
              file=sys.stderr, flush=True)
        earlier = []
    pending = None
    try:
        pending = pending_archive(viewer, summary, pair)
    except MATRIX_DATA_ERRORS as error:
        print(f"{pair['map']} seed {pair['seed']}: pending archive could not be recovered. {error}",
              file=sys.stderr, flush=True)
    candidates = [(attempt, False) for attempt in earlier]
    candidates.extend(((pair.get("sourceAttempt"), False), (pending, False),
                       (pair.get("firstAttempt"), True), (pair, False)))
    history = []
    for attempt, first in candidates:
        if not isinstance(attempt, dict) or attempt.get("status") != "incomplete":
            continue
        try:
            verify_archived_attempt(viewer, summary, pair["seed"], attempt, first)
        except MATRIX_DATA_ERRORS as error:
            detail = "pending archive could not be recovered" if attempt is pending else "source logs could not be archived"
            print(f"{pair['map']} seed {pair['seed']}: {detail}. {error}", file=sys.stderr, flush=True)
        else:
            if attempt is pending:
                paths = [record["log"] for record in attempt["runs"]]
                if any(paths == [record["log"] for record in archive["runs"]] for archive in history):
                    continue
            history.append(attempt)
    if (len(history) >= 2 and history[-1] is pair and
            history[-2] is pair.get("firstAttempt") and repeats_first_attempt(pair)):
        history.pop()
    diagnostics = prior_failures(pair)
    first = pair.get("firstAttempt")
    if isinstance(first, dict) and first.get("status") == "failed":
        if error := portable_failure(first.get("error")):
            diagnostics.append(error)
    if error := portable_failure(pair.get("retryError")):
        diagnostics.append(f"Retry failed. {error}")
    if pair.get("status") == "failed":
        if error := portable_failure(pair.get("error")):
            diagnostics.append(error)
    return [*diagnostics, *history]


def repeats_first_attempt(pair):
    # A failed automatic retry can export the same first attempt twice.
    first = pair.get("firstAttempt")
    return ("retryError" in pair and isinstance(first, dict) and "runs" in first and
            [run["sha256"] for run in first["runs"]] ==
            [run["sha256"] for run in pair["runs"]])


def parse_matrix_summary(data):
    summary = json.loads(data)
    if not isinstance(summary, dict) or summary.get("version") != 1:
        raise ValueError("Expected a version 1 matrix summary.")
    if "batchId" in summary and (not isinstance(summary["batchId"], str) or
                                 not re.fullmatch(r"[0-9a-f]{32}", summary["batchId"])):
        raise ValueError("The matrix has an invalid batch identifier.")
    pairs, intervals = summary["pairs"], summary["intervals"]
    if (not isinstance(pairs, list) or not pairs or not isinstance(intervals, list) or len(intervals) != 2 or
            any(type(interval) is not int or interval < 1 for interval in intervals) or intervals[0] == intervals[1]):
        raise ValueError("Expected two distinct bot intervals and at least one matrix pair.")
    if type(summary.get("stopAtObjectives", False)) is not bool:
        raise ValueError("The matrix has an invalid objective-stopping setting.")
    difficulty = summary.get("difficulty", DEFAULT_DIFFICULTY)
    if difficulty not in DIFFICULTIES or (summary.get("opponent") == "observatory-fixed" and
                                          difficulty != DEFAULT_DIFFICULTY):
        raise ValueError("The matrix has an invalid Classic difficulty.")
    bot = summary.get("bot", DEFAULT_BOT)
    if bot not in BOT_PROFILES or (summary.get("opponent") == "observatory-fixed" and bot != DEFAULT_BOT):
        raise ValueError("The matrix has an invalid recorded bot profile.")
    return summary


def read_matrix_summary(viewer):
    return parse_matrix_summary(retry_file_contention((viewer / "summary.json").read_bytes))


def matrix_pair_key(pair):
    map_name, seed = pair["map"], pair["seed"]
    if (not isinstance(map_name, str) or not re.fullmatch(r"[a-z0-9-]+\.oramap", map_name) or
            type(seed) is not int or not -(2 ** 31) <= seed < 2 ** 31):
        raise ValueError("Invalid map filename or seed.")
    return map_name, seed


def parse_matrix_pair_args(parser, argv):
    parser.add_argument("--pair", action="append", nargs=2, metavar=("MAP.oramap", "SEED"),
                        help="Limit the check to a map and seed. Repeat to select multiple pairs.")
    args = parser.parse_args(argv)
    if not args.pair:
        return args, None

    try:
        selected = {matrix_pair_key({"map": name, "seed": int(seed)}) for name, seed in args.pair}
    except ValueError as error:
        parser.error(f"Invalid --pair selection: {error}")
    if len(selected) != len(args.pair):
        parser.error("Each --pair selection must be unique.")
    return args, selected


def missing_matrix_pairs(selected, found):
    return ", ".join(f"{name} seed {seed}" for name, seed in sorted(selected - found))


def format_cutoff(result, provisional=False):
    suffix = " (provisional)" if provisional else ""
    if result.cutoff is not None:
        return f"{format_match_time(result.cutoff)} shared cutoff{suffix}"
    if result.production_cutoff is not None:
        return f"{format_match_time(result.production_cutoff)} shared production cutoff{suffix}"
    return "no shared cutoff"


def describe_pending_archive(viewer, summary, pair):
    try:
        attempt = pending_archive(viewer, summary, pair)
        if attempt is None:
            return "no copied logs available"
        result = verify_archived_attempt(viewer, summary, pair["seed"], attempt)
    except MATRIX_DATA_ERRORS as error:
        return f"could not verify the copied logs. {error}"
    return f"verified, {format_cutoff(result, provisional=True)}. Resume the batch to include it."


def verify_matrix(argv):
    parser = argparse.ArgumentParser(description="Verify a saved Bot Observatory matrix without launching OpenRA.")
    parser.add_argument("--verify-matrix", type=Path, required=True, metavar="VIEWER_FOLDER")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--csv", action="store_true", help="Write one CSV row per pair to standard output")
    output.add_argument("--production-csv", action="store_true",
                        help="Write verified production totals for each recorded run and archived attempt")
    args, selected = parse_matrix_pair_args(parser, argv)
    viewer = args.verify_matrix.resolve()
    try:
        summary = read_matrix_summary(viewer)
        if args.production_csv and summary["opponent"] not in (*BOT_PROFILES, "observatory-fixed"):
            raise ValueError("The matrix has an unknown opponent profile.")
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"{viewer}: {error}\n")
    pairs, intervals = summary["pairs"], summary["intervals"]

    writer = csv.writer(sys.stdout, lineterminator="\n") if args.csv or args.production_csv else None
    if args.production_csv:
        writer.writerow(("map", "seed", "difficulty", "bot", "opponent", "attempt", "attempt_status",
                         "interval", "endpoint_ms", "stop_reason", "endpoint_exact", "shared_production_ms", "shared_provisional",
                         "recorded_queued", "recorded_completed", "recorded_paid", "recorded_refunded", "recorded_sample_ms",
                         "shared_queued", "shared_completed", "shared_paid", "shared_refunded", "shared_sample_ms"))
    elif args.csv:
        writer.writerow(("map", "seed", "status", "integrity", "interval_a", "interval_b",
                         "first_attack_a_ms", "first_attack_b_ms", "shared_cutoff_ms"))
    seen = set()
    all_complete = True
    for index, pair in enumerate(pairs, 1):
        label = f"Pair {index}"
        identity = (None, None)
        try:
            identity = matrix_pair_key(pair)
            if selected is not None and identity not in selected:
                continue
            map_name, seed = identity
            label = f"{map_name} seed {seed}"
            status = pair["status"]
            if (map_name, seed) in seen:
                raise ValueError("Duplicate map and seed.")
            seen.add((map_name, seed))
            archives = verify_archived_attempts(viewer, summary, pair, args.production_csv)
            if status in {"completed", "incomplete"}:
                result = verify_matrix_pair(viewer, summary, pair, args.production_csv)
                integrity = "verified"
            elif status in {"pending", "running", "failed", "interrupted"}:
                result = VerifiedPair([None, None], None)
                integrity = "no pair"
            else:
                raise ValueError("Unknown matrix pair status.")
        except MATRIX_DATA_ERRORS as error:
            print(f"{label}: {error}", file=sys.stderr)
            all_complete = False
            if args.csv:
                writer.writerow((*identity, "invalid", "failed", *intervals, None, None, None))
            continue

        all_complete &= status == "completed"
        if args.production_csv:
            prefix = (map_name, seed, summary.get("difficulty", DEFAULT_DIFFICULTY),
                      summary.get("bot", DEFAULT_BOT), summary["opponent"])
            for attempt, archive in archives:
                writer.writerows((*prefix, attempt, "incomplete", *row) for row in archive.production_rows)
            if result.production_rows and not repeats_first_attempt(pair):
                writer.writerows((*prefix, "Current", status, *row) for row in result.production_rows)
        elif args.csv:
            writer.writerow((map_name, seed, status, integrity, *intervals, *result.attack_ms, result.cutoff))
        else:
            detail = integrity
            if integrity == "verified":
                detail += ", " + format_cutoff(result, provisional=status == "incomplete")
            print(f"{label}: {status} ({detail})")
            for index, error in enumerate(prior_failures(pair), 1):
                print(f"  Prior failure {index}: {error}")
            first = pair.get("firstAttempt")
            if isinstance(first, dict) and first.get("status") == "failed" and isinstance(first.get("error"), str):
                print(f"  First attempt: {first['error']}")
            if error := portable_failure(pair.get("retryError")):
                print(f"  Retry failed. {error}")
            if status == "failed" and (error := portable_failure(pair.get("error"))):
                print(f"  Failed attempt: {error}")
            for attempt, archive in archives:
                print(f"  {attempt}: verified, {format_cutoff(archive, provisional=True)}")
            if pair.get("pendingArchive") is not None:
                print(f"  Pending archive: {describe_pending_archive(viewer, summary, pair)}")
    if selected is not None and (missing := missing_matrix_pairs(selected, seen)):
        print(f"Missing requested pairs: {missing}.", file=sys.stderr)
        all_complete = False
    return 0 if all_complete else 1


def complete_matrix_pairs(viewer, summary, selected=None):
    pairs = {}
    for pair in summary["pairs"]:
        key = matrix_pair_key(pair)
        if selected is not None and key not in selected:
            continue
        name = f"{key[0]} seed {key[1]}"
        if key in pairs or pair["status"] != "completed":
            raise ValueError(f"{name} must occur once and be completed.")
        try:
            verify_matrix_pair(viewer, summary, pair)
            verify_archived_attempts(viewer, summary, pair)
        except MATRIX_DATA_ERRORS as error:
            raise ValueError(f"{name}: {error}") from error
        pairs[key] = pair
    if selected is not None and (missing := missing_matrix_pairs(selected, pairs.keys())):
        raise ValueError(f"{viewer}: Missing requested pairs: {missing}.")
    return pairs


def compare_matrices(argv):
    parser = argparse.ArgumentParser(description="Check whether recorded matrix pairs have byte-identical match logs.")
    parser.add_argument("--compare-matrices", type=Path, nargs=2, required=True, metavar=("BASELINE", "CANDIDATE"))
    parser.add_argument("--details", action="store_true", help="Report which saved JSON fields differ in changed logs")
    args, selected = parse_matrix_pair_args(parser, argv)
    folders = [folder.resolve() for folder in args.compare_matrices]
    try:
        baseline, candidate = [read_matrix_summary(folder) for folder in folders]
        if not baseline["buildSha256"] or not candidate["buildSha256"]:
            raise ValueError("Both matrices must record engine build hashes.")
        controls = ("buildSha256", "intervals", "maxTicks", "opponent", "isolatedBotRandom")
        changed = [key for key in controls if baseline[key] != candidate[key]]
        if baseline.get("stopAtObjectives", False) != candidate.get("stopAtObjectives", False):
            changed.append("stopAtObjectives")
        if baseline.get("difficulty", DEFAULT_DIFFICULTY) != candidate.get("difficulty", DEFAULT_DIFFICULTY):
            changed.append("difficulty")
        if baseline.get("bot", DEFAULT_BOT) != candidate.get("bot", DEFAULT_BOT):
            changed.append("bot")
        if changed:
            raise ValueError("Matrix settings differ: " + ", ".join(changed))
        a, b = [complete_matrix_pairs(folder, summary, selected) for folder, summary in zip(folders, (baseline, candidate))]
        if a.keys() != b.keys():
            raise ValueError("The matrices do not contain the same map and seed pairs.")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Could not compare matrices: {error}\n")

    identical = 0
    for (map_name, seed), pair in a.items():
        for reference, comparison in zip(pair["runs"], b[(map_name, seed)]["runs"]):
            same = reference["sha256"] == comparison["sha256"]
            identical += same
            result = "byte-identical" if same else "different JSON"
            left, right = reference["observation"], comparison["observation"]
            if left != right:
                result += (f" ({left['stopReason']} at tick {left['observedThroughTick']} versus "
                           f"{right['stopReason']} at tick {right['observedThroughTick']})")
            print(f"{map_name} seed {seed}, interval {reference['interval']}: {result}")
            if args.details and not same:
                try:
                    first, second = (read_matrix_log(folder, record)
                                     for folder, record in zip(folders, (reference, comparison)))
                except MATRIX_DATA_ERRORS as error:
                    parser.exit(1, f"Could not read comparison details: {error}\n")
                missing = object()
                changed_fields = [key for key in sorted(first.keys() | second.keys())
                                  if first.get(key, missing) != second.get(key, missing)]
                if changed_fields:
                    print("  Changed fields: " + ", ".join(changed_fields))
                else:
                    print("  JSON values match. The original bytes differ.")
    total = 2 * len(a)
    print(f"{identical}/{total} match logs byte-identical.")
    return 0 if identical == total else 1


def prepare_matrix_retry(args):
    viewer = args.retry_matrix.resolve()
    data = retry_file_contention((viewer / "summary.json").read_bytes)
    summary = parse_matrix_summary(data)
    args.batch_id = summary.get("batchId")
    opponent = summary["opponent"]
    if opponent not in (*BOT_PROFILES, "observatory-fixed"):
        raise ValueError("The source matrix has an unknown opponent profile.")
    if type(summary["maxTicks"]) is not int or type(summary["isolatedBotRandom"]) is not bool:
        raise ValueError("The source matrix is missing valid tick-limit or random-stream settings.")

    args.benchmark = opponent == "observatory-fixed"
    args.opponent = None if args.benchmark else opponent
    args.intervals = summary["intervals"]
    args.max_ticks = summary["maxTicks"]
    args.isolate_bot_random = summary["isolatedBotRandom"]
    args.stop_at_objectives = summary.get("stopAtObjectives", False)
    args.difficulty = summary.get("difficulty", DEFAULT_DIFFICULTY)
    args.bot = summary.get("bot", DEFAULT_BOT)
    if args.timeout is None:
        timeout = summary.get("timeoutSeconds", 360)
        if type(timeout) is not int or timeout < 1:
            raise ValueError("The source matrix has an invalid wall-clock limit.")
        args.timeout = timeout
    if args.platform is None:
        platform = summary.get("platform")
        if platform is not None and (not isinstance(platform, str) or
                                     not re.fullmatch(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*", platform)):
            raise ValueError("The source matrix has an invalid platform assembly name.")
        args.platform = platform
    checkpoint = summary.get("requestedCheckpointTicks")
    if checkpoint is not None and (type(checkpoint) is not int or not 25 <= checkpoint < 2 ** 31):
        raise ValueError("The source matrix has an invalid checkpoint interval.")
    if args.checkpoint_ticks is None:
        args.checkpoint_ticks = checkpoint

    seen = set()
    unfinished = []
    source_attempts = {}
    for pair in summary["pairs"]:
        map_name, seed = matrix_pair_key(pair)
        key = (map_name, seed)
        if key in seen or args.benchmark and map_name != MAP_NAME:
            raise ValueError(f"Unexpected or duplicate source pair {map_name} seed {seed}.")
        seen.add(key)
        status = pair["status"]
        if status == "completed":
            try:
                verify_matrix_pair(viewer, summary, pair)
                verify_archived_attempts(viewer, summary, pair)
            except MATRIX_DATA_ERRORS as error:
                raise ValueError(f"{map_name} seed {seed} cannot be skipped: {error}") from error
        elif status in {"incomplete", "pending", "running", "failed", "interrupted"}:
            launch = (None if args.benchmark else map_name, seed)
            unfinished.append(launch)
            history = retry_history(viewer, summary, pair)
            if history:
                source_attempts[launch] = history
        else:
            raise ValueError(f"Unknown source status for {map_name} seed {seed}.")
    return unfinished, hashlib.sha256(data).hexdigest(), source_attempts


def write_matrix_summary(viewer, summary):
    data = (json.dumps(summary, indent=2) + "\n").replace("\n", os.linesep).encode("utf-8")
    publish_bytes(viewer / "summary.json", data)


def export_matrix_pair(viewer, directory, intervals, recordings, passed):
    matches = [match for match, _ in recordings]
    attacks, _, cutoff = combat_window(matches)
    production = shared_production_ms(matches)
    records = []
    files = []
    for interval, attack, (match, data) in zip(intervals, attacks, recordings):
        name = f"interval-{interval}.json"
        files.append((name, data))
        records.append({
            "interval": interval, "firstAttackTick": attack,
            "firstAttackMs": None if attack is None else attack * match["setup"]["timestepMs"],
            "observation": match["observation"], "mapUid": match["setup"]["mapUid"],
            "log": f"{directory}/{name}", "sha256": hashlib.sha256(data).hexdigest(),
        })
    pair_directory = viewer / directory
    pair_directory.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix=".recording-", dir=pair_directory) as temporary:
        staging = Path(temporary)
        for name, data in files:
            write_staged_bytes(staging / name, data)
        try:
            for name, _ in files:
                retry_file_contention(lambda: (staging / name).replace(pair_directory / name))
        except (OSError, KeyboardInterrupt):
            for name, _ in files:
                # A signal can arrive just after the rename returns.
                if not (staging / name).exists():
                    destination = pair_directory / name
                    try:
                        retry_file_contention(lambda: destination.unlink(missing_ok=True))
                    except OSError as error:
                        print(f"Could not remove unpublished log {destination}: {error}", file=sys.stderr, flush=True)
            raise
    return {"status": "completed" if passed else "incomplete", "commonFollowUpMs": cutoff,
            "commonProductionMs": production, "runs": records}


def archived_recording(pair, directory, subdirectory):
    records = [{**record, "log": f"{directory}/{subdirectory}/interval-{record['interval']}.json"}
               for record in pair["runs"]]
    result = {"status": "incomplete", "commonFollowUpMs": pair["commonFollowUpMs"], "runs": records}
    if "commonProductionMs" in pair:
        result["commonProductionMs"] = pair["commonProductionMs"]
    return result


def copy_source_attempt(viewer, directory, source, pair, subdirectory="source-attempt"):
    logs = [read_matrix_log_bytes(source, record) for record in pair["runs"]]
    result = archived_recording(pair, directory, subdirectory)
    pair_directory = viewer / directory
    pair_directory.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix=".archive-", dir=pair_directory) as temporary:
        staging = Path(temporary)
        for record, data in zip(result["runs"], logs):
            write_staged_bytes(staging / PurePosixPath(record["log"]).name, data)
        retry_file_contention(lambda: staging.replace(pair_directory / subdirectory))
    return result


def run_matrix(args, launches=None, retry_of=None, source_attempts=None):
    root = Path(tempfile.mkdtemp(prefix="matrix-", dir=args.output.resolve()))
    viewer = root / "viewer"
    viewer.mkdir()
    print(f"Matrix output: {root}", flush=True)
    if launches is None:
        launches = [
            (map_name, seed) for map_name in (args.maps or [args.map])
            for seed in (args.seeds or [args.seed])
        ]
    summary = {
        "version": 1,
        "batchId": getattr(args, "batch_id", None) or uuid4().hex,
        "buildSha256": {
            name: hashlib.sha256((args.engine / "bin" / name).read_bytes()).hexdigest()
            for name in ("OpenRA.dll", "OpenRA.Game.dll", "OpenRA.Mods.Common.dll", "OpenRA.Mods.Cnc.dll",
                         "OpenRA.Utility.dll", f"OpenRA.Platforms.{args.platform or 'Default'}.dll")
            if (args.engine / "bin" / name).is_file()
        },
        "intervals": args.intervals, "maxTicks": args.max_ticks, "timeoutSeconds": args.timeout,
        "retryTimeoutSeconds": args.retry_timeout,
        "requestedCheckpointTicks": args.checkpoint_ticks,
        "platform": args.platform,
        "opponent": "observatory-fixed" if args.benchmark else args.opponent or "normal",
        "isolatedBotRandom": args.benchmark or args.isolate_bot_random,
        "stopAtObjectives": args.stop_at_objectives,
        "difficulty": args.difficulty,
        "bot": args.bot,
        "pairs": [
            {"map": map_name or (MAP_NAME if args.benchmark else "blitz.oramap"),
             "seed": seed, "directory": f"pair-{index:03}", "status": "pending"}
            for index, (map_name, seed) in enumerate(launches, 1)
        ],
    }
    if retry_of is not None:
        summary["retryOfSha256"] = retry_of
    source_attempts = source_attempts or {}
    for entry, launch in zip(summary["pairs"], launches):
        diagnostics = [attempt for attempt in source_attempts.get(launch, []) if isinstance(attempt, str)]
        if diagnostics:
            entry["priorFailures"] = diagnostics
    write_matrix_summary(viewer, summary)
    if source_attempts:
        source = args.retry_matrix.resolve()
        for entry, launch in zip(summary["pairs"], launches):
            history = [attempt for attempt in source_attempts.get(launch, []) if isinstance(attempt, dict)]
            try:
                for index, attempt in enumerate(history, 1):
                    folder = "source-attempt" if index == len(history) else f"earlier-attempt-{index:03}"
                    # Publish the expected paths and hashes before making the archived files visible.
                    entry["pendingArchive"] = archived_recording(attempt, entry["directory"], folder)
                    write_matrix_summary(viewer, summary)
                    try:
                        archived = copy_source_attempt(viewer, entry["directory"], source, attempt, folder)
                    except RECORDING_ERRORS as error:
                        print(f"{entry['map']} seed {entry['seed']}: source logs could not be copied. {error}",
                              file=sys.stderr, flush=True)
                    else:
                        if previous := entry.get("sourceAttempt"):
                            entry.setdefault("earlierAttempts", []).append(previous)
                        entry["sourceAttempt"] = archived
                    del entry["pendingArchive"]
                    write_matrix_summary(viewer, summary)
            except KeyboardInterrupt:
                entry["status"] = "interrupted"
                write_matrix_summary(viewer, summary)
                print(f"Matrix interrupted. See {viewer / 'summary.json'}.", file=sys.stderr)
                return 130
    for entry, (map_name, seed) in zip(summary["pairs"], launches):
        session = root / entry["directory"]
        session.mkdir()
        entry["status"] = "running"
        write_matrix_summary(viewer, summary)
        print(f"Recording {entry['map']} with seed {seed}.", flush=True)
        pair_args = argparse.Namespace(**(vars(args) | {"map": map_name, "seed": seed}))
        try:
            try:
                passed, recordings = run_session(pair_args, session)
            except MissingCheckpointTimeout as error:
                if not args.retry_timeout:
                    raise
                recordings = None
                entry["firstAttempt"] = {"status": "failed", "error": error.description}
                print(error, file=sys.stderr, flush=True)
            else:
                observations = [match["observation"] for match, _ in recordings]
                if args.retry_timeout and any(observation["stopReason"] == "wall_timeout" for observation in observations):
                    entry["firstAttempt"] = {
                        "directory": entry["directory"],
                        "observations": observations,
                        **export_matrix_pair(viewer, f"{entry['directory']}/first-attempt",
                                             args.intervals, recordings, passed),
                    }
            if "firstAttempt" in entry:
                retry = session / "retry"
                try:
                    retry.mkdir()
                    write_matrix_summary(viewer, summary)
                    print(f"Retrying {entry['map']} seed {seed} with a {args.retry_timeout}s timeout.", flush=True)
                    pair_args.timeout = args.retry_timeout
                    passed, recordings = run_session(pair_args, retry)
                except RECORDING_ERRORS as error:
                    if recordings is None:
                        raise RuntimeError(f"Retry failed. {error}") from error
                    entry["retryError"] = str(error)
                    print(f"{entry['map']} seed {seed}: retry failed, retaining first-attempt logs. {error}",
                          file=sys.stderr, flush=True)
            entry.update(export_matrix_pair(viewer, entry["directory"], args.intervals, recordings, passed))
        except KeyboardInterrupt:
            entry["status"] = "interrupted"
            write_matrix_summary(viewer, summary)
            print(f"Matrix interrupted. See {viewer / 'summary.json'}.", file=sys.stderr)
            return 130
        except RECORDING_ERRORS as error:
            entry["status"] = "failed"
            entry["error"] = str(error)
            print(f"{entry['map']} seed {seed}: {error}", file=sys.stderr, flush=True)
        write_matrix_summary(viewer, summary)
    completed_pairs = [entry for entry in summary["pairs"] if entry["status"] == "completed"]
    combat_cutoffs = sum(entry["commonFollowUpMs"] is not None for entry in completed_pairs)
    production_cutoffs = sum(entry["commonProductionMs"] is not None for entry in completed_pairs)
    completed = len(completed_pairs)
    print(f"{completed}/{len(launches)} pairs completed, {combat_cutoffs} with a shared combat cutoff "
          f"and {production_cutoffs} with a shared production cutoff. See {viewer / 'summary.json'}.")
    return 0 if completed == len(launches) else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--compare-matrices" in argv:
        return compare_matrices(argv)
    if any(option == "--verify-matrix" or option.startswith("--verify-matrix=") for option in argv):
        return verify_matrix(argv)
    if "--compare-logs" in argv:
        return compare_logs(argv)

    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="For saved data, use --compare-logs A.json B.json, --verify-matrix VIEWER_FOLDER, "
        "or --compare-matrices BASELINE CANDIDATE.",
    )
    parser.add_argument("engine", type=Path, help="Path to the built OpenRA-ClassicAI checkout")
    parser.add_argument("--content", type=Path, required=True, help="OpenRA Content directory containing ra/v2")
    parser.add_argument("--output", type=Path, required=True, help="Parent directory for the two runs")
    seeds = parser.add_mutually_exclusive_group()
    seeds.add_argument("--seed", type=int)
    seeds.add_argument("--seeds", nargs="+", type=int, metavar="SEED", help="Record a pair for each listed seed")
    parser.add_argument("--intervals", nargs=2, type=int, metavar=("A", "B"))
    parser.add_argument("--retry-matrix", type=Path, metavar="VIEWER_FOLDER",
                        help="Record only unfinished pairs from a saved matrix into a new folder")
    parser.add_argument("--timeout", type=int, help="Maximum wall-clock seconds per match (default 360)")
    parser.add_argument("--checkpoint-ticks", type=int, metavar="TICKS",
                        help="Request an export checkpoint interval of at least 25 ticks")
    parser.add_argument("--retry-timeout", type=int, metavar="SECONDS",
                        help="Retry a matrix pair once after a recorded timeout, using a longer limit")
    parser.add_argument("--stop-at-objectives", action="store_true",
                        help="End recording on the simulation tick that resolves the stock match objectives")
    parser.add_argument("--benchmark", action="store_true", help="Use the fixed opponent on Observatory Range")
    parser.add_argument("--isolate-bot-random", action="store_true",
                        help="Use a seeded bot random stream separate from presentation draws")
    maps = parser.add_mutually_exclusive_group()
    maps.add_argument("--map", metavar="MAP.oramap", help="Use a stock Red Alert map instead of Blitz")
    maps.add_argument("--maps", nargs="+", metavar="MAP.oramap", help="Record a pair on each listed stock map")
    parser.add_argument("--difficulty", choices=DIFFICULTIES,
                        help="Select the Classic difficulty preset. Defaults to classic-normal.")
    parser.add_argument("--bot", choices=BOT_PROFILES,
                        help="Set the recorded bot at spawn 1. Defaults to rush.")
    parser.add_argument("--opponent", choices=BOT_PROFILES,
                        help="Change the Soviet opponent profile for both skirmishes")
    parser.add_argument("--max-ticks", type=int,
                        help="Stop at this simulation tick. Defaults to 12000 for the benchmark and matrix, or zero otherwise.")
    parser.add_argument("--dotnet", default="dotnet", help="Path to the .NET executable")
    parser.add_argument("--platform", help="Optional OpenRA platform assembly name")
    args = parser.parse_args(argv)
    if args.checkpoint_ticks is not None and not 25 <= args.checkpoint_ticks < 2 ** 31:
        parser.error("--checkpoint-ticks must be between 25 and 2147483647.")
    retry_inputs = None
    if args.retry_matrix is not None:
        if (args.map or args.maps or args.seed is not None or args.seeds or args.intervals or
                args.bot or args.opponent or args.difficulty or args.benchmark or args.isolate_bot_random or
                args.stop_at_objectives or args.max_ticks is not None):
            parser.error("--retry-matrix inherits match controls from the source matrix.")
        try:
            retry_inputs = prepare_matrix_retry(args)
        except (OSError, KeyError, TypeError, ValueError) as error:
            parser.exit(1, f"{args.retry_matrix}: {error}\n")
    args.difficulty = args.difficulty or DEFAULT_DIFFICULTY
    args.bot = args.bot or DEFAULT_BOT
    args.seed = 42 if args.seed is None else args.seed
    args.intervals = args.intervals or [2, 4]
    args.timeout = 360 if args.timeout is None else args.timeout

    if args.checkpoint_ticks is None:
        inherited = os.environ.get(CHECKPOINT_ENV, "").strip().removeprefix("+").lstrip("0")
        if re.fullmatch(r"[0-9]{1,10}", inherited) and 25 <= int(inherited) < 2 ** 31:
            args.checkpoint_ticks = int(inherited)
    if args.retry_timeout is not None and (not (args.seeds or args.maps or args.retry_matrix) or args.retry_timeout <= args.timeout):
        parser.error("--retry-timeout requires matrix mode and a limit greater than --timeout.")
    if args.benchmark and (args.map or args.maps or args.opponent):
        parser.error("The fixed benchmark has its own map and opponent.")
    selected_maps = args.maps or ([args.map] if args.map else [])
    if any(not re.fullmatch(r"[a-z0-9-]+\.oramap", name) for name in selected_maps):
        parser.error("Use a stock map filename such as warwind.oramap.")
    if args.max_ticks is None:
        args.max_ticks = 12000 if args.benchmark or args.maps or args.seeds else 0
    if args.benchmark and args.bot != DEFAULT_BOT:
        parser.error("The fixed benchmark requires the rush bot.")
    if args.benchmark and args.difficulty != DEFAULT_DIFFICULTY:
        parser.error("The fixed benchmark requires classic-normal difficulty.")
    if args.benchmark and args.stop_at_objectives:
        parser.error("The fixed benchmark requires the tick limit to be the endpoint.")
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

    if retry_inputs is not None and not retry_inputs[0]:
        print("All source pairs are complete and verified.")
        return 0
    args.output.mkdir(parents=True, exist_ok=True)
    if retry_inputs is not None or args.seeds or args.maps:
        try:
            return run_matrix(args, *(retry_inputs or ()))
        except KeyboardInterrupt:
            parser.exit(130, "Matrix interrupted. Resume from the last published viewer summary.\n")
        except OSError as error:
            parser.exit(1, f"Matrix stopped while accessing files: {error}\n")
    session = Path(tempfile.mkdtemp(prefix=f"seed-{args.seed}-", dir=args.output.resolve()))
    try:
        passed, _ = run_session(args, session)
        return 0 if passed else 1
    except KeyboardInterrupt:
        parser.exit(130, f"Run interrupted. Partial output is in {session}\n")
    except RECORDING_ERRORS as error:
        parser.exit(1, f"{error}\nPartial output is in {session}\n")


if __name__ == "__main__":
    raise SystemExit(main())
