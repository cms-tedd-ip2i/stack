# Tedd DCS stack

Stack configuration: 

* [docker-compose.yml](docker-compose.yml) : production stack with the core services: 
  * mosquitto : mqtt broker
  * web_server : for labview data ingestion
  * influxdb : time-series database
  * telegraf : ingests data from the mqtt broker into the database
  * dashboard : Grafana monitoring dashboard
  * low_voltage : Control of the Rhode and Schwartz low-voltage power supply
  * dummy modules for testing: 
    * a dummy high-voltage power supply, 
    * a dummy low-voltage power supply, 
    * a dummy environmental sensor. 

## Getting the stack

`caen_hvps` and `tracker_dcs_web` are **submodules** of this repo and
`config_files` is committed in it, so one clone brings everything:

```
git clone --recurse-submodules -b CAEN_PS_Integration https://github.com/cms-tedd-ip2i/stack.git stack
```

On a clone you already have: `git submodule update --init --recursive`. Without
it the `caen_hvps/` and `tracker_dcs_web/` build contexts are empty and `up`
fails with `failed to read dockerfile`. See
[doc/clean_install.md](doc/clean_install.md) for a full install from scratch.

## Prerequisites

* Install [docker](https://docs.docker.com/get-docker/)

## Initial setup 

Start the InfluxDB service: 

```
docker compose up -d influxdb
```

Check that influxdb is running with: 

```
docker compose ps 
```

If the influxdb container keeps restarting, something is going wrong. 
Check the logs: 

```
docker compose logs -f influxdb
```

If you see: 

```
stack-influxdb-1  | Error: config name "default" already exists
```

Then remove the default section from `influxdb/config/influx-configs`: 

```
[default]
  url = "http://localhost:8086"
  token = "LQTfSPzx9pwBMWmOzdhPWiM_vQb7aaO-Qy5uKhEpICs0SuXL4ie40Rv-S2DzkErBevBRk64wsEZ0S_uheZpjxQ=="
  org = "cms-tedd"
  active = true
```

And try again from the beginning of this section

Extract the generated token to later connect to influxdb from telegraf
and from grafana: 

```
docker exec stack-influxdb-1 influx auth list --user dbuser 
```

Create a file named `my.env` with this content (make sure to use your own token): 

```  
TRACKER_DCS_INFLUXDB_TOKEN=<influxdb_token>
```

**WARNING: do not commit this file to git, for security reasons.**

## Restoring InfluxDB Data (e.g., after OS upgrade)

If you have a backup folder, you can restore it with: 

```bash
docker exec -it stack-influxdb-1 influx restore /var/lib/influxdb2/backup \
  --token <your_token>
```

## Start the stack together with the dummy services 

```
docker compose up -d 
```

To check the running services:

```
docker compose ps 
```

```
NAME                  COMMAND                  SERVICE             STATUS              PORTS
stack-grafana-1       "/run.sh"                grafana             running             0.0.0.0:3001->3000/tcp
stack-hv-1            "python dummy/hv.py …"   hv                  running             
stack-influxdb-1      "/entrypoint.sh infl…"   influxdb            running             0.0.0.0:8087->8086/tcp
stack-low_voltage-1   "python3 hmp.py lw_v…"   low_voltage         exited (1)          
stack-lv-1            "python dummy/hv.py …"   lv                  running             
stack-mosquitto-1     "/docker-entrypoint.…"   mosquitto           running             0.0.0.0:1884->1883/tcp
stack-sensor_1-1      "python dummy/sensor…"   sensor_1            running             
stack-telegraf-1      "/entrypoint.sh tele…"   telegraf            running             8125/udp
stack-web_server-1    "uvicorn tracker_dcs…"   web_server          running             0.0.0.0:8001->8000/tcp
```

In the case above, I'm running the stack on my mac, which has no access to 
the low voltage power supply. As a consequence, the low voltage container 
exits with an error. This is perfectly fine. 

On the DAQ PC however, the container must be running.

## Using the services

* [SSH tunnel](doc/tunnel.md): Establish an SSH tunnel to access services from outside the lab
* [Mosquitto](doc/mosquitto.md): The stack message broker
* [Grafana](doc/grafana.md): The dashboard system
* [Nodered](doc/nodered.md): To be written...
* [Ph2_ACF](doc/ph2_acf.md): Building, versioning and upgrading the Ph2_ACF image
* [Split stack](doc/split_stack.md): Running the services on `lyoilcdaq02` and Ph2_ACF on `lyocmsmu03`

## Development and Testing

### Ph2_ACF Configuration
The XML configuration files for Ph2_ACF are stored in `./ph2_acf/settings`. These are mapped to `/opt/Ph2_ACF/settings` in the container.

DQM output (`Results`, `MonitorResults`, `logs`, `RunNumbers.dat`) is bind-mounted
from `./ph2_acf_persisted` so it survives image rebuilds. **Do not remove those
mounts** - without them the output exists only inside the container and is lost
whenever the container is recreated.

Two build rules that are easy to undo by accident:

1. **Leave `ENV PH2_ACF_VERSION` where it is in `ph2_acf/Dockerfile`** - low in
   the file, directly above the `git clone`. Moving it up to the other `ENV`
   lines at the top invalidates the cached protobuf / ROOT / uhal layers, turning
   a version bump into a full ~20 minute rebuild for no benefit. Keeping it just
   above the clone also guarantees a fresh clone containing the pinned commit.
   Pin a commit SHA, not a branch or tag name.
2. **Tag each image with its version** (`ph2-acf-env:v6-41`), never a single
   floating tag, so that rolling back is a one-line change instead of a rebuild.

See [doc/ph2_acf.md](doc/ph2_acf.md) for the full upgrade procedure and for why
`ph2acf_container_edits.patch` is no longer applied.

### Running Unit Tests
We use `pytest` for testing the stack's auxiliary scripts.
```bash
pip install --user pytest
python3 -m pytest test_reproducibility.py test_grafana_export.py
```
