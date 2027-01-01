# Two-host Compose layout

Use the Compose file that belongs to each machine. Both files live in the `stack` repository.

| Host | Compose file | Long-running services |
|---|---|---|
| `lyoilcdaq02` | `docker-compose.services.yml` | Mosquitto, InfluxDB, Telegraf, Grafana, Node-RED, web server, CAEN controller (`hw` profile) |
| DAQ host (`lyocmsmu03` now, another AlmaLinux 9 PC later) | `docker-compose.daq.yml` | Ph2_ACF, MongoDB, run log recorder/API/restore, CablingMap listener, CMS database service |

Start or update the services host:

```sh
docker compose -f docker-compose.services.yml --profile hw up -d
docker compose -f docker-compose.services.yml --profile hw ps
```

Start or update the DAQ host:

```sh
docker compose -f docker-compose.daq.yml up -d
docker compose -f docker-compose.daq.yml ps
```

The DAQ file retains the historical project name `runlog` and explicitly uses
`runlog_mongo_data` and `runlog_mongo_config`. These are the existing live
MongoDB volumes. Do not run `down -v`: that removes recorded runs. The older
`docker-compose.ph2acf.yml`, `docker-compose.runlog.yml`,
`docker-compose.cablingmap.yml`, and `docker-compose.cmsdb.yml` files are kept
for reference and one-time tools; do not start their listeners alongside the
combined DAQ file. The generator and backfill remain available on demand:

```sh
docker compose -f docker-compose.daq.yml run --rm cablingmap --help
docker compose -f docker-compose.daq.yml run --rm backfill --dry-run
```

The DAQ PC needs direct FC7 network access and a reachable MQTT broker on the
services PC. In its `.env`/`my.env`, set `MQTT_BROKER`, `MQTT_BROKER_IP`,
`CABLINGMAP_SRC`, and `RESULTS_HOST_PREFIX` for its own paths and hostnames;
provide the InfluxDB tokens used by the POTATO builder. Preserve
`ph2_acf_persisted` (including `RunNumbers.dat`) and
`shared_ph2acf_files` when moving to another PC. Firmware and published XMLs
must be on the DAQ PC because the controller reads them from `/opt/data`.

Before switching a running DAQ PC to the combined file, wait for calibrations
to finish, stop and remove only the old `ph2acf`, `cablingmap`, and `cmsdb`
containers, then run `docker compose -f docker-compose.daq.yml up -d --no-recreate`. Leave the `runlog` MongoDB project and its volumes in place.
This migration was performed on `lyocmsmu03` on 2026-12-17; all seven services
were healthy afterward. The installed firmware
`ps_8m_10g_cic2_l12octa_l8quad.bin` was verified inside Ph2_ACF at
`/opt/data/ps_8m_10g_cic2_l12octa_l8quad.bin`.
