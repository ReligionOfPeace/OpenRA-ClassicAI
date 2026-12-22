# The Bot Observatory

Compare production, squad formation, first attack decisions, and combat
outcomes in two OpenRA runs. Open
[`index.html`](index.html) in a browser. The viewer starts with two simulated
runs, reads imported JSON locally, and shows both runs on one elapsed-time scale.

## Check the viewer

From the repository root, run the dependency-free checks with Node.js 22 or
later:

```sh
node --test tools/bot-observatory/viewer.test.cjs
```

The suite drives the viewer's file inputs and timeline handlers with a minimal
DOM harness. It checks historical log import, the inclusive observation
cutoff, rejection of duplicate unit losses, and how the timeline displays a
retreat decision that issued zero orders. It also imports every bundled match
log through the same file-input handler. No game assets or match recording
are required. GitHub's Linux CI runs the same suite.

## Compare the same amount of combat time

The pair runner aligns combat summaries to the first issued attack order in
each run. When both orders are observed, it counts events only through the
shorter shared follow-up window. Events at that boundary count. If either
opening is unobserved, the runner reports that there is no common window
and gives the individual coverage it has. The JSON exports still contain
each complete recorded trace. In the browser viewer, choose **Since first
attack order** and click **Jump to shared cutoff** to inspect the same
window. The viewer labels the shared duration and the run that sets it,
and marks the cutoff on the combat overview. The slider can still show a
longer individual trace.

The simulated examples open with the cursor at 28.00 seconds, which is the
full recorded follow-up for Run A. [Before clicking the button](screenshots/before-cutoff.jpg)

After clicking **Jump to shared cutoff**, the cursor moves to 19.60 seconds.
Both runs have observations through that point after their respective first
attack orders. [After clicking the button](screenshots/shared-cutoff.jpg)

Recompute the runner's comparison from two saved logs without launching OpenRA:

```sh
python3 tools/bot-observatory/run-pair.py --compare-logs path/to/a.json path/to/b.json
```

Use logs with recorded observation endpoints, different bot intervals, and
matching control settings. The command reports each endpoint before the
comparison.

The comparison checks run with:

```sh
python3 -m unittest discover -s tools/bot-observatory -p 'test_*.py'
```

## Compare production over the same match time

Use **Jump to shared production cutoff** below the resource charts to move
the match cursor to the earlier production endpoint. Queue and completion
counts include jobs at that endpoint. Funds and payments use the last
recorded resource sample at or before the cursor, and each card labels the
sample time. The dashed line marks the cutoff when one trace extends farther.

You can keep inspecting the longer trace beyond that point. The shorter
card identifies where its observations end. Production deltas and paired
queue highlights appear only within the shared window. Timed-out traces
and older logs without an observation endpoint have a provisional cutoff.
For the older logs, the last resource sample bounds the comparison.

`--compare-logs` prints production totals for each recording and, when
the endpoints differ, totals through the shared production cutoff.

To save the same figures for an entire batch, run the offline verifier:

```sh
python3 tools/bot-observatory/run-pair.py --verify-matrix path/to/viewer --production-csv > production.csv
```

The report contains one row per recorded interval, including archived attempts.
Recorded totals use each log's endpoint, and shared totals use the shorter
endpoint for that attempt. Times are in milliseconds. The sample columns
identify when funds were recorded, and blank fields mean the trace or sample
was unavailable. The verify command still exits with status 1 when a pair is
unfinished or invalid. A failed retry that shows its original attempt again
contributes one set of rows for that attempt.

## Record a cadence pair

On an Observatory checkout the exporter is already integrated. Build directly
from the repository root with the .NET 10 SDK. On Apple Silicon use the
`osx-arm64` native target.

```sh
dotnet build OpenRA.Launcher/OpenRA.Launcher.csproj -p:TargetPlatform=osx-arm64
dotnet build OpenRA.Platforms.Default/OpenRA.Platforms.Default.csproj -p:TargetPlatform=osx-arm64
dotnet build OpenRA.Mods.Cnc/OpenRA.Mods.Cnc.csproj -p:TargetPlatform=osx-arm64
```

For a separate baseline checkout pinned at
`02ab064f89aa65ab7e3d38abf201586136d64082`, apply the
[exporter patch](openra-exporter.patch) before building:

```sh
git apply --check /path/to/bot-observatory/openra-exporter.patch
git apply /path/to/bot-observatory/openra-exporter.patch
```

Run the pair from a desktop session with OpenRA's Red Alert content installed.
This command uses the included [Blitz skirmish profile](blitz.settings.yaml)
and stores each match's settings and logs in a fresh directory.

```sh
python3 /path/to/bot-observatory/run-pair.py /path/to/OpenRA-ClassicAI \
  --content "$HOME/Library/Application Support/OpenRA/Content" \
  --output ./observatory-runs --seed 42 --intervals 2 4
```

The profile records a Rush bot at spawn 1 against a Normal bot at spawn 2 by
default. Use `--bot` to record a different bot style and `--opponent` to
select its opponent. Both accept `rush`, `normal`, `turtle`, and `naval`.
Both bots use Classic Normal by default. Use `--difficulty classic-easy` or
`--difficulty classic-hard` to select a different preset on stock maps. The
fixed benchmark uses Rush on Classic Normal.

The viewer displays the recorded bot style and difficulty. Matrices store both
settings, the verifier checks them against the logs, and retries inherit them.
Legacy matrices without these fields use Rush and Classic Normal. The
`--intervals` flag overrides the recorded bot's update interval. Other preset
behavior still applies, including the order quotient and enabled bot modules.
Classic Easy gives gameplay bonuses to human players.

Each run ends when the match ends, all four milestones occur, or the wall-clock
timeout expires. You can also set a simulation cutoff with `--max-ticks`.
Import the two `match-*.json` files in the viewer. Missing events appear as
dashes. The comparison reports `B − A`. A positive value means the event happened
later in B.

The exporter can also be enabled in a manually configured local `ra-classic`
skirmish. Set `OPENRA_OBSERVATORY_DIR` to a writable directory before launching
OpenRA. Set `OPENRA_OBSERVATORY_SPAWN` to an explicit spawn number to record
only that bot. `OPENRA_OBSERVATORY_INTERVAL` overrides the cadence only when a
spawn is selected. `OPENRA_OBSERVATORY_SEED` fixes the lobby seed and derives
the local random seed. Both seeds are recorded. On Blitz, the two bots
share this local stream with each other and some presentation effects.
Compare Blitz runs with the same game speed, renderer, lobby settings, and
opponent. A reactive opponent can behave differently after the first
divergence. For stock-map repeats, add `--isolate-bot-random` to separate
both bots' random draws from presentation draws. The bots still share a
stream with each other. The runner checks the exported `setup.botRandomSeed`
in both matches. Keep this option consistent across repeats. The fixed
benchmark already uses the isolated stream.

