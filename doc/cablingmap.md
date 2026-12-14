# Generating dcs.yaml and the Ph2_ACF detector XMLs (cablingmap)

`config_files/dcs.yaml` and the per-FC7 detector XMLs under `ph2_acf/settings/`
used to be maintained by hand. Both are now generated from the CMS Outer
Tracker cabling map, in a container of their own, so the configs for a sector
can be produced **before** a Ph2_ACF test is started and **before** any CAEN
channel is switched on.

The generator never writes to `config_files/` or `ph2_acf/settings/`. It writes
to `config_staging/`; you review the diff and promote by hand.

---

## 1. Quick start

Edit the sector you want in `cablingmap/sector.yaml`, then:

```bash
cd ~/Arnab_Purohit/Tracker_DCS/stack
docker compose -f docker-compose.cablingmap.yml run --rm cablingmap \
    --sector-file /opt/cablingmap-gen/sector.yaml \
    --outdir /work/staging
```

Results land in `config_staging/` on the host, owned by `daqtedd`. Review:

```bash
diff -u config_files/dcs.yaml config_staging/dcs.yaml
```

Flags can override the file without editing it:

```bash
docker compose -f docker-compose.cablingmap.yml run --rm cablingmap \
    --section TEDD_2 --layer 2 --surfaces 34 --side + --topbottom bottom \
    --sector 1 --outdir /work/staging
```

`--skip-dcs` / `--skip-xml` generate only one half.

## 1b. From the Node-RED dashboard (the normal way)

Generation lives on the **Global View** tab, in the *Generate Configuration
Files* group. It had a tab of its own until 2026-12-09; it is on Global View
now so that generating a sector's configs, loading them into the crate,
powering up and testing it are one page in that order. Pick the five
parameters and press **Generate configuration files**:

| control | values |
|---------|--------|
| Double Disc | DD 1 … DD 5 |
| Dee type | Odd / Even |
| Side | Plus / Minus |
| Dee Top/Bottom | Top / Bottom |
| Sector | 1 … 6 |

The *Generator Output* panel shows a status line and the generator's full log,
including which template and which board address each FC7 file used.

All five must be selected. They are deliberately not defaulted — generating for
a sector nobody chose is the one mistake worth refusing — so the panel answers
`Select all parameters first. Missing: …` instead of guessing.

### 1b.1 Handing the XMLs to Ph2_ACF

Generating only *stages* the files on mu03. To make them loadable by the DAQ,
press **Publish XMLs to DAQ**. That copies the staged XMLs into
`shared_ph2acf_files/`, which is the directory `daq_lyon.py:357` resolves an
XML against (`/opt/data/<basename>`, which it then copies into
`/opt/Ph2_ACF/settings/` itself). The log reports which files were new and
which replaced an existing one.

Publishing is a **separate press on purpose**. Generating is harmless; making a
config loadable by the DAQ is not, so the two are not one button.

After publishing, the operator's remaining work on the **Ph2_ACF** tab is:

1. pick the FC7 — *Select xml file* is then filled in automatically with that
   FC7's freshly generated config;
2. pick a calibration (and HV setV if the test needs it);
3. **Run Selected Test**.

Three behaviours are worth knowing, because each is a deliberate guard:

* **Before** a publish, the *Select xml file* dropdown is left exactly as it
  was. Files that exist only in `config_staging/` are never offered, because
  the DAQ could not read them.
* Once published, the dropdown offers **only** the files just generated, so a
  config from an earlier sector cannot be picked by accident.
* Choosing an FC7 that this sector generated nothing for (it has no modules on
  it) **clears** the selection rather than leaving the previous FC7's file
  sitting there. `Build calibration command` then refuses with its existing
  `Select an FC7 and XML file before running a test.` — the alternative would
  be a test run against the wrong detector description.

`dcs.yaml` is **not** moved by this button. It keeps the manual, diff-reviewed
promotion of §8, because it decides which SY4527 slot and channel powers which
module.

### 1b.2 The generated dcs.yaml on the Global View tab

The generated file is written to `config_files/dcs_generated.yaml` on the
services host, which the nodered service mounts at
`/usr/src/node-red/files` (`docker-compose.services.yml:145`) — the same
directory the Global View's config-file dropdown reads from. That dropdown now
carries a fifth entry, **`dcs_generated`**, alongside `dcs_sector1`,
`dcs_sector2`, `dcs_sector5` and `test`.

