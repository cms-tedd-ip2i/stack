---
name: tedd-dcs-dev-stack
description: Bring up, operate, and extend the CMS Phase-2 TEDD 2S/PS cold-test DCS/DAQ stack on a laptop WITHOUT hardware (simulators + Docker), and add/repair its Grafana & Node-RED dashboards. Use whenever working in the Tracker_DCS project on the laptop stack, the docker-compose.laptop.yml, the CAEN/LabVIEW/Ph2_ACF MQTT data, InfluxDB/telegraf, or the Ph2_ACF ROOT noise plots.
---

# TEDD cold-test DCS/DAQ laptop dev stack

Runbook for running the IP2I CMS Phase-2 TEDD 2S/PS module cold-test **DCS + DAQ**
stack on a Mac laptop with **no real hardware**, driven by MQTT simulators, so
flows / dashboards / web changes can be developed locally and applied on the lab PC.

- **Project root:** `/Users/apurohit/Documents/Tracker_Lab_IP2I/Cold_Test_Result/Tracker_DCS`
- **Stack dir:** `<root>/stack`  ·  **Laptop compose:** `stack/docker-compose.laptop.yml`
- The real lab file `stack/docker-compose.yml` is left untouched; the laptop file is a
  standalone variant that swaps the hardware services (`caen_hvps`, real `ph2_acf`) for
  simulators (`caen_dummy`, `ph2_acf_dummy`) plus a `dummy_labview` injector.

## Quick start
```bash
cd <root>/stack
docker compose -f docker-compose.laptop.yml up -d --build
```
Down / wipe:  `docker compose -f docker-compose.laptop.yml down`  (add `-v` to erase data volumes).

## Services & URLs
| Service | URL / port | Notes |
|---|---|---|
| Grafana | http://localhost:3001 | login `admin` / `admin`; dashboards auto-provisioned into folder **CAEN** |
| Node-RED | http://localhost:1880 , UI http://localhost:1880/ui | operator dashboard |
| InfluxDB UI | http://localhost:8087 | org `cms-tedd`, bucket `my-bucket` |
| web_server | http://localhost:5001 | LabVIEW ingestion (5000 is taken by macOS AirPlay → mapped to 5001) |
| mosquitto | tcp://localhost:1884 (1883 in-network) | MQTT broker, anonymous |

## Data flow
`simulators → mosquitto (MQTT) → telegraf → InfluxDB (my-bucket) → Grafana`.
web_server republishes LabVIEW HTTP data to MQTT `/labview`. Telegraf config:
`stack/telegraf/telegraf.conf`. Influx auth token: `stack/my.env`
(`TRACKER_DCS_INFLUXDB_TOKEN`), pinned into influxdb via `DOCKER_INFLUXDB_INIT_ADMIN_TOKEN`.

### MQTT contracts (same schema for dummy AND real hardware)
- **CAEN HV/LV** — topic `/SY4527/status`, JSON array of `{slot, number, vreq, ireq, status}`
  (status 1=ON, 8=ALARM). telegraf measurement `SY4527`, tags slot/number.
- **Ph2_ACF monitoring** — topic `/ph2acf/monitor`, JSON array per lpGBT of
  `{board, opticalGroup, lpgbt, SensorTemp, LpGBTtemp, BPOL2V5temp, BPOL12Vtemp, VDD, VDDA, VIN, 1V25_Left, VTRxLeakageCurr}`.
  measurement `ph2acf`, tags board/opticalGroup/lpgbt. (Registers mirror `<MonitoringSettings>` in the 2S XML.)
- **LabVIEW** — topic `/labview` (published by web_server), 68 fields (per-module PT100 temps,
  humidity `*_Igro. [%]`, temps/dew points `*_[oC]`, rail voltages `PS/2S [V]`, `P [mbar]`).
  measurement `labview`.
- Ph2_ACF command/response demo: `ph2_acf/commands/#` → `ph2_acf/output/<fc7>`.

Simulators: `stack/dummy/caen_sim.py`, `stack/dummy/ph2_acf_sim.py` (built via `stack/dummy/Dockerfile`,
`paho-mqtt<2`). LabVIEW injector = `dummy_labview` service running the `webtest` image's built-in script.

