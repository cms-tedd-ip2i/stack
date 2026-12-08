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

The dashboard has a **Config Generation** tab. Pick the five parameters and
press **Generate configuration files**:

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

### How it is wired

```
dashboard (lyoilcdaq02)                       lyocmsmu03
  5 ui_dropdown
    -> flow vars
  ui_button
    -> mqtt out  cablingmap/commands/generate ---> cablingmap_listener
                                                     runs generate_configs.py
                                                     writes config_staging/
  ui_template <- mqtt in cablingmap/output   <---   streamed log + manifest
  file node   <- mqtt in cablingmap/output/dcs_yaml
```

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
host from *its* checkout. Editing it here changes nothing until that host pulls
and Node-RED reloads:

```bash
# on lyoilcdaq02, in ~/Tracker_DCS/stack
git pull
docker compose -f docker-compose.services.yml restart nodered
```

The flow was added with `driver/build_flow.py`-style deterministic node ids, so
re-applying it replaces only its own 24 nodes and leaves the other 3198 alone.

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
  SY4527 `hv`/`lv` board and channel plus the module name; the `global:` block
  (ramp rates, trips, setV) comes from `cablingmap/templates/global.yml`.
  Boards follow upstream's `lvBoardsOffset=0`, `hvBoardsOffset=12`, i.e. LV
  from board 1 and HV from board 13.
* `sector_test_fc7_<N>_<TYPE>.xml` — one Ph2_ACF config per FC7, with exactly
  one `<OpticalGroup>` per **installed** module. Each group carries an XML
  comment naming its module and ring, so the file is self-documenting.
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
`dcs.yaml`:

* The live `config_files/dcs.yaml` was identified as
  **TEDD_2 / surfaces 34 / bottom / sector 1** (26 of 26 modules matching), and
  regenerating that spec produces a file **identical** to the committed one.
* For that sector the optical side gives three FC7s, each homogeneous in module
  type — FC7 1: 5×PS5G, FC7 2: 11×2S, FC7 3: 10×PS10G — so no board ever needs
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