> **Selecting an entry in that dropdown is not passive.** It runs
> `file in` → `yaml` → `mqtt out /SY4527/cmd/setgrp`, with no confirm step, and
> `control_ps.py:387` then walks every channel in the file and applies the
> `global:` block to the real boards with `set_ch_param`. It does not energize
> anything — that is `switch` / `switchall` and the per-channel buttons — but
> it does write parameters to the crate.
>
> So `dcs_generated` is **one click from a crate write**, and it holds whatever
> the last generation produced, reviewed or not. Read the file before picking
> it. If this ever wants to be safer, the fix is to split the chain so that
> selecting a file only loads it and a separate button does the `setgrp`
> publish — which would also protect the four pre-existing entries.

Two things make that write do what it says, both of them recent:

* The generated file spells the channel key **`chan`**, which is the only
  spelling `setgrp` reads (§4b). The four pre-existing entries are not all
  like this: `dcs.yaml`, `dcs_sector2.yaml` and `dcs_test.yaml` use `channel`,
  so selecting one of those gives `set_ch_param` a `None` channel.
  `dcs_sector5.yaml` is the one old entry that works.
* The `global:` block ships **`hv setV: 0.0`** (`templates/global.yml`), not
  the `20.0` inherited from the older `dcs.yaml`. A generated config should
  never arrive with a bias voltage already in it; raising HV stays a separate,
  deliberate act.

Because several sectors' configs can sit in `shared_ph2acf_files/` at once, the
filenames carry the sector: `sector_test_s<SECTOR>_fc7_<N>_<TYPE>.xml`
(`cablingmap.yaml: xml_filename`). A new sector can therefore never silently
overwrite another's config, and the filename itself records where it came from.

### How it is wired

```
dashboard (lyoilcdaq02)                        lyocmsmu03
  5 ui_dropdown
    -> flow vars
  ui_button "Generate"
    -> mqtt out  cablingmap/commands/generate  ---> cablingmap_listener
                                                      runs generate_configs.py
                                                      writes config_staging/
  ui_template <- mqtt in cablingmap/output     <---    streamed log + manifest
  file node   <- mqtt in cablingmap/output/dcs_yaml

  ui_button "Publish XMLs to DAQ"
    -> mqtt out  cablingmap/commands/publish   ---> copies config_staging/*.xml
                                                      into shared_ph2acf_files/
                                                      (= /opt/data, what
                                                       daq_lyon.py reads)
              <- "published" event with fc7_map <---

  Ph2_ACF tab:
    "offer generated XMLs"  -> ui_dropdown "Select xml file"  (msg.options)
                            -> function   "Set Payload"       (flow.xml_file)
    ui_dropdown "Select FC7" -> "preselect XML for chosen FC7"
```

Two details of that last block are easy to get wrong if the flow is ever
rebuilt by hand:

* At runtime `ui_dropdown` takes `msg.options` as **plain strings** (or
  `{label: value}` pairs) — *not* the `{label: …, value: …}` objects the editor
  stores. Sending the editor's shape renders three rows reading `label` and
  `value`.
* The widget's `passthru` does **not** forward an empty payload, so clearing
  the selection through the widget alone would leave `flow.xml_file` holding
  the previous filename while the UI showed blank. Both functions therefore
  also feed the tab's own `Set Payload` node directly, which keeps the widget
  and the variable `Build calibration command` reads in step.

The listener (`cablingmap/mqtt_listener.py`, compose service
`cablingmap_listener`) is modelled on `ph2_acf/ph2_acf/daq_lyon.py`: same paho
API version, same 30 × 5 s connect retry, same structured-event payloads. Start
it with

```bash
docker compose -f docker-compose.cablingmap.yml --profile listener up -d
```

It is long-running, because it has to be to listen, but it only ever runs the
generator on demand and still writes nothing outside `config_staging/`.

**The XMLs stay on mu03** — which is where Ph2_ACF needs them, bind-mounted at
`/opt/Ph2_ACF/settings/`. Only `dcs.yaml` is also sent back over MQTT as text,
because the CAEN control path reads it on the services host, which has its own
checkout. Node-RED writes it to **`config_files/dcs_generated.yaml`** there — a
new filename, never `dcs.yaml` — so no button can overwrite a config in use.
Promoting it is still the manual, diff-reviewed step in §8.

### Deploying a change to the flow

`node-red/data/flows.json` is tracked in git, and Node-RED runs on the services
host, lyoilcdaq02.

**Build the patch on top of what is live, never on top of the tracked file.**
On 2026-12-08 the two had drifted apart in both directions: the live dashboard
had a whole `CAEN IV Scan` tab that had been built in the browser and never
written back, and the tracked file had a cablingmap tab that had never been
deployed. Pushing the tracked file as-is would have deleted the IV-scan panel,
`SY4527 cmd` node and all.

