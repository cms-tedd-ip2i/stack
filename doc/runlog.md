# Run log — MongoDB record of every Ph2_ACF run

One document per run, on the DAQ host (`lyocmsmu03`). It answers the questions
a hand-written logbook is supposed to answer, without anyone having to write in
it:

* which tests ran on a given day, and whether they finished
* which configuration a run actually used — the bytes, not the filename
* which modules were on it
* where the output files are, and what the run printed while it ran

It replaces nothing: Ph2_ACF still writes `Results/Run_N/` exactly as before.
This is a reader of that, plus the MQTT traffic the dashboard already produces.

Laurent's point, which is the whole design brief: you want to be able to pull a
log or a config out of any day in the history without having kept a notebook.

---

## 1. What it is made of

| part | what it does |
|---|---|
| `runlog/runlog.py` | long-running service; listens to MQTT, writes one document per run |
| `runlog/ingest.py` | shared: turns a `Run_N` directory into a document |
| `runlog/api.py` | long-running service; answers the dashboard's queries over MQTT |
| `runlog/restore.py` | the only writer: puts a run's files back on disk so `-r` works |
| `runlog/backfill.py` | one-shot; ingests runs that happened before the service existed |
| `runlog/query.py` | ad-hoc read-only look at the collection |
| `runlog/apitest.py` | exercises every query op, including the error paths |
| `runlog/uiprobe.py` | publishes synthetic replies, to render-test the dashboard tab |
| `docker-compose.runlog.yml` | `mongo` + `runlog` + `runlog_api` + `runlog_restore` (profile `log`), `backfill` (profile `tools`) |
| Node-RED tab "Run Log" | the browse UI; built by `driver/build_runlog_tab.py` |

`ingest.py` is shared on purpose: a backfilled run and a live one come out the
same shape, so a query never has to care which it is.

### The recorder is subscribe-only

`runlog.py` publishes to **no** MQTT topic, and mounts `Results/`,
`ph2_acf/settings/`, `config_files/` and `config_staging/` **read-only**. It
cannot start a test and it cannot touch the CAEN crate. If Mongo is down or the
container is stopped, runs carry on unchanged — the log is lossy, the DAQ is
not. When Mongo is unreachable the metadata is spooled as JSON to
`/tmp/runlog_spool/` inside the container so the run is not lost outright.

`api.py` is a **separate** service precisely so that stays true: answering the
dashboard means publishing, and keeping that in its own process leaves
"the recorder publishes nothing" trivially auditable. `api.py` is read-only on
Mongo — the only verbs it uses are find, aggregate and distinct — and it
mounts no results directory at all.

Mongo is published on **loopback only** (`127.0.0.1:27017`) and stays there.
The dashboard reaches the log over MQTT instead (§7), so no new inbound path
to the DAQ host was needed and the database is never on the wire.

---

## 2. Running it

```bash
cd ~/Arnab_Purohit/Tracker_DCS/stack
docker compose -f docker-compose.runlog.yml --profile log up -d
docker compose -f docker-compose.runlog.yml -p runlog ps
```

Both containers should read `Up (healthy)`. The `runlog` healthcheck is a
heartbeat file touched only while the broker connection is up, so "healthy"
means *connected*, not merely *running* (`python:3.11-slim` ships no `procps`,
so a process check was not an option anyway).

It is its own compose project (`name: runlog`) and both services sit behind the
`log` profile, so a bare `docker compose up` in this directory never starts it
and never disturbs `ph2acf` or `cablingmap`.

### Backfilling historic runs

```bash
docker compose -f docker-compose.runlog.yml -p runlog run --rm backfill --dry-run
```

```bash
docker compose -f docker-compose.runlog.yml -p runlog run --rm backfill --apply
```

`--dry-run` is the compose default, so a bare `run --rm backfill` previews and
does not write. Passing neither flag, or both, is refused rather than guessed
at — ingesting the whole history should be something you asked for. Re-running
`--apply` is safe: a run already present is skipped by run number.

A backfilled run is marked `source: "backfill"` and carries a `note` saying what
it cannot know (see §4).

---

## 3. What is stored, and what is not

| | where it goes |
|---|---|
| `Results.root` | **path, size and sha256 only** |
| every other file in `Run_N/` | GridFS, with a sha256 |
| the XML that was requested, the XML that was used, `dcs.yaml` | inline in the document |

