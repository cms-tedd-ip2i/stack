# Split stack: services on `lyoilcdaq02`, Ph2_ACF on `lyocmsmu03`

For the current single-Compose-per-host deployment, see
[Two-host Compose layout](dual_host_compose.md). The deployment steps below
describe the original split and are retained as background.

## Why

`lyoilcdaq02` is a maintained, always-on machine, so the long-lived services
belong there. Ph2_ACF does not: it needs the direct ethernet path to the
MicroTCA crate for readout throughput. Splitting along MQTT puts each half where
it belongs without changing how anything is operated.

MQTT is already the integration seam, which is what makes this cheap. The only
service that has to reach across hosts is Ph2_ACF, and it only ever exchanged
MQTT messages with the rest of the stack in the first place.

    any lab machine ---> http://lyoilcdaq02:1880/ui    (Node-RED operator UI)
                     \-> http://lyoilcdaq02:3001       (Grafana)

    lyoilcdaq02  mosquitto 1883 <--- MQTT ---> lyocmsmu03  ph2_acf
                 influxdb                     (0.27-0.55 ms apart)
                 telegraf                             |
                 grafana                              +-- MicroTCA / FC7
                 nodered                              +-- ./ph2_acf_persisted
                 web_server
                 caen_hvps ---> SY4527 @ 10.2.2.20

Addresses, resolved from mu03:

    lyocmsmu03.in2p3.fr    134.158.137.54
    lyoilcdaq02.in2p3.fr   134.158.139.120

Both sit inside `134.158.136.0/21`, so no routing work is needed and the FQDN
resolves from inside containers (verified) - no `extra_hosts` entry required.

## The three couplings, and why only one was real

**Shared file directory - not a coupling.** `shared_ph2acf_files` (XMLs, FC7
firmware `.bin`) is mounted by both `nodered` and `ph2_acf` in the single-host
file, which looks like it needs to be shared across hosts. It does not:

* `node-red/data/flows.json` references `shared_ph2acf_files` in **0 of 3198
  nodes**. The mount exists but the deployed flow never reads it.
* MQTT payloads carry **filenames only** - `payload.get("xml_file")`,
  `firmware_name`. `daq_lyon.py` resolves them locally against `/opt/data`.

So the files must exist on the machine running Ph2_ACF, and nowhere else. They
stay on mu03. No network filesystem is needed for the split to work.

**Broker reachability - already fine.** mosquitto was already bound to
`0.0.0.0`, not localhost, and the inter-host latency is sub-millisecond.

**Broker hostname - the one real change.** `daq_lyon.py` hardcoded
`mqtt_host = "mosquitto"` and port `1883`; the `MQTT_BROKER` env var in the
compose file was decorative, read by nothing.

## What changed

| File | Change |
|---|---|
| `ph2_acf/ph2_acf/daq_lyon.py` | broker host/port from env; connect retry |
| `docker-compose.services.yml` | new - everything except Ph2_ACF |
| `docker-compose.ph2acf.yml` | new - Ph2_ACF alone |
| `mosquitto/mosquitto.conf.lan` | new - inert authenticated broker config |

`docker-compose.yml` is untouched and still works as the single-host stack.

### `daq_lyon.py`

    mqtt_host = os.environ.get("MQTT_BROKER", "mosquitto")
    mqtt_port = int(os.environ.get("MQTT_PORT", "1883"))

The defaults reproduce the previous behaviour exactly, so the single-host
compose is unaffected.

A connect retry (30 attempts, 5 s apart) was added at the same time, and it is
**not optional**. Previously `depends_on: condition: service_healthy`
guaranteed the broker was up before Ph2_ACF started. Across hosts compose cannot
order them, so without the retry a reboot of `lyoilcdaq02`, a mosquitto restart
or a network blip would crash-loop the DAQ container. 30 x 5 s = 150 s, which
sits inside the 180 s healthcheck `start_period` so a slow broker does not also
mark the service unhealthy.

