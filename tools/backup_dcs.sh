#!/bin/bash
# ===========================================================================
# Tracker_DCS stack backup   (works on lyocmsmu03 AND lyovis12)
# ===========================================================================
# Backs up the state that is NOT in git:
#
#   influx/    InfluxDB 2.x backup  (online, via `influx backup` in-container)
#   grafana/   grafana.db           (users, alert rules, hand-made dashboards)
#   nodered/   flows + settings     (the deployed operator flow)
#   secrets/   my.env, config.json  (mode 600 - see SECURITY below)
#   dqm/       ph2_acf_persisted    (hardlinked snapshots, cheap after the 1st)
#
# NOT backed up, deliberately: compose files, telegraf.conf, provisioned
# dashboards and all source. Those live in git and are pushed to GitHub.
#
# Needs no root and installs nothing: only docker, tar, rsync, gzip.
#
# SECURITY: secrets/ contains the InfluxDB admin token and the SY4527 crate
# password in CLEARTEXT. The backup root is mode 700 and the secrets tarballs
# mode 600. Never copy this tree anywhere world-readable or into a git repo.
#
# Usage:  backup_dcs.sh [DEST]          DEST defaults to $HOME/dcs-backups
# Env:    STACK_DIR    override stack location
#         INFLUX_TOKEN use this token instead of discovering one
#         KEEP_DAYS    prune archives older than this (default 30)
#         KEEP_SNAPS   number of dqm snapshots to keep (default 14)
# ===========================================================================
set -euo pipefail

STACK_DIR="${STACK_DIR:-$HOME/Arnab_Purohit/Tracker_DCS/stack}"
CAEN_DIR="${CAEN_DIR:-$HOME/Arnab_Purohit/Tracker_DCS/caen_hvps}"
DEST="${1:-$HOME/dcs-backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
KEEP_SNAPS="${KEEP_SNAPS:-14}"

STAMP="$(date +%Y%m%d-%H%M%S)"
HOST="$(hostname -s)"
ROOT="$DEST/$HOST"
LOG_DIR="$ROOT/log"
LOG="$LOG_DIR/backup-$(date +%Y%m%d).log"

mkdir -p "$ROOT"/{influx,grafana,nodered,secrets,dqm} "$LOG_DIR"
chmod 700 "$DEST" "$ROOT" "$ROOT/secrets"