For stock matches that may finish on objectives, add `--stop-at-objectives`.
The recorder waits past the fourth milestone and stops at the end of the
simulation tick on which OpenRA schedules game over. This avoids including
ticks run during the wall-clock delay before the results screen. An explicit
`--max-ticks` cap takes precedence if both conditions occur on the same tick.
The fixed benchmark requires its tick cap. For an exported local skirmish
with automatic stopping enabled, `OPENRA_OBSERVATORY_STOP_AT_OBJECTIVES=1`
enables the same endpoint.

For long recordings, pass `--checkpoint-ticks 250` or set
`OPENRA_OBSERVATORY_CHECKPOINT_TICKS` to request
fewer intermediate JSON checkpoints. For example, `250` writes a checkpoint
at the first economy sample at least 250 ticks after the last write. The
default is 25 ticks. Milestones and graceful stops still write immediately,
and economy sampling and final log contents use the original cadence. If the
client is killed, a sparser schedule may leave an older partial checkpoint.
New matrix summaries record the explicit or inherited interval request as
`requestedCheckpointTicks`. With no valid request, the field is null.

## Compare on another stock map

Build the OpenRA utility alongside the skirmish client. Choose a bundled
`.oramap` filename and an opponent, then use the same options for both
cadences:

```sh
dotnet build OpenRA.Utility/OpenRA.Utility.csproj -p:TargetPlatform=osx-arm64
python3 tools/bot-observatory/run-pair.py . \
  --content "$HOME/Library/Application Support/OpenRA/Content" \
  --output ./observatory-runs --seed 42 --intervals 2 4 \
  --map ore-gardens.oramap --opponent turtle --max-ticks 6000
```

The runner asks OpenRA for the selected map's UID and checks the exported
map and opponent in both logs. Use an appropriate map if selecting a naval
opponent. The fixed-opponent benchmark below keeps its own map and opponent.

## Record a matrix of stock-map pairs

Use `--maps`, `--seeds`, or both to record a pair for each map and seed
combination. Each pair uses the same opponent and tick limit. The matrix
default is 12,000 ticks per match.

```sh
python3 tools/bot-observatory/run-pair.py . \
  --content "$HOME/Library/Application Support/OpenRA/Content" \
  --output ./observatory-runs --maps warwind.oramap blitz.oramap \
  --seeds 42 43 --intervals 2 4 --opponent normal --isolate-bot-random \
  --max-ticks 13500
```

The runner captures the bytes of each log at the end of its recording and
uses those same bytes for the viewer export and checksum. If a synced folder
adds a numbered copy, the runner can still use the original when all copies
have the same recording identifier. Publication requires the original
when only a numbered copy is present. Multiple distinct recordings require
investigation. The runner writes each pair into its own directory under a fresh `matrix-*`
folder. The `viewer` subfolder contains only the comparison summary and
match logs. Its `summary.json` updates after every pair and records the build
hashes, run endpoints, first attack times, shared cutoff, and log locations.
If a recording is malformed or its endpoint conflicts with the requested tick
limit, the runner reports the source path and marks the affected pair as
failed. Other pairs continue recording. Both captured files are staged before
either final filename appears. The summary references the new files only
after both have been published. A failed publication leaves an earlier retry
archive available if one was already published.
If a running game cannot write a checkpoint because a file is temporarily
held, it keeps recording and tries again at the next scheduled checkpoint
or milestone. At the final simulation tick, the game briefly retries the
same snapshot so it can retain the exact endpoint.
The runner briefly retries a busy or shared file while writing a temporary
checkpoint, summary, or log and while promoting it into place. Each staged
write starts from the full captured payload. A failed checkpoint or summary
write keeps the previous file in place and removes the temporary copy.
The runner also retries busy recording and archive reads before validation,
and retries removing a newly promoted log when publication of its pair fails.
If the log remains held, the runner reports its path. The published summary
omits the logs left behind by that failed publication.
If a summary update still fails, the command reports the file error. Use
`--retry-matrix` with the last readable viewer folder to resume.
An interruption stops the batch even if its last checkpoint cannot be read.
The summary identifies the interrupted pair so it can be resumed.
In the browser viewer, choose the `viewer` subfolder and select a recorded pair
to open both logs together. Expand **Batch results** and use **Open pair**
to load an available attempt directly from its row. The row button marks
the attempt currently loaded. Select a cutoff value in that row to load the
pair and jump there. **Back to Batch results** returns to the cutoff control
that opened the comparison or to **Open pair** for the current attempt.
The table shows first attack times, each run's endpoint, shared combat and
production cutoffs, and the status of pairs still recording or unavailable. Combat
coverage is measured after each first attack order. Production coverage
uses the shared match clock. Older manifests show a dash in the production
column. Opening a pair derives production coverage from its logs and
checks it against the manifest when the field is present. An incomplete pair with both logs
can be opened from the same picker. Its combat comparison uses the recorded
coverage and marks the shared cutoff as provisional. If either first attack
is missing, the jump button stays disabled. The viewer checks SHA-256 log
checksums when the manifest supplies them and the browser supports local
cryptography. It also checks the logged intervals, opponent, random stream,
and tick limit against those fields when the manifest provides them. Both
logs must agree on the remaining recorded controls, including lobby options.
A pair's status must agree with the recorded stop reasons. **Log checksums
verified** confirms both files matched their manifest. Use the command-line
verifier when browser checksum verification is unavailable. Re-select the
same folder to read a newer manifest. If the folder has no valid manifest,
the current batch stays available. When a refreshed batch adds recordings with
declared checksums and both log files, the viewer announces their availability
even with no pair selected. New matrix exports carry a batch identifier that
a retry inherits, so fresh runs with identical settings stay separate.
For older exports the viewer matches shared recording declarations, or the
same settings and map/seed pairs when no recording has been declared. The **Batch results** table labels each newly
available recording, including when several arrive in one refresh. Use **Go
to new pair** to focus the first new recording's **Open pair** button while
keeping the current comparison. In a multi-map batch, use **Map** to show
one map. **Show only new recordings** can narrow those results further. A
same-batch refresh keeps the selected map while it is present and keeps the
new-only filter while new recordings remain available. If a new pair is
still declared in the manifest and its logs are temporarily missing, the
table shows the available rows until the new recording returns. If no rows match,
**Clear filters** restores the whole table. **Go to new pair**
and **Back to Batch results** clear any filter that hides their destination.
Open a pair to verify its logs.
When the new manifest contains the selected attempt with the same verified log hashes,
both clocks keep their positions. **Back to Batch results** returns to the
cutoff that opened the comparison when that control is available, scrolling
it into view in the table. If the attempt is missing from the
new folder or its logs fail verification, the previous comparison stays
visible and **Back to Batch results** focuses the table summary. Reopen a
folder with that attempt and both valid logs to restore the selection. If a refresh arrives while a chosen pair is loading, a browser
with checksum support continues the selection using matching logs from the
refreshed folder. A selected cutoff opens after those logs pass verification.
Keyboard focus follows the same batch control when the recording can be
matched by its log checksums. Otherwise it returns to the batch summary.

