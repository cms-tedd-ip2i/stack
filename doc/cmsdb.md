# The construction-database facility

The CMS construction database is where a module's test results eventually
belong. What this stack should upload to it has not been decided; this facility
exists so that the decision is the only thing missing, rather than the
plumbing, the credentials and the data model as well.

It does two things:

* **Reads** which modules are integrated on a Dee, from the database that knows
  — because this stack cannot know. Ph2_ACF never records a module serial
  number.
* **Records** test results in a form that can be projected onto whatever CMS
  accepts, with everything that does not fit kept rather than dropped.

It cannot upload. That is deliberate and enforced, not an omission; see §8.

---

## 1. Why there are two stores

| | holds | written by |
|---|---|---|
| parts | the assembly record: Dees, modules, positions, serials | **nobody here** |
| `cmsdb_submissions` | test results measured by this stack | this service |

The parts tree is owned by the assembly software on lyocms20. This stack reads
it and must never write to it, so the SQLite snapshot is opened `mode=ro`:
a mistake in `parts.py` cannot corrupt a copy of their database, rather than
merely being unlikely to.

Results go to Mongo, in the collection `cmsdb_submissions` of the existing
`tracker_dcs` database. There is no second Mongo — see §7.

## 2. Where the parts data comes from

Two backends behind one interface, mirroring the assembly software's own split:

**`mock`** — a copy of `lyocms20:/localhome/daqtedd/assembly-software/mock.db`.
Realistically shaped: 40 Dees, ~5900 2S modules, ~5600 PS modules, the right
hierarchy. **Its serial numbers are generated.** `SERIAL00033`, `10002_serial`
and so on come from an `rstring()` helper in their own `mock_database.py`. It is
for developing and testing the flow and is never a source of real serials.

One mock Dee is unusually useful. `TEDD DEE / SERIAL00033`, barcode
`BARCODE00033`, carries nine modules at positions `7-6, 7-10, 7-12, 9-14, 9-16,
11-18, 13-22, 13-24, 15-26` — the eight real Prod 9 integration positions plus
one extra. So the geometry is real even though the serials are not.

**`central`** — the CMS construction database. **Not implemented.** See §8.

The backend is chosen by `CMSDB_PARTS_BACKEND`, and defaults to `mock`, never
to central.

### 2b. Getting the snapshot

`mock.db` is gitignored: lyocms20 owns that data, the file is large, and a
snapshot goes stale as soon as anything is integrated there. Fetch it with

```
ssh -J lyoserv.in2p3.fr,lyocms36.in2p3.fr daqtedd@lyocms20.in2p3.fr \
  'cat /localhome/daqtedd/assembly-software/mock.db' > /tmp/mock.db
scp /tmp/mock.db lyocmsmu03.in2p3.fr:.../stack/cmsdb/mock.db
```

`daqtedd@lyocms20` is password-only, so this cannot be automated from here.
The service reports the snapshot's modification time as `snapshot_taken` on
every lookup, so the dashboard can show its age rather than implying it is live.

## 3. The hierarchy, and what counts as a module

The parts tree is deeper than "a Dee has modules":

```
TEDD DEE
 +- PS Module / 2S Module      <- what we want
 |   +- PS Carrier / 2S Carrier
 +- Naked Fanout               <- also a direct child, no POSITION
```

`modules_on_dee` takes direct children whose `KIND_OF_PART` ends in `Module`.
Fanouts are children of the Dee too, and each module has its own carrier below
it; neither belongs in a list of integrated modules.

Two traps the live data revealed, both now covered by tests:

* **Positions do not sort as strings.** `7-10` precedes `7-6` alphabetically.
  Sorting is on the parsed `(ring, index)` pair, so the dashboard lists a Dee in
  ring order.
* **17608 rows carry an empty-string parent**, not null. A blank parent serial
  would match all of them and report the entire database as integrated on one
  Dee, so a blank serial is refused outright.

## 4. The record: a superset, on two levels

The construction database's test tables are fixed per kind-of-part, and new
fields are requested from its managers. If this stack could only record what CMS
currently accepts, adding a measurement here would be blocked on a process
elsewhere. So the record holds everything measured and the *projection* decides
what travels.

The measurements sit at two levels, and the record keeps them apart:

* **per run** — chamber temperature, humidity, dew point. Properties of the cold
  box during the run, not of any one module.
* **per module** — sensor temperature, dead channels, optical parameters. What
  the construction database stores against a serial number.

Flattening these together is how the same chamber reading gets uploaded once per
module, as if it were nine separate measurements. A test holds that line.

Each record also carries, for life:

* `parts_backend` — which backend the serials came from.
* `serials_are_real` — `false` for the mock. No later upload step can mistake
  development data for the real thing.
* `parts_snapshot` — how old the parts data was when the record was made.

## 5. The projection, and what it refuses to guess

`payload.py` is the placeholder. **When the content of a submission is decided,
it is the only file that changes.**

It enforces two rules.

**We cannot invent columns.** A payload carrying a column the loader does not
know is rejected *in full*, not field by field. So output is restricted to the
`TestResult` columns by construction, and anything else is reported as
`local_only` rather than appended hopefully.

**We do not guess semantics.** Of the thirteen columns, five can be filled
today:

