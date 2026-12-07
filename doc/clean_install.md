# Clean install of the DCS stack on `lyoilcdaq02`

Everything comes from GitHub or a container registry. The only things copied
from another machine are **measurement data and operational state** — listed
explicitly in section 5. Secrets are set once, in section 3.

## 1. Directory layout

`stack/docker-compose.services.yml` builds two services from **sibling**
directories, so the layout is load-bearing:

    ~/Tracker_DCS/
    ├── stack/                  this repo: compose files, configs, docs
    ├── caen_hvps/              separate repo; compose builds ../caen_hvps
    ├── tracker_dcs_web/        separate repo; compose builds ../tracker_dcs_web
    └── config_files/           mounted into node-red as ../config_files

The parent directory can be called anything. The four child names cannot — they
appear as literal relative paths in the compose file. If a GitHub repo is named
differently, force the directory name on clone:

    git clone <url> caen_hvps

`stack/` itself must be named `stack`: the compose project name derives from it,
and therefore so do the `stack_influxdb2` and `stack_grafana` volume names.

The three repos, with the branches that actually carry what is needed:

    git clone -b CAEN_PS_Integration https://github.com/cms-tedd-ip2i/stack.git stack
    git clone -b dev --recurse-submodules https://github.com/ArnabPurohit/caen_hvps.git caen_hvps
    git clone https://github.com/cms-tedd-ip2i/tracker_dcs_web.git tracker_dcs_web

**Mind the branches.** `main` is the default branch of all three and is the
wrong one for two of them: `stack`'s split-stack files are on
`CAEN_PS_Integration`, and `caen_hvps`'s tracked CAEN library is on `dev`.
Cloning either default gives a tree that cannot build. `--recurse-submodules`
matters because `caen_hvps` carries `py-caen-libs` as a submodule.

`config_files` is not a repo anywhere — see section 5.

## 2. Pre-flight checks

Run these before cloning anything — each one has bitten this project before:

    docker compose version                 # must be Compose v2
    id -u                                  # see "Host uid" below - must be 1000
    getenforce                             # see note below
    df -h ~ /var                           # InfluxDB grows ~630 MB/day
    for p in 1883 1880 3001 5000 8087; do ss -ltn "sport = :$p"; done

**Host uid.** The `nodered` service bind-mounts `./node-red/data` into a
container that runs as **uid 1000**, so the stack silently assumes the host
account is uid 1000 too. That is true of `daqtedd` on mu03 and false of
`acqilc` on lyoilcdaq02 (uid 2283), where Node-RED crash-looped on
`EACCES: permission denied, mkdir '/data/node_modules'`. `chown` needs root; an
ACL does not, and the directory's owner can set one:

    setfacl -R    -m u:1000:rwX node-red/data shared_ph2acf_files ../config_files
    setfacl -R -d -m u:1000:rwX node-red/data shared_ph2acf_files ../config_files

The `-d` pass sets the default ACL so files Node-RED creates later inherit it.
Check with `getfacl -p node-red/data`. Do this **before** the first `up`, or
Node-RED will restart-loop with an exit code of 0, which `docker compose ps`
reports as `Restarting (0)` rather than as an error.

**SELinux.** Verified on both hosts, and the answer is reassuring: `getenforce`
returns `Enforcing`, but Docker's SELinux labelling is **not** enabled on either
(`docker info --format '{{json .SecurityOptions}}'` lists only seccomp and
cgroupns, and there is no `/etc/docker/daemon.json`). That is why the bind mounts
work with ordinary `user_home_t` contexts and why the compose files need no
`:z`/`:Z`. Re-check it on any new host rather than assuming, because this project
has already lost a day to SELinux silently blocking a bind-mounted file on
`lyocms36` (`/localhome` got `default_t` instead of `ssh_home_t`, and sshd could
not read a correctly installed key). A bind mount that is present but unreadable
inside the container looks exactly like an empty directory.

## 3. Secrets — set once, never again

Nothing here is copied from another machine.

**3.1 GitHub access.** Nothing at all if the repos are public — clone over
HTTPS. If private, a read-only deploy key per repo, which is the pattern already
in use on mu03. One key per repo, selected with `core.sshCommand`, because the
service account is shared.