Verified against the real image with `MQTT_BROKER=broker.invalid`:

    Connecting to MQTT broker broker.invalid:1883 (attempt 1/30)...
    MQTT connect failed ([Errno -2] Name or service not known); retrying in 5s

### Compose project name

`docker-compose.ph2acf.yml` sets `name: ph2acf` rather than inheriting `stack`.
This keeps the container out of the `stack` project so that a stray
`docker compose up -d --remove-orphans` against the old single-host file cannot
delete it.

**Consequence:** the container is `ph2acf-ph2_acf-1`, not `stack-ph2_acf-1`.
The `docker exec` commands in `doc/ph2_acf.md` change accordingly.

## Deploying

### On `lyoilcdaq02`

1. SSH key from mu03, so the two hosts can be driven from one place:

       ssh-copy-id acqilc@lyoilcdaq02      # you type the password

2. Clone the repo **with its submodules**. `caen_hvps` and `tracker_dcs_web`
   are submodules of this repo and `config_files` is committed in it, so this
   one command brings everything:

       git clone --recurse-submodules -b CAEN_PS_Integration \
           https://github.com/cms-tedd-ip2i/stack.git stack

   On a clone you already have: `git submodule update --init --recursive`.
   Skip it and the build contexts are empty directories, and `up` fails with
   `failed to read dockerfile`. The directory must end up named `stack`,
   because the compose project name - and therefore the `stack_influxdb2` and
   `stack_grafana` volume names - is derived from it.

3. **Create `my.env` and the `.env` symlink before the first `up`.** Both are
   gitignored, so a fresh clone has neither. Without them
   `${TRACKER_DCS_INFLUXDB_TOKEN}` expands to the empty string, InfluxDB
   initialises with an **empty admin token**, and telegraf then gets 401 on
   every write. The only fix at that point is wiping the volume.

       printf 'TRACKER_DCS_INFLUXDB_TOKEN=%s\n' "$(openssl rand -base64 64 | tr -d '\n')" > my.env
       ln -s my.env .env

4. Check Compose v2 is present, then start:

       docker compose version
       docker compose -f docker-compose.services.yml --profile hw up -d

   Or omit `--profile hw` to leave CAEN HV out while it is still failing.

5. Open the firewall. 1883 should be restricted to mu03; the web UIs to the lab
   subnet:

       sudo firewall-cmd --permanent --new-zone=dcs
       sudo firewall-cmd --permanent --zone=dcs --add-source=134.158.137.54/32
       sudo firewall-cmd --permanent --zone=dcs --add-port=1883/tcp
       sudo firewall-cmd --permanent --zone=public --add-port=1880/tcp
       sudo firewall-cmd --permanent --zone=public --add-port=3001/tcp
       sudo firewall-cmd --reload

6. Deploy the Node-RED flow and Grafana dashboards. Both are in git; the flow
   also needs to be copied into the container's `/data` and node-red restarted.

### On `lyocmsmu03`

1. Stop the old full stack, keeping the DQM data (it is bind-mounted on the
   host, so this is safe):

       docker compose --profile hw down

2. Start Ph2_ACF alone:

       docker compose -f docker-compose.ph2acf.yml up -d

3. Confirm it reached the remote broker:

       docker logs ph2acf-ph2_acf-1 | grep -i mqtt
       # expect: Connecting to MQTT broker lyoilcdaq02.in2p3.fr:1883 (attempt 1/30)
       #         Connected to MQTT broker.

4. End-to-end check: trigger a short calibration from Node-RED on
   `lyoilcdaq02` and confirm a new `Run_<N>` appears under
   `ph2_acf_persisted/Results/` on mu03.

## What lives where

