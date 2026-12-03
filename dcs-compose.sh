#!/bin/bash
# Bring up the Tracker_DCS stack.
#
#   ./dcs-compose.sh            -> hardware stack  (--profile hw)
#   ./dcs-compose.sh sim        -> simulator stack (--profile sim)
#
# Any extra arguments are passed through to `docker compose up`, e.g.
#   ./dcs-compose.sh hw --build
#
# The InfluxDB admin token is read from my.env through the .env symlink,
# so exporting INFLUX_TOKEN is no longer required.
set -euo pipefail
cd "$(dirname "$0")"

PROFILE="${1:-hw}"
case "$PROFILE" in
  hw|sim) ;;
  *) echo "usage: $0 [hw|sim] [extra docker compose args...]" >&2; exit 2 ;;
esac

exec docker compose --profile "$PROFILE" up -d "${@:2}"
