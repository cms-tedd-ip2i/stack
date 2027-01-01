# Ph2_ACF image: building, versioning and upgrading

The `ph2_acf` service runs Ph2_ACF inside a container built from
`stack/ph2_acf/Dockerfile`. This page covers how it is versioned, the two
non-obvious rules that keep builds fast and rollbacks possible, and the upgrade
procedure.

## Where the outputs go

DQM output is bind-mounted onto the host, so it survives image rebuilds and
container recreation:

    ./ph2_acf_persisted/Results         -> /opt/Ph2_ACF/Results
    ./ph2_acf_persisted/MonitorResults  -> /opt/Ph2_ACF/MonitorResults
    ./ph2_acf_persisted/logs            -> /opt/Ph2_ACF/logs
    ./ph2_acf_persisted/RunNumbers.dat  -> /opt/Ph2_ACF/RunNumbers.dat

These four are the complete output set. **Without them, everything Ph2_ACF
produces lives only in the container's writable layer and is destroyed by any
`docker compose up` that recreates the container.** Do not remove them.

`./ph2_acf/settings` is also bind-mounted, so the runtime settings are the
host's copy — whatever is baked into the image at `settings/` is shadowed and
never read.

Two consequences worth knowing:

- Files the container creates on the host are owned by **`root:root`**, because
  the container runs as root. Reading and copying is fine; deleting or editing
  them needs `sudo`.
- `RunNumbers.dat` is a **single-file** bind mount. Never delete or recreate it
  on the host while the container is running — the container keeps the old
  inode and your writes will appear to vanish. Stop the container first.

`ulimits: core: 0` is set deliberately. Without it, Ph2_ACF crash dumps
accumulate in the writable layer; 56 of them totalling 5.9 GB had built up on
`lyovis12` before it was added.

## Rule 1 — where `ENV PH2_ACF_VERSION` goes, and why

**Keep `ENV PH2_ACF_VERSION` where it is: low in the file, immediately above
the `git clone`. Do not move it up to the other `ENV` lines at the top.**

A Docker layer's cache is invalidated by any change to the instruction *or to
anything before it*. The expensive layers in this Dockerfile are all near the
top:

- Protocol Buffers built from source, including `make check`
- uhal / controlhub
- ROOT and its satellite packages
- gcc-toolset-12, pybind11, git-lfs

Together they are the bulk of a ~20 minute build. If `ENV PH2_ACF_VERSION` sits
above them, **bumping the version rebuilds all of it** even though none of it
depends on the Ph2_ACF version. With the `ENV` placed just above the clone,
those layers stay cached and only the clone, checkout and compile re-run.

It is placed *above* the `git clone` rather than below it on purpose: that way a
version bump also invalidates the clone, guaranteeing a fresh fetch that
contains the newly pinned commit. Putting it after the clone would let Docker
reuse a stale clone that may predate the commit, and `git checkout` would fail
confusingly.

**Pin a commit SHA, not a branch or tag name.** A tag can be moved and a branch
moves constantly, so neither is reproducible. Record the tag in a comment if
useful.

## Rule 2 — tag images with the version, never rely on `:latest`

Build each version under its own tag:

    docker build -t ph2-acf-env:v6-41 ./ph2_acf

and point the `image:` key in `docker-compose.yml` at that tag. The previous
image stays on disk, so rollback is editing one line and re-running
`docker compose up -d --no-deps ph2_acf`. With a single floating tag,
rollback means another full rebuild from a Dockerfile you have already changed.

Use `docker build` rather than `docker compose build` when you want to produce
a new image **without** touching the compose file — that way the running
container cannot be affected by an unrelated `up -d` before you are ready to
switch.

## The local patch: `ph2acf_container_edits.patch`

Historically the build applied this 499-line patch, which touched eight
`settings/` files plus `tools/MonitorOnly.cc`.

**As of v6-41 it is deliberately NOT applied,** and the `COPY` / `RUN git apply`
lines have been removed. The file is kept in git in case it is needed again.
Reasons:

- `tools/MonitorOnly.cc` was refactored upstream (669 -> 261 lines).
  `loadMQTTSettings()` no longer exists; the MQTT logic moved into
  `MonitorUtils/OTMonitor.cc` (commit `1cf5fe18`, *"update MonitorOnly, relying
  on OTMonitor"*). The hunk has no target, so `git apply` fails outright.
- What that hunk achieved — MQTT broker default `cmslabserver` -> `mosquitto`,
  plus explicit `findValueInSettings<std::string>` template arguments — is now
  redundant. v6-41 reads the same XML setting names (`MQTTBrokerHost`,
  `MQTTTopic`, `MQTTEnabled`) via `Parser/FileParser.cc` into
  `DetectorMonitorConfig`, and the host settings already specify
  `MQTTBrokerHost = mosquitto`. Host settings survive upgrades; a source default
  does not need to.
- The eight `settings/` hunks are shadowed at runtime by the
  `./ph2_acf/settings` bind mount, so patching them in the image changes
  nothing the DAQ reads. The three that conflicted on v6-41 were `CMSIT_RD53*`
  files — inner-tracker RD53 pixel-chip configuration, not used by this 2S/PS
  outer-tracker setup.

If a future version genuinely needs local source changes, prefer putting them
in host-side settings where possible, and re-base only the hunks that still
have a target.

Note `MQTTEnabled` is `0` in the host settings, so Ph2_ACF's own MQTT publishing
is off. Monitoring currently flows through `ph2_acf/ph2_acf/daq_lyon.py` using
`paho-mqtt`, independently of `OTMonitor`. v6-41's `OTMonitor` publishes by
shelling out to `mosquitto_pub`/`mosquitto_sub`; the Dockerfile already
installs the `mosquitto` package, so no extra dependency is needed if it is
ever switched on.

## Upgrade procedure

> **Container name depends on which compose file is in use.** The single-host
> `docker-compose.yml` gives `stack-ph2_acf-1`; the split-stack
> `docker-compose.ph2acf.yml` sets `name: ph2acf` and so gives
> `ph2acf-ph2_acf-1` (see [split_stack.md](split_stack.md)). The commands below
> use the single-host name — substitute as needed, or set
> `C=$(docker compose -f <file> ps -q ph2_acf)` and use `$C`.
>
> In the split stack, `docker compose up -d --no-deps ph2_acf` in step 6 becomes
> `docker compose -f docker-compose.ph2acf.yml up -d` (there are no deps to
> skip, since the broker is on another host).

1. Back up and record the current state:

       ./tools/backup_dcs.sh
       ls ph2_acf_persisted/Results | wc -l
       md5sum ph2_acf_persisted/RunNumbers.dat
       docker exec stack-ph2_acf-1 sh -c 'cd /opt/Ph2_ACF && git log -1 --format=%h'

2. Find the target version. The repo is readable anonymously:

       git ls-remote --tags https://gitlab.cern.ch/cms_tk_ph2/Ph2_ACF.git \
         | sed 's|.*refs/tags/||' | grep -v '\^{}' | sort -V | tail

   Prefer the newest `v6-NN` tag over the `Dev` branch tip: a tag is a fixed
   point, `Dev` moves daily. Resolve it to a SHA and pin that.

3. Set `ENV PH2_ACF_VERSION=<sha>` in `ph2_acf/Dockerfile`, leaving it in place
   (see Rule 1).

4. Build under a new tag, which does not disturb the running container:

       docker build -t ph2-acf-env:<version> ./ph2_acf

5. Verify the image before switching to it:

       docker run --rm --entrypoint sh ph2-acf-env:<version> -c \
         'cd /opt/Ph2_ACF && git log -1 --format=%h && git status --porcelain | wc -l'
       docker run --rm --entrypoint sh ph2-acf-env:<version> -c \
         'ls /opt/Ph2_ACF/bin | wc -l'    # expect ~35 binaries

6. Point `image:` at the new tag and switch:

       docker compose up -d --no-deps ph2_acf

7. Confirm nothing was lost and the service is healthy:

       ls ph2_acf_persisted/Results | wc -l          # same as step 1
       md5sum ph2_acf_persisted/RunNumbers.dat       # same as step 1
       docker exec stack-ph2_acf-1 pgrep -af daq_lyon.py
       docker logs --tail 20 stack-ph2_acf-1          # expect MQTT connected

   Then run one short test and check a new `Run_<N>` appears under
   `ph2_acf_persisted/Results/` on the host.

8. **Diff upstream's `settings/` against the host copy.** The host settings are
   yours and are never upgraded automatically. A renamed or retyped XML field is
   the most likely cause of a subtle post-upgrade failure, and it will not
   announce itself.

9. Rollback: point `image:` back at the previous tag and repeat step 6. The data
   is host-side, so rollback costs nothing.

## Version history

| Tag | Ph2_ACF commit | Date | Notes |
|---|---|---|---|
| `ph2-acf-env:local` | `48e9abf7c` | 2026-04-10 | patch applied |
| `ph2-acf-env:v6-41` | `16ce822e9` | 2026-11-17 | `v6-41`; patch dropped, 298 commits newer |