When a first attack was unobserved, the picker and the offline verifier
list the shared production cutoff if both logs cover production. A failed pair leaves its
logs in place, and the remaining pairs still run. Add `--retry-timeout` with a value greater than `--timeout` to
retry once after a wall-clock timeout, including when a run times out before
writing its first checkpoint. In that case, the batch results show the first
attempt's timeout without a cutoff. The original engine output remains in
the run directory. If both first-attempt logs are available, the runner keeps
them in the portable viewer folder and records their endpoints
and checksums in the summary. While the retry is running, you can open the
first attempt and inspect its provisional cutoff. When both attempts have
logs, use **First attempt** and **Retry** in the same picker to switch between
them. The offline verifier checks the archived first-attempt logs too. If the retry fails
before it can produce a pair, the viewer export retains the two original logs
as incomplete. The viewer and text verifier show the retry error alongside
that provisional comparison. When the first attempt had no checkpoint and
the retry fails, the pair is marked failed and both diagnostics remain in the
summary. The command exits
nonzero if any pair still fails or stops unexpectedly.

### Retry unfinished entries

Point the runner at a saved matrix's viewer folder to create a fresh batch
containing only unfinished pairs. The retry keeps the source map and seed
combinations, recorded bot style, bot intervals, difficulty, opponent, random stream,
and tick limit.
The viewer labels the resumed pair **Retry**, including when the source
contains only a failure diagnostic and has no pair to archive.
The source wall-clock limit and platform are used by default. Pass
`--timeout` to give slow matches more time.

```sh
python3 tools/bot-observatory/run-pair.py . \
  --content "$HOME/Library/Application Support/OpenRA/Content" \
  --output ./observatory-runs --retry-matrix ./previous-matrix/viewer --timeout 900
```

The runner verifies completed pairs before skipping them. It leaves the
source folder intact and records its summary hash in the new manifest.
The retry inherits the objective-stopping setting along with the other match
controls. Valid logs from an incomplete source pair are copied into the new
viewer folder. Select **Source attempt** and **Retry** to compare their
cutoffs in one folder. When resuming an interrupted or incomplete retry,
the latest inspectable attempt becomes **Source attempt**. Older verified
attempts appear first as **Earlier attempt 1**, **Earlier attempt 2**, and
so on. The runner skips missing or damaged source logs and can still
retry the pair. Failure messages from earlier runs remain visible as
**Prior failure** rows even when they have no recording, including when a
failed automatic retry fell back to the first attempt's logs. The original
engine log paths stay in their source manifests. The new folder publishes
all prior failures before it starts copying recordings and updates the
manifest before and after each copy. A new resume can recover an archive
whose files were copied just before an interruption, once both logs match
their recorded hashes and match settings. If a later copy fails, the newest
successfully copied recording remains the source attempt. The text report
from the offline verifier lists these messages and checks every copied
recording.
If the source records a checkpoint interval, the retry uses it unless
`--checkpoint-ticks` supplies a new request.

### Verify a saved matrix

Use the runner to audit a portable viewer export without OpenRA or game
content. It checks the log hashes and recorded controls and recalculates
first attack times and shared cutoffs from the saved observations. The text
report lists each verified archived attempt and its provisional cutoff. An
interrupted copy is also reported when it contains a verified archive that
the next resume can recover. In the viewer, open the original interrupted
folder and look for **Copied archive**. Its cutoff is available once both
files pass checksum and match checks. The archive stays provisional and
can be inspected before another run starts. If two archive rows contain
identical logs, refreshing preserves the selected comparison and cutoff
focus when the original log paths still identify its row.

```sh
python3 tools/bot-observatory/run-pair.py --verify-matrix ./observatory-runs/matrix-EXAMPLE/viewer
python3 tools/bot-observatory/run-pair.py --verify-matrix ./observatory-runs/matrix-EXAMPLE/viewer --csv > matrix.csv
```

The command exits successfully when every pair is complete and verifies.
A completed pair with no shared cutoff still passes verification. For a
partial batch, the command reports each pair it can verify and exits with
status 1. Add `--pair MAP.oramap SEED` to limit the verification and either
CSV report to the selected pairs. Repeat the option to select multiple pairs.
CSV uses integer milliseconds and leaves unobserved values blank.

To check that a change in checkpoint frequency leaves final logs identical,
compare two complete exports from the same build with the same maps, seeds,
intervals, tick limit, difficulty, recorded bot style, opponent, objective-stopping setting,
and random settings.

```sh
python3 tools/bot-observatory/run-pair.py --compare-matrices ./baseline/viewer ./candidate/viewer
```

To compare a completed pair while the rest of a batch is recording, add
`--pair` with the map filename and seed. Repeat the option for multiple pairs.
Each selection must be complete and verify in both exports.

```sh
python3 tools/bot-observatory/run-pair.py --compare-matrices ./baseline/viewer ./candidate/viewer \
  --pair ore-gardens.oramap 43
```

The comparison verifies the selected pairs and their archives before checking final log hashes. Differences
in the requested checkpoint interval or timeout are allowed. A changed log
or mismatched batch exits with status 1. Add `--details` to list the JSON
fields that differ in changed logs and identify byte differences where the
decoded values match. The command includes recorded
stop ticks when endpoints differ. An exact `match_ended` endpoint is the
tick that was observed when OpenRA signaled game over. The objective system
can delay that signal in wall-clock time, so a naturally ended replay can
record a different final tick even when its opening milestones match.
Use `--stop-at-objectives` in both stock-map batches to compare up to the
objective-resolution tick.

## Run the fixed-opponent benchmark

Add `--benchmark` to run the original Observatory Range map. The launcher
generates the map in each isolated support directory using installed Red
Alert terrain. The fixed opponent issues four waves at ticks 750, 2000,
3500, and 5200. Each wave has a preset composition, spawn positions, and
destination. The modified Classic Normal squad threshold is six for both
cadences. The map leaves the simulation running after either side is
eliminated so both runs can reach the same observation limit.