log() { printf '%s  %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }
fail() { log "FAILED: $*"; exit 1; }

# Report a non-fatal step failure but keep going, so one broken component
# cannot cost us the backup of all the others.
ERRORS=0
soft_fail() { log "ERROR: $*"; ERRORS=$((ERRORS + 1)); }

cd "$STACK_DIR" || fail "no stack dir $STACK_DIR"
command -v docker >/dev/null || fail "docker not on PATH"

log "===== backup start  host=$HOST  dest=$ROOT ====="

cname() { docker compose ps -q "$1" 2>/dev/null | head -1; }

# --- token discovery ------------------------------------------------------
# lyocmsmu03 bind-mounts an influx-configs holding a token, so `influx backup`
# just works there. lyovis12 does not, and returns 401, so a token has to be
# supplied. It is passed as a container env var and never written to the log.
discover_token() {
  local tok="${INFLUX_TOKEN:-}"
  if [ -z "$tok" ] && [ -f "$STACK_DIR/my.env" ]; then
    tok=$(sed -n 's/^[[:space:]]*TRACKER_DCS_INFLUXDB_TOKEN=//p' "$STACK_DIR/my.env" | tail -1)
  fi
  # Last resort: the literal in telegraf.conf. Skip values that are env refs
  # ($VAR / ${VAR}) rather than real tokens.
  if [ -z "$tok" ] && [ -f "$STACK_DIR/telegraf/telegraf.conf" ]; then
    tok=$(sed -n 's/^[[:space:]]*token[[:space:]]*=[[:space:]]*"\{0,1\}\([^"]*\)"\{0,1\}[[:space:]]*$/\1/p' \
            "$STACK_DIR/telegraf/telegraf.conf" | grep -v '^\$' | tail -1)
  fi
  printf '%s' "$tok"
}

# --- 1. InfluxDB ----------------------------------------------------------
# Written by a THROWAWAY influx container that bind-mounts the destination and
# reaches the live influxdb over the compose network. This matters at scale:
# the obvious approach (back up into the running container, then `docker cp`,
# then tar) makes three copies of the whole dataset and bloats the container's
# writable layer. lyovis12's bucket is ~98 GB, where that is not viable.
#
# Output is a dated DIRECTORY, not a tarball: influx already gzips its own
# files, so re-taring 98 GB would burn hours of CPU for nothing.
#
# Set SKIP_INFLUX=1 to back up everything else and leave influx alone - useful
# while the bucket is still unbounded.
if [ "${SKIP_INFLUX:-0}" = "1" ]; then
  log "influx   SKIPPED (SKIP_INFLUX=1)"
elif INF=$(cname influxdb) && [ -n "$INF" ]; then
  TOK="$(discover_token)"
  if [ -z "$TOK" ]; then
    soft_fail "influx: no token could be discovered - SKIPPED"
  else
    NET=$(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$INF" 2>/dev/null | awk '{print $1}')
    IMG=$(docker inspect -f '{{.Config.Image}}' "$INF" 2>/dev/null)
    ORG="$(sed -n 's/^[[:space:]]*organization[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' \
             "$STACK_DIR/telegraf/telegraf.conf" 2>/dev/null | tail -1)"
    ORG="${INFLUX_ORG:-${ORG:-cms-tedd}}"
    OUT="$ROOT/influx/influx-$STAMP"
    mkdir -p "$OUT"
    if [ -z "$NET" ] || [ -z "$IMG" ]; then
      soft_fail "influx: could not determine network/image - SKIPPED"
    elif docker run --rm --network "$NET" --user "$(id -u):$(id -g)" \
            -v "$OUT:/backup" -e "INFLUX_TOKEN=$TOK" "$IMG" \
            influx backup /backup --host http://influxdb:8086 --org "$ORG" >>"$LOG" 2>&1; then
      log "influx   ok  $(du -sh "$OUT" | cut -f1)  (dir, not tarred)"
    else
      soft_fail "influx backup via transient container"
      rmdir "$OUT" 2>/dev/null || true
    fi
  fi
  unset TOK
else
  soft_fail "influxdb container not running - SKIPPED"
fi

# --- 2. Grafana -----------------------------------------------------------
# The volume's host path is root-only, so pull grafana.db out of the running
# container. This is a hot sqlite copy: fine for a nightly snapshot, but if a
# write lands mid-copy the newest rows can be lost. The -wal/-shm files are
# copied too when present so the pair stays recoverable.
if GRA=$(cname grafana) && [ -n "$GRA" ]; then
  GSTAGE="$ROOT/grafana/.stage-$STAMP"
  rm -rf "$GSTAGE"; mkdir -p "$GSTAGE"
  if docker cp "$GRA:/var/lib/grafana/grafana.db" "$GSTAGE/grafana.db" >>"$LOG" 2>&1; then
    for ext in wal shm; do
      docker cp "$GRA:/var/lib/grafana/grafana.db-$ext" "$GSTAGE/grafana.db-$ext" >>"$LOG" 2>&1 || true
    done
    tar -C "$GSTAGE" -czf "$ROOT/grafana/grafana-$STAMP.tar.gz" . \
      && log "grafana  ok  $(du -h "$ROOT/grafana/grafana-$STAMP.tar.gz" | cut -f1)" \
      || soft_fail "grafana tar"
  else
    soft_fail "grafana docker cp grafana.db"
  fi
  rm -rf "$GSTAGE"
else
  soft_fail "grafana container not running - SKIPPED"
fi

# --- 3. Node-RED ----------------------------------------------------------
# node-red/data is bind-mounted on both hosts, so tar it from the host.
# node_modules is reinstallable and large; .flows.json.backup is noise.
if [ -d "$STACK_DIR/node-red/data" ]; then
  tar -C "$STACK_DIR/node-red" \
      --exclude='data/node_modules' \
      --exclude='data/.flows.json.backup' \
      -czf "$ROOT/nodered/nodered-$STAMP.tar.gz" data \
    && log "nodered  ok  $(du -h "$ROOT/nodered/nodered-$STAMP.tar.gz" | cut -f1)" \
    || soft_fail "nodered tar"
else
  soft_fail "no node-red/data dir - SKIPPED"
fi

# --- 4. Secrets -----------------------------------------------------------
# Kept separate so this one file can be handled with more care than the rest.
# Positional parameters rather than an array: "$@" is safe when empty under
# `set -u` on every bash, and explicit `if` blocks avoid the `set -e` trap
# where `[ -s f ] && list+=(f)` aborts the script when f is absent.
set --
if [ -s "$STACK_DIR/my.env" ]; then set -- "$@" "$STACK_DIR/my.env"; fi
if [ -s "$STACK_DIR/influxdb/config/influx-configs" ]; then set -- "$@" "$STACK_DIR/influxdb/config/influx-configs"; fi
if [ -s "$CAEN_DIR/py-caen-libs/config.json" ]; then set -- "$@" "$CAEN_DIR/py-caen-libs/config.json"; fi
if [ "$#" -gt 0 ]; then
  if tar -czf "$ROOT/secrets/secrets-$STAMP.tar.gz" \
         --transform='s|.*/||' "$@" 2>>"$LOG"; then
    chmod 600 "$ROOT/secrets/secrets-$STAMP.tar.gz"
    log "secrets  ok  $# file(s), mode 600"
  else
    soft_fail "secrets tar"
  fi
else
  log "secrets  none found on this host - nothing to do"
fi

# --- 5. DQM output (ph2_acf_persisted) ------------------------------------
# Hardlinked snapshots: only changed files cost space, so N snapshots of a
# 7 GB tree cost ~7 GB plus the deltas rather than N x 7 GB.
DQM_SRC="$STACK_DIR/ph2_acf_persisted"
if [ -d "$DQM_SRC" ] && command -v rsync >/dev/null; then
  CUR="$ROOT/dqm/$STAMP"
  LAST="$(find "$ROOT/dqm" -mindepth 1 -maxdepth 1 -type d -name '20*' 2>/dev/null | sort | tail -1)"
  # No arrays here: under `set -u`, expanding an empty array as "${a[@]}" is an
  # unbound-variable error on bash < 4.4, which lyovis12 still runs.
  if { [ -n "$LAST" ] \
         && rsync -a --delete --link-dest="$LAST" "$DQM_SRC/" "$CUR/" >>"$LOG" 2>&1; } \
     || { [ -z "$LAST" ] \
         && rsync -a --delete "$DQM_SRC/" "$CUR/" >>"$LOG" 2>&1; }; then
    log "dqm      ok  $(du -sh "$CUR" | cut -f1) apparent, snapshot $STAMP"
  else
    soft_fail "dqm rsync"
  fi
  find "$ROOT/dqm" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort | head -n -"$KEEP_SNAPS" \
    | while read -r old; do log "prune dqm snapshot $(basename "$old")"; rm -rf "$old"; done
else
  soft_fail "no ph2_acf_persisted or no rsync - SKIPPED"
fi

# --- 6. Prune old archives ------------------------------------------------
for d in grafana nodered secrets; do
  find "$ROOT/$d" -maxdepth 1 -type f -name '*.tar.gz' -mtime +"$KEEP_DAYS" \
    -print -delete 2>/dev/null | sed "s|^|$(date '+%F %T')  prune |" >>"$LOG" || true
done
# Influx backups are directories, so they need their own pass.
find "$ROOT/influx" -mindepth 1 -maxdepth 1 -type d -name 'influx-*' -mtime +"$KEEP_DAYS" \
  2>/dev/null | while read -r old; do log "prune influx $(basename "$old")"; rm -rf "$old"; done
find "$LOG_DIR" -maxdepth 1 -type f -name 'backup-*.log' -mtime +90 -delete 2>/dev/null || true

# --- 7. Summary -----------------------------------------------------------
log "total on disk: $(du -sh "$ROOT" | cut -f1)   free here: $(df -h "$ROOT" | awk 'NR==2{print $4}')"
if [ "$ERRORS" -gt 0 ]; then
  log "===== backup finished WITH $ERRORS ERROR(S) ====="
  exit 1
fi
log "===== backup OK ====="
