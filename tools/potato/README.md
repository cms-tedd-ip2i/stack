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