```sh
python3 /path/to/bot-observatory/run-pair.py /path/to/OpenRA-ClassicAI \
  --content "$HOME/Library/Application Support/OpenRA/Content" \
  --output ./observatory-runs --benchmark --seed 42 --intervals 2 4
```

The default benchmark limit is 12,000 simulation ticks. The run pair passes
only when both logs confirm that exact cutoff. Use `--max-ticks` to change
the observation window and `--timeout` to give a slower machine more
wall-clock time. The benchmark checks the map checksum and fixed opponent
before comparing the timelines. It also checks the dispatched wave ticks
against [the schedule](benchmark/waves.json). The benchmark seeds a
dedicated bot random stream and records it as `setup.botRandomSeed`.
Combat outcomes can still depend on both sides' actions and game rules.

## Compare squads and attacks

Import both match logs and use **Inspect at** for the same point in both
runs. The squad overview marks formation and each squad’s first attack
on the shared time scale. Select a mark to inspect that moment.
**Active rosters** lists the units assigned
at the cursor. The event table also lists joins, departures, and
disbanding. Unit IDs identify actors within each run.

**Run A first attack** and **Run B first attack** move the cursor to
the corresponding match milestone. The squad cards name the squad, its
formation time and reason, the decision that queued its first attack,
the target, and the participants when the order was issued. The event
table shows queue and issue separately when they fell on different
ticks. Use **Squad type** or **First attack squads only** to focus the
history. **Show decision checks** displays the scheduled Assault and
Rush evaluations, including the available units and required count.

A squad forms when its first member joins. The raw trace also records
registry entries that never gained members. A departure uses the tick
when the squad manager removes the actor from the roster. Squads
already present when recording starts display their first observed
roster. The attack trace covers
the AI’s marked, enemy-targeted squad attack orders. The game’s
automatic attacks and ordinary defense orders have their own paths.
The viewer still opens older milestone and production logs.

## How seed 42 reached its first attack

Load the [2-tick run](squad-runs/seed42-interval2.json) as A and the
[4-tick run](squad-runs/seed42-interval4.json) as B. At 109.60 s,
expand B’s **Active rosters** to see its Protection squad. Select
**Run B first attack** to see the Rush decision and the unit it sent.

Both runs formed Protection squads first, at 24.40 s in A and
30.24 s in B. The first squads to issue a recorded attack followed
different formation paths.

| | Run A, 2 ticks | Run B, 4 ticks |
|---|---|---|
| First attacking squad | Assault #3 at 38.80 s | Rush #7 at 125.12 s |
| Formation check | 6 eligible, threshold 6 | 14 ground units, threshold 6, 1 unassigned |
| Members | 4 Rifle Infantry, 2 Rocket Soldiers | 1 Rifle Infantry |
| First order | 39.76 s toward a Mobile Construction Vehicle | 127.52 s toward a Construction Yard |

B’s Protection #6 took 13 units at 109.44 s in response to a Heavy
Tank. At 109.60 s, B’s Assault check found zero unassigned units. Its
later Rush check counted the 13 units already in Protection and the one
unassigned Rifle Infantry that joined the Rush. Each first attack order
followed a ground engagement check that approved the attack after
assessing four nearby enemies.

A diagnostic replay separated B’s two checks. The Rush formation
scan found zero eligible defenders near the target base at 125.12 s.
The engagement scan at 127.52 s assessed four enemy actors. Both first
engagement checks scored 15 on the engine’s attack-or-flee scale.
The attack branch accepts scores below 30.

Removing only the [70 s wave](squad-runs/seed42-interval4-omit-wave-3500.json)
left 11 units available at B’s 77.60 s Assault check. That squad
issued its first attack at 79.52 s. Removing only the
[104 s wave](squad-runs/seed42-interval4-omit-wave-5200.json)
left 13 units eligible for Assault at 109.60 s and led to a first
attack at 115.52 s. These controls each reached the same 240 s cutoff.

In the [2-tick](squad-runs/seed42-no-waves-interval2.json)
and [4-tick](squad-runs/seed42-no-waves-interval4.json) runs with all
waves removed, both bots formed Assault as their first squad. Their
first attack orders came at 39.76 s and 79.52 s.

With the squad threshold raised from six to twelve, the
[2-tick run](squad-runs/seed42-threshold12-interval2.json)
formed its attack squad at 86.80 s and issued the first order at
87.76 s. The [4-tick run](squad-runs/seed42-threshold12-interval4.json)
still met its Rush threshold with 14 ground units at 125.12 s.
Its first order again went to one Rifle Infantry at 127.52 s.

## Squad benchmark runs

Every fixed-opponent pair ran to 240 s. The first formation column
includes Protection squads. An em dash marks an event unobserved at
the cutoff.

| Seed | First formed, A | First formed, B | First attack, A | First attack, B | Import logs |
|---:|---|---|---|---|---|
| 42 | Protection 24.40 s | Protection 30.24 s | Assault 39.76 s | Rush 127.52 s | [2 ticks](squad-runs/seed42-interval2.json) · [4 ticks](squad-runs/seed42-interval4.json) |
| 43 | Protection 40.96 s | Protection 48.16 s | Assault 59.28 s | Assault 148.56 s | [2 ticks](squad-runs/seed43-interval2.json) · [4 ticks](squad-runs/seed43-interval4.json) |
| 44 | Protection 24.16 s | Protection 28.96 s | Assault 66.04 s | Assault 72.08 s | [2 ticks](squad-runs/seed44-interval2.json) · [4 ticks](squad-runs/seed44-interval4.json) |
| 45 | Protection 23.80 s | — | Assault 74.56 s | — | [2 ticks](squad-runs/seed45-interval2.json) · [4 ticks](squad-runs/seed45-interval4.json) |
| 46 | Protection 75.76 s | Protection 196.88 s | Assault 142.60 s | — | [2 ticks](squad-runs/seed46-interval2.json) · [4 ticks](squad-runs/seed46-interval4.json) |
| 47 | Protection 24.16 s | Protection 56.64 s | Assault 42.80 s | Assault 151.60 s | [2 ticks](squad-runs/seed47-interval2.json) · [4 ticks](squad-runs/seed47-interval4.json) |

Protection was the earliest formation in every fixed-opponent run
that formed a squad. At the cutoff, B on seed 45 had formed zero
squads. B on seed 46 had formed one Protection squad and recorded
zero attack orders.

In a longer seed 46 run, B formed a second Protection squad at
255.76 s. Its 34 Assault checks found at most two eligible units
against the six-unit threshold. Both extended runs reached the
wall-clock limit. B’s last confirmed checkpoint was 1,093.84 s
with zero recorded attack orders. Compare the
[extended 2-tick run](squad-runs/seed46-extended-interval2.json)
and [extended 4-tick run](squad-runs/seed46-extended-interval4.json).