`Results.root` is the deliberate exception. It is 55 MB for Run_197 against
~2.5 MB for everything else in that directory, it is already on disk, and
copying it into Mongo would buy nothing — so the document records where it is:

```json
"root": {
  "name": "Results.root",
  "bytes": 590914,
  "sha256": "eeadde7f...",
  "stored": false,
  "path": ".../stack/ph2_acf_persisted/Results/Run_199/Results.root"
}
```

The sha256 is there so you can tell whether the file on disk is still the file
the run produced.

The other ~82 files per run go to GridFS rather than inline because a BSON
document is capped at 16 MB and a run holds ~80 per-chip dumps of ~24 kB.
That keeps the run document itself small enough to read in a shell while still
holding the bytes. `outputs.dir` is the path **on mu03**, not the path inside
the container, so it is something a human can `cd` to.

The XML and `dcs.yaml` are *also* inline, duplicating a few kB. That is on
purpose: they are what you actually want to see when you open a run, and they
are the files most likely to have been overwritten on disk since.

### Config: requested vs. used

`config.xml_requested` is the file the dashboard handed Ph2_ACF.
`config.xml_used` is `Run_N/Configuration.xml`, which Ph2_ACF writes out as the
configuration it really ran with. They differ whenever someone edits
`ph2_acf/settings/` between selecting a config and pressing start, which is
exactly the case a logbook needs to catch. Queries about "which runs used this
config" should use `config.xml_used.sha256`, which is indexed.

`BE0_Config.xml`, which sits next to it, is a back-end register dump, not a
description of what was connected — it is stored in GridFS like any other
output file but is not treated as the config.

---

## 4. Document shape

```
run              195            run number, from the directory name
status           ok | error | unknown
started, ended   UTC; duration_s when both are known
day              "2026-12-08", indexed — "what ran that day"
request          the dashboard command: fc7_id, xml_file, calibration, ...
sector           the cablingmap spec that generated the configs, if known
operator         who was on shift when the run started   indexed, may be null
station          which bench                             indexed, may be null
location         the test centre, from SITE              indexed, may be null
shift_set_at     when that shift was last declared
dee_identifier   scanned Dee barcode or manually entered name; indexed, may be null
dee_set_at       when the Dee identifier was entered
modules          ["7-10", "7-12", ...]   indexed — "every test this module saw"
module_detail    per module: type, ring, fc7, channel, fmc
hardware         target_ip, target_port, event_type, optical_groups[{id, fmc}]
config           xml_requested, xml_used, dcs   (each: name, path, bytes, sha256, content)
log              {lines, text}   everything the run printed
outputs          dir, container_dir, files[], root, bytes_total, bytes_stored
source           absent for live runs, "backfill" for historic ones
ingested_at
```

Module serials sit at the **top level** (`modules`) as well as in
`module_detail`, because the CMS construction database is keyed on module
traceability, not on run number. A log that cannot answer "every test this
module has seen" would have to be rebuilt before it could ever be exported
upward to POTATO or a central DB.

They come from the XML comments the cablingmap generator writes:

```
<!-- 2S module 12-50 (ring 12) on FC7 1.1 -> FMC L8 -->
```

**Backfilled runs have `modules: []`, and that is expected.** Ph2_ACF rewrites
the config and strips comments, so the module names survive only in the file
that was *handed* to it — which a backfill, working from the run directory
alone, does not have. Live runs get them from `request.xml_file`.

`hardware` is what rescues a backfilled run: even with no module comments it
still says which FC7 answered (`192.168.1.104`), how many optical groups were
enabled and on which FMC, and the event type — enough to tell two runs apart.
It is parsed with regexes rather than ElementTree deliberately, so a historic
file of unknown vintage that is not well-formed still gets logged.

### Who ran it, and where

Three fields, from two different places on purpose.

`location` is the **test centre**, and it comes from the `SITE` environment
variable on the recorder (`IP2I Lyon`), not from anything anyone types. It is
the same for every run recorded on this host, so making an operator retype it
each shift would only create ways for it to be wrong. `backfill.py` takes the
same `--site`, because the site is as true of a 2024 run as of today's.

`operator` and `station` are the **bench and the person**, which genuinely
vary, so those are dashboard fields. Shift Details in the Setup tab publishes them as a **retained** message:

```
tracker_dcs/shift   retain=true
{"operator": "A. Purohit", "station": "cold box", "since": "2026-12-08T22:35:59Z"}
```