So the deploy sequence is: read the live flows, patch *those*, check that no
live node is lost, push, then write the result back into the repo so the two
agree again.

```bash
# from mu03 (lyoilcdaq02:1880 is reachable from there)
curl -s http://lyoilcdaq02.in2p3.fr:1880/flows -o /tmp/live_flows.json
python3 driver/build_flow.py --flows /tmp/live_flows.json --out /tmp/flows_deploy.json
# the builder prints "existing nodes patched (wires only)"; confirm it is 1
```

Then POST it back with the live `rev` for optimistic locking, so a concurrent
edit is rejected rather than silently overwritten, and
`Node-RED-Deployment-Type: full` to restart the flows:

```bash
curl -s -X POST http://lyoilcdaq02.in2p3.fr:1880/flows \
     -H 'Content-Type: application/json' \
     -H 'Node-RED-API-Version: v2' \
     -H 'Node-RED-Deployment-Type: full' \
     -d "{\"flows\": $(cat /tmp/flows_deploy.json), \"rev\": \"<rev from GET>\"}"
```

A full deploy stops and restarts every node. Before doing it, check what fires
on startup — `inject` nodes with `once: true`. Today there is exactly one,
`Initialize IV defaults`, and it feeds a single function node with no onward
wires, so nothing is published to the SY4527. **Re-check this if an inject is
ever added**; a restart that commands the HV crate would be a nasty surprise.
The other three injects are the 1 s temperature/humidity/pressure simulators,
which already run continuously.

Keep a copy of the live flows before every deploy
(`~/nodered_backups/flows_live_<timestamp>.json` on mu03), and afterwards write
what is live back into `node-red/data/flows.json` and commit it, so the tracked
file keeps describing what is actually running.

The flow is added with deterministic node ids derived from node names
(`driver/build_flow.py`), so re-applying it replaces only its own 28 nodes and
touches exactly one foreign node: the `Select FC7` dropdown, whose existing
wires are preserved and ours appended. With nothing generated, that tab behaves
exactly as it did before.

## 2. Inputs

| key | values |
|-----|--------|
| `section`   | `TEDD_1`, `TEDD_2` |
| `layer`     | TEDD_1: 1–2; TEDD_2: 1–3 |
| `surfaces`  | `12` (odd dee), `34` (even dee) |
| `side`      | `+`, `-` |
| `topbottom` | `top`, `bottom` |
| `sector`    | **1–6** |

layer → dee: TEDD_1 l1=DD1, l2=DD2; TEDD_2 l1=DD3, l2=DD4, l3=DD5.

### Operator-facing aliases

The detector is normally described by double disc and dee type rather than by
section/layer/surfaces, so the generator accepts those directly — this is the
form the Node-RED dashboard sends:

| alias | expands to |
|-------|-----------|
| `--double-disc 1` | `--section TEDD_1 --layer 1` |
| `--double-disc 2` | `--section TEDD_1 --layer 2` |
| `--double-disc 3` | `--section TEDD_2 --layer 1` |
| `--double-disc 4` | `--section TEDD_2 --layer 2` |
| `--double-disc 5` | `--section TEDD_2 --layer 3` |
| `--dee-type odd` | `--surfaces 12` |
| `--dee-type even` | `--surfaces 34` |

`--side` also accepts `plus`/`minus` as well as `+`/`-`. So

```bash
--double-disc 4 --dee-type even --side plus --topbottom bottom --sector 1
```

is the same request as the `sector.yaml` default, and upstream confirms the
mapping by printing `TEDD_2+ DD 4 even bottom dee`.

Two traps inherited from upstream `SectorTest.ipynb`:

* Its cell 1 sets `sector = 7`, which matches **no modules** and produces an
  empty `dcs.yaml`. Valid sectors are 1–6 and the generator refuses 7 outright.
* Its cell 1 sets `cablingFile = "cablingMapIntegrationExercise.json"`, which is
  not in the release tarball. Only `cablingMap.json` ships, and that is the
  default here.

The electrical PP1 is **degenerate in `layer` and `side`** — every TEDD_2
layer/side combination yields the same module set — so several specs map to one
output. That is upstream behaviour, not a bug here.

## 3. What comes out

