#!/usr/bin/env python3
"""Move Config Generation onto the Global View dashboard tab, and retire its
own tab.

The widgets do not move: in dashboard 1.x a widget's place is decided solely
by the ui_group it names, and a ui_group's place by the ui_tab IT names. So
repointing the two groups is the whole move - the nine widgets, their wiring
and the flow behind them are not touched at all. The flow (editor) tab stays
where it is; it holds the logic and is not something the operator sees.

Orders 4 and 5 put generation above Load Configs (6), Power Control (7) and
Sector Test (8), so Global View reads in the order the work actually happens:
generate the configs, load them into the crate, power up, test the sector.

Guards, since unlike the panel deploy this one EDITS and DELETES:

  * exactly the two named ui_groups may change, and only their tab, order and
    width; every other node byte for byte
  * exactly the one named ui_tab may disappear, and only once nothing points
    at it any more - deleting a tab that still owns a group would strand the
    group's widgets with no page to render on
  * no order collision on the destination tab

  --dry-run / --apply
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = "http://lyoilcdaq02.in2p3.fr:1880"

GLOBAL_VIEW = "48b344b7.f0736c"
OLD_UI_TAB = "76e10928cab5cec5"          # dashboard tab "Config Generation"

# group id -> what it becomes on Global View. Width 6 was fine on a tab of its
# own; beside Power Control (12) and Sector Test (24) it reads as a stray
# column, so both go to 12.
MOVES = {
    "fb8ab1e0a6ac4596": {"tab": GLOBAL_VIEW, "order": 4, "width": 12},
    "bb82de489f48a60d": {"tab": GLOBAL_VIEW, "order": 5, "width": 12},
}
EDITABLE_FIELDS = {"tab", "order", "width"}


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
        sys.exit("REFUSING: no rev from the admin API")

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"live_flows_backup_{stamp}.json"
    with open(backup, "w") as fh:
        json.dump(doc, fh, indent=1)
    print(f"backup -> {backup}")

    by_id = {n["id"]: n for n in live}
    for gid in MOVES:
        g = by_id.get(gid)
        if not g:
            sys.exit(f"REFUSING: group {gid} is not in the live flow")
        if g.get("type") != "ui_group":
            sys.exit(f"REFUSING: {gid} is a {g.get('type')}, not a ui_group")
        print(f"  {gid} {g.get('name')!r}: tab {g.get('tab')} order "
              f"{g.get('order')} width {g.get('width')}  ->  "
              f"{MOVES[gid]['tab']} order {MOVES[gid]['order']} "
              f"width {MOVES[gid]['width']}")

    old = by_id.get(OLD_UI_TAB)
    if not old or old.get("type") != "ui_tab":
        sys.exit(f"REFUSING: {OLD_UI_TAB} is not a live ui_tab")
    print(f"  retiring dashboard tab {old.get('name')!r} ({OLD_UI_TAB})")

    new = []
    for n in live:
        if n["id"] == OLD_UI_TAB:
            continue
        if n["id"] in MOVES:
            n = dict(n)
            n.update(MOVES[n["id"]])
        new.append(n)

    # ---- guard 1: only the named nodes change, and only in allowed fields
    after = {n["id"]: n for n in new}
    for n in live:
        if n["id"] == OLD_UI_TAB:
            continue
        a_n = after.get(n["id"])
        if a_n is None:
            sys.exit(f"REFUSING: node {n['id']} would disappear")
        if json.dumps(n, sort_keys=True) == json.dumps(a_n, sort_keys=True):
            continue
        if n["id"] not in MOVES:
            sys.exit(f"REFUSING: unexpected change to {n['id']}")
        diff = {k for k in set(n) | set(a_n) if n.get(k) != a_n.get(k)}
        if not diff <= EDITABLE_FIELDS:
            sys.exit(f"REFUSING: {n['id']} would change {sorted(diff)}, "
                     f"beyond {sorted(EDITABLE_FIELDS)}")
    print(f"guard: {len(live) - 1 - len(MOVES)} nodes untouched, "
          f"{len(MOVES)} changed in {sorted(EDITABLE_FIELDS)} only")

    # ---- guard 2: nothing may still point at the tab being deleted
    orphans = [n["id"] for n in new
               if n.get("type") == "ui_group" and n.get("tab") == OLD_UI_TAB]
    if orphans:
        sys.exit(f"REFUSING: group(s) {orphans} would be left on the deleted "
                 f"tab, so their widgets would have nowhere to render")
    print("guard: nothing points at the retired tab")

    # ---- guard 3: no order collision on Global View
    seen = {}
    for n in new:
        if n.get("type") == "ui_group" and n.get("tab") == GLOBAL_VIEW:
            seen.setdefault(n.get("order"), []).append(n.get("name"))
    clash = {o: names for o, names in seen.items() if len(names) > 1}
    if clash:
        sys.exit(f"REFUSING: order collision on Global View: {clash}")
    print("guard: Global View orders " +
          ", ".join(f"{o}={names[0]}" for o, names in sorted(
              seen.items(), key=lambda kv: (kv[0] is None, kv[0]))))

    print(f"result: {len(live)} -> {len(new)} nodes ({len(new) - len(live)})")
    if a.dry_run:
        print("\n[dry run] nothing deployed")
        return

    body = json.dumps({"flows": new, "rev": rev}).encode()
    try:
        st, res = api("/flows", body,
                      {"Node-RED-API-Version": "v2",
                       "Node-RED-Deployment-Type": "flows"}, base=a.base)
    except urllib.error.HTTPError as e:
        sys.exit(f"deploy failed {e.code}: {e.read().decode()[:400]}")
    print(f"deployed: http={st} rev={(res or {}).get('rev')}")


if __name__ == "__main__":
    main()