In the reactive Blitz pair, the
[2-tick run](squad-runs/blitz-seed42-interval2.json)
queued its 34-unit Rush’s first order at 240.80 s and issued it at
240.82 s. Inspect 240.80 s to see the queued decision, then 240.82 s
to see the issued order. The
[4-tick run](squad-runs/blitz-seed42-interval4.json)
issued a 29-unit Assault at 169.60 s.

A fresh build reproduced all 12 fixed-opponent squad logs byte for
byte. The original milestone and production fields matched the earlier
benchmark exports. Separate fixtures exercised Air and Naval
assignments, releases, and departures after actor loss. Seed 42 also ran
to 960 simulation seconds at both cadences and preserved the same squad
history through 240 seconds. The viewer opened both extended logs and
matched their event histories at 41 cursor positions.

## Compare combat and losses

In **Combat and losses**, **Since first attack order** gives each run
its own zero point. Drag the cursor to compare the same elapsed time
after each bot’s opening order. Each event also shows its match time.
Choose **Match clock** to use the shared **Inspect at** cursor and see
earlier combat, including runs with no recorded attack order.

**Opening attack units only** follows the actors named in the first
order, including after they leave or change squads. The loss counts
use confirmed deaths of owned mobile units and tracked squad members.
A destroyed vehicle contributes one casualty at the unit's death tick.
Each row gives the unit’s name, ID, current squad if assigned, and the
damage source when available. Squad release and reassignment are roster
changes. **Contact** marks the first observed positive damage dealt or
received against an enemy in its phase. The opening contact uses the
actors in the first attack order.

**Retreat decided** marks an AI state transition and gives its reason.
**Retreat order issued** records an actual command to a live, orderable
unit, linked to that decision by its retreat ID. Use the **Combat event**
filter to see only contacts, losses, or retreats. **Previous event** and
**Next event** jump between the times that match the current filters.

For fresh runs, use the fixed benchmark or set `--max-ticks` on the
Blitz runner to keep logging after contact. Use
`--max-ticks 18000 --timeout 600` for a 360-second simulation window
with a ten-minute wall-clock limit per match.
The runner prints the elapsed coverage for each bot, since the same
match cutoff can leave different amounts of time after its first order.

### Seed 42 after the first attack

Open [the 2-tick run](combat-runs/seed42-interval2.json) as Run A and
[the 4-tick run](combat-runs/seed42-interval4.json) as Run B. Select
**Since first attack order** and **Opening attack units only**. The
plus signs below indicate time since each run's first attack order.
Both logs end at 240.00 s on the match clock.

| Event | Run A · 2 ticks | Run B · 4 ticks |
|---|---|---|
| First attack order | 39.76 s match time · Assault #3 · 6 units | 127.52 s match time · Rush #7 · 1 unit |
| First contact | +4.82 s · Rifle Infantry received damage from enemy Rifle Infantry | +11.46 s · Rifle Infantry damaged a Mobile Construction Vehicle |
| Opening units lost by +30 s | 3 Rifle Infantry at +5.62, +7.22, and +8.72 s | 0 |
| Opening squad decided to retreat | +60.04 s · No reachable target | +48.16 s · No reachable target |
| First command issued for that retreat | +63.06 s · Move | +54.24 s · Move |
| Opening units lost by the cutoff | 6 of 6 | 0 of 1 |

A lost its three remaining opening units at +64.64, +66.64, and +69.04 s,
after the retreat orders were issued. Those units had already left
Assault #3 in the bot's roster, and the combat timeline still follows
their actor IDs. B's earlier retreat relative to its own opening happened
later on the match clock, at 175.68 s compared with A's 99.80 s.

### Matched combat runs

All six pairs used Observatory Range and ended at tick 12,000
(240.00 s). Four pairs had an opening order for both runs. In those
pairs, the 4-tick bot reached contact sooner after ordering the attack
on seeds 43 and 44, and took longer on seeds 42 and 47.
The loss columns count opening attack units through +30 s. A dash
indicates the first attack order was unobserved.

| Seed | Contact after the opening order · 2 ticks | Contact after the opening order · 4 ticks | Opening losses · 2 ticks | Opening losses · 4 ticks | Logs |
|---:|---:|---:|---:|---:|---|
| 42 | +4.82 s | +11.46 s | 3 | 0 | [2 ticks](combat-runs/seed42-interval2.json) · [4 ticks](combat-runs/seed42-interval4.json) |
| 43 | +10.76 s | +3.66 s | 5 | 0 | [2 ticks](combat-runs/seed43-interval2.json) · [4 ticks](combat-runs/seed43-interval4.json) |
| 44 | +7.18 s | +3.36 s | 0 | 1 | [2 ticks](combat-runs/seed44-interval2.json) · [4 ticks](combat-runs/seed44-interval4.json) |
| 45 | +1.24 s | — | 1 | — | [2 ticks](combat-runs/seed45-interval2.json) · [4 ticks](combat-runs/seed45-interval4.json) |
| 46 | +11.22 s | — | 0 | — | [2 ticks](combat-runs/seed46-interval2.json) · [4 ticks](combat-runs/seed46-interval4.json) |
| 47 | +2.92 s | +9.74 s | 1 | 0 | [2 ticks](combat-runs/seed47-interval2.json) · [4 ticks](combat-runs/seed47-interval4.json) |

The 600 s follow-ups on seeds 45 and 46 still showed no opening attack
order for the 4-tick bots. Their recorded Assault and Rush checks stayed
below the squad threshold. Seed 45 lost one Ore Truck at 84.48 s.
Seed 46 recorded two defensive contacts and eight unit losses. Use
**Match clock** to inspect those events.
[Seed 45, 2 ticks](combat-runs/seed45-interval2-600s.json) ·
[Seed 45, 4 ticks](combat-runs/seed45-interval4-600s.json) ·
[Seed 46, 2 ticks](combat-runs/seed46-interval2-600s.json) ·
[Seed 46, 4 ticks](combat-runs/seed46-interval4-600s.json)

The clean-build repeat reproduced all 12 logs byte for byte. Removing
the combat trace from each log yielded the same parsed data as its
existing squad log, including the milestones and production ledger.
Seed 42 cutoffs one tick before and on the opening squad's first order,
contact, loss, retreat decision, and retreat command reproduced the
corresponding prefixes of the full log.

### Seed 42 wave controls