**3.2 InfluxDB token.** Generated on the box, before the first `up`:

    cd stack
    printf 'TRACKER_DCS_INFLUXDB_TOKEN=%s\n' "$(openssl rand -base64 64 | tr -d '\n')" > my.env
    ln -s my.env .env

Both are gitignored, so a fresh clone has neither. **If you skip this,
`${TRACKER_DCS_INFLUXDB_TOKEN}` expands to the empty string, InfluxDB
initialises with an empty admin token, telegraf then gets 401 on every write,
and the only fix is destroying the volume and starting over.**

`.env` is what Compose reads for interpolation; `my.env` is what telegraf and
grafana read via `env_file`. The symlink makes one file serve both.

**3.3 SY4527 crate credentials.** `caen_hvps/py-caen-libs/config.json` holds the
crate username and password and is gitignored. You create it and type the
credentials. Keep `"arg": "10.2.2.20"` — that is the current crate address.

**3.4 Grafana admin password.** Currently `GF_SECURITY_ADMIN_PASSWORD=daqtedd`,
hardcoded in the compose file and therefore committed. While you are setting
secrets anyway, move it to `my.env` and reference it as
`${TRACKER_DCS_GRAFANA_PASSWORD}`. This is a small compose edit, not part of the
split itself.

**3.5 Your own SSH key** for access from lab machines.

**3.6 MQTT authentication — deliberately not now.** `mosquitto/mosquitto.conf.lan`
holds the broker side, inert. Enabling it breaks five clients and two need code
written. Use the firewalld restriction in section 4 instead; it costs nothing on
the client side.

## 4. Bring-up

`--profile hw` builds `caen_hvps` from the clone, CAEN library included, with
nothing to copy in first. Clone the three repos on the branches in section 1 and
bring up. Starting the core services and adding `hw` afterwards is perfectly
fine.

    docker compose -f docker-compose.services.yml --profile hw up -d

Omit `--profile hw` to leave CAEN HV out while the `TIMEERR` fault is
unresolved. Core services carry no profile and start either way.

Firewall — 1883 restricted to mu03 only, web UIs open to the lab:

    sudo firewall-cmd --permanent --new-zone=dcs
    sudo firewall-cmd --permanent --zone=dcs --add-source=134.158.137.54/32
    sudo firewall-cmd --permanent --zone=dcs --add-port=1883/tcp
    sudo firewall-cmd --permanent --zone=public --add-port=1880/tcp
    sudo firewall-cmd --permanent --zone=public --add-port=3001/tcp
    sudo firewall-cmd --reload

This is hardening, not a prerequisite. `firewalld` is active on lyoilcdaq02 with
`eth0` in the `public` zone, and port 1883 is already reachable from mu03 as
shipped — verified by publishing to it from a container on mu03 and reading the
points back out of InfluxDB here. So the seam works before you touch firewalld;
the zone above narrows who else can reach the broker while it is anonymous.

**What a bring-up of the monitoring chain alone looks like**, which is worth
doing first on a host with little disk, since it needs ~4.5 GB of images against
the ~10 GB the full set wants:

    docker compose -f docker-compose.services.yml up -d mosquitto influxdb telegraf grafana nodered

All five reach `healthy`; Grafana provisions its InfluxDB datasource at
`http://influxdb:8086` and Node-RED loads all 3198 nodes of the flow and
connects to the broker. `web_server` and `caen_hvps` are the two that still need
their sibling repos cloned and, for `caen_hvps`, the CAEN library.

## 5. The only things copied from another machine

| What | From | How |
|---|---|---|
| InfluxDB measurements | lyovis12 / mu03 | `influx restore --bucket my-bucket` |
| `grafana.db` | mu03 | file copy into the `grafana` volume |
| `config_files/` | mu03 | see below — commit it instead |

**The CAEN HV Wrapper library is no longer copied — and never needed to be.**
An earlier version of this page said CAEN does not licence it for
redistribution. That was wrong. `CAEN_License_Agreement.txt` inside
`CAENHVWrapper-6.3.tgz` grants a licence to use it "for any purpose, including
commercial applications and redistribute it freely", provided its origin is not
misrepresented, the software, its licence and its installer are not altered, the
notice is not removed, and it is not resold. Shipping the vendor tarball
unmodified satisfies every one of those, and the notice travels inside the
archive.

