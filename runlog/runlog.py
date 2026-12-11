#!/usr/bin/env python3
"""Record every Ph2_ACF run into MongoDB, by listening to MQTT.

This service is SUBSCRIBE-ONLY. It never publishes to any topic, so it can
neither start a test nor touch the CAEN crate, and it mounts the results
read-only. If Mongo is down or this container is stopped, runs carry on
exactly as before - the log is lossy, the DAQ is not.

It learns about a run from the traffic that already exists:

    ph2_acf/commands/#      the request: fc7_id, xml_file, calibration
    ph2_acf/output/<fc7>    start / line / end / error  (daq_lyon.py:90)
    cablingmap/output       which sector spec produced the configs
    tracker_dcs/shift       retained: who is on shift, and on which bench

The shift topic is RETAINED, which is what makes it usable here: this service
restarts, the dashboard restarts, and the broker hands whoever asks the last
value either way. The recorder stamps the shift that was in force when the run
STARTED, not when it finished, so a long run is attributed to the person who
launched it.

A retained value also goes stale silently, which is the real failure mode - not
a blank operator, but yesterday's operator quietly attached to today's runs. So
anything older than SHIFT_MAX_AGE_H is treated as unset. An unattributed run is
a correct record; a confidently wrong one is not.

Run directories are matched to the Run N started banner in each FC7's own
output stream. Directory creation order cannot identify concurrent runs.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

import gridfs
import paho.mqtt.client as mqtt
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from ingest import build_document, ensure_indexes, utcnow

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("runlog")

MQTT_BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://mongo:27017")
MONGO_DB = os.environ.get("MONGO_DB", "tracker_dcs")

RESULTS_DIR = Path(os.environ.get("RESULTS_DIR", "/data/Results"))
RESULTS_HOST_PREFIX = os.environ.get("RESULTS_HOST_PREFIX") or None
SETTINGS_DIR = Path(os.environ.get("SETTINGS_DIR", "/data/settings"))
CONFIG_FILES_DIR = Path(os.environ.get("CONFIG_FILES_DIR", "/data/config_files"))
STAGING_DIR = Path(os.environ.get("STAGING_DIR", "/data/config_staging"))

HEARTBEAT = "/tmp/runlog.alive"
HEARTBEAT_INTERVAL = 30
SETTLE_SECONDS = float(os.environ.get("SETTLE_SECONDS", "10"))

COMMAND_WILDCARD = "ph2_acf/commands/#"
OUTPUT_WILDCARD = "ph2_acf/output/#"
CABLINGMAP_OUTPUT = "cablingmap/output"
SHIFT_TOPIC = "tracker_dcs/shift"
DEE_TOPIC = "tracker_dcs/dee"

# The test centre. Deliberately configuration and not a dashboard field: it is
# the same for every run on this host, so making someone retype it per shift
# would only create ways for it to be wrong.
SITE = os.environ.get("SITE") or None

# How long a retained shift message is believed. Past this the run is recorded
# with no operator rather than with a stale one.
SHIFT_MAX_AGE_H = float(os.environ.get("SHIFT_MAX_AGE_H", "12"))


ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
RUN_STARTED_RE = re.compile(r"\bRun (\d+) started\s*$")


def reported_run_number(lines):
    """Use only this job's explicit allocation banner; never guess by mtime."""
    numbers = set()
    for line in lines:
        match = RUN_STARTED_RE.search(ANSI_SGR_RE.sub("", line).strip())
        if match:
            numbers.add(int(match.group(1)))
    if len(numbers) > 1:
        raise ValueError(f"conflicting run numbers in one FC7 stream: {sorted(numbers)}")
    return next(iter(numbers)) if numbers else None


