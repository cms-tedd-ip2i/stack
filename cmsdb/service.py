"""MQTT front end for the construction-database facility.

Same shape as runlog/api.py, because the dashboard already speaks it:

    in   cmsdb/query    {"id": "<token>", "op": "<name>", ...}
    out  cmsdb/result   {"id": "<token>", "op": "<name>", "ok": true, "data": ...}
                        {"id": "<token>", "op": "<name>", "ok": false, "error": "..."}

Operations:

    dee          a Dee barcode or serial -> the modules integrated on it
    gaps         what stands between a stored record and a real submission
    record       store a test result for a Dee
    submissions  recent records, newest first
    submission   one record by id
    payload      the CMS rows a stored record would produce (a preview)

Two safety properties this file exists to hold:

* Serial numbers are never taken from the caller.  ``record`` accepts
  measurements keyed by POSITION -- the one identifier the DAQ and the
  construction database share -- and resolves serials from the parts lookup
  itself.  A mistyped serial in Node-RED would file a measurement against
  somebody else's module, and nothing downstream could tell.

* A record remembers whether its serials are real.  The mock's serials are
  generated; a record built from them is marked so, permanently, so that no
  later upload step can mistake development data for the real thing.

Nothing here can upload to CMS: the central backend refuses to construct.  The
worst this service can do is write a document to its own collection.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError

from . import payload as payload_mod
from . import parts as parts_mod
from .record import RecordError, build_record, set_state

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
)
log = logging.getLogger("cmsdb")

MQTT_BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://mongo:27017")
MONGO_DB = os.environ.get("MONGO_DB", "tracker_dcs")
COLLECTION = os.environ.get("CMSDB_COLLECTION", "cmsdb_submissions")

TOPIC_QUERY = "cmsdb/query"
TOPIC_RESULT = "cmsdb/result"

HEARTBEAT = "/tmp/cmsdb.alive"
HEARTBEAT_INTERVAL = 30

MAX_ROWS = 200
SITE = os.environ.get("SITE", "IP2I Lyon")


def jsonable(obj):
    """Last resort for json.dumps: ObjectId and anything else exotic."""
    return str(obj)


class Service:
    def __init__(self):
        self.coll = None
        self.parts = None
        self.stop = threading.Event()

    # ---------------------------------------------------------------- mongo
    def connect_mongo(self) -> bool:
        try:
            client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
            client.admin.command("ping")
            self.coll = client[MONGO_DB][COLLECTION]
            self.coll.create_index([("created", DESCENDING)])
            self.coll.create_index([("dee.serial_number", ASCENDING)])
            self.coll.create_index([("run.run_number", ASCENDING)])
            log.info("connected to %s/%s.%s", MONGO_URI, MONGO_DB, COLLECTION)
            return True
        except PyMongoError as e:
            log.warning("mongo unavailable (%s)", e)
            self.coll = None
            return False

    def need_mongo(self):
        if self.coll is None and not self.connect_mongo():
            raise RuntimeError("the construction-database store is not reachable")
        return self.coll

    # ---------------------------------------------------------------- parts
    def need_parts(self):
        """Open the parts backend lazily, so a missing snapshot is reported
        per request rather than preventing the service from starting."""
        if self.parts is None:
            self.parts = parts_mod.open_parts()
        return self.parts

    # ------------------------------------------------------------ operations
    def op_dee(self, req):
        """A Dee barcode or serial -> the modules integrated on it."""
        key = str(req.get("key") or req.get("barcode") or "").strip()
        if not key:
            raise ValueError("give a Dee barcode or serial as 'key'")
        return self.need_parts().lookup(key)

    def op_gaps(self, _req):
        """What stands between a stored record and a real submission."""
        return payload_mod.describe_gaps()

    def op_record(self, req):
        """Store a test result for a Dee.

        Expects::

            {"op": "record",
             "dee_key": "BARCODE00033",
             "run": {"run_number": 1234, "calibration": "pedenoise"},
             "measurements": {"7-12": {"sensor_temp_degc": -18.4, "ch_dead": 3}},
             "environment": {"chamber_temp_degc": -22.0, "humidity_pct": 1.2},
             "operator": "..."}

        ``measurements`` are keyed by Dee position, never by serial: the serial
        comes from the parts lookup.  A position that is not on this Dee is an
        error, not something to skip -- silently dropping a measurement would
        lose data the run cannot produce again.
        """
        dee_key = str(req.get("dee_key") or req.get("key") or "").strip()
        if not dee_key:
            raise ValueError("give the Dee as 'dee_key'")

        run = req.get("run") or {}
        measurements = req.get("measurements") or {}
        if not isinstance(measurements, dict):
            raise ValueError("'measurements' must be an object keyed by position")
        if not measurements:
            raise ValueError("nothing to record: 'measurements' is empty")

        found = self.need_parts().lookup(dee_key)
        by_position = {m["position"]: m for m in found["modules"] if m["position"]}

        unknown = sorted(set(measurements) - set(by_position))
        if unknown:
            raise ValueError(
                f"position(s) {', '.join(unknown)} are not integrated on "
                f"{found['dee']['serial_number']}; it has "
                f"{', '.join(sorted(by_position)) or 'none'}"
            )

        modules = []
        for position, values in measurements.items():
            if not isinstance(values, dict):
                raise ValueError(f"measurements for {position} must be an object")
            entry = dict(by_position[position])
            # Caller-supplied values may not overwrite identity.
            for protected in ("serial_number", "kind_of_part", "barcode", "position"):
                values.pop(protected, None)
            entry.update(values)
            modules.append(entry)

        record = build_record(
            run=run,
            dee=found["dee"],
            modules=modules,
            environment=req.get("environment") or {},
            site=req.get("site") or SITE,
            operator=req.get("operator") or "",
        )

        # Carried for the life of the record: generated serials must never be
        # mistaken later for real ones.
        record["parts_backend"] = found["backend"]
        record["serials_are_real"] = bool(found.get("serials_are_real"))
        record["parts_snapshot"] = found.get("snapshot_taken", "")

        # A record whose measurements have no CMS column is not a failure; it is
        # stored and honestly labelled.
        preview = payload_mod.project(record)
        if not preview["uploadable"]:
            record = set_state(
                record,
                "local_only",
                "stored; not uploadable while the CMS column mapping is undecided",
            )

        res = self.need_mongo().insert_one(dict(record))
        log.info(
            "recorded run %s on %s (%d modules, backend=%s, real_serials=%s)",
            run.get("run_number"),
            found["dee"]["serial_number"],
            len(modules),
            record["parts_backend"],
            record["serials_are_real"],
        )
        return {
            "id": str(res.inserted_id),
            "state": record["state"],
            "module_count": record["module_count"],
            "serials_are_real": record["serials_are_real"],
            "local_only": preview["local_only"],
        }

    def op_submissions(self, req):
        """Recent records, newest first."""
        limit = max(1, min(int(req.get("limit") or 20), MAX_ROWS))
        query = {}
        if req.get("dee"):
            query["dee.serial_number"] = str(req["dee"])
        if req.get("run_number"):
            query["run.run_number"] = req["run_number"]
        rows = []
        for d in (
            self.need_mongo()
            .find(query, {"modules": 0})
            .sort("created", DESCENDING)
            .limit(limit)
        ):
            d["id"] = str(d.pop("_id"))
            rows.append(d)
        return {"rows": rows, "count": len(rows)}

    def _by_id(self, req):
        from bson import ObjectId
        from bson.errors import InvalidId

        rid = str(req.get("record_id") or req.get("record") or "").strip()
        if not rid:
            raise ValueError("give 'record_id'")
        try:
            oid = ObjectId(rid)
        except (InvalidId, TypeError) as e:
            raise ValueError(f"{rid!r} is not a record id") from e
        doc = self.need_mongo().find_one({"_id": oid})
        if doc is None:
            raise ValueError(f"no record {rid}")
        doc["id"] = str(doc.pop("_id"))
        return doc

    def op_submission(self, req):
        """One record, in full."""
        return self._by_id(req)

    def op_payload(self, req):
        """The CMS rows a stored record would produce.

        A preview only: nothing uploads from here, because the central backend
        refuses to construct.  Its purpose is review, and later diffing against
        a real submission once one exists.
        """
        return payload_mod.project(self._by_id(req))

    OPS = {
        "dee": op_dee,
        "gaps": op_gaps,
        "record": op_record,
        "submissions": op_submissions,
        "submission": op_submission,
        "payload": op_payload,
    }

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
            log.warning("query %r failed: %s", op, e)
            reply = {
                "id": rid,
                "op": op,
                "ok": False,
                "error": f"{type(e).__name__}: {e}",
            }
            if isinstance(e, PyMongoError):
                self.coll = None  # reconnect on the next request
            if isinstance(e, parts_mod.PartsUnavailable):
                self.parts = None  # re-open on the next request
        try:
            client.publish(
                TOPIC_RESULT, json.dumps(reply, default=jsonable), qos=0
            )
        except Exception:
            log.exception("could not publish the reply to %r", op)

    def heartbeat(self, client):
        while not self.stop.wait(HEARTBEAT_INTERVAL):
            if client.is_connected():
                Path(HEARTBEAT).touch()

    def run(self):
        self.connect_mongo()
        try:
            self.need_parts()
        except parts_mod.PartsError as e:
            # Not fatal: the snapshot can be copied in while we are running.
            log.warning("parts backend not ready (%s)", e)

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
        threading.Thread(target=self.heartbeat, args=(client,), daemon=True).start()

        def bye(*_):
            self.stop.set()
            client.disconnect()

        signal.signal(signal.SIGTERM, bye)
        signal.signal(signal.SIGINT, bye)

        client.loop_forever()
        return 0


if __name__ == "__main__":
    sys.exit(Service().run())
