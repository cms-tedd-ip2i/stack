#!/usr/bin/env python3
"""Put a run's files back on disk, out of the database.

Why this exists
---------------
`runCalibration -r N` repeats a test against the hardware description saved
by run N. It reads exactly one path:

    ${PH2ACF_BASE_DIR}/Results/Run_<N>/Configuration.xml

(runCalibration.cc:122, OUTPUT_CONFIGURATION_FILE, getResultDirectoryName)

So -r stops working the moment that directory is cleaned up, even though the
run log still holds every byte of it. This service writes it back.

This is the ONLY component of the run log that can write to Results/. The
recorder and the query API both mount it read-only and have no business
touching it; keeping the one writer in its own container is what makes that
claim checkable.

What it will not do
-------------------
* overwrite. If Results/Run_N already exists it refuses, full stop - a run
  directory on disk is real data and this is not the thing that gets to
  decide it is stale. Move it aside yourself if you mean to replace it.
* leave a half-restored run behind. Files go into a temporary directory and
  are renamed into place only once they are all written and their sha256
  matches what was recorded, so Results/Run_N either does not exist or is
  complete. A partially written Configuration.xml that -r then read would be
  the worst outcome available.
* write anywhere but Results/Run_<digits>. The run number is an integer and
  every filename is reduced to its basename.
* bring back Results.root. It was never stored - by design, it is the bulk of
  a run and it is large. A restored run can be rerun and re-analysed; it does
  not get its old ROOT file back.

    in   runlog/commands/restore  {"id", "op": "restore"|"disk", "run": N}
    out  runlog/result            the same envelope api.py uses
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

import gridfs
import paho.mqtt.client as mqtt
from pymongo import MongoClient
from pymongo.errors import PyMongoError

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("runlog-restore")

MQTT_BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://mongo:27017")
MONGO_DB = os.environ.get("MONGO_DB", "tracker_dcs")
RESULTS_DIR = Path(os.environ.get("RESULTS_DIR", "/data/Results"))

TOPIC_COMMAND = "runlog/commands/restore"
TOPIC_RESULT = "runlog/result"
HEARTBEAT = "/tmp/runlog_restore.alive"
HEARTBEAT_INTERVAL = 30

# The one file runCalibration -r actually opens.
NEEDED_BY_RERUN = "Configuration.xml"
RUN_DIR = "Run_{}"


def sha256_of(path: Path, chunk=1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def run_number(value) -> int:
    n = int(value)                      # raises for anything else
    if n < 0:
        raise ValueError(f"not a run number: {value!r}")
    return n


def target_dir(n: int) -> Path:
    """Results/Run_<n>, proven to sit directly inside RESULTS_DIR."""
    path = (RESULTS_DIR / RUN_DIR.format(n)).resolve()
    root = RESULTS_DIR.resolve()
    if path.parent != root:
        raise ValueError(f"refusing to write outside {root}: {path}")
    return path


def safe_name(name: str) -> str:
    base = os.path.basename(name or "")
    if not base or base in (".", "..") or "/" in base or "\\" in base:
        raise ValueError(f"unsafe filename in the log: {name!r}")
    return base


class Restorer:
    def __init__(self):
        self.db = None
        self.coll = None
        self.fs = None
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def connect_mongo(self) -> bool:
        try:
            client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
            client.admin.command("ping")
            self.db = client[MONGO_DB]
            self.coll = self.db["runs"]
            self.fs = gridfs.GridFS(self.db)
            log.info("connected to %s/%s", MONGO_URI, MONGO_DB)
            return True
        except PyMongoError as e:
            log.warning("mongo unavailable (%s)", e)
            self.db = self.coll = self.fs = None
            return False

    def need_mongo(self):
        if self.coll is None and not self.connect_mongo():
            raise RuntimeError("the run log database is not reachable")
        return self.coll

    # ------------------------------------------------------------------ ops
    def op_disk(self, req):
        """Is this run still on disk, and could -r use it?"""
        n = run_number(req.get("run"))
        path = target_dir(n)
        present = path.is_dir()
        config = path / NEEDED_BY_RERUN
        files = sorted(p.name for p in path.iterdir()) if present else []
        return {
            "run": n,
            "dir": str(path),
            "present": present,
            "rerunnable": config.is_file(),
            "n_files": len(files),
            "needed_by_rerun": NEEDED_BY_RERUN,
        }

    def op_restore(self, req):
        n = run_number(req.get("run"))
        dest = target_dir(n)
        coll = self.need_mongo()

        if dest.exists():
            raise FileExistsError(
                f"{dest} already exists; this will not overwrite a run "
                f"directory. Move it aside first if you mean to replace it.")

        doc = coll.find_one({"run": n}, {"outputs": 1, "run": 1})
        if not doc:
            raise LookupError(f"no run {n} in the log")
        stored = [f for f in (doc.get("outputs") or {}).get("files") or []
                  if f.get("stored") and f.get("gridfs_id")]
        if not stored:
            raise LookupError(f"run {n} has no stored files to put back")

        names = {safe_name(f["name"]) for f in stored}
        if NEEDED_BY_RERUN not in names:
            log.warning("run %s has no %s; -r will not work on it",
                        n, NEEDED_BY_RERUN)

        # Build it under a temporary name, so Run_N never exists half-written.
        staging = dest.with_name(dest.name + f".restoring.{os.getpid()}")
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)

        written, mismatched = [], []
        try:
            for f in stored:
                name = safe_name(f["name"])
                out = staging / name
                with self.fs.get(f["gridfs_id"]) as src, open(out, "wb") as fh:
                    shutil.copyfileobj(src, fh)
                got = sha256_of(out)
                if f.get("sha256") and got != f["sha256"]:
                    mismatched.append(name)
                written.append({"name": name, "bytes": out.stat().st_size})

            if mismatched:
                raise IOError("sha256 mismatch after writing: "
                              + ", ".join(sorted(mismatched)[:5]))

            # Last moment something else could have created it.
            if dest.exists():
                raise FileExistsError(f"{dest} appeared while restoring")
            staging.rename(dest)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        root = (doc.get("outputs") or {}).get("root") or {}
        log.info("restored run %s: %d file(s) into %s", n, len(written), dest)
        return {
            "run": n,
            "dir": str(dest),
            "restored": len(written),
            "bytes": sum(w["bytes"] for w in written),
            "rerunnable": (dest / NEEDED_BY_RERUN).is_file(),
            "root_not_restored": root.get("name") or "Results.root",
            "note": ("Results.root was never stored, so it is not back. "
                     "The configuration -r needs is."),
        }

    OPS = {"restore": op_restore, "disk": op_disk}

    # ----------------------------------------------------------------- mqtt
    def on_connect(self, client, userdata, flags, rc, properties=None):
        log.info("connected to broker rc=%s", rc)
        client.subscribe(TOPIC_COMMAND, 0)

    def on_message(self, client, userdata, msg):
        rid = op = None
        try:
            req = json.loads(msg.payload.decode())
            if not isinstance(req, dict):
                raise ValueError("expected a JSON object")
            rid, op = req.get("id"), req.get("op")
            handler = self.OPS.get(op)
            if handler is None:
                raise ValueError(f"no such op {op!r}; have {sorted(self.OPS)}")
            # One restore at a time: two at once on the same run would race
            # on the rename.
            with self.lock:
                data = handler(self, req)
            reply = {"id": rid, "op": op, "ok": True, "data": data}
        except Exception as e:
            log.warning("%r failed: %s", op, e)
            reply = {"id": rid, "op": op, "ok": False,
                     "error": f"{type(e).__name__}: {e}"}
            if isinstance(e, PyMongoError):
                self.coll = None
        try:
            client.publish(TOPIC_RESULT, json.dumps(reply, default=str), qos=0)
        except Exception:
            log.exception("could not publish the reply to %r", op)

    def heartbeat(self, client):
        while not self.stop.wait(HEARTBEAT_INTERVAL):
            if client.is_connected():
                Path(HEARTBEAT).touch()

    def serve(self):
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


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--serve", action="store_true",
                    help="listen on MQTT (the container's default)")
    ap.add_argument("--run", type=int, help="restore this run, then exit")
    ap.add_argument("--disk", type=int, help="report on this run, then exit")
    a = ap.parse_args()

    r = Restorer()
    if a.serve:
        return r.serve()
    if a.disk is None and a.run is None:
        ap.error("say --serve, --run N or --disk N")

    # An operator at a prompt wants a sentence, not a traceback.
    try:
        out = (r.op_disk({"run": a.disk}) if a.disk is not None
               else r.op_restore({"run": a.run}))
    except Exception as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