* `dcs.yaml` — the CAEN channel map. `channels:` maps a position to an
  SY4527 `hv`/`lv` board and `chan` plus the module name; the `global:` block
  (ramp rates, trips, setV) comes from `cablingmap/templates/global.yml`.
  The arithmetic is

  ```
  board = position // channels_per_board + board_offset
  chan  = position %  channels_per_board
  ```

  with LV 8 channels per board from board 0, and HV 12 per board from board
  12 — all five numbers set in `cablingmap.yaml: dcs_format`. This is **not**
  upstream's `ElectricalPP1.to_yaml`, which is bypassed; see §5b.
* `sector_test_s<SECTOR>_fc7_<N>_<TYPE>.xml` — one Ph2_ACF config per FC7, with
  exactly one `<OpticalGroup>` per **installed** module. Each group carries an
  XML comment naming its module and ring, so the file is self-documenting. The
  sector is in the name (`cablingmap.yaml: xml_filename`) because published
  files from several sectors share `shared_ph2acf_files/`; without it, a new
  sector would quietly overwrite an earlier one's config.
* `generated.json` — a machine-readable record of the run: the sector spec,
  every output file, the template and target IP used, and the channel list.

## 4. Where the source comes from

Upstream is `phase2tracker/cablingmap` on UCLouvain GitLab
(`cp3-git.irmp.ucl.ac.be`).

**From mu03, `cp3-git.irmp.ucl.ac.be:22` is silently dropped** — a TCP connect
hangs until it times out rather than being refused — while **:443 is open**. So
an SSH clone URL can never be used here; only
`https://cp3-git.irmp.ucl.ac.be/phase2tracker/cablingmap.git` works, and the
repo is private (its `info/refs` returns HTTP 401), so a live clone needs a
GitLab **deploy token with `read_repository`**. If one is ever used, keep it in
a `chmod 600` file outside the repo (the pattern of
`~/.influx_token_lyoilcdaq02`) or in `my.env`, which is gitignored — never in a
tracked file and never in a remote URL.

**Today no token is needed**: the source was installed from a release tarball at

```
/home/daqtedd/cablingmap_src/cablingmap-master      (36 MB, sha256 07ca1499…)
```

deliberately **outside** this repo, and bind-mounted **read-only** at
`/opt/cablingmap`. Point the mount elsewhere with `CABLINGMAP_SRC` in `my.env`.
It is not a git submodule because it did not arrive as a clone; if it is ever
switched to one, note that upstream has no `setup.py`/`pyproject.toml` and no
`setuptools_scm`, so the `fallback_version` problem that bit
`tracker_dcs_web` does not apply.

## 4b. Both writers are ours; upstream is only read for the cabling

Neither output file is written by upstream any more, for different reasons.

* **The XMLs**, because `OpticalPP1FromCabling.to_xml()` is an unimplemented
  stub — see §5.
* **`dcs.yaml`**, because `ElectricalPP1.to_yaml()` hard-codes two things that
  have since changed: the key name (`channel`) and a `+1` in the board
  arithmetic. The tarball at `/opt/cablingmap` is **not** the latest upstream;
  the current convention is `chan` and boards without the `+1`, which is what
  `config_files/dcs_sector5.yaml` holds and, decisively, what
  `control_ps.py`'s `setgrp` handler reads — it looks up `chan` and nothing
  else, so a file using `channel` yields a `None` channel there.

So `generate_configs.py: dcs_channel_map()` builds the channel map itself and
every number it uses lives in `cablingmap.yaml: dcs_format`. The point is that
the output stops depending on which vintage of the cablingmap source happens
to be mounted. If upstream changes convention again, edit `dcs_format`; the
generator does not need to follow upstream's source to stay correct.

Upstream is still the authority on the thing it is good at — which module sits
at which position, and which optical link it uses. None of that is reimplemented
here.

## 5. The templates — read this before changing them

Upstream's `OpticalPP1FromCabling.to_xml()` is an unimplemented stub
(`print("FIXME: to be implemented")`, `CablingDisplay.py:556`). The XML writer
therefore lives here, in `cablingmap/generate_configs.py`, and upstream is left
untouched and read-only.

It works by **cloning a real, hand-curated config** and replacing its optical
groups. Every `<OpticalGroup>` in both templates is identical once `Id` and
`FMCId` are ignored (verified), so cloning one and setting those two attributes
reproduces the template exactly — `Settings`, `MonitoringSettings`,
`CommunicationSettings` and all `BeBoard` attributes included.

Templates of record, copied into `cablingmap/templates/`:

| type | template | from |
|------|----------|------|
| 2S | `sector_test_fc7_2_2S.xml` | `ph2_acf/settings/` |
| PS | `sector_test_fc7_1_PS5G_2June.xml` | `ph2_acf/settings/` |