Retained is the whole trick. The broker hands the last value to the recorder
when it reconnects and to the dashboard when a browser reloads, so nobody
retypes a name after a restart — and Node-RED's own `contextStorage` is
commented out in `settings.js:315`, so flow context would not have survived one
anyway.

The Dee barcode/name field in the Setup tab publishes a separate retained
`tracker_dcs/dee` message. The recorder stores the latest entered operator,
station, site and Dee identifier in MongoDB `tracker_dcs.context`
(`_id: "current"`). It also copies the fresh values into each run document.
A Dee entry older than 12 hours is omitted from new runs until entered again.

The shift is captured when the run **starts**, not when it finishes, so a long
run is attributed to whoever launched it, and changing the field mid-run does
not rewrite it.

**The real failure mode is staleness, not blankness.** A retained value sticks
forever, so the risk is yesterday's operator quietly attached to today's runs.
Hence `SHIFT_MAX_AGE_H` (default 12): past that the recorder logs a warning and
records the run with no operator, and the dashboard banner turns to
`set 19 h ago - TOO OLD, runs are recorded unattributed`. An unattributed run
is a correct record of a run nobody claimed. A confidently wrong one is not.

**This is provenance, not authentication.** The dashboard has no login; the
name is typed, and anyone can type anything. It answers "who do I ask about
Run 203", which is what a logbook is for. It does not answer "who is
accountable for Run 203". If this ever feeds the CMS construction database,
that gap needs real auth on the dashboard, which is a much larger change than
this one.

---

## 5. How a live run is captured

```
ph2_acf/commands/#      the request    -> remembered per fc7_id
ph2_acf/output/<fc7>    start          -> open a record, snapshot Results/
                        line           -> append to the log
                        end | error    -> close, wait, match the directory
cablingmap/output       start          -> remember the sector spec
tracker_dcs/shift       retained       -> who is on shift, read at `start`
tracker_dcs/dee         retained       -> Dee barcode/name, read at `start`
```

The run directory is matched by diffing a snapshot of `Results/` taken at
`start` against one taken after `end`. `daq_lyon.py` does not put the run
number in its end event, and it hardcodes `return_code=0`
(`daq_lyon.py:228`), so neither is trusted here — `status` comes from which
event arrived (`end` → `ok`, `error` → `error`).

There is a `SETTLE_SECONDS=10` wait before the directory is read, because
Ph2_ACF is still flushing when the completion marker appears. If more than one
new directory shows up, the newest by mtime is taken and a warning is logged.

---

## 6. Queries

A shell on the collection:

```bash
docker compose -f docker-compose.runlog.yml -p runlog exec mongo mongosh tracker_dcs
```

The whole log, newest first, plus a stored document:

```bash
docker compose -f docker-compose.runlog.yml -p runlog run --rm --no-deps --entrypoint python runlog /opt/runlog/query.py
```

What ran on a given day:

```js
db.runs.find({day: "2026-12-08"}, {run: 1, status: 1, "request.calibration": 1, modules: 1})
```

Every test a module has seen:

```js
db.runs.find({modules: "7-10"}, {run: 1, day: 1, "request.calibration": 1}).sort({run: 1})
```

The configuration a run actually used, printed:

```js
db.runs.findOne({run: 199}).config.xml_used.content
```

Which runs used the same config as Run_199:

```js
var h = db.runs.findOne({run: 199}).config.xml_used.sha256;
db.runs.find({"config.xml_used.sha256": h}, {run: 1, day: 1})
```

What a run printed:

```js
db.runs.findOne({run: 199}).log.text
```

Where the ROOT file is:

```js
db.runs.findOne({run: 199}).outputs.root.path
```

Pull one stored output file back out of GridFS:

```bash
docker compose -f docker-compose.runlog.yml -p runlog exec mongo mongofiles -d tracker_dcs --local /tmp/Configuration.xml get "Run_199/Configuration.xml"
```

(`--local` matters: without it `mongofiles` writes into the container's working
directory, which it cannot write to.)

Indexes exist on `run`, `started`, `day`, `modules`,
`request.calibration`, `config.xml_used.sha256` and `hardware.target_ip` —
i.e. on the questions above.

---

## 7. The dashboard tab

