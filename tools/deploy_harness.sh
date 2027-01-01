#!/bin/bash
# Push the Run Log tab into a throwaway Node-RED that holds this tab and
# nothing else, so it can be tried without touching the live dashboard.
#
# Expects two ssh tunnels (the services host is not reachable from a laptop):
#   ssh -f -N -L 1881:127.0.0.1:1881     lyocmsmu03.in2p3.fr   # the harness
#   ssh -f -N -L 18800:lyoilcdaq02.in2p3.fr:1880 lyocmsmu03.in2p3.fr
#
# and the harness itself, on mu03:
#   docker run -d --name runlog_harness -p 127.0.0.1:1881:1880 \
#       -v /home/daqtedd/runlog_harness/data:/data stack-nodered:latest
#
# The harness publishes only to runlog/query, which can only read.
set -euo pipefail
cd "$(dirname "$0")"

HARNESS=${HARNESS:-http://localhost:1881}
LIVE=${LIVE:-http://localhost:18800}

python3 build_runlog_tab.py --out /tmp/runlog_tab_harness.json \
        --broker-host "${BROKER_HOST:-lyoilcdaq02.in2p3.fr}" >/dev/null

# Borrow the live dashboard's ui_base so the harness looks like the real
# thing (theme, grid sizes). Read-only: a GET of /flows.
curl -fsS -H 'Node-RED-API-Version: v2' "$LIVE/flows" -o /tmp/live_flows.json

python3 - <<'PY'
import json
live = json.load(open('/tmp/live_flows.json'))
lf = live['flows'] if isinstance(live, dict) else live
base = [n for n in lf if n.get('type') == 'ui_base']
ours = json.load(open('/tmp/runlog_tab_harness.json'))
pub = {n.get('topic') for n in ours if n.get('type') == 'mqtt out'}
assert pub <= {'runlog/query'}, f'harness would publish to {pub}'
json.dump(base + ours, open('/tmp/harness_flows.json', 'w'), indent=1)
print(f'harness: {len(base) + len(ours)} nodes, publishes to {pub}')
PY

code=$(curl -s -o /tmp/nr_deploy_out -w '%{http_code}' \
  -X POST "$HARNESS/flows" \
  -H 'Content-Type: application/json' \
  -H 'Node-RED-API-Version: v1' \
  -H 'Node-RED-Deployment-Type: full' \
  --data-binary @/tmp/harness_flows.json)
echo "deploy http=$code $(cat /tmp/nr_deploy_out)"