class RunLogger:
    def __init__(self):
        self.lock = threading.Lock()
        self.context_write_lock = threading.Lock()
        self.pending_request = {}     # fc7_id -> last command payload
        self.open_runs = {}           # fc7_id -> in-flight record
        self.sector = None            # last cablingmap generation spec
        self.shift = {}               # retained tracker_dcs/shift
        self.dee = {}                 # retained tracker_dcs/dee
        self.mongo = None
        self.coll = None
        self.context_coll = None
        self.fs = None
        self.stop = threading.Event()

    # ---------------------------------------------------------------- mongo
    def connect_mongo(self):
        """Connect, but never die trying. A log that takes the DAQ down with
        it is worse than no log."""
        try:
            client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
            client.admin.command("ping")
            db = client[MONGO_DB]
            self.mongo, self.coll, self.fs = client, db["runs"], gridfs.GridFS(db)
            self.context_coll = db["context"]
            ensure_indexes(self.coll)
            log.info("connected to %s/%s", MONGO_URI, MONGO_DB)
            return True
        except PyMongoError as e:
            log.warning("mongo unavailable (%s); will retry", e)
            self.mongo = self.coll = self.context_coll = self.fs = None
            return False

    def store(self, doc):
        if self.coll is None and not self.connect_mongo():
            self._spool(doc)
            return
        try:
            res = self.coll.insert_one(doc)
            log.info("stored run %s as %s (%d file(s) in GridFS)",
                     doc.get("run"), res.inserted_id,
                     len(doc.get("outputs", {}).get("files", [])))
        except PyMongoError as e:
            log.error("insert failed (%s); spooling to disk", e)
            self.coll = None
            self._spool(doc)

    def store_context(self):
        """Keep the most recent entered setup metadata in MongoDB."""
        # Serialise writes so a slow older update cannot overwrite a newer one.
        with self.context_write_lock:
            with self.lock:
                shift = dict(self.shift)
                dee = dict(self.dee)
            if self.context_coll is None and not self.connect_mongo():
                return
            try:
                self.context_coll.update_one(
                    {"_id": "current"}, {"$set": {
                        "operator": shift.get("operator") or None,
                        "station": shift.get("station") or None,
                        "location": SITE,
                        "shift_set_at": shift.get("since") or None,
                        "dee_identifier": dee.get("identifier") or None,
                        "dee_set_at": dee.get("since") or None,
                        "updated_at": utcnow(),
                    }}, upsert=True)
            except PyMongoError as exc:
                log.warning("could not store setup context: %s", exc)
                self.context_coll = None

    def _spool(self, doc):
        """Mongo is down: keep the metadata rather than lose the run."""
        spool = Path("/tmp/runlog_spool")
        spool.mkdir(exist_ok=True)
        slim = {k: v for k, v in doc.items() if k != "outputs"}
        slim["outputs"] = {"dir": doc.get("outputs", {}).get("dir")}
        name = f"run_{doc.get('run') or int(time.time())}.json"
        (spool / name).write_text(json.dumps(slim, default=str, indent=2))
        log.warning("spooled %s - reingest with backfill.py once mongo is up",
                    spool / name)

    # ----------------------------------------------------------------- mqtt
    def on_connect(self, client, userdata, flags, rc, properties=None):
        log.info("connected to broker rc=%s", rc)
        client.subscribe([(COMMAND_WILDCARD, 0), (OUTPUT_WILDCARD, 0),
                          (CABLINGMAP_OUTPUT, 0), (SHIFT_TOPIC, 0),
                          (DEE_TOPIC, 0)])

    def on_message(self, client, userdata, msg):
        try:
            self._handle(msg)
        except Exception:
            log.exception("while handling %s", msg.topic)

    def _handle(self, msg):
        topic = msg.topic
        try:
            payload = json.loads(msg.payload.decode())
        except (ValueError, UnicodeDecodeError):
            return

        if topic == SHIFT_TOPIC:
            if isinstance(payload, dict):
                with self.lock:
                    self.shift = payload
                threading.Thread(target=self.store_context, daemon=True).start()
                log.info("shift: operator=%r station=%r since=%r",
                         payload.get("operator"), payload.get("station"),
                         payload.get("since"))
            return

        if topic == DEE_TOPIC:
            if isinstance(payload, dict):
                with self.lock:
                    self.dee = payload
                threading.Thread(target=self.store_context, daemon=True).start()
                log.info("dee: identifier=%r since=%r",
                         payload.get("identifier"), payload.get("since"))
            return

        if topic == CABLINGMAP_OUTPUT:
            if isinstance(payload, dict) and payload.get("event") == "start":
                self.sector = payload.get("spec")
            return

        if topic.startswith("ph2_acf/commands/"):
            if isinstance(payload, dict) and payload.get("fc7_id"):
                with self.lock:
                    self.pending_request[payload["fc7_id"]] = {
                        **payload, "topic": topic, "received": utcnow()}
            return

        if not topic.startswith("ph2_acf/output/"):
            return
        fc7 = topic.rsplit("/", 1)[-1]
        event = payload.get("event")

        if event == "start":
            with self.lock:
                shift = self.current_shift()
                dee = self.current_dee()
                self.open_runs[fc7] = {
                    "started": utcnow(),
                    "request": self.pending_request.pop(fc7, {}),
                    "sector": self.sector,
                    "shift": shift,
                    "dee": dee,
                    "lines": [],
                }
            log.info("run opened on %s (operator=%r station=%r)", fc7,
                     shift.get("operator"), shift.get("station"))
        elif event == "line":
            with self.lock:
                rec = self.open_runs.get(fc7)
                if rec is not None:
                    rec["lines"].append(payload.get("line", ""))
        elif event in ("end", "error"):
            with self.lock:
                rec = self.open_runs.pop(fc7, None)
            if rec is None:
                log.info("%s on %s with no open run - ignored", event, fc7)
                return
            rec["ended"] = utcnow()
            rec["status"] = "ok" if event == "end" else "error"
            rec["lines"].append(payload.get("line", ""))
            threading.Thread(target=self._finalise, args=(fc7, rec),
                             daemon=True).start()

    # ---------------------------------------------------------------- shift
    def current_shift(self):
        """Who is on shift, or {} if nobody is or the answer is too old.

        Callers hold self.lock. Returns a copy, so a run keeps the shift it
        started under even if someone changes it mid-run.
        """
        shift = self.shift or {}
        operator = (shift.get("operator") or "").strip()
        station = (shift.get("station") or "").strip()
        if not operator and not station:
            return {}

        since = shift.get("since")
        if since:
            try:
                set_at = datetime.datetime.fromisoformat(
                    str(since).replace("Z", "+00:00"))
                if set_at.tzinfo is None:
                    set_at = set_at.replace(tzinfo=datetime.timezone.utc)
                age_h = (utcnow() - set_at).total_seconds() / 3600.0
            except ValueError:
                log.warning("shift has an unparseable timestamp %r; ignoring it",
                            since)
                return {}
            if age_h > SHIFT_MAX_AGE_H:
                log.warning("shift is %.1f h old (limit %.1f); recording this "
                            "run with no operator", age_h, SHIFT_MAX_AGE_H)
                return {}
        else:
            # No timestamp means there is no way to tell stale from current.
            log.warning("shift carries no 'since'; ignoring it")
            return {}

        return {"operator": operator or None, "station": station or None,
                "since": since}

    def current_dee(self):
        """Return the recently entered Dee identifier, or an empty dict."""
        dee = self.dee or {}
        identifier = str(dee.get("identifier") or "").strip()
        since = dee.get("since")
        if not identifier or not since:
            return {}
        try:
            set_at = datetime.datetime.fromisoformat(
                str(since).replace("Z", "+00:00"))
            if set_at.tzinfo is None:
                set_at = set_at.replace(tzinfo=datetime.timezone.utc)
            age_h = (utcnow() - set_at).total_seconds() / 3600.0
        except ValueError:
            return {}
        if age_h > SHIFT_MAX_AGE_H:
            return {}
        return {"identifier": identifier, "since": since}

    # ------------------------------------------------------------- finalise
    @staticmethod
    def _snapshot():
        try:
            return {p.name for p in RESULTS_DIR.iterdir() if p.is_dir()}
        except OSError:
            return set()

    def _finalise(self, fc7, rec):
        # Ph2_ACF is still flushing when the completion marker appears.
        time.sleep(SETTLE_SECONDS)

        run_dir = None
        identity_note = None
        try:
            run_number = reported_run_number(rec["lines"])
        except ValueError as exc:
            run_number = None
            identity_note = str(exc)
        if run_number is not None:
            candidate = RESULTS_DIR / f"Run_{run_number}"
            if candidate.is_dir():
                run_dir = candidate
            else:
                identity_note = f"Reported Run_{run_number}, but its results directory is missing"
        elif identity_note is None:
            identity_note = "No run-allocation banner received; no results directory inferred"
        if identity_note:
            log.warning("%s: %s", fc7, identity_note)

        req = rec["request"] or {}
        xml_name = req.get("xml_file")
        xml_path = None
        if xml_name:
            cand = SETTINGS_DIR / Path(xml_name).name
            xml_path = cand if cand.is_file() else None

        dcs_path = None
        for cand in (STAGING_DIR / "dcs.yaml", CONFIG_FILES_DIR / "dcs.yaml"):
            if cand.is_file():
                dcs_path = cand
                break

        doc = build_document(
            run_dir, self.fs, request=req, log_lines=rec["lines"],
            started=rec["started"], ended=rec["ended"], status=rec["status"],
            xml_path=xml_path, dcs_path=dcs_path, sector=rec["sector"],
            host_prefix=RESULTS_HOST_PREFIX,
            shift=rec.get("shift"), dee=rec.get("dee"), location=SITE)
        doc["fc7_id"] = fc7
        doc["run"] = run_number
        doc["run_identity_source"] = "ph2acf_start_banner" if run_number is not None else "unresolved"
        if identity_note:
            doc["note"] = identity_note
        self.store(doc)

    # ------------------------------------------------------------ heartbeat
    def heartbeat(self, client):
        while not self.stop.wait(HEARTBEAT_INTERVAL):
            if client.is_connected():
                Path(HEARTBEAT).touch()

    # ----------------------------------------------------------------- main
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
    sys.exit(RunLogger().run())