Node-RED tab **"Run Log"** on the services host: day picker, run table,
detail panel, and a viewer for the log and the configs. Built by
`tools/build_runlog_tab.py`, whose node ids are md5-derived from stable
names, so re-running it updates the tab rather than adding a second copy.

The table carries **Operator** and **Station** beside the time, and the
detail panel a **Taken by** line that adds the location. All three may be
unset - every run taken before the shift fields existed has none - and the
table then renders the cell **empty** rather than `-`: a dash in each of
those columns would read as recorded data meaning "nobody", which is not
what an old run means. The detail panel, which has room for a sentence, says
`no shift recorded` instead. The API needs nothing for this; `_row` already
returns all three, coalesced to `""`.

### Why it talks MQTT and not HTTP

Node-RED runs on lyoilcdaq02; Mongo runs on mu03 bound to loopback. mu03
already connects out to the broker on lyoilcdaq02, and that is the path the
whole stack uses. An HTTP API would have needed a new inbound route to the
DAQ host and a new listening port on it. So the tab publishes a question and
waits for an answer:

```
out  runlog/query    {"id": "...", "op": "runs", "day": "2026-12-08"}
in   runlog/result   {"id": "...", "op": "runs", "ok": true, "data": [...]}
```

Replies are routed by `op`: each op has exactly one place in the UI it can
land. `id` is sent and echoed so correlation is possible later without a
protocol change, but nothing depends on it today.

This tab publishes to `runlog/query` and to nothing else, and that topic can
only read. It cannot start a test or touch the CAEN crate.

### Operations

| op | gives |
|---|---|
| `days` | every day that has runs, with counts — drives the picker |
| `runs` | the run table for one day (or the most recent runs) |
| `run` | one run in full, minus file contents |
| `log` | that run's log text |
| `config` | the bytes of `xml_used`, `xml_requested` or `dcs` |
| `module` | every run a module has been through |
| `modules`, `stats` | the distinct module list; counts for the status line |

Every request gets exactly one reply, errors included — a UI that hangs
waiting for a reply that is never coming is worse than one that says no.
Long logs are clipped to the last 200 kB, since the tail is where the
failure is.

### Two traps worth knowing

**A widget's own outgoing message comes back to it as `msg`.** The first
version of the table wiped itself on every row click, because the click's
own `{run: N}` message re-entered the template's `$watch('msg')` and was
read as an empty result. The router now tags every reply (`kind: 'rows'`,
`kind: 'detail'`) and the templates ignore anything untagged.

**Dropdown options are `{label: value}` pairs at runtime**, not the
`{label:…, value:…}` objects the editor stores. The day picker builds the
former.

### Rebuilding and deploying it

```bash
python3 driver/build_runlog_tab.py --out runlog_tab_live.json
```

```bash
python3 driver/deploy_live.py --dry-run
```

`deploy_live.py` is append-only and refuses to proceed unless every node
that is live now survives byte for byte, the only `mqtt out` it adds
publishes to `runlog/query`, and its nodes wire only to each other. It takes
a timestamped backup of the live flow first, locks against concurrent
deploys with the admin API's `rev`, and deploys with
`Node-RED-Deployment-Type: flows` — so Node-RED starts only the tab that
changed and leaves every other tab's nodes running. A `full` deploy would
restart everything and re-fire every `once:true` inject on the CAEN and
Ph2_ACF tabs.

To try changes without touching the live dashboard, `driver/deploy_harness.sh`
pushes the tab into a throwaway Node-RED (`docker run … stack-nodered:latest`
on port 1881) that contains this tab and nothing else.

## 8. Putting a run back on disk, and rerunning it

Ph2_ACF can repeat a test against a previous run's configuration:

```bash
runCalibration -r 33 -c pedenoise
```

It opens exactly one path to do it, and it is worth being precise about
which, because everything here follows from it:

```
${PH2ACF_BASE_DIR}/Results/Run_<N>/Configuration.xml
```

(`src/runCalibration.cc:122`, `OUTPUT_CONFIGURATION_FILE` in
`Parser/ParserDefinitions.h`, `getResultDirectoryName` in `Utils/Utilities.cc`.)

So `-r` stops working the moment that directory is cleaned up — even though
the run log still holds every byte of it. `runlog/restore.py` writes it back.

```bash
docker compose -f docker-compose.runlog.yml -p runlog run --rm runlog_restore python /opt/runlog/restore.py --disk 196
```

