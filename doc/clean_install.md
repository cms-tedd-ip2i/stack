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

> **Unverified:** whether `config_files` is its own repo or a loose directory on
> the lab machines. If it is not on GitHub it has to be put there before this
> procedure can be followed as written. Check item 1 in section 7.

## 2. Pre-flight checks

Run these before cloning anything — each one has bitten this project before:

    docker compose version                 # must be Compose v2
    getenforce                             # see note below
    df -h ~                                # InfluxDB grows ~630 MB/day
    for p in 1883 1880 3001 5000 8087; do ss -ltn "sport = :$p"; done

**SELinux.** If `getenforce` returns `Enforcing`, check that bind mounts work
before assuming they do. The current compose files carry no `:z`/`:Z` labels and
work on mu03, but this project has already lost a day to SELinux silently
blocking a bind-mounted file on `lyocms36` (`/localhome` got `default_t` instead
of `ssh_home_t`, and sshd could not read a correctly installed key). A bind
mount that is present but unreadable inside the container looks exactly like an
empty directory.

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

`--profile hw` builds `caen_hvps`, and that build needs the CAEN HV Wrapper
library already in place (section 5). So the order is: clone all four
directories → copy the CAEN library in → *then* bring up with `hw`. Starting
the core services first and adding `hw` afterwards is perfectly fine.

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

## 5. The only things copied from another machine

| What | From | How |
|---|---|---|
| InfluxDB measurements | lyovis12 / mu03 | `influx restore --bucket my-bucket` |
| `grafana.db` | mu03 | file copy into the `grafana` volume |
| `node-red/data/flows.json` | mu03 | see below — commit it instead |
| CAEN HV Wrapper library | mu03 | approved exception, see below |

**The CAEN HV Wrapper library is an approved exception.** CAEN does not licence
it for redistribution, so it cannot go in a public GitHub repo and must be
copied. This is a deliberate decision, not a gap in the procedure. Record where
the copy came from and which version it is, because nothing else in this install
will tell you later.

**Restore the bucket, not the instance.** A full `influx restore` rewrites the
KV store including the old tokens, which would replace the token you generated
in 3.2 — after which telegraf 401s using the token still in `my.env`. Restoring
only the bucket avoids this. *Untested:* try it against a throwaway instance
before trusting it with the real data.

**The Node-RED flow should stop being a copied artifact.** It is 3198 nodes, it
is not in git, and nobody is rebuilding it by hand — so today it exists only as
a file copied between machines. Committing it to the `stack` repo removes it
from this table permanently and makes it satisfy the from-GitHub-only rule
rather than being an exception to it.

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

## 7. Open items to verify on mu03

1. **What is actually in `config_files`, and is it a git repo?** It is mounted
   into Node-RED at `/usr/src/node-red/files` and holds 10 entries; the names
   have not been inspected. Section 1 assumes it is on GitHub. If it turns out
   to be generated or machine-specific, it may belong in the section 5 table
   instead.
2. ~~How does `caen_hvps` obtain the CAEN HV Wrapper library?~~ **Resolved:**
   it is copied, as an approved exception — see section 5.
3. **Is `CAEN_PS_Integration` pushed?** The split-stack files are uncommitted on
   mu03 as of this writing, so they are not yet obtainable from GitHub at all.
4. **Exact `.gitignore` contents**, to confirm the secret list in section 3 is
   complete and that nothing else needed is excluded.
5. **Is `node-red/data/flows.json` tracked?** Section 5 assumes not.

Item 3 blocks the whole procedure. Item 1 affects Node-RED only.
