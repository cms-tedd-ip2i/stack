#!/usr/bin/env python3
"""Tests for operator / station / location on the run document.

No Mongo and no broker: the shift logic is pure, and build_document is called
with fs=None so it stores no bytes.

    docker compose -f docker-compose.runlog.yml -p runlog \
        run --rm --entrypoint python backfill /opt/runlog/shifttest.py
"""
from __future__ import annotations

import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import runlog as rl                                       # noqa: E402
from ingest import build_document, ensure_indexes         # noqa: E402


def iso(hours_ago: float) -> str:
    when = rl.utcnow() - datetime.timedelta(hours=hours_ago)
    return when.isoformat().replace("+00:00", "Z")


def logger(shift=None):
    lg = rl.RunLogger()
    lg.shift = shift if shift is not None else {}
    return lg


class Shift(unittest.TestCase):
    def test_fresh_shift_is_used(self):
        lg = logger({"operator": "A. Purohit", "station": "cold box",
                     "since": iso(0.5)})
        self.assertEqual(lg.current_shift()["operator"], "A. Purohit")
        self.assertEqual(lg.current_shift()["station"], "cold box")

    def test_nothing_set_is_empty(self):
        self.assertEqual(logger().current_shift(), {})
        self.assertEqual(logger({"since": iso(0.1)}).current_shift(), {})
        self.assertEqual(
            logger({"operator": "   ", "station": "", "since": iso(0.1)})
            .current_shift(), {})

    def test_stale_shift_is_dropped(self):
        lg = logger({"operator": "A. Purohit", "since": iso(13)})
        self.assertEqual(lg.current_shift(), {},
                         "a 13 h old shift must not be attributed")

    def test_the_limit_is_inclusive_enough_to_be_useful(self):
        lg = logger({"operator": "A. Purohit", "since": iso(11.9)})
        self.assertEqual(lg.current_shift()["operator"], "A. Purohit")

    def test_no_timestamp_is_dropped(self):
        # Without `since` there is no way to tell current from last week's.
        lg = logger({"operator": "A. Purohit"})
        self.assertEqual(lg.current_shift(), {})

    def test_unparseable_timestamp_is_dropped(self):
        lg = logger({"operator": "A. Purohit", "since": "last tuesday"})
        self.assertEqual(lg.current_shift(), {})

    def test_naive_timestamp_is_read_as_utc(self):
        naive = (rl.utcnow() - datetime.timedelta(hours=1)).replace(
            tzinfo=None).isoformat()
        lg = logger({"operator": "A. Purohit", "since": naive})
        self.assertEqual(lg.current_shift()["operator"], "A. Purohit")

    def test_whitespace_is_trimmed(self):
        lg = logger({"operator": "  A. Purohit  ", "station": " bench 2 ",
                     "since": iso(1)})
        got = lg.current_shift()
        self.assertEqual(got["operator"], "A. Purohit")
        self.assertEqual(got["station"], "bench 2")

    def test_operator_alone_is_enough(self):
        lg = logger({"operator": "A. Purohit", "since": iso(1)})
        self.assertEqual(lg.current_shift()["operator"], "A. Purohit")
        self.assertIsNone(lg.current_shift()["station"])

    def test_current_context_is_written_with_dee_and_shift(self):
        calls = []

        class FakeCollection:
            def update_one(self, query, update, upsert=False):
                calls.append((query, update, upsert))

        lg = logger({"operator": "A. Purohit", "station": "LyoCMSMu03",
                     "since": iso(0)})
        lg.dee = {"identifier": "DEE-123", "since": iso(0)}
        lg.context_coll = FakeCollection()
        lg.store_context()
        self.assertEqual(calls[0][0], {"_id": "current"})
        self.assertTrue(calls[0][2])
        saved = calls[0][1]["$set"]
        self.assertEqual(saved["operator"], "A. Purohit")
        self.assertEqual(saved["station"], "LyoCMSMu03")
        self.assertEqual(saved["dee_identifier"], "DEE-123")

    def test_dee_is_snapshotted_separately_from_shift(self):
        lg = logger({"operator": "First", "since": iso(1)})
        lg.dee = {"identifier": "DEE-123", "since": iso(0)}
        self.assertEqual(lg.current_dee()["identifier"], "DEE-123")
        self.assertEqual(lg.current_shift()["operator"], "First")
        lg.dee = {"identifier": "DEE-456", "since": iso(0)}
        self.assertEqual(lg.current_dee()["identifier"], "DEE-456")

    def test_stale_dee_is_not_attached_to_a_run(self):
        lg = logger()
        lg.dee = {"identifier": "OLD-DEE", "since": iso(13)}
        self.assertEqual(lg.current_dee(), {})

    def test_the_run_keeps_the_shift_it_started_under(self):
        lg = logger({"operator": "First", "since": iso(1)})
        captured = lg.current_shift()
        lg.shift = {"operator": "Second", "since": iso(0)}
        self.assertEqual(captured["operator"], "First",
                         "changing shift mid-run must not rewrite the run")


