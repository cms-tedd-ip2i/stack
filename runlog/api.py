#!/usr/bin/env python3
"""Answer run-log queries over MQTT, so the dashboard can browse the log.

Why MQTT and not HTTP
---------------------
Node-RED runs on the services host (lyoilcdaq02); Mongo runs here on mu03 and
is published on loopback only. mu03 already connects out to the broker on the
services host - that path is known to work and is the one the whole stack uses.
An HTTP API would instead need a new inbound path to the DAQ host and a new
listening port on it. So: no new network exposure, no Mongo on the wire, and
the dashboard needs nothing installed (core `mqtt in`/`mqtt out` only).

Why this is a separate service from runlog.py
---------------------------------------------
runlog.py publishes to NO topic, which is what makes it trivially auditable as
unable to start a test or touch the CAEN crate. This one has to publish, so it
lives apart and keeps that property intact. It reads run records and appends operator observations to a separate Mongo
collection. It mounts no results directory and never sends hardware commands.

Protocol
--------
    in   runlog/query    {"id": "<token>", "op": "<name>", ...}
    out  runlog/result   {"id": "<token>", "op": "<name>", "ok": true,
                          "data": ...}
                         {"id": ..., "ok": false, "error": "..."}

`id` is echoed back untouched so the dashboard can ignore the answer to a
question it has stopped caring about. Every request gets exactly one reply,
including a malformed one - a UI that hangs waiting for a reply that is never
coming is worse than one that shows an error.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from pymongo import MongoClient
from pymongo.errors import PyMongoError

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("runlog-api")

MQTT_BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://mongo:27017")
MONGO_DB = os.environ.get("MONGO_DB", "tracker_dcs")

TOPIC_QUERY = "runlog/query"
TOPIC_RESULT = "runlog/result"

HEARTBEAT = "/tmp/runlog_api.alive"
HEARTBEAT_INTERVAL = 30

# A browser <pre> holding megabytes of text is not a feature. Long logs are
# truncated at the FRONT - the tail is where the failure is.
MAX_TEXT = int(os.environ.get("MAX_TEXT", "200000"))
# Cap the file manifest too: ~82 entries is normal, but a pathological run
# should not produce a payload the dashboard chokes on.
MAX_FILES = 500
MAX_ROWS = 500


def jsonable(obj):
    """Datetimes to ISO, ObjectIds to str, so the dashboard sees plain JSON."""
    if isinstance(obj, datetime.datetime):
        return obj.replace(microsecond=0).isoformat()
    return str(obj)


def clip(text: str | None, limit: int = MAX_TEXT) -> tuple[str, bool]:
    if not text:
        return "", False
    if len(text) <= limit:
        return text, False
    return text[-limit:], True


class Api:
    def __init__(self):
        self.coll = None
        self.stop = threading.Event()

    # ---------------------------------------------------------------- mongo
    def connect_mongo(self) -> bool:
        try:
            client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
            client.admin.command("ping")
            self.coll = client[MONGO_DB]["runs"]
            log.info("connected to %s/%s", MONGO_URI, MONGO_DB)
            return True
        except PyMongoError as e:
            log.warning("mongo unavailable (%s)", e)
            self.coll = None
            return False

    def need_mongo(self):
        if self.coll is None and not self.connect_mongo():
            raise RuntimeError("the run log database is not reachable")
        return self.coll

    # ------------------------------------------------------------ operations
    def op_days(self, _req):
        """Every day that has runs, newest first. Drives the day picker."""
        coll = self.need_mongo()
        rows = list(coll.aggregate([
            {"$group": {
                "_id": "$day",
                "runs": {"$sum": 1},
                "ok": {"$sum": {"$cond": [{"$eq": ["$status", "ok"]}, 1, 0]}},
                "error": {"$sum": {"$cond": [{"$eq": ["$status", "error"]}, 1, 0]}},
                "first": {"$min": "$run"},
                "last": {"$max": "$run"},
            }},
            {"$sort": {"_id": -1}},
        ]))
        return [{"day": r["_id"], "runs": r["runs"], "ok": r["ok"],
                 "error": r["error"], "first": r["first"], "last": r["last"]}
                for r in rows]

    @staticmethod
    def _row(d):
        """One table row. Deliberately small: no file bytes, no log text."""
        out = d.get("outputs") or {}
        root = out.get("root") or {}
        req = d.get("request") or {}
        hw = d.get("hardware") or {}
        started = d.get("started")
        return {
            "run": d.get("run"),
            "day": d.get("day"),
            "time": started.strftime("%H:%M:%S") if started else "",
            "started": started,
            "duration_s": d.get("duration_s"),
            "status": d.get("status") or "unknown",
            "operator": d.get("operator") or "",
            "station": d.get("station") or "",
            "location": d.get("location") or "",
            "dee_identifier": d.get("dee_identifier") or "",
            "calibration": req.get("calibration") or "",
            "sector_run_id": req.get("sector_run_id") or "",
            "source_run_number": req.get("run_number"),
            "fc7": d.get("fc7_id") or hw.get("target_ip") or "",
            "modules": d.get("modules") or [],
            "n_modules": len(d.get("modules") or []),
            "n_og": hw.get("n_optical_groups"),
            "event_type": hw.get("event_type") or "",
            "n_files": len(out.get("files") or []),
            "root_mb": round((root.get("bytes") or 0) / 1e6, 1),
            "log_lines": (d.get("log") or {}).get("lines") or 0,
            "source": d.get("source") or "live",
            "dir": out.get("dir") or "",
        }

    # Only the fields _row needs, so a day with many runs stays a small reply.
    ROW_FIELDS = {
        "run": 1, "day": 1, "started": 1, "duration_s": 1, "status": 1,
        "operator": 1, "station": 1, "location": 1,
        "dee_identifier": 1,
        "request.calibration": 1, "request.sector_run_id": 1,
        "request.run_number": 1, "fc7_id": 1, "hardware": 1, "modules": 1,
        "outputs.files.name": 1, "outputs.root.bytes": 1, "outputs.dir": 1,
        "log.lines": 1, "source": 1,
    }

    def op_runs(self, req):
        """The runs of one day, or the most recent runs if no day is given."""
        coll = self.need_mongo()
        day = req.get("day")
        query = {"day": day} if day else {}
        cur = (coll.find(query, self.ROW_FIELDS)
               .sort("run", -1).limit(MAX_ROWS))
        return [self._row(d) for d in cur]

    def op_run(self, req):
        """One run in full, minus the bulky bits."""
        coll = self.need_mongo()
        run = req.get("run")
        if run is None:
            raise ValueError("which run?")
        d = coll.find_one({"run": int(run)})
        if not d:
            raise LookupError(f"no run {run} in the log")

        out = dict(d.get("outputs") or {})
        files = out.get("files") or []
        out["files"] = [{"name": f.get("name"), "bytes": f.get("bytes"),
                         "stored": f.get("stored")} for f in files[:MAX_FILES]]
        out["n_files"] = len(files)

        cfg = {}
        for key, val in (d.get("config") or {}).items():
            if not val:
                cfg[key] = None
                continue
            # Names and hashes here; the content is a separate request, so
            # opening a run does not drag three files along with it.
            cfg[key] = {"name": val.get("name"), "path": val.get("path"),
                        "bytes": val.get("bytes"), "sha256": val.get("sha256"),
                        "has_content": bool(val.get("content"))}

        return {
            "row": self._row(d),
            "request": d.get("request") or {},
            "observations": self.op_observations({"run": run}),
            "sector": d.get("sector"),
            "shift_set_at": d.get("shift_set_at"),
            "hardware": d.get("hardware") or {},
            "module_detail": d.get("module_detail") or [],
            "config": cfg,
            "outputs": out,
            "log_lines": (d.get("log") or {}).get("lines") or 0,
            "ingested_at": d.get("ingested_at"),
            "source": d.get("source") or "live",
            "note": d.get("note"),
        }

    def op_log(self, req):
        coll = self.need_mongo()
        run = req.get("run")
        if run is None:
            raise ValueError("which run?")
        d = coll.find_one({"run": int(run)}, {"log": 1, "run": 1})
        if not d:
            raise LookupError(f"no run {run} in the log")
        text, cut = clip((d.get("log") or {}).get("text"))
        return {"run": d.get("run"), "text": text, "truncated": cut,
                "lines": (d.get("log") or {}).get("lines") or 0}

    def op_config(self, req):
        """The bytes of one of a run's three configs."""
        coll = self.need_mongo()
        run, which = req.get("run"), req.get("which") or "xml_used"
        if run is None:
            raise ValueError("which run?")
        if which not in ("xml_used", "xml_requested", "dcs"):
            raise ValueError(f"no config called {which!r}")
        d = coll.find_one({"run": int(run)}, {f"config.{which}": 1, "run": 1})
        if not d:
            raise LookupError(f"no run {run} in the log")
        val = (d.get("config") or {}).get(which)
        if not val:
            raise LookupError(f"run {run} has no {which}")
        text, cut = clip(val.get("content"))
        return {"run": d.get("run"), "which": which, "name": val.get("name"),
                "path": val.get("path"), "bytes": val.get("bytes"),
                "sha256": val.get("sha256"), "text": text, "truncated": cut}

    def op_module(self, req):
        """Every run a module has been through. The traceability question."""
        coll = self.need_mongo()
        module = (req.get("module") or "").strip()
        if not module:
            raise ValueError("which module?")
        cur = (coll.find({"modules": module}, self.ROW_FIELDS)
               .sort("run", -1).limit(MAX_ROWS))
        rows = [self._row(d) for d in cur]
        return {"module": module, "runs": rows, "n": len(rows)}

    def op_modules(self, _req):
        coll = self.need_mongo()
        return sorted(m for m in coll.distinct("modules") if m)

    def op_stats(self, _req):
        coll = self.need_mongo()
        n = coll.count_documents({})
        newest = coll.find_one({}, {"run": 1, "day": 1}, sort=[("run", -1)])
        return {"runs": n,
                "newest_run": (newest or {}).get("run"),
                "newest_day": (newest or {}).get("day"),
                "modules": len([m for m in coll.distinct("modules") if m])}

    def observation_collection(self):
        return self.need_mongo().database["observations"]

    @staticmethod
    def observation_run(value):
        if value is None or value == "":
            return None
        if isinstance(value, bool) or not str(value).isdigit():
            raise ValueError("run number must be a non-negative integer")
        return int(value)

    def op_add_observation(self, req):
        text = req.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("write an observation before saving")
        text = text.strip()
        if len(text) > 4000:
            raise ValueError("observation exceeds 4000 characters")
        rid = req.get("id")
        if not isinstance(rid, str) or not rid or len(rid) > 100:
            raise ValueError("a request ID is required")
        doc = {"_id": rid, "text": text,
               "run": self.observation_run(req.get("run")),
               "created_at": datetime.datetime.now(datetime.timezone.utc)}
        coll = self.observation_collection()
        coll.update_one({"_id": rid}, {"$setOnInsert": doc}, upsert=True)
        saved = coll.find_one({"_id": rid})
        if saved["text"] != text or saved.get("run") != doc["run"]:
            raise ValueError("request ID was already used for a different observation")
        return saved

    def op_observations(self, req):
        query = {}
        if req.get("run") is not None and req.get("run") != "":
            query["run"] = self.observation_run(req["run"])
        return list(self.observation_collection().find(query)
                    .sort("created_at", -1).limit(100))

    OPS = {"days": op_days, "runs": op_runs, "run": op_run, "log": op_log,
           "config": op_config, "module": op_module, "modules": op_modules,
           "stats": op_stats, "add_observation": op_add_observation,
           "observations": op_observations}

    # ----------------------------------------------------------------- mqtt
    def on_connect(self, client, userdata, flags, rc, properties=None):
        log.info("connected to broker rc=%s", rc)
        client.subscribe(TOPIC_QUERY, 0)

    def on_message(self, client, userdata, msg):
        req, rid, op = {}, None, None
        try:
            req = json.loads(msg.payload.decode())
            if not isinstance(req, dict):
                raise ValueError("expected a JSON object")
            rid, op = req.get("id"), req.get("op")
            handler = self.OPS.get(op)
            if handler is None:
                raise ValueError(f"no such op {op!r}; have {sorted(self.OPS)}")
            data = handler(self, req)
            reply = {"id": rid, "op": op, "ok": True, "data": data}
        except Exception as e:
            # Including a crash in a handler: the UI gets an error it can show.
            log.warning("query %r failed: %s", op, e)
            reply = {"id": rid, "op": op, "ok": False,
                     "error": f"{type(e).__name__}: {e}"}
            if isinstance(e, PyMongoError):
                self.coll = None      # reconnect on the next request
        try:
            client.publish(TOPIC_RESULT,
                           json.dumps(reply, default=jsonable), qos=0)
        except Exception:
            log.exception("could not publish the reply to %r", op)

    def heartbeat(self, client):
        while not self.stop.wait(HEARTBEAT_INTERVAL):
            if client.is_connected():
                Path(HEARTBEAT).touch()

    def run(self):
        self.connect_mongo()
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        client.on_connect = self.on_connect
        client.on_message = self.on_message

        for attempt in range(1, 31):
            try:
                client.connect(MQTT_BROKER, MQTT_PORT, 60)
                break
            except OSError as e:
                log.warning("broker connect %d/30 failed: %s", attempt, e)
                time.sleep(5)
        else:
            log.error("giving up on %s:%s", MQTT_BROKER, MQTT_PORT)
            return 1

        Path(HEARTBEAT).touch()
        threading.Thread(target=self.heartbeat, args=(client,),
                         daemon=True).start()

        def bye(*_):
            self.stop.set()
            client.disconnect()
        signal.signal(signal.SIGTERM, bye)
        signal.signal(signal.SIGINT, bye)

        client.loop_forever()
        return 0


if __name__ == "__main__":
    sys.exit(Api().run())
