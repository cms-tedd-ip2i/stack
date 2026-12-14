"""Send one query to the running service and print the reply.

The counterpart to runlog/apitest.py: proves the service is answering, over the
real broker, without the dashboard being involved.

    python -m cmsdb.probe dee key=BARCODE00033
    python -m cmsdb.probe gaps
    python -m cmsdb.probe submissions limit=5

Read-only by default. 'record' is accepted but needs its arguments as JSON, so
it is awkward on purpose: storing a test result is the dashboard's job, not
something to fire off casually from a shell.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid

import paho.mqtt.client as mqtt

BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
PORT = int(os.environ.get("MQTT_PORT", "1883"))
TOPIC_QUERY = "cmsdb/query"
TOPIC_RESULT = "cmsdb/result"
TIMEOUT = float(os.environ.get("PROBE_TIMEOUT", "15"))


def parse_args(argv):
    """`op k=v k=v` -> a request dict.  Values that parse as JSON are used as
    JSON, so `limit=5` is a number and `run={"run_number":1}` is an object."""
    if not argv:
        raise SystemExit(__doc__)
    req = {"op": argv[0]}
    for arg in argv[1:]:
        if "=" not in arg:
            raise SystemExit(f"expected key=value, got {arg!r}")
        k, v = arg.split("=", 1)
        try:
            req[k] = json.loads(v)
        except json.JSONDecodeError:
            req[k] = v
    return req


def main(argv):
    req = parse_args(argv)
    req["id"] = f"probe-{uuid.uuid4().hex[:8]}"

    got = {}

    def on_connect(client, _u, _f, rc, _p=None):
        if rc != 0:
            print(f"broker refused the connection: rc={rc}", file=sys.stderr)
            return
        client.subscribe(TOPIC_RESULT, 0)
        # Subscribe before publishing, or the reply can arrive first.
        client.publish(TOPIC_QUERY, json.dumps(req), qos=0)

    def on_message(_c, _u, msg):
        try:
            reply = json.loads(msg.payload.decode())
        except (ValueError, UnicodeDecodeError):
            return
        # Other clients share this topic; only our own token counts.
        if reply.get("id") == req["id"]:
            got["reply"] = reply

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(BROKER, PORT, 30)
    client.loop_start()

    deadline = time.time() + TIMEOUT
    while time.time() < deadline and "reply" not in got:
        time.sleep(0.1)
    client.loop_stop()
    client.disconnect()

    reply = got.get("reply")
    if reply is None:
        print(f"no reply to {req['op']!r} within {TIMEOUT:g}s", file=sys.stderr)
        return 2
    if not reply.get("ok"):
        print(f"{req['op']}: {reply.get('error')}", file=sys.stderr)
        return 1
    print(json.dumps(reply["data"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