```bash
docker compose -f docker-compose.runlog.yml -p runlog run --rm runlog_restore python /opt/runlog/restore.py --run 196
```

or over MQTT, which is what the dashboard uses:

```
in   runlog/commands/restore   {"id": "...", "op": "restore"|"disk", "run": 196}
out  runlog/result             the same envelope api.py uses
```

`disk` answers whether a run is still on disk and whether `-r` could use it
(`rerunnable`: is `Configuration.xml` there). `restore` writes the stored
files back.

### What it will not do

**This is the only component of the run log that can write to `Results/`.**
The recorder and the query API both mount it read-only; keeping the single
writer in its own container is what makes that claim checkable.

* **It will not overwrite.** If `Results/Run_N` exists it refuses outright. A
  run directory on disk is real data, and this is not the thing that gets to
  decide it is stale — move it aside yourself if you mean to replace it.
* **It will not leave a half-restored run.** Files are written into
  `Run_N.restoring.<pid>` and renamed into place only once every one is
  written and its sha256 matches what was recorded. `Results/Run_N` therefore
  either does not exist or is complete. A partially written
  `Configuration.xml` that `-r` then read would be the worst outcome on offer.
* **It will not write outside `Results/Run_<digits>`.** The run number goes
  through `int()`, the destination's parent is checked against the results
  root, and every filename is reduced to its basename.
* **It does not bring back `Results.root`.** That was never stored (§3). A
  restored run can be rerun and re-analysed; it does not get its old ROOT
  file back. `Configuration.xml`, which is the file `-r` needs, is stored.

`Results/` is `daqtedd`-owned and group-writable, so a restored directory is
created as uid 1000. Existing run directories are root-owned because Ph2_ACF
runs as root; it reads a uid-1000 directory perfectly well.

### The driver side

`daq_lyon.py` accepts `run_number` in a `ph2_acf/commands/run_calibration`
payload and passes `-r` instead of `-f`. The run number is `int()`-cast at
the MQTT boundary and shell-quoted after it. A payload with neither an XML
file nor a run number is reported as an error rather than returning a silent
`-1`.

It also no longer carries its own list of calibrations. `runCalibration
--help` prints the catalogue — 127 accepted `-c` values in six categories,
against the nine that used to be hardcoded here, which did not include
`pedenoise` — so the driver parses that at startup and validates against it.
A new test added upstream appears with no edit on our side. The old nine
remain as a fallback if the help layout ever changes.
`ph2_acf/commands/list_calibrations` publishes the catalogue on
`ph2_acf/output/calibrations`.

Running `runCalibration --help` starts nothing: it prints usage and exits
before any hardware is touched.

> **`-r` only makes sense for the same modules.** The saved description names
> the modules the run was taken with, so reusing it against different
> hardware tests the wrong thing. Neither the driver nor the restore service
> can check that, and neither pretends to.

## 9. State as of 2026-12-08

5 runs ingested (Run_195 … Run_199), 247 files in GridFS, 6.0 MB. Recorder
and API are both connected to the broker and to Mongo, and the Run Log tab is
deployed on the live dashboard (3235 → 3252 nodes, nothing else altered).

No run started through the dashboard has been recorded yet — that needs an
operator-initiated run, so the live capture path in §5 is the one piece that
has not been exercised against real traffic. The tab's module list, module
table and log viewer were render-tested with synthetic replies published on
`runlog/result` (`runlog/uiprobe.py`), since every run in the log today is a
backfill and has none of those.

Backfilled runs show `status: "unknown"`, `started: null`, an empty `request`
and an empty `log`, because none of that is recoverable from the directory.
Run_195 and Run_198 also have an empty `hardware`: they are 0- and 1-file
directories, i.e. runs that died before writing a configuration.

---

## 10. Where this could go

Not built, in rough order of usefulness:

1. **Link the DCS side in.** The run document records the `dcs.yaml` in force,
   but the temperatures and voltages during the run live in InfluxDB on the
   services host. `started`/`ended` are enough to build a Grafana URL for
   exactly that window, and that URL belongs in the document.
2. **Export upward.** `modules` is indexed for this reason. POTATO wants the
   ROOT files; a central DB wants per-module test history. Neither is a change
   to the schema, only a reader of it.
3. **Retention.** GridFS will grow at ~1.2 MB/run. Nothing prunes it yet; at
   the current rate that is not a problem this year, but it is worth a decision
   before it is.
