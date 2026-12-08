# Testing a whole sector in one press (the Sector Test panel)

The *Sector Test* group at the bottom of the **Global View** dashboard tab
configures every FC7 in the published sector and runs one test on each, in
parallel. Per-FC7 and per-module work stays on the **Ph2_ACF** tab — this is
the whole-sector path, not a replacement for it.

Global View now reads in the order the work actually happens:

| order | group | what it is for |
|-------|-------|----------------|
| 1 | Shift | who is on shift |
| 2 | CAEN SY4527 | crate init / off / clear alarm |
| 3 | Global Status | every HV and LV channel at a glance |
| 4 | Generate Configuration Files | build this sector's dcs.yaml and FC7 XMLs |
| 5 | Generator Output | the generator's log |
| 6 | Load Configs | apply a dcs config to the crate |
| 7 | Power Control | LV / HV / all on and off |
| 8 | **Sector Test** | configure the FC7s and run the tests |

## 1. The normal run

1. **Generate Configuration Files** → **Publish XMLs to DAQ**. Publishing is
   what arms the panel; see §3.
2. Check the FC7 table that appears. One row per board: type, module count,
   the firmware it will be given, and `ready` or `skip` with a reason.
3. **Configure all FC7s** — one `configure_fpga` per ready board, each with
   its own XML and its own firmware.
4. Pick a **Test**, optionally tick **IV scan first**, press **Start**.
5. Watch the progress table: one row per FC7, its state and its last line of
   output.

## 2. Generic test names

The dropdown offers what the operator means, not what Ph2_ACF calls it. The
concrete suite is chosen per board from its module type:

| you pick | a 2S board runs | a PS board runs |
|----------|-----------------|-----------------|
| QuickTest | `2SquickTest` | `PSquickTest` |
| FullTest | `2SfullTest` | `PSfullTest` |
| Pedestal & Noise | `pedenoise` | `pedenoise` |

All five names exist in `runCalibration --help` on the live container.
`pedenoise` is type-agnostic upstream, so both columns are the same;
`PSpedestalcalibrationandpedenoise` also exists but does more than pedestal
and noise, so it is not what this entry maps to.

The resolution happens **before anything is sent**, so a sector containing a
board with no suite for the chosen test fails on the button rather than part
way through the fan-out.

## 3. Only a *published* sector arms the panel

A `files` event from the cablingmap listener means the XMLs are in staging. A
`published` event means they are in the directory `daq_lyon.py` actually
loads from. Only the second arms the panel — otherwise **Configure all FC7s**
would be offered for files the DAQ cannot open, and would fail per board for
a reason nowhere on screen. It is the same rule the Ph2_ACF tab's XML
dropdown follows (doc/cablingmap.md §1b.1).

Until then the panel says so, and names the button to press.

## 4. A board whose firmware is missing is skipped, never substituted

Each row's firmware comes from `fc7_detail` on the cablingmap event: the
generator derives the name, the listener says whether that `.bin` is on the
DAQ (doc/cablingmap.md §11.1). A board is `ready` only when it has an XML, a
derived image, and that image is present. `firmware_present: null` means
"could not be checked" and counts as not ready.

Boards that are not ready are **skipped and named**; the others still run.
The images differ by lpGBT line rate, so a near miss trains at the wrong rate
and fails a long way from the cause — and one board missing a file is no
reason to stop testing the rest of the sector.

As of 2026-12-09 this is not hypothetical: sector 5's fc7_2 is PS10G and
`ps_8m_10g_cic2_l12octa_l8quad.bin` is in `ph2_acf/settings/` but not in
`shared_ph2acf_files/`, so the panel shows 2 of 3 ready.

## 5. Parallel, and the run-number gate

Each ready board gets its own `run_calibration` message. `daq_lyon._start_job`
runs one job per FC7 on its own thread, so the tests genuinely run at the same
time, and a board already busy answers `Another command is already running on
fc7_N` — which shows in the progress table as `error` rather than being lost.

Starting a whole sector at once is exactly what would have hit the Ph2_ACF
run-number race (commit `bba69e6`): four boards reading `RunNumbers.dat`
together all claim the same number and overwrite each other's results. The
gate in `daq_lyon.py` serialises the allocation while leaving the tests
parallel. **It is only active once the `ph2_acf` container has been
restarted.**