class ShiftMessage(unittest.TestCase):
    """The retained message reaching the recorder over MQTT."""

    class FakeMsg:
        def __init__(self, topic, payload):
            self.topic = topic
            self.payload = json.dumps(payload).encode()

    def test_the_topic_sets_the_shift(self):
        lg = rl.RunLogger()
        body = {"operator": "A. Purohit", "station": "cold box",
                "since": iso(0)}
        lg._handle(self.FakeMsg(rl.SHIFT_TOPIC, body))
        self.assertEqual(lg.shift["operator"], "A. Purohit")

    def test_a_non_dict_payload_is_ignored(self):
        lg = logger({"operator": "A. Purohit", "since": iso(0)})
        lg._handle(self.FakeMsg(rl.SHIFT_TOPIC, ["nonsense"]))
        self.assertEqual(lg.shift["operator"], "A. Purohit",
                         "a bad message must not clear a good shift")

    def test_dee_message_is_received(self):
        lg = rl.RunLogger()
        lg._handle(self.FakeMsg(rl.DEE_TOPIC,
                                {"identifier": "DEE-123", "since": iso(0)}))
        self.assertEqual(lg.dee["identifier"], "DEE-123")

    def test_the_shift_topic_is_subscribed(self):
        seen = {}

        class FakeClient:
            def subscribe(self, topics):
                seen["topics"] = [t for t, _ in topics]

        rl.RunLogger().on_connect(FakeClient(), None, None, 0)
        self.assertIn(rl.SHIFT_TOPIC, seen["topics"])
        self.assertIn(rl.DEE_TOPIC, seen["topics"])


class Document(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "Run_999"
        self.run_dir.mkdir()
        (self.run_dir / "Configuration.xml").write_text(
            '<HwDescription><BeBoard Id="0" '
            'connectionId="board" fpgaconfig="x" '
            'eventType="VR"/></HwDescription>')

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, **kw):
        return build_document(self.run_dir, None, **kw)

    def test_dee_identifier_is_top_level(self):
        doc = self.build(dee={"identifier": "DEE-123",
                              "since": "2026-12-11T12:00:00Z"})
        self.assertEqual(doc["dee_identifier"], "DEE-123")
        self.assertEqual(doc["dee_set_at"], "2026-12-11T12:00:00Z")

    def test_fields_are_top_level(self):
        doc = self.build(shift={"operator": "A. Purohit", "station": "cold box",
                                "since": "2026-12-08T22:00:00Z"},
                         location="IP2I Lyon")
        self.assertEqual(doc["operator"], "A. Purohit")
        self.assertEqual(doc["station"], "cold box")
        self.assertEqual(doc["location"], "IP2I Lyon")
        self.assertEqual(doc["shift_set_at"], "2026-12-08T22:00:00Z")

    def test_an_unattributed_run_is_null_not_missing(self):
        doc = self.build()
        for key in ("operator", "station", "location", "shift_set_at"):
            self.assertIn(key, doc, f"{key} must always be present")
            self.assertIsNone(doc[key])

    def test_empty_strings_become_null(self):
        doc = self.build(shift={"operator": "", "station": None}, location="")
        self.assertIsNone(doc["operator"])
        self.assertIsNone(doc["station"])
        self.assertIsNone(doc["location"])

    def test_location_without_an_operator(self):
        # What a backfilled run looks like.
        doc = self.build(shift=None, location="IP2I Lyon")
        self.assertIsNone(doc["operator"])
        self.assertEqual(doc["location"], "IP2I Lyon")

    def test_nothing_else_moved(self):
        doc = self.build(shift={"operator": "x", "since": iso(0)})
        for key in ("run", "status", "day", "request", "sector", "modules",
                    "config", "log", "outputs", "ingested_at"):
            self.assertIn(key, doc)
        self.assertEqual(doc["run"], 999)


class Indexes(unittest.TestCase):
    def test_the_new_fields_are_indexed(self):
        made = []

        class FakeColl:
            def create_index(self, key):
                made.append(key)

        ensure_indexes(FakeColl())
        for key in ("operator", "station", "location"):
            self.assertIn(key, made, f"{key} needs an index to be queryable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