`PS5G` and `PS10G` share the PS template by decision. If the lpGBT line rate
ever has to differ between them, split `module_type_map` in
`cablingmap/cablingmap.yaml` into separate `PS5G`/`PS10G` keys and add a second
template — no code change needed.

2S and PS are **not** interchangeable: 2S hybrids carry 8×`CBC` with
`CIC2_2S.txt` and `lpGBT_v1_2S.txt`; PS hybrids carry 8×`SSA2` + 8×`MPA2` with
`CIC2_PS.txt` and `lpGBT_v2_PS.txt`, plus a `<Global>` element, `invertClock`,
and a second `VTRx+` NTC. The `BeBoard` differs too — 2S is
`eventType="VR2S"`, PS is `eventType="VR"` with `enableSparsification="1"`.

> **Do not use `ph2_acf/settings/sector_test_fc7_1_PS5G.xml` or
> `sector_test_fc7_3_PS5G.xml` as PS templates.** Despite their names they
> contain only `CBC` chips and zero `MPA2`/`SSA2` — they are 2S configurations
> under PS filenames. `sector_test_fc7_3_PS5G.xml` is doubly wrong: FC7 3
> carries **PS10G** modules. These files are left in place untouched; the
> generator writes corrected ones into `config_staging/` for comparison.

To refresh a template after a deliberate change to a live config, copy it in
again and commit it, so the change is reviewable:

```bash
cp -p ph2_acf/settings/sector_test_fc7_2_2S.xml cablingmap/templates/
```

## 6. FMCId is assigned here, not derived from the cabling map

The cablingmap package has **no concept of an FMC** — a grep for
`fmc|quad|octa|L8|L12` across its sources finds nothing. It only hands out link
labels `"<fc7>.<channel>"` (`deeTestCabling.py:477`), which also fixes the
channel count per FC7: **12 for 2S, 10 for PS5G/PS10G**.

So `FMCId` is assigned by the `fmc_assignment` table in
`cablingmap/cablingmap.yaml`:

```yaml
fmc_assignment:
  L8:  [1, 2, 3, 4]
  L12: [5, 6, 7, 8, 9, 10, 11, 12]
```

L8 is a quad FMC (4 links), L12 an octa (8) — cf. the firmware name
`ps_8m_5g_cic2_l12octa_l8quad.bin`; 4 + 8 = 12 is exactly the 2S channel count.
**This table is an inference from the two real templates, not from a document**:
both put their first four groups on L8 and the rest on L12. If the crate is
cabled otherwise, correct it there. A channel missing from the table is an
error, not a silent default. Getting it wrong makes a link fail to come up; it
cannot damage hardware.

Do **not** copy FMCIds from GIPHT on lyocms36: GIPHT drives single-module test
stands on a different FMC layout (its `Configuration.xml` files are uniformly
`FMCId="L12"`), so they say nothing about the sector-test crate.

## 7. FC7 → board address

`fc7_address` in `cablingmap/cablingmap.yaml` maps an FC7 number to its uTCA
address. It was seeded from the `target=` values already in
`ph2_acf/settings/`, and there is **no arithmetic rule** — FC7 1 appears as both
`.101` and `.104` across existing files — so the table is authoritative and
should be checked against the crate:

| FC7 | address |
|-----|---------|
| 1 | 192.168.1.101 |
| 2 | 192.168.1.104 |
| 3 | 192.168.1.105 |
| 4 | 192.168.1.107 |

The boards are reachable from mu03 only over the USB NIC `enp0s20f0u1`
(192.168.1.1/16). The generator does not contact them; it only writes the
address into the config.

## 8. Promoting a staged file

**`config_files/dcs.yaml` decides which SY4527 slot and channel powers which
module. A wrong file there powers the wrong module.** Never copy one over
without reading the diff first.

```bash
cd ~/Arnab_Purohit/Tracker_DCS/stack

# 1. review
diff -u config_files/dcs.yaml config_staging/dcs.yaml
diff -u ph2_acf/settings/sector_test_fc7_2_2S.xml \
        config_staging/sector_test_fc7_2_2S.xml

# 2. keep a backup, then promote
cp -p config_files/dcs.yaml config_files/dcs.yaml.bak.$(date +%Y%m%d-%H%M)
cp -p config_staging/dcs.yaml config_files/dcs.yaml

# 3. commit, so the change to a safety-critical file is on the record
git add config_files/dcs.yaml && git commit
```

`config_staging/` is gitignored — it is scratch space, not a deliverable.

Promoting an XML needs no container restart: `ph2_acf/settings` is bind-mounted
into `ph2acf-ph2_acf-1` at `/opt/Ph2_ACF/settings/`, so a new file is visible
immediately. It is read when a run starts, so **do not promote one while a run
is in progress.**

