#!/usr/bin/env python3
"""Add (or update) the Run Log tab on the live Node-RED. Append-only.

Guards, because this is the dashboard that drives the CAEN crate:

  * the live flow is fetched fresh and written to a backup file first
  * every node that is live now must still be present, byte for byte,
    afterwards - this change may only ADD
  * the only mqtt out it may introduce publishes to runlog/query
  * deployment type is "flows", not "full": Node-RED then starts only the
    tab that changed and leaves every other tab's nodes running. A "full"
    deploy would restart everything, and re-fire every once:true inject on
    the CAEN and Ph2_ACF tabs.

  --dry-run  say what would change
  --apply    do it
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import urllib.error
import urllib.request

# Was a local tunnel, which no longer exists; reachable from mu03
# directly. A flag, so it is not a hardcoded assumption again.
DEFAULT_BASE = "http://lyoilcdaq02.in2p3.fr:1880"
OUR_TAB = "755bcfcdd0c6d38a"          # from build_runlog_tab.py
ALLOWED_PUBLISH = {"runlog/query"}


def api(path, data=None, headers=None, base=None):
    req = urllib.request.Request(
        (base or DEFAULT_BASE) + path, data=data,
        headers={"Content-Type": "application/json",
                 "Accept": "application/json", **(headers or {})},
        method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return r.status, (json.loads(body) if body else None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", default="runlog_tab_live.json")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--base", default=DEFAULT_BASE)
    a = ap.parse_args()
    if a.dry_run == a.apply:
        sys.exit("say which: --dry-run to preview, --apply to deploy")

    # v2, so we get a rev: another session is working on this same stack and
    # the rev is what stops us overwriting a deploy of theirs made since.
    st, doc = api("/flows", headers={"Node-RED-API-Version": "v2"},
                  base=a.base)
    live = doc["flows"] if isinstance(doc, dict) else doc
    rev = doc.get("rev") if isinstance(doc, dict) else None
    print(f"live: {len(live)} nodes, rev={rev}")
    if not rev:
        sys.exit("REFUSING: no rev from the admin API, so a concurrent "
                 "deploy could be silently overwritten")

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"live_flows_backup_{stamp}.json"
    with open(backup, "w") as fh:
        json.dump(doc, fh, indent=1)
    print(f"backup -> {backup}")

    ours = json.load(open(a.nodes))
    our_ids = {n["id"] for n in ours}

    # A redeploy replaces our own nodes; it must touch nothing else.
    keep = [n for n in live if n["id"] not in our_ids and n.get("z") != OUR_TAB]
    dropped = len(live) - len(keep)
    if dropped:
        print(f"replacing {dropped} node(s) of an earlier Run Log tab")
    else:
        print("the Run Log tab is not deployed yet; adding it")

    new = keep + ours

    # ---- guard 1: nothing that is live now may vanish, except our own
    before = {n["id"]: json.dumps(n, sort_keys=True) for n in live
              if n["id"] not in our_ids and n.get("z") != OUR_TAB}
    after = {n["id"]: json.dumps(n, sort_keys=True) for n in new}
    lost = sorted(set(before) - set(after))
    if lost:
        sys.exit(f"REFUSING: {len(lost)} existing node(s) would disappear: "
                 f"{lost[:8]}")
    changed = [i for i, s in before.items() if after[i] != s]
    if changed:
        sys.exit(f"REFUSING: {len(changed)} existing node(s) would change: "
                 f"{changed[:8]}")
    print(f"guard: {len(before)} existing nodes preserved byte for byte")

    # ---- guard 2: what we add may publish to runlog/query and nothing else
    added_pub = [n for n in ours if n.get("type") == "mqtt out"]
    topics = {n.get("topic") for n in added_pub}
    if not topics <= ALLOWED_PUBLISH:
        sys.exit(f"REFUSING: new mqtt out publishes to {topics}")
    print(f"guard: adds {len(added_pub)} mqtt out, topic(s) {topics or '{}'}")

    # ---- guard 3: our tab must not reach any node outside itself
    outside = set()
    for n in ours:
        for port in n.get("wires", []):
            outside |= {t for t in port if t not in our_ids}
    if outside:
        sys.exit(f"REFUSING: our nodes wire into {outside}")
    print("guard: our nodes wire only to each other")

    print(f"result: {len(live)} -> {len(new)} nodes "
          f"(+{len(new) - len(live)})")

    if a.dry_run:
        print("\n[dry run] nothing deployed")
        return

    body = json.dumps({"flows": new, "rev": rev}).encode()
    try:
        st, res = api("/flows", body,
                      {"Node-RED-API-Version": "v2",
                       # only the changed tab is restarted
                       "Node-RED-Deployment-Type": "flows"},
                      base=a.base)
    except urllib.error.HTTPError as e:
        sys.exit(f"deploy failed {e.code}: {e.read().decode()[:400]}")
    print(f"deployed: http={st} rev={(res or {}).get('rev')}")


if __name__ == "__main__":
    main()