## Grafana dashboards (folder CAEN, datasource uid `LouhvboVk`)
Provisioned from `stack/grafana/dashboards/*.json` (+ provider + datasource under `stack/grafana/provisioning/`):
| Title | UID / URL |
|---|---|
| CAEN SY4527 – HV/LV Channel Monitoring | `/d/caen-sy4527` |
| TEDD Cold-Test Environment (LabVIEW) | `/d/tedd-labview` |
| Ph2_ACF – Module Sensor & lpGBT Monitoring | `/d/tedd-ph2acf` |
| Ph2_ACF – Strip Noise (DQM runs) | `/d/tedd-ph2acf-noise` |

Grafana is **9.5.2**: use `custom.displayMode` (not `cellOptions`) for table cell colouring, and
**restart grafana** (`docker restart stack-grafana-1`) after adding a NEW provisioned dashboard file —
9.x won't register it on the 10s poll (known quirk). Verify with:
`curl -s -u admin:admin http://localhost:3001/api/search?type=dash-db`.

## Ph2_ACF ROOT noise plots → Grafana
DQM `Results*.root` hold per-strip noise (TH1F `StripChannelNoise_Hybrid(y)`, 2032 strips, VCth units).
Converter: **`stack/tools/root_to_influx.py`** (uproot). It encodes **strip index as a pseudo-timestamp**
(2020-01-01 + strip seconds) so a Grafana time-series draws noise-vs-strip; the distribution is a native
Histogram panel. Measurement `strip_noise`, tags run/board/opticalGroup/hybrid/chip.
```bash
cd <root>/stack/tools
python3 -m venv venv && ./venv/bin/pip install uproot numpy
TOKEN=$(grep -o '=.*' ../my.env | cut -c2-)
./venv/bin/python root_to_influx.py /path/to/Results.root <run_label> http://localhost:8087 "$TOKEN"
```
The noise dashboard uses a FIXED absolute time range **2020-01-01 00:00→00:34** (x-axis "time" == strip index).
If it looks empty, set that range and pick Run/Hybrid in the top-left dropdowns.

## Node-RED
Full lab operator flow lives in `<root>/flows_nodered_copied.json` (907 nodes: Global/HV/Channel/LV views).
Deploy it into the laptop container:
```bash
docker cp <root>/flows_nodered_copied.json stack-nodered-1:/data/flows.json
docker exec -u root stack-nodered-1 chown node-red:node-red /data/flows.json
docker restart stack-nodered-1
```
node-red image ships `node-red-dashboard`, `apexcharts`, `js-yaml` (ApexCharts is available for custom
ui_template plots — the clean way to draw ROOT noise with a real strip x-axis if wanted).

## Troubleshooting / gotchas
- **Telegraf 401 Unauthorized → no data in Influx:** the `stack_influxdb2` volume pre-existed, so the pinned
  token was ignored. Fix: `docker compose -f docker-compose.laptop.yml rm -sf influxdb && docker volume rm stack_influxdb2 && docker compose -f docker-compose.laptop.yml up -d`.
- **web_server "Created"/won't start:** host port 5000 = macOS AirPlay (`ControlCenter`) → already remapped to 5001.
- **web_server numpy crash** (`numpy.dtype size changed`): `tracker_dcs_web/pyproject.toml` pins `numpy>=1.24,<2`
  (pandas 2.0.3 is numpy-1.x ABI). Rebuild: `docker compose -f docker-compose.laptop.yml build --no-cache web_server`.
- **New Grafana dashboard not showing:** restart grafana (see above).
- Verify a datapath quickly: `docker compose -f docker-compose.laptop.yml logs <svc>` and query influx with
  the token from `my.env` against `http://localhost:8087/api/v2/query?org=cms-tedd`.

## Backups / important facts
- The `*_v1.tar` files in the project root are `docker save` **images**, NOT volume data — they do NOT
  contain the recorded measurements, Grafana dashboards, or deployed Node-RED flows.
- Current Grafana dashboards for the real lab exist only on the lab machine's grafana volume (export via
  Share→JSON or copy grafana.db). Node-RED real flows = `nodered_data_backup/flows.json` and `flows_nodered_copied.json`.

## Real-hardware TODO (not done yet)
Get real Ph2_ACF **SensorTemp** (lpGBT ADC4 + NTC `ntc_1k.csv`, already in the 2S XML `<MonitoringSettings>`)
onto MQTT `/ph2acf/monitor` using the SAME schema above — so Grafana needs no change. Recommended:
a small Python sidecar (like `control_ps.py`) that reads Ph2_ACF `DetectorMonitor` output and republishes to MQTT;
or add an Eclipse Paho MQTT C++ client inside `DetectorMonitor`.