Note the `.gitignore` rule `ph2_acf/settings/**` with
`!ph2_acf/settings/**/*.xml`: XMLs there are committable, anything else is
invisible to git.

## 9. Validation

The generator reproduces current practice, which is why it can be trusted with
`dcs.yaml`.

**The anchor is `config_files/dcs_sector5.yaml`**, the current hand-checked
file for the sector under test. It was identified as

| control | value |
|---------|-------|
| Double Disc | DD 3 (TEDD_2 layer 1) |
| Dee type | Odd (surfaces 12) |
| Side | Plus |
| Dee Top/Bottom | Top |
| Sector | 5 |

found by scanning every (section, side, layer, surfaces, top/bottom, sector)
and matching **position and module together** — the module names alone are not
enough, since `TEDD_2 −` holds the same eight modules at different positions,
and the position is what picks the SY4527 board and channel.

That dee holds 22 modules while the file lists 8, because only 8 are currently
connected and the rest were removed by hand. Trim the generated file to those
8 positions and it is **byte-for-byte** `dcs_sector5.yaml` — same modules, same
boards, same channels, same `global:` block.

Layers 1, 2 and 3 of `TEDD_2` give the same CAEN map, so DD 3, 4 and 5 cannot
be told apart from the dcs file alone; they do differ on the optical side.

* The older `config_files/dcs.yaml` is **no longer reproduced**, and that is
  deliberate. It predates the format change: it spells the key `channel` and
  numbers both boards one higher. The same goes for `dcs_sector2.yaml` and
  `dcs_test.yaml`. It was identified as TEDD_2 / surfaces 34 / bottom /
  sector 1 (26 of 26 modules) and was reproduced exactly under the old format,
  so the module and position logic is unchanged — only the encoding moved.
* For sector 5 the optical side gives three FC7s, each homogeneous in module
  type — FC7 1: 8×PS5G, FC7 2: 12×2S, FC7 3: 2×2S — so no board ever needs
  two templates. The generator refuses a mixed FC7 rather than guessing.

One difference to be aware of when promoting the XMLs: the generator numbers
`OpticalGroup Id` from the cabling map's **1-based** channel labels, so FC7 2
comes out as Ids 1–11. The existing `sector_test_fc7_2_2S.xml` is 0-based
(Ids 0–8), while the hand-curated PS file `sector_test_fc7_1_PS5G_2June.xml` is
1-based and sparse (Ids 1, 2, 3, 5). **Confirm against the crate which base
Ph2_ACF expects before promoting an XML**, since it selects a physical link.

## 10. Container notes

* Image `cablingmap-gen:local`, built from `cablingmap/Dockerfile`
  (`python:3.11-slim` + the four runtime deps). It is **not** based on
  `ph2-acf-env`, so it builds in seconds and never touches the ~8 GB DAQ image.
* Its own compose project (`name: cablingmap`), so nothing it does can stop,
  recreate or orphan `ph2acf-ph2_acf-1`.
* It sits behind the `tools` profile and has **no `restart:` policy**: a bare
  `docker compose up` does not start it. It is a run-on-demand tool.
* It runs as `user: "1000:1000"` (= `daqtedd`) so generated files stay
  host-editable. This is deliberate: the Ph2_ACF container runs as root, which
  is how `ph2_acf_persisted/Results/Run_*` became root-owned and unwritable.
* `drawSvg` is pinned to the **1.x** line — the code does
  `import drawSvg as draw`, and 2.x renamed the package to `drawsvg`. libcairo
  is intentionally not installed; without it drawSvg only loses PNG raster
  output, which this generator never produces. The import-time warning is
  harmless.
* The generator script, `cablingmap.yaml`, `sector.yaml` and the templates are
  bind-mounted read-only, so they can be edited and re-run with no rebuild.
  Rebuild only when `requirements.txt` or the `Dockerfile` changes:

  ```bash
  docker compose -f docker-compose.cablingmap.yml --profile tools build cablingmap
  ```

* `cablingmap_listener` is the one long-running piece. Besides
  `config_staging/` it mounts `shared_ph2acf_files/` at `/opt/data`
  (`CABLINGMAP_DAQ_DIR`), which is the only writable path outside staging and
  is written to **only** by the publish command. It is `restart:
  unless-stopped` and sits behind the `listener` profile, so a bare
  `docker compose up` still does not start it.