| Thing | Host | Why |
|---|---|---|
| mosquitto, influxdb, telegraf, grafana, nodered, web_server | lyoilcdaq02 | always on, maintained |
| caen_hvps | lyoilcdaq02 | crate answers in 0.49 ms from there |
| ph2_acf | lyocmsmu03 | direct ethernet to MicroTCA |
| `shared_ph2acf_files` (XML, firmware) | lyocmsmu03 | only Ph2_ACF reads it |
| `ph2_acf_persisted` (DQM output) | lyocmsmu03 | written during runs |

`caen_hvps` and `web_server` need no change: both take the broker as `mosquitto`
(argv and env respectively) and both stay colocated with it. All eight
`[[inputs.mqtt_consumer]]` blocks in `telegraf.conf` point at
`tcp://mosquitto:1883` and likewise stay colocated.

## Network storage

A mount visible from both machines helps, but not everything should go on it.

**Put on the mount:**

* Backups. `tools/backup_dcs.sh` already takes `DEST` as `$1`, so this is a
  one-word change.
* Archived DQM runs - synced after each run, not written to live. Writing
  `Results/` straight onto NFS during a run partly surrenders the throughput
  that is the whole reason Ph2_ACF is on mu03.
* `shared_ph2acf_files`. This becomes genuinely useful once shared, since XMLs
  and firmware could then be edited from either host. It is the one case where
  the mount adds capability rather than just storage.

**Keep on local disk:**

* **InfluxDB** (`influxdb2` volume) - bolt + TSM over NFS risks corruption and
  file-locking failures.
* **`grafana.db`** - sqlite, same reason.
* **`RunNumbers.dat`** - a single-file bind mount; NFS inode semantics will
  silently lose writes to it.

Sizing, from the measured rates: InfluxDB ~630 MB/day (~230 GB/year, 99.8% of it
`SY4527` at ~82 M points/day) and DQM ~315 MB per active day, mean 37 MB/run.
1 TB is comfortable; 2 TB if InfluxDB retention stays `infinite`. Dropping CAEN
sampling from 1 Hz to 0.1 Hz cuts the InfluxDB figure roughly tenfold.

## Security

`mosquitto.conf` has `allow_anonymous true`. On one host that cost nothing. With
the broker on the lab network it means anyone who can reach port 1883 can ramp
HV and start DAQ runs with no credential.

The firewalld source restriction in step 5 is the cheap fix and needs no client
changes - do that as part of this deployment.

Real authentication is a separate change, because it touches five clients and
two of them need code written: `telegraf` (8 consumer blocks), `nodered` (broker
config node), `web_server` (needs user/pass env vars), `caen_hvps`
(`control_ps.py` takes the broker as argv only) and `ph2_acf` (`daq_lyon.py`).
`mosquitto/mosquitto.conf.lan` holds the broker side of it, inert, with the
enable procedure in its header.

## Operating it

No `ssh -Y` needed. Once ports 1880 and 3001 are open, any lab machine opens
`http://lyoilcdaq02:1880/ui` and `http://lyoilcdaq02:3001` in its own browser -
faster than X11-forwarded Firefox, and it works from a laptop. Keep `ssh -Y` as
the fallback if the network blocks those ports.

## Rolling back

`docker-compose.yml` is unchanged, so reverting is:

    # on mu03
    docker compose -f docker-compose.ph2acf.yml down
    docker compose --profile hw up -d

The `daq_lyon.py` change needs no revert - its defaults are the old behaviour.

## Open items

* `caen_hvps` fails with `CAENHV_DeinitSystem failed: Connection failed
  (TIMEERR)` against `10.2.2.20`, which pings fine from both hosts - so the
  fault is at the CAEN protocol level, not routing. Settle it before relying on
  HV control from `lyoilcdaq02`.
* The 7.1 GB of historical DQM on `lyovis12` has never been migrated (mu03 has
  ~57 MB). Decide whether it moves before `lyovis12` is retired.
* `mosquitto/config/` on mu03 is owned by uid 1883 mode 775, so the `daqtedd`
  account cannot write there. Harmless, but it is why the `.lan` config sits one
  directory up.