Each control removes one scheduled wave and keeps the rest of that
run's settings. On the 2-tick run, omitting the 40 s wave preserved the
opening order at 39.76 s. The opening squad then lost its first units
at +65.48 and +66.68 s, for two confirmed deaths by the cutoff. Omitting
the 15 s wave also preserved the attack time and led to four opening
losses within +30 s.

| Control | Contact after its first order | Opening losses by +30 s | First retreat decision involving opening units |
|---|---:|---:|---:|
| [2 ticks · omit the 15 s wave](combat-runs/seed42-interval2-omit-wave-750.json) | +4.06 s | 4 of 6 | — |
| [2 ticks · omit the 40 s wave](combat-runs/seed42-interval2-omit-wave-2000.json) | +11.16 s | 0 of 6 | +75.08 s |
| [4 ticks · omit the 70 s wave](combat-runs/seed42-interval4-omit-wave-3500.json) | +9.90 s | 0 of 11 | +48.00 s |
| [4 ticks · omit the 104 s wave](combat-runs/seed42-interval4-omit-wave-5200.json) | +9.24 s | 0 of 13 | +48.16 s |

With all four waves removed, both bots made contact and recorded zero
unit deaths through 240 s. [2-tick no-wave run](combat-runs/seed42-no-waves-interval2.json) ·
[4-tick no-wave run](combat-runs/seed42-no-waves-interval4.json)

### Combat against a reactive opponent

On Blitz seed 42, the 2-tick bot's 34-unit Rush first damaged an Ore
Truck at +11.22 s. The 4-tick bot's 29-unit Assault first took damage
from a Flame Tower at +5.82 s. They lost 20 and 15 opening units
respectively in the first 30 seconds, and both lost their entire opening
groups by the 360 s match cutoff. [2-tick Blitz run](combat-runs/blitz-seed42-interval2.json) ·
[4-tick Blitz run](combat-runs/blitz-seed42-interval4.json)

On Blitz seed 45, the 2-tick bot's opening squad decided to retreat
at +30.00 s with three units left. Its Rocket Soldier, Rifle Infantry,
and Light Tank died at +30.08, +31.28, and +32.48 s. The log records
zero issued commands for that retreat. In the same elapsed 30-second
window, the 4-tick bot's opening squad took zero losses after first
damaging a SAM Site at +26.54 s. [2-tick Blitz run](combat-runs/blitz-seed45-interval2.json) ·
[4-tick Blitz run](combat-runs/blitz-seed45-interval4.json)

## Compare resources and production

Import both match logs, then use **Inspect at** or click either chart to
set the same time in both runs. Use **Run A first attack** or **Run B
first attack** to compare both runs at that milestone. The balances show
cash and ore value, gross production payments, refunds, credited income,
power, and enabled queue categories. Under the balances, **B − A** shows
the difference in accepted orders, completions, gross paid, and available
funds. The queue table pairs the first accepted order in each category
with the first on the other side, then the second with the
second, and so on. Filter by queue or choose **Show different choices**
to focus on the rows where the two sides chose different items or only
one side has an entry at the selected time. Each row's stage bars share
the selected time as their right edge. The command-line runner also
prints the queue and payment totals at each observation endpoint.

Each entry shows its quoted cost, actual payments from cash and ore, and
the ticks for queue acceptance, first processing, readiness, placement
or completion, and cancellation when observed. For buildings,
**Ready to place** marks construction finishing and **Placed** marks the
building entering the map. The stage bars mark funding waits and low
power during production. Low power follows the latest recorded power
checkpoint. The table shows credited refunds. The balance cards show
the difference between overall net spending and net production spending
as **other net spending**.

The exporter records accepted standard and Classic production queue
entries for the observed bot. Lifecycle transitions use exact simulation
ticks. Balance samples and item payments share checkpoints, usually
every 25 ticks and at the end of the observation. The cursor shows the
latest financial checkpoint on or before the selected time. Logs
without an economy trace still show the match milestones.

## Where the benchmark runs diverged

Load [interval 2 as Run A](production-runs/seed42-interval2.json) and
[interval 4 as Run B](production-runs/seed42-interval4.json). Both runs
started with 5,000 credits on Observatory Range and faced the same
scheduled waves. The first accepted order was a Power Plant in both
runs. A queued it at 5.16 s and placed it at 10.04 s. B queued it
at 10.14 s and placed it at 15.14 s. Both orders entered their queues
before the first scheduled wave at 15.00 s.

The cadence setting controls how often bot modules evaluate decisions,
including the base builder and squad manager. The Power Plant took
3.60 s from queue acceptance to readiness in each run. The time to
queue it and the time from readiness to placement both varied. A
separate diagnostic replay logged the base builder's Power Plant
decisions at 5.08 s and 10.08 s. The engine accepted each order within
0.08 s of the decision.

The first item choice that differed was in the Infantry queue. A queued a
Rocket Soldier at 19.26 s and completed it at 22.88 s. B queued a
Rifle Infantry at 26.46 s and completed it at 27.68 s. A placed its
first Ore Refinery at 37.10 s, while it was still under construction in
B. Enter **39.76 s**, when A issued its first attack order, to compare the
state of both runs at that point.

| At 39.76 s | Run A, interval 2 | Run B, interval 4 |
|---|---:|---:|
| Accepted orders | 11 | 8 |
| Completed orders | 10 | 6 |
| Infantry completed | 7 | 4 |
| Gross production payments | 3,422 | 2,610 |
| Available funds | 1,553 | 2,355 |
| Latest balance checkpoint | 39.76 s | 39.68 s |

B still had more funds available at A's first attack. The timeline
shows a delay in accepting the first order, a different first Infantry
choice, and a widening gap in completed production before B issued its
first attack order at 127.52 s. A diagnostic replay showed that A had
six eligible units at its 38.80 s squad check and sent a six-unit
Assault squad. B had zero units available for a new Assault squad at
its 45.60, 77.60, and 109.60 s checks. Its first attack order came
from a one-unit Rush squad.

With the waves removed, the first attacks came at 39.76 s and 79.52 s.
The timing gap persisted, and the scheduled waves widened it in this
seed. Compare [interval 2 without waves](production-runs/seed42-no-waves-interval2.json)
and [interval 4 without waves](production-runs/seed42-no-waves-interval4.json).

Seed 45 shows a different pattern. A's second building order was an
Allied Barracks. B chose an Ore Refinery, then queued a War Factory at
39.42 s. The War Factory was cancelled at 73.10 s when the building
queue cleared. The game credited all 1,514 paid back to the bot
(422 cash and 1,092 ore). B had no recorded unit production queue or
attack order by the 240 s cutoff. Load
[seed 45 interval 2](production-runs/seed45-interval2.json) and
[seed 45 interval 4](production-runs/seed45-interval4.json) and inspect
73.52 s to see the cancellation, refund, and disabled queues together.