It is also not a new decision: the tarball has been tracked at
`caen_hvps/caen_hvps/caenlib/CAENHVWrapper-6.3.tgz` since 2023. The actual
defect was that `caen_hvps/Dockerfile` copied the *other* `./caenlib`, a
gitignored top-level duplicate, so a clean clone could not build the image and
somebody had to copy the library in by hand. Fixed in `caen_hvps` `ecb0ff3`,
which builds from the tracked copy; a clone is now sufficient.

**Restore the bucket, not the instance.** A full `influx restore` rewrites the
KV store including the old tokens, which would replace the token you generated
in 3.2 — after which telegraf 401s using the token still in `my.env`. Restoring
only the bucket avoids this. *Untested:* try it against a throwaway instance
before trusting it with the real data.

**The Node-RED flow is no longer copied.** `node-red/data/flows.json` is tracked
on `CAEN_PS_Integration` (added by `cabf493`, 3198 nodes, 1.95 MB), so it arrives
with the clone. It is absent from `main`, which is where the belief that it was
untracked came from.

**`config_files/` is the last thing that cannot come from GitHub.** Seven files —
`dcs.yaml`, `dcs_sector2.yaml`, `dcs_sector5.yaml`, `dcs_test.yaml`,
`group_1.json`, `group_2.json`, `CAEN_image.jpg` — mounted into Node-RED at
`/usr/src/node-red/files`. It is not a git repo on mu03 and is not under version
control anywhere, so it has to be copied, which makes it the one standing
exception to the from-GitHub-only rule. It is ~2.8 MB of hand-edited operator
configuration with no secrets in it; committing it to the `stack` repo would
close the gap for good. Worth deciding deliberately rather than copying it
again at each install.

Grafana dashboards need no copying: `grafana/dashboards/*.json` and
`grafana/provisioning/` are both in the repo. Note the known defect — four of
the eight JSONs share `uid: LouhvboVk`, which blocks the whole provider from
writing. That fault will arrive on the new host along with the files.

DQM results are not copied: Ph2_ACF stays on mu03 and writes them there.

## 6. Making it survive a reboot

    sudo systemctl enable --now docker

Every service already has `restart: always`, but that does nothing across a
reboot unless the daemon itself starts at boot. This is the step that decides
whether the stack comes back on its own.

Then the backup, once:

    crontab -e
    30 2 * * * cd $HOME/Tracker_DCS/stack && ./tools/backup_dcs.sh >> $HOME/dcs-backups/cron.log 2>&1

**Keep secrets on local disk, not the network mount.** If `my.env` lives on the
mount and the mount is not ready when Docker starts, the stack comes up at boot
with an empty token — the 3.2 failure, but at 3 a.m. and unattended.

## 7. Open items

All five of the original items are resolved:

1. ~~What is in `config_files`, and is it a git repo?~~ **Not a repo**, not under
   version control anywhere; seven files, listed in section 5.
2. ~~How does `caen_hvps` obtain the CAEN HV Wrapper library?~~ Copied, as an
   approved exception — section 5.
3. ~~Is `CAEN_PS_Integration` pushed?~~ **Yes.** The split-stack files are on
   GitHub and this procedure clones them.
4. ~~Exact `.gitignore` contents.~~ Confirmed: `*.env` covers `my.env` and the
   `.env` symlink, and nothing else the install needs is excluded.
5. ~~Is `node-red/data/flows.json` tracked?~~ **Yes**, on this branch — section 5.

What remains is not verification but decisions and capacity:

* **Disk.** lyoilcdaq02 has ~31 GB in total with the volume group fully
  allocated, `/` at 95% and 11 GB on `/var`. The monitoring chain fits; the full
  set plus a restored bucket does not, and lyovis12's archive is far beyond it.
  This needs a disk added, or the data on a network mount.
* **Grafana duplicate UIDs.** Four of the eight dashboard JSONs share
  `uid: LouhvboVk`, so the provider logs `has no database write permissions
  because of duplicates` and only five of the eight dashboards register. This
  reproduces on every host because the files carry the fault. Needs a decision
  on which file keeps the UID.
* **`caen_hvps` `TIMEERR`** against the SY4527 at 10.2.2.20, which answers ping
  in ~0.5 ms from lyoilcdaq02. Unresolved on both hosts, so it is not a
  consequence of the move.
* **`config_files`** — commit it or keep copying it (section 5).