* Its healthcheck is a heartbeat file (`/tmp/cablingmap_listener.alive`,
  touched every 30 s and only while the broker connection is up, stale after
  90 s), not `pgrep`. `python:3.11-slim` ships no procps, so the `pgrep -f`
  check copied from the `ph2_acf` service reported `unhealthy` forever; the
  heartbeat is also a stronger liveness signal, since a listener with a dead
  broker connection is useless even though its process is alive.

## 11. MQTT interface

| direction | topic | payload |
|-----------|-------|---------|
| in | `cablingmap/commands/generate` | the five-key sector spec, as JSON |
| in | `cablingmap/commands/publish` | empty; publishes the last staged run |
| in | `cablingmap/commands/status` | empty; asks for a status event |
| out | `cablingmap/output` | `start`, `line`, `files`, `end`, `published`, `busy`, `error` |
| out | `cablingmap/output/dcs_yaml` | the generated `dcs.yaml` as text |

The `files` and `published` events both carry `fc7_map`, a
`{"fc7_<N>": "<filename>"}` dictionary — this is what lets the Ph2_ACF tab
preselect the right XML for a chosen FC7. Only the `published` one feeds the
dropdown; see §1b.1 for why.

Generation is single-flight: a second `generate` while one is running answers
`busy` rather than queueing or running two at once.

### 11.1 `fc7_detail`, and which firmware each board gets

Both events also carry `fc7_detail`, keyed exactly like `fc7_map` but with a
dictionary per board:

```json
"fc7_2": {
  "fc7": 2,
  "file": "sector_test_s5_fc7_2_PS10G.xml",
  "ip": "192.168.1.104",
  "groups": 8,
  "types": {"PS10G": 8},
  "type": "PS10G",
  "firmware": "ps_8m_10g_cic2_l12octa_l8quad",
  "firmware_present": false,
  "firmware_reason": "ps_8m_10g_cic2_l12octa_l8quad.bin is not in /opt/data; copy it there before configuring this FC7"
}
```

`fc7_map` is deliberately left alone. The Ph2_ACF tab's XML dropdown reads its
values directly, so its `{id: filename}` shape is load-bearing; `fc7_detail`
is the additive companion.

This exists for the Global View sector panel, which configures every FC7 in a
sector in one press and so cannot stop and ask which `.bin` each board wants.
`type` is there for the same reason on the calibration side: it is the single
module type when a board has one, which is what turns a generic test name into
its PS or 2S variant.

**Who decides what.** The *name* comes from the generator, which has the
cabling map and the config in hand; `pick_firmware` in `generate_configs.py`
reads the `firmware:` section of `cablingmap.yaml` and records the answer in
`generated.json`. Change the rules in that config section, not in code. The
*availability* is answered by the listener at event time, against `DAQ_DIR`
(`shared_ph2acf_files/`, `/opt/data` in the containers) — because that is
where `daq_lyon.py` resolves a firmware name from, because it can change after
generation when someone copies an image across, and because what matters is
whether the file is there now.

Firmware names omit `.bin`. `daq_lyon.py` appends it, the same convention the
manual firmware dropdown uses, so a stored name carrying the suffix would be
loaded as `<name>.bin.bin`.

Rules are keyed on the concrete `MFC_type` (`2S` / `PS5G` / `PS10G`), *not* on
the template key. `module_type_map` deliberately collapses PS5G and PS10G onto
one Ph2_ACF template, but they are not one firmware: the lpGBT line rate is
baked into the image, and loading the 5G build on a 10G board trains at the
wrong rate and fails a long way from the cause.

**Exactly one of `firmware` and `firmware_reason` is ever set**, so a caller
always has either an image to load or a sentence to show the operator. A board
is reported unservable, rather than given a near-miss image, when its modules
are of mixed type, when its type has no rule, or when its module count is
outside every rule for that type. `firmware_present` is `true`, `false`, or
`null` for "could not be checked" — `null` must be read as unknown, never as
yes.

**Known gap.** There is no 12-module 10G build upstream, so `PS10G` has no
rule above 8 modules, and `channels_per_fc7` caps PS at 10 — a PS10G board
with 9 or 10 modules is reported unservable by design. Separately,
`ps_8m_10g_cic2_l12octa_l8quad.bin` exists only in `ph2_acf/settings/` and not
in `shared_ph2acf_files/`, so in the current sector 5 fc7_2 derives a correct
name that is not yet loadable (`firmware_present: false`). Copy the image
across to close that.

`tools/test_firmware_map.py` covers both halves — derivation against the
shipped rules, and pass-through plus the presence check — with no MQTT and no
hardware:

```bash
python3 tools/test_firmware_map.py
```