## 6. IV scan first, and why it is never concurrent

With **IV scan first** ticked, **Start** sends the IV scan *alone* and parks
the calibrations. An IV scan ramps the bias over minutes; a calibration
started underneath it would be reading a sensor whose bias is moving.

The calibrations are released only when `/SY4527/iv/state` reports
`state: "done"` **and** `bias_down: true`. On `aborted`, `error`, `rejected`,
or a `done` whose bias was not confirmed down, they are dropped and the panel
says why. After a failed HV operation, whether to run anything is the
operator's call, not the dashboard's.

**Which channels get scanned.** They come from `ConfigChannels` — the dcs
config the operator **loaded** in *Load Configs*, which the existing path
already parses into flow context. Not from the generated-but-unpromoted file:
this ramps real bias, and the only mapping safe to drive it with is the one
that was applied to the crate. With nothing loaded, the panel refuses the
scan and says so. The status line names the file the channels came from and
the bias it is ramping to, so neither is ever a surprise.

**Max bias** offers the same three choices as the CAEN IV Scan tab, in the
same order. Untouched it means −350 V, the naked-sensor limit, so a dropdown
nobody set under-biases rather than over-biases. `control_ps.py` validates it
again and refuses anything beyond −800 V.

## 7. Rebuilding and redeploying it

```bash
python3 tools/build_sector_panel.py -o sector_panel.json
```

Node ids are md5-derived from stable names, so a rebuild produces the same
ids and a redeploy updates the panel instead of adding a second copy.

Test the function nodes — no MQTT, no hardware, run in the real Node-RED
image so the javascript is the javascript Node-RED will run:

```bash
docker cp sector_panel.json runlog_harness:/tmp/ && docker cp tools/test_sector_panel.js runlog_harness:/tmp/ && docker exec runlog_harness node /tmp/test_sector_panel.js /tmp/sector_panel.json
```

Deploy (from mu03, which can reach the services host's admin API):

```bash
python3 tools/deploy_sector_panel.py --nodes sector_panel.json --dry-run
```

`--apply` instead of `--dry-run` to deploy. It backs the live flow up first,
refuses without a `rev` (other sessions deploy to this same Node-RED), and
refuses if any existing node would change, if the new nodes would publish to
anything but the three topics the panel is for, if they wire outside
themselves, or if the group order collides with another group on Global View.
It deploys with `Node-RED-Deployment-Type: flows`, so only the changed tab
restarts and no other tab's `once: true` injects re-fire.

`tools/move_config_generation.py` is the one-off that moved the generation
groups onto Global View and retired their tab. It is kept because it records
what was changed and its guards describe the shape of that change; re-running
it on a flow where the move has already happened refuses.

## 8. What it publishes, and nothing else

| topic | payload |
|-------|---------|
| `ph2_acf/commands/configure_fpga` | `{fc7_id, xml_file, firmware_name}` |
| `ph2_acf/commands/run_calibration` | `{fc7_id, xml_file, calibration}` |
| `/SY4527/cmd/ivscan` | `{vmax, channels:[{slot,channel,module}]}` |

and subscribes to `cablingmap/output`, `ph2_acf/output/fc7_1…4` and
`/SY4527/iv/state`. The deploy guard reads those topics out of the function
bodies, not the `mqtt out` nodes — the fan-out sets `msg.topic` per message,
so the nodes' own topic field is empty and checking only it would report that
the panel publishes nothing at all.

## 9. Known gaps

* The **ph2_acf container has not been restarted**, so the run-number gate,
  `-r` rerun and the 127-value calibration catalogue are all still inactive.
* `ps_8m_10g_cic2_l12octa_l8quad.bin` needs copying into
  `shared_ph2acf_files/` before fc7_2 of sector 5 can be configured.
* The sector IV scan reuses `ConfigChannels`, which is set when a config is
  *selected* in Load Configs, not when **Configure** is pressed. The status
  line names the file so the operator can see which one it used.
* `tools/deploy_sector_panel.py` duplicates about sixty lines of guard logic
  from `tools/deploy_live.py`. Deliberate for now — the Run Log tool's
  allow-list protects the CAEN dashboard and should not be widened to serve a
  second caller — but the two will drift.
