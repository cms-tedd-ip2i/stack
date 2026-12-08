#!/usr/bin/env python3
"""Ad-hoc look at the run log. Read-only."""
import json
import os
import sys

from pymongo import MongoClient

c = MongoClient(os.environ.get("MONGO_URI", "mongodb://mongo:27017"))
db = c[os.environ.get("MONGO_DB", "tracker_dcs")]
runs = db["runs"]

print(f"documents : {runs.count_documents({})}")
print(f"gridfs    : {db['fs.files'].count_documents({})} files, "
      f"{sum(f['length'] for f in db['fs.files'].find({}, {'length': 1}))/1e6:.1f} MB")
print(f"db size   : {db.command('dbstats')['dataSize']/1e6:.1f} MB")
print()

print("=== the log, newest first ===")
for d in runs.find({}, {"run": 1, "day": 1, "status": 1, "source": 1,
                        "request.calibration": 1, "fc7_id": 1,
                        "hardware": 1, "modules": 1,
                        "outputs.bytes_total": 1, "outputs.root": 1}
                   ).sort("run", -1):
    hw = d.get("hardware") or {}
    root = (d.get("outputs") or {}).get("root") or {}
    print(f"Run_{d['run']:<4} {d.get('day')}  {str(d.get('status')):8}"
          f" {str((d.get('request') or {}).get('calibration')):10}"
          f" fc7={d.get('fc7_id') or hw.get('target_ip')}"
          f" og={hw.get('n_optical_groups')}"
          f" ev={hw.get('event_type')}"
          f" mods={len(d.get('modules') or [])}"
          f" root={root.get('name')} ({(root.get('bytes') or 0)/1e6:.1f} MB)")

print()
print("=== one document, trimmed ===")
d = runs.find_one(sort=[("run", -1)])
if d:
    d["_id"] = str(d["_id"])
    for k in ("config",):
        for sub in list(d.get(k, {})):
            if d[k][sub] and d[k][sub].get("content"):
                d[k][sub]["content"] = (
                    f"<{len(d[k][sub]['content'])} chars elided>")
    if d.get("outputs", {}).get("files"):
        n = len(d["outputs"]["files"])
        d["outputs"]["files"] = d["outputs"]["files"][:2] + [f"<{n - 2} more>"]
    if d.get("log", {}).get("text"):
        d["log"]["text"] = f"<{len(d['log']['text'])} chars elided>"
    print(json.dumps(d, indent=2, default=str))