## Keeping the upstream CablingMap up to date

The generator reads upstream CablingMap from `/opt/cablingmap`, bind-mounted
from `CABLINGMAP_SRC` (see `docker-compose.cablingmap.yml`). mu03 cannot clone
`cp3-cms/CablingMap` itself: the project belongs to CP3, `daqtedd` is a shared
account, and a personal key does not belong on one. So the **clone lives on the
Mac** and mu03 holds a synced copy.

On the Mac, the clone is the `cablingmap` submodule of
`integration-software-dee-files`:

```
git -C ~/Downloads/integration-software-dee-files pull --recurse-submodules
rsync -az --exclude=.git --exclude=__pycache__ \
    ~/Downloads/integration-software-dee-files/cablingmap/ \
    lyocmsmu03.in2p3.fr:/home/daqtedd/cablingmap_src/cablingmap-current/
```

`cablingmap_src/CURRENT_REVISION.txt` records which revision was synced; update
it by hand when you sync. The September 2025 snapshot stays at
`cablingmap_src/cablingmap-master` as an untouched fallback, and it is what
`CABLINGMAP_SRC` resolves to by default.

### Before switching CABLINGMAP_SRC: diff the output

Upstream changes can move module groups between FC7 boards. Generate from both
trees and compare before pointing the stack at a new one:

```
mkdir -p config_staging/new config_staging/old
CABLINGMAP_SRC=/home/daqtedd/cablingmap_src/cablingmap-current \
  docker compose -f docker-compose.cablingmap.yml run --rm cablingmap \
  --sector-file /opt/cablingmap-gen/sector.yaml --outdir /work/staging/new
CABLINGMAP_SRC=/home/daqtedd/cablingmap_src/cablingmap-master \
  docker compose -f docker-compose.cablingmap.yml run --rm cablingmap \
  --sector-file /opt/cablingmap-gen/sector.yaml --outdir /work/staging/old
diff -rq config_staging/old config_staging/new
```

### Status: a82d276 is HELD

Synced 14 December 2026, **not** in use. Against the committed `sector.yaml`
(TEDD_2 layer 2, surfaces 34, side +, bottom, sector 1):

* `dcs.yaml` is byte-identical, so the CAEN channel mapping is unaffected.
* `dee_layout.json` regenerates byte-identical, so the Global View Dee map
  needs no update; `cablingMap.json` itself is unchanged since September 2025.
* **FC7 2 and FC7 3 swap module types.** September gives FC7 2 = 2S x 11 and
  FC7 3 = PS10G x 10; a82d276 gives FC7 2 = PS10G x 10 and FC7 3 = 2S x 11. The
  IP addresses stay with the board number, so each board would be configured for
  the other board type, and FC7 2 would come out with `firmware: null` because
  no PS10G rule covers 10 modules.

Whether that is an upstream fix or a regression has to be settled against how
the uTCA crate is actually cabled, with the CablingMap authors, before
`CABLINGMAP_SRC` is switched. The changed upstream files are
`deeTestCabling.py`, `OpticalPP0.py`, `OpticalPP1.py` and `CablingDisplay.py`;
a82d276 also adds `generate_xml_sector_tests.py` and `preheaters.json`, an
upstream XML generator that overlaps this one.

#### Sector 5 is unaffected

Checked the same way against the sector actually under cold test, TEDD_2
layer 1, surfaces 12, side +, top (DD 3 odd top), sector 5, 22 modules:

```
diff -rq config_staging/s5_old config_staging/s5_new
# only generated.json differs, and only in its own outdir field
```

`dcs.yaml`, all three FC7 XMLs and all three firmware choices come out
byte-identical from both trees: FC7 1 PS5G x 8, FC7 2 2S x 12, FC7 3 2S x 2. The
FC7 2 / FC7 3 swap belongs to the DD 4 even bottom sector 1 spec and does not
touch this one.

So switching `CABLINGMAP_SRC` would change nothing for the current cold test.
It is still held, because the swap would change DD 4 sector 1 for whoever
generates it next and nobody has explained it yet; the cost of staying on the
September tree meanwhile is zero.

Two notes found while checking:

* The three `ph2_acf/settings/sector_test_s5_*.xml` files are modified in the
  working tree and byte-identical to what the generator produces, so they look
  like promoted output that was never committed.
* `cablingmap/sector.yaml` says its default reproduces `config_files/dcs.yaml`
  exactly. It does not: the generator writes `chan:` keys and the committed file
  has `channel:`, and the board numbers differ by one. Worth reconciling before
  anyone trusts that sentence.