A diagnostic replay confirmed that both second building choices came
from the base builder's shuffled list of eligible structures. In a
separate run with all four waves removed, B queued the same first three
buildings at the same times, placed its War Factory at 63.80 s, and
issued an attack at 119.12 s.
Compare [interval 2 without waves](production-runs/seed45-no-waves-interval2.json)
and [interval 4 without waves](production-runs/seed45-no-waves-interval4.json)
as a separate pair.

Removing only the [40 s wave](production-runs/seed45-interval4-omit-wave-2000.json)
kept B at 74 power supplied against 30 used at the 50.52 s checkpoint.
The original run supplied 25 against 30 then. B finished the factory at
63.80 s and attacked at 215.12 s with that wave removed. Removing only
the [70 s wave](production-runs/seed45-interval4-omit-wave-3500.json)
reproduced the 73.10 s cancellation.

Seed 46 shows slower production after orders were accepted. Both bots
completed a War Factory. B began work on its first Ranger at 64.88 s,
3.68 s earlier than A, whose Vehicle queue had an Ore Truck ahead of
the Ranger. The Ranger took 6.00 s from start to completion in A and
17.96 s in B. At B's start the latest checkpoint showed 7 power supplied
against 60 used and 3,181 credits available.
The game's low-power production slowdown was active, and the Ranger
recorded no funding waits. Compare
[seed 46 interval 2](production-runs/seed46-interval2.json) with
[seed 46 interval 4](production-runs/seed46-interval4.json) at 82.84 s.
In the [interval 2 control](production-runs/seed46-no-waves-interval2.json)
and [interval 4 control](production-runs/seed46-no-waves-interval4.json)
without waves, both first Rangers took 6.00 s from work start to completion.

With 2,500 starting credits on seed 42, both Ore Refineries stalled
for funds. Inspect **45.00 s** to see their zero balances alongside
their funding waits. A's first wait ran from 34.02 to 52.78 s.
B's ran from 40.34 to 78.24 s. These controls ran for 480 s.
Load the [2-tick low-cash run](production-runs/seed42-low-cash-interval2.json)
and the [4-tick low-cash run](production-runs/seed42-low-cash-interval4.json).

## Production benchmark logs

All six matched pairs ran in the headless harness to tick 12,000
(240 s), with the same four scripted waves. Both bots opened with a
Power Plant in every pair. The 2-tick bot accepted that order between
4.98 and 5.34 seconds earlier, and the time from queue acceptance to
readiness was 3.60 s in all 12 runs. The 2-tick bot completed more
orders in each of these pairs. Four pairs recorded both first attack
orders, all earlier at interval 2. An em dash marks an attack order
that was still unobserved at the cutoff.

| Seed | Queued, 2 / 4 | Completed, 2 / 4 | Gross paid, 2 / 4 | First attack in seconds, 2 / 4 | Import logs |
|---:|---:|---:|---:|---:|---|
| 42 | 62 / 54 | 59 / 52 | 27,040 / 21,918 | 39.76 / 127.52 | [2 ticks](production-runs/seed42-interval2.json) · [4 ticks](production-runs/seed42-interval4.json) |
| 43 | 73 / 57 | 71 / 56 | 32,177 / 26,539 | 59.28 / 148.56 | [2 ticks](production-runs/seed43-interval2.json) · [4 ticks](production-runs/seed43-interval4.json) |
| 44 | 77 / 68 | 73 / 65 | 31,746 / 26,877 | 66.04 / 72.08 | [2 ticks](production-runs/seed44-interval2.json) · [4 ticks](production-runs/seed44-interval4.json) |
| 45 | 66 / 3 | 64 / 2 | 28,658 / 3,214 | 74.56 / — | [2 ticks](production-runs/seed45-interval2.json) · [4 ticks](production-runs/seed45-interval4.json) |
| 46 | 24 / 11 | 22 / 9 | 18,496 / 8,601 | 142.60 / — | [2 ticks](production-runs/seed46-interval2.json) · [4 ticks](production-runs/seed46-interval4.json) |
| 47 | 73 / 58 | 68 / 55 | 31,434 / 25,295 | 42.80 / 151.60 | [2 ticks](production-runs/seed47-interval2.json) · [4 ticks](production-runs/seed47-interval4.json) |

A clean checkout reproduced all 12 logs byte for byte. The per-order
cash and ore debits and refunds reconcile with every production
checkpoint. Safari opened the seed 42 pair and displayed both balances
and order counts at the 39.76 s cursor position.

## Match log version 1

Ticks are elapsed simulation ticks since match start. The viewer uses
`timestepMs` for the exact conversion when present and falls back to
`tickRate` for older logs. The exporter updates the same JSON file
atomically as milestones arrive. It includes the map checksum, seeds, bot
profiles, and lobby options for comparison.

New logs also carry optional `observation` metadata. Older version 1 logs
continue to open in the viewer, which shows that their observation endpoint
is unavailable. A normal match end, objective-resolution stop, milestone
stop, or simulation cap records an exact final tick. Objective stopping is
recorded in `setup.stopAtObjectives` and the matrix summary. An abrupt exit or wall-clock
timeout carries the last confirmed checkpoint. The viewer shows the stop
reason and marks the observation boundary on each timeline.

When present, `economy.samples` contains time-ordered balance snapshots
with cumulative `productionPaid` and `productionRefunded` values.
`economy.jobs` contains accepted entries in queueing order. A payment
slice records the actual cash and ore charged from its `firstTick`
through the checkpoint in `tick`. The optional `startedAt`, `readyAt`,
`completedAt`, and `cancelledAt` fields record lifecycle transitions.
Funding waits start on a failed charge and record the required payment
and funds available at that tick. They end at the next successful
charge or cancellation. A wait that is still open appears up to the
observation boundary. A pause or slowdown can extend the time between
payment attempts.

When present, `squadTimeline.squads` contains the squad kind, registry
tick, formation reason, optional initial target and disband tick,
ordered membership changes, and the optional first attack. An attack
records the queue and issue ticks, its order code, triggering decision,
target, participating actors, and the number of enemies assessed when
the decision supplied that count. Its `sequence` resolves orders issued
on the same tick. Participants reflect the actors the bot could still
order when it issued the command. Each actor record contains an actor ID,
internal type, and display name. `squadTimeline.decisions` records the scheduled
Assault and Rush evaluations, including the number of unassigned units
and the result. A decision that created or reinforced a squad also
identifies that squad.

When present, `combatTimeline.events` is sorted by tick and preserves the
recorded order of events within a tick. `afterOpeningOrder` records whether
the bot's first attack order had already been issued, even when the event
shares its tick. `openingUnit` follows a participating actor across roster
changes. For retreat decisions, it indicates that at least one opening
participant was in the squad when it decided to retreat.