| column | source |
|---|---|
| `HASH` | computed from run + serial + calibration |
| `SERIAL_NUMBER` | the parts lookup |
| `KIND_OF_PART` | the parts lookup |
| `SENSOR_TEMP_DEGC` | module sensor temperature |
| `CH_DEAD` | dead channels from the noise scan |

The rest stay blank with a recorded reason. `OPTIC_TXM_*` are not measured by
this stack. The `_TEST` columns — `SENSOR_TEMP_TEST`, `CH_DEAD_TEST`,
`OPTIC_TXM_TEST` — sit beside each measurement and most likely hold a verdict or
the name of the test, but that is an inference from a column name, not something
established. Filing a wrong number against a real module's serial in the real
database is worse than filing nothing, and much harder to find later.

**Chamber temperature and humidity have no column at all.** They are recorded
and returned under `local_only`, never uploaded as a module measurement. If CMS
later accepts run conditions, that is a different table and a different payload,
not extra columns here.

`describe_gaps()` returns all of this, so an operator can see that a result is
stored but not uploadable, and why, without reading the source.

## 6. The MQTT interface

Same shape as `runlog/api.py`, so the dashboard has nothing new to learn:

```
in   cmsdb/query    {"id": "<token>", "op": "<name>", ...}
out  cmsdb/result   {"id": "<token>", "op": "<name>", "ok": true,  "data": ...}
                    {"id": "<token>", "op": "<name>", "ok": false, "error": "..."}
```

| op | does |
|---|---|
| `dee` | `{"key": "BARCODE00033"}` → the Dee and its modules |
| `gaps` | what stands between a record and a real submission |
| `record` | store a test result (below) |
| `submissions` | recent records, newest first |
| `submission` | one record in full |
| `payload` | the CMS rows a record would produce — a preview |

`dee` accepts a barcode **or** a serial in the same field, because an operator
scanning a label should not have to say which it is.

### 6b. Recording a result

```json
{"op": "record",
 "dee_key": "BARCODE00033",
 "run": {"run_number": 1234, "calibration": "pedenoise"},
 "measurements": {"7-12": {"sensor_temp_degc": -18.4, "ch_dead": 3}},
 "environment": {"chamber_temp_degc": -22.0, "humidity_pct": 1.2},
 "operator": "ap"}
```

**Measurements are keyed by Dee position, never by serial.** Position is the one
identifier the DAQ and the construction database share: the DAQ knows `7-12`,
the database knows the serial. The service resolves the serial itself from the
parts lookup, so the dashboard never supplies one — a mistyped serial would file
a measurement against someone else's module and nothing downstream could tell.
Identity fields in an incoming payload (`serial_number`, `kind_of_part`,
`barcode`, `position`) are dropped rather than merged.

**A position not integrated on that Dee is refused**, and the error lists the
positions that are. Skipping it would silently lose a measurement the run cannot
produce again.

## 7. Running it

```
docker compose -f docker-compose.runlog.yml --profile log   up -d
docker compose -f docker-compose.cmsdb.yml  --profile cmsdb up -d
```

The run log must come up first. This service joins `runlog_default` rather than
running a second Mongo, because the run log already holds what a run produced —
most of what would eventually be uploaded — and a separate database would mean
two stores of the same facts. The cost is a real dependency: with the run log
down, this fails to start saying the network is missing. That is the honest
error, since there would be nowhere to write.

The code is mounted read-only, parts snapshot included.

## 8. What is deliberately not implemented

**The central backend.** `CentralParts` raises rather than returning nothing.
Reads would go through RHAPI at `https://cmsdca.cern.ch/trk_rhapi`, which needs a
CERN SSO session; the assembly software gets one from a Qt password dialog
(`CentralDBInterface.login`), which cannot run in a headless container. Filling
this in needs a non-interactive credential for the construction database, which
is a decision for whoever administers that access — not something to work
around. Until then, **only the mock is available, and its serials are not real.**

A note on their configuration, worth knowing before anyone wires up writes:
`CentralDBInterface.write_url` in the assembly software points at
`trk_loader/trker/cmsr`, database `trker_cmsr` — that is **production**. The
`int2r` integration database is the commented-out line above it, and there is a
`test_write` flag that appends `?test`. Anything built here must default to
int2r and require an explicit opt-in for production, or a stray submission lands
in the real construction database.

**The mapping itself**, for the eight columns in §5 that stay blank.

## 9. Tests

```
python3 -m cmsdb.tests.test_parts     # 46
python3 -m cmsdb.tests.test_record    # 54
python3 -m cmsdb.tests.test_service   # 47
```

All 147 run without a broker, a database or any lab access: the parts fixture is
built from the assembly software's own models, and Mongo and the broker are
stubbed. `tests/make_fixture.py` mirrors `SERIAL00033` including the awkward
cases — the `7-6` position that breaks string sorting, a carrier hanging off a
module, and rows with empty-string parents.

`vendor/mock_database.py` is copied verbatim from lyocms20 and **is not the
source of truth**; `vendor/PROVENANCE.txt` records when and from where. Only the
schema is reused, not `DBInterface.py`, whose bulk is caching, an offline queue
and commit machinery for *writing* parts — which this stack never does.
