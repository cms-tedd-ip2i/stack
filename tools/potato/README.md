# POTATO builder

Turns a finished Ph2_ACF run into POTATO-format ROOT files, one per module,
because POTATO grades module by module while our runs cover a whole FC7.

| file | what it is |
|---|---|
| `potato_builder.py` | gathers the measurements and drives the macro; standard library only |
| `make_potato.C` | the ROOT side: filters the run to one optical group and adds the blocks |
| `modules.json` | Dee position to module serial and CAEN channels |

## How it is triggered

The **Make POTATO files** switch on the Sector Test panel sets the Node-RED flow
flag `sector_potato`. When the test finishes, the sector lifecycle publishes
`ph2_acf/commands/make_potato` with the run window and each FC7's XML, and
`daq_lyon.py` runs the builder. Progress goes back on `ph2_acf/output`, so it
appears in the dashboard's live terminal. Output lands in
`Results/potato/<serial>_<date>_<temp>_<version>.root`.

## Files for the construction database

Beside each ROOT the builder writes what `py4dbupload` ingests:

| file | record |
|---|---|
| `<serial>_ModuleTest_DB_CSV_FILE.csv` | `TEST_ROOT_FILES`; the ROOT is zipped with the XML and uploaded |
| `<serial>_IV_DB_CSV_FILE.csv` | `TEST_ASSEMBLY_SMMRY` plus `TEST_MODULE_IV`, one row per point |

They are prefixed with the serial so a sector's modules do not collide, and they
sit in the same directory as the ROOT because the ModuleTest uploader resolves
`ROOT_FILE` relative to the CSV. The IV file is only written when there are
points: an empty record would upload just as happily and would assert a
measurement that was never made.

Uploading is not automated. On lyocms36, with `py4dbupload` and a CERN SSO
cookie:

    python3 ./py4dbupload/run/uploadOTModuleTestRootFile.py --upload --store --data=<csv>
    python3 ./py4dbupload/run/uploadOTModuleIV.py          --upload --store --data=<csv>

Add `--isDevelopment` to write to **int2r**, the test database, instead of
**cmsr**. Use it until a round trip has been read back and checked.

**`#RunType` is deliberately empty** unless `POTATO_RUN_TYPE` is set. Reception
uses `mod_final` and `mod_bonded`; a Dee sector test needs a value agreed with
whoever owns the OT schema. An empty one makes the loader refuse the file, which
is the desired failure: a guessed run type would file cold-test results as
reception results and mix the two in every later query. `POTATO_DB_LOCATION`
likewise defaults to `Lyon`, the database's own location code, which is not the
free-text `IP2I Lyon` the run log carries.

**Two temperatures, kept apart.** `ROOT_TEMP_DEGC` and the IV rows' `TEMP_DEGC`
are the box air from LabVIEW. The module's own silicon temperature goes into the
ROOT as
`MonitorDQM/Detector/Board_0/OpticalGroup_n/D_B(0)_LpGBT_DQM_SensorTemp_OpticalGroup(n)`,
where POTATO reads it for `SENSOR_TEMP_C`; it is not in the CSV at all. The
difference is not academic — in run 209 the air was −14.5 °C and the sensors were
at +7.8 °C.

## Deploying a change

These are the sources. The copies the container actually runs live in
`shared_ph2acf_files/potato/`, which is a runtime directory and not tracked:

    cp tools/potato/* shared_ph2acf_files/potato/

No rebuild or restart is needed — the builder is started afresh per request.
`daq_lyon.py` itself is bind-mounted, so changing *that* does need
`docker compose -f docker-compose.ph2acf.yml up -d`.

## Things that are easy to get wrong

**The optical group is not a list index.** `OpticalGroup Id` is the cabling
channel minus one, and the module lists elsewhere are sorted alphabetically, so
neither position in a list nor the run log's `channel` gives it. The only
authority is the comment the generator writes above each `<OpticalGroup>` in the
source XML. Ph2_ACF strips those comments when it rewrites `Configuration.xml`
into the run directory, so the builder reads the source XML and matches it to a
run directory through the `target=<ip>` in that file's connection uri.

**The module serial is ours to supply.** GIPHT writes it into the ROOT as
`D_B(0)_NameId_OpticalGroup(n)`; our `monitoronly` runs do not, so `modules.json`
is the only place it exists on the DAQ side. Add a row when a module is
integrated, or that module is skipped with a note in the log.

**Two InfluxDBs.** HV and LV come from the DCS instance on lyoilcdaq02, which has
its own token, not the one in this host's `my.env`. The environment still comes
from the old stack on lyovis12. Both are passed in through the compose
environment from `my.env`. When LabVIEW starts posting to the live stack, drop
`LABVIEW_INFLUX_URL` and it follows the DCS one.

**The IV block** is filled from the `iv_scan` measurement, written by
`control_ps.py` since 9 December 2026. A run with no scan in its window gets no
`IV/` directory rather than an invented one.