The exporter records a squad's first contact in each observed phase.
Those phases are before the bot's opening attack order, after that order
but before this squad's own first attack order, and after this squad's
first attack order. `firstSquadContact` identifies those rows.
`openingContact` identifies the first qualifying damage involving any
participant in the bot's opening attack. One event can carry both flags.
`retreatId` joins each retreat decision to any commands issued for it.
Actor IDs are unique within a run.

```json
{
  "version": 1,
  "label": "Cadence 2",
  "setup": {
    "map": "Example map",
    "seed": 42,
    "faction": "Allies",
    "opponent": "Normal",
    "spawn": "1",
    "tickRate": 25,
    "timestepMs": 40,
    "botTickInterval": 2,
    "botOrderQuotient": 4,
    "difficulty": "classic-normal"
  },
  "events": [
    { "type": "production_building", "tick": 625 },
    { "type": "combat_unit", "tick": 1100 },
    { "type": "attack_order", "tick": 1800 },
    { "type": "enemy_contact", "tick": 2100 }
  ],
  "observation": {
    "observedThroughTick": 2400,
    "stopReason": "tick_limit",
    "exact": true,
    "tickLimit": 2400
  }
}
```

| Event | Recorded when |
|---|---|
| `production_building` | The bot places its first production building with a rally point. |
| `combat_unit` | The bot produces its first armed non-building actor. |
| `attack_order` | The bot issues its first offensive squad order against an enemy. |
| `enemy_contact` | A unit in that first attack order deals or receives positive enemy damage. |

Events can arrive out of order or repeat in imported logs. The viewer displays
the earliest tick for each event. The order-to-contact interval can include
order latency and travel. Units that are already fighting can register
contact immediately after the order.

## Blitz pilot results

The pilot used six matched seeds on Blitz with the included Rush-vs-Normal
profile. The Normal opponent used its built-in reactive AI. Each pair
held the exported controls fixed and changed the Rush bot's tick interval
from 2 to 4. Matches ran in a local test harness with a headless renderer.
Runs stopped at the fourth milestone or the wall-clock cap. The cap was
six minutes for seeds 42–44 and eight minutes for seeds 45–47. The
interval-4 run for seed 44 was repeated with a twelve-minute cap and
ended after recording production and combat-unit milestones.

On seed 42, the first measured gap appeared at production building placement
(53.24 s for interval 2 and 24.92 s for interval 4). The
4-tick bot issued its first offensive order 71.22 s earlier.
An [independent repeat](runs/seed42-interval2-repeat.json) of the interval-2
run reproduced all four milestone ticks exactly. The packaged runner also
reproduced both logs for seeds 42 and 45 byte for byte.

Both runs issued an offensive order within the observation window on 5 of
6 seeds. Interval 4 was earlier in 2 pairs and later in 3.
The median paired change was +9.84 s.

Times are in simulation seconds. Negative changes mean the event happened
earlier at interval 4. A dash marks an unresolved comparison.

| Seed | Attack at interval 2 | Attack at interval 4 | Attack change | Contact change | Logs |
|---:|---:|---:|---:|---:|---|
| 42 | 240.82 | 169.60 | -71.22 | -76.62 | [2 ticks](runs/seed42-interval2.json) · [4 ticks](runs/seed42-interval4.json) |
| 43 | 212.92 | 173.84 | -39.08 | -33.10 | [2 ticks](runs/seed43-interval2.json) · [4 ticks](runs/seed43-interval4.json) |
| 44 | 124.44 | — | — | — | [2 ticks](runs/seed44-interval2.json) · [4 ticks](runs/seed44-interval4.json) |
| 45 | 191.96 | 239.92 | +47.96 | +67.52 | [2 ticks](runs/seed45-interval2.json) · [4 ticks](runs/seed45-interval4.json) |
| 46 | 171.84 | 181.68 | +9.84 | +3.10 | [2 ticks](runs/seed46-interval2.json) · [4 ticks](runs/seed46-interval4.json) |
| 47 | 168.48 | 204.96 | +36.48 | +30.30 | [2 ticks](runs/seed47-interval2.json) · [4 ticks](runs/seed47-interval4.json) |

An exploratory [1-tick run](runs/seed42-interval1.json) on seed 42 issued its
first attack at 201.40 s. The 4-tick
run took 169.60 s and the 2-tick run took 240.82 s.

## First release verification

The exporter patch applied to the pinned checkout, and the Apple Silicon
build succeeded. Two local Blitz matches ran through a native Mac test launcher with the SDL/OpenGL
renderer. Their observer windows reached the exact 13,500-tick cap. Safari
opened the resulting [interval-2 log](runs/mac-blitz-interval2.json) and
[interval-4 log](runs/mac-blitz-interval4.json), including their observation
endpoints. The paired launcher was also checked from the clean build in
headless mode. Run-end probes covered a match ending on its own, a wall-clock
timeout, a user interruption, and a fatal map-script error.

The Mac Blitz pair issued its first attack orders at 120.80 s and 229.60 s.

## Fixed benchmark results

Three headless pairs on Observatory Range reached exactly tick 12,000.
Each run dispatched the four scripted waves at ticks 750, 2000, 3500,
and 5200. The runs also passed the boundary check at ticks 749 and 750.
The first wave appeared at the cutoff in the 750-tick runs. A separate test
edited the scenario sources between matches and confirmed both matches
used the one saved package. The results below use the headless renderer.

| Seed | Attack at interval 2 (s) | Attack at interval 4 (s) | Attack change (s) | Contact change (s) | Logs |
|---:|---:|---:|---:|---:|---|
| 42 | 39.76 | 127.52 | +87.76 | +94.40 | [2 ticks](benchmark-runs/seed42-interval2.json) · [4 ticks](benchmark-runs/seed42-interval4.json) |
| 43 | 59.28 | 148.56 | +89.28 | +82.18 | [2 ticks](benchmark-runs/seed43-interval2.json) · [4 ticks](benchmark-runs/seed43-interval4.json) |
| 45 | 74.56 | — | — | — | [2 ticks](benchmark-runs/seed45-interval2.json) · [4 ticks](benchmark-runs/seed45-interval4.json) |

A negative change means interval 4 recorded the milestone earlier. A dash
marks an event that remained unobserved at the common cutoff.

Both runs issued an attack order on two of three seeds. Interval 4 was
later in both pairs, with a median change of +88.52 s. Seed 45 remained
unresolved at the cutoff.

An independent headless repeat of seed 42 reproduced both benchmark logs
byte for byte.
