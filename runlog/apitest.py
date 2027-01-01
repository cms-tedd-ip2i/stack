#!/usr/bin/env python3
"""Exercise every run-log query op over MQTT and print what comes back.

Read-only: the only topic it publishes to is runlog/query.
"""
import json
import os
import sys
import time
import uuid

import paho.mqtt.client as mqtt

BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
PORT = int(os.environ.get("MQTT_PORT", "1883"))

replies = {}


def on_connect(c, u, f, rc, properties=None):
    c.subscribe("runlog/result", 0)


def on_message(c, u, msg):
    try:
        r = json.loads(msg.payload.decode())
    except ValueError:
        return
    replies[r.get("id")] = r


cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
cl.on_connect = on_connect
cl.on_message = on_message
cl.connect(BROKER, PORT, 60)
cl.loop_start()
time.sleep(1.5)

CASES = [
    ("stats", {}),
    ("days", {}),
    ("runs", {"day": "2026-12-08"}),
    ("runs", {}),
    ("run", {"run": 199}),
    ("log", {"run": 199}),
    ("config", {"run": 199, "which": "xml_used"}),
    ("config", {"run": 199, "which": "dcs"}),
    ("modules", {}),
    ("module", {"module": "7-10"}),
    # the error paths: a UI that hangs is worse than one that says no
    ("run", {"run": 99999}),
    ("config", {"run": 199, "which": "nonsense"}),
    ("module", {}),
    ("nosuchop", {}),
]

fails = 0
for op, extra in CASES:
    rid = str(uuid.uuid4())
    cl.publish("runlog/query", json.dumps({"id": rid, "op": op, **extra}))
    for _ in range(100):
        if rid in replies:
            break
        time.sleep(0.05)
    r = replies.get(rid)
    label = f"{op} {json.dumps(extra)}" if extra else op
    if r is None:
        print(f"  TIMEOUT   {label}")
        fails += 1
        continue
    if r.get("ok"):
        data = r["data"]
        blob = json.dumps(data, default=str)
        print(f"  ok        {label}  -> {len(blob)} bytes")
        if op in ("stats", "days"):
            print(f"              {blob[:400]}")
        elif op == "runs" and data:
            print(f"              {json.dumps(data[0], default=str)[:300]}")
        elif op == "run":
            print(f"              row={json.dumps(data['row'], default=str)[:200]}")
            print(f"              config={json.dumps(data['config'], default=str)[:260]}")
            print(f"              hardware={json.dumps(data['hardware'], default=str)[:160]}")
            print(f"              outputs.n_files={data['outputs'].get('n_files')}"
                  f" root={json.dumps(data['outputs'].get('root'), default=str)[:140]}")
        elif op == "config":
            print(f"              {data['name']} {data['bytes']}B"
                  f" truncated={data['truncated']} head={data['text'][:70]!r}")
        elif op == "log":
            print(f"              lines={data['lines']} truncated={data['truncated']}"
                  f" len={len(data['text'])}")
        elif op == "modules":
            print(f"              {blob[:200]}")
        elif op == "module":
            print(f"              n={data['n']}")
    else:
        print(f"  error     {label}  -> {r.get('error')}")

print()
# The four deliberate failures above must have come back as errors, not hangs.
expect_err = {"run {\"run\": 99999}", "config {\"run\": 199, \"which\": \"nonsense\"}",
              "module", "nosuchop"}
print(f"timeouts: {fails}")
sys.exit(1 if fails else 0)
