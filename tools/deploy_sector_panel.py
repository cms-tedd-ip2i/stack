#!/usr/bin/env python3
"""Add (or update) the Sector Test panel on the live Node-RED. Append-only.

A sibling of tools/deploy_live.py rather than a flag on it. That tool's guards
are written for a tab that may publish to runlog/query and nothing else; this
panel has to publish three hardware-command topics, and widening the Run Log
guard to let it would weaken the guard that protects the CAEN dashboard for
the sake of a second caller. The shared ~60 lines are duplicated knowingly.

Guards, because this dashboard drives the CAEN crate and the DAQ:

  * the live flow is fetched fresh, with a rev, and backed up first; no rev
    means refuse, since other sessions deploy to this same Node-RED
  * every node live now must still be present, byte for byte, afterwards -
    this change may only ADD
  * the only topics the new nodes may publish are the three named below, and
    they are read out of the function bodies, not just the mqtt out nodes,
    because that is where the topic is actually set
  * the new nodes may wire only to each other
  * the new ui_group's order must not collide with another group on the same
    dashboard tab, or one of them becomes unreachable

  --dry-run  say what would change
  --apply    do it
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import urllib.error
import urllib.request

# Reachable from mu03 directly; deploy_live.py used a local tunnel instead,
# so this is a flag rather than a constant.
DEFAULT_BASE = "http://lyoilcdaq02.in2p3.fr:1880"
OUR_TAB = "7d0ca74c15337d5c"            # from build_sector_panel.py
OUR_UI_GROUP = "1996b58fe8e9096c"
TARGET_UI_TAB = "48b344b7.f0736c"       # Global View

# Exactly what the panel is for. configure_fpga loads firmware,
# run_calibration starts a test, ivscan ramps bias: nothing else may leave it.
ALLOWED_PUBLISH = {
    "ph2_acf/commands/configure_fpga",
    "ph2_acf/commands/run_calibration",
    "/SY4527/cmd/ivscan",
}

TOPIC_RE = re.compile(r"""topic\s*:\s*["']([^"']+)["']""")


def api(path, data=None, headers=None, base=None):
    req = urllib.request.Request(
        (base or DEFAULT_BASE) + path, data=data,
        headers={"Content-Type": "application/json",
                 "Accept": "application/json", **(headers or {})},
        method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return r.status, (json.loads(body) if body else None)


def published_topics(nodes):
    """Every topic the new nodes could publish to.

    The mqtt out nodes carry an empty topic on purpose - the fan-out sets
    msg.topic per message - so reading only their `topic` field would report
    that this panel publishes nothing at all. The literals in the function
    bodies are the real answer.
    """
    topics = set()
    for n in nodes:
        if n.get("type") == "mqtt out" and n.get("topic"):
            topics.add(n["topic"])
        if n.get("type") == "function":
            topics |= set(TOPIC_RE.findall(n.get("func") or ""))
    return topics


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", default="sector_panel.json")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--base", default=DEFAULT_BASE)
    a = ap.parse_args()
    if a.dry_run == a.apply:
        sys.exit("say which: --dry-run to preview, --apply to deploy")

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

    keep = [n for n in live
            if n["id"] not in our_ids and n.get("z") != OUR_TAB]
    dropped = len(live) - len(keep)
    print(f"replacing {dropped} node(s) of an earlier Sector Test panel"
          if dropped else "the Sector Test panel is not deployed yet; adding it")

    new = keep + ours

    # ---- guard 1: nothing live may vanish or change, except our own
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

    # ---- guard 2: only the three hardware topics this panel is for
    topics = published_topics(ours)
    if not topics <= ALLOWED_PUBLISH:
        sys.exit(f"REFUSING: new nodes publish to "
                 f"{sorted(topics - ALLOWED_PUBLISH)}")
    print(f"guard: publishes only {sorted(topics)}")

    # ---- guard 3: our nodes wire only to each other
    outside = set()
    for n in ours:
        for port in n.get("wires", []):
            outside |= {t for t in port if t not in our_ids}
    if outside:
        sys.exit(f"REFUSING: our nodes wire into {outside}")
    print("guard: our nodes wire only to each other")

    # ---- guard 4: no ui_group order collision on the target dashboard tab
    mine = [n for n in ours if n.get("type") == "ui_group"]
    for g in mine:
        if g.get("tab") != TARGET_UI_TAB:
            sys.exit(f"REFUSING: group {g['id']} targets {g.get('tab')}, "
                     f"not {TARGET_UI_TAB}")
        clash = [n for n in keep
                 if n.get("type") == "ui_group"
                 and n.get("tab") == TARGET_UI_TAB
                 and n.get("order") == g.get("order")]
        if clash:
            sys.exit(f"REFUSING: order {g.get('order')} on that dashboard tab "
                     f"is already taken by "
                     f"{[(c['id'], c.get('name')) for c in clash]}")
    others = sorted((n.get("order"), n.get("name")) for n in keep
                    if n.get("type") == "ui_group"
                    and n.get("tab") == TARGET_UI_TAB)
    print(f"guard: group order(s) {[g.get('order') for g in mine]} free; "
          f"existing {others}")

    print(f"result: {len(live)} -> {len(new)} nodes (+{len(new) - len(live)})")

    if a.dry_run:
        print("\n[dry run] nothing deployed")
        return

    body = json.dumps({"flows": new, "rev": rev}).encode()
    try:
        st, res = api("/flows", body,
                      {"Node-RED-API-Version": "v2",
                       # only the changed tab restarts; a "full" deploy would
                       # re-fire every once:true inject on the CAEN tabs
                       "Node-RED-Deployment-Type": "flows"},
                      base=a.base)
    except urllib.error.HTTPError as e:
        sys.exit(f"deploy failed {e.code}: {e.read().decode()[:400]}")
    print(f"deployed: http={st} rev={(res or {}).get('rev')}")


if __name__ == "__main__":
    main()
