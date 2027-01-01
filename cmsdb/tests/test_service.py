"""Checks for the MQTT service's logic, with Mongo and the broker stubbed.

Covers the two properties that matter most and cannot be seen by reading the
record or payload modules alone: that measurements join to parts by POSITION,
and that a caller cannot supply or override a serial number.

Run:  python3 -m cmsdb.tests.test_service
"""

import json
import os
import tempfile

from .make_fixture import DEE_BARCODE, DEE_SERIAL, build

_checks = 0
_failures = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _failures.append(label)


def expect_raises(exc, fn, label):
    global _checks
    _checks += 1
    try:
        fn()
    except exc:
        return
    except Exception as e:  # noqa: BLE001
        _failures.append(f"{label} (raised {type(e).__name__}: {e})")
        return
    _failures.append(f"{label} (did not raise)")


class FakeResult:
    def __init__(self, oid):
        self.inserted_id = oid


class FakeCollection:
    """Just enough of a pymongo collection for these operations."""

    def __init__(self):
        self.docs = []

    def create_index(self, *_a, **_k):
        return "idx"

    def insert_one(self, doc):
        oid = f"{len(self.docs):024d}"
        doc = dict(doc)
        doc["_id"] = oid
        self.docs.append(doc)
        return FakeResult(oid)


class FakeClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload, qos=0):
        self.published.append((topic, json.loads(payload)))

    def subscribe(self, *_a, **_k):
        pass

    def is_connected(self):
        return True


def main():
    tmp = tempfile.mkdtemp(prefix="cmsdb-svc-")
    fixture = build(os.path.join(tmp, "fixture.db"))
    os.environ["CMSDB_PARTS_DB"] = fixture
    os.environ["CMSDB_PARTS_BACKEND"] = "mock"

    # Imported after the environment is set, so open_parts() finds the fixture.
    from ..service import Service

    svc = Service()
    svc.coll = FakeCollection()

    RUN = {"run_number": 1234, "calibration": "pedenoise"}

    # --- dee ---------------------------------------------------------------
    d = svc.op_dee({"key": DEE_BARCODE})
    check(d["dee"]["serial_number"] == DEE_SERIAL, "op_dee finds the Dee")
    check(d["module_count"] == 9, "op_dee reports nine modules")
    check(d["serials_are_real"] is False, "op_dee flags mock serials")
    check(svc.op_dee({"barcode": DEE_BARCODE})["module_count"] == 9,
          "op_dee accepts 'barcode' too")
    expect_raises(ValueError, lambda: svc.op_dee({}), "op_dee needs a key")
    expect_raises(ValueError, lambda: svc.op_dee({"key": "  "}), "blank key refused")

    # --- gaps --------------------------------------------------------------
    g = svc.op_gaps({})
    check(g["ready_to_upload"] is False, "op_gaps says not ready")
    check(bool(g["unmapped"]), "op_gaps lists unmapped columns")

    # --- record, happy path --------------------------------------------------
    res = svc.op_record({
        "dee_key": DEE_BARCODE,
        "run": RUN,
        "measurements": {
            "7-12": {"sensor_temp_degc": -18.4, "ch_dead": 3},
            "15-26": {"sensor_temp_degc": -17.9, "ch_dead": 0},
        },
        "environment": {"chamber_temp_degc": -22.0, "humidity_pct": 1.2},
        "operator": "ap",
    })
    check(res["module_count"] == 2, "records the two measured modules")
    check(res["state"] == "local_only", "stored as local_only, not pretend-uploaded")
    check(res["serials_are_real"] is False, "record knows its serials are generated")
    check("environment" in res["local_only"], "reports environment as unuploadable")
    check(len(svc.coll.docs) == 1, "one document stored")

    doc = svc.coll.docs[0]
    check(doc["parts_backend"] == "mock", "backend recorded on the document")
    check(doc["dee"]["serial_number"] == DEE_SERIAL, "Dee recorded")
    check(doc["operator"] == "ap", "operator recorded")
    check(doc["environment"]["humidity_pct"] == 1.2, "humidity stored")
    serials = sorted(m["serial_number"] for m in doc["modules"])
    check(serials == ["10006_serial", "40014_serial"],
          f"serials came from the parts lookup (got {serials})")
    by_serial = {m["serial_number"]: m for m in doc["modules"]}
    check(by_serial["40014_serial"]["position"] == "7-12", "position preserved")
    check(by_serial["40014_serial"]["kind_of_part"] == "PS Module", "kind from parts")
    check(by_serial["40014_serial"]["sensor_temp_degc"] == -18.4, "measurement merged")
    check(by_serial["10006_serial"]["ch_dead"] == 0, "zero dead channels stored")
    check(
        all("humidity_pct" not in m for m in doc["modules"]),
        "per-run environment not copied onto modules",
    )

    # --- a caller cannot supply identity --------------------------------------
    svc.coll = FakeCollection()
    svc.op_record({
        "dee_key": DEE_BARCODE,
        "run": RUN,
        "measurements": {
            "7-12": {
                "sensor_temp_degc": -1.0,
                # All of these must be ignored: identity comes from the
                # database, never from whoever sent the message.
                "serial_number": "ATTACKER_SERIAL",
                "kind_of_part": "2S Module",
                "barcode": "NOPE",
                "position": "9-99",
            }
        },
    })
    m = svc.coll.docs[0]["modules"][0]
    check(m["serial_number"] == "40014_serial", "caller cannot set the serial")
    check(m["kind_of_part"] == "PS Module", "caller cannot set the kind")
    # NB "40014BARCO" in the live sqlite3 -column output was that column
    # truncated to ten characters, not the stored value.
    check(m["barcode"] == "40014_serialBARCO", "caller cannot set the barcode")
    check(m["position"] == "7-12", "caller cannot set the position")
    check(m["sensor_temp_degc"] == -1.0, "the measurement itself still lands")

    # --- record, refusals ------------------------------------------------------
    svc.coll = FakeCollection()
    expect_raises(
        ValueError,
        lambda: svc.op_record({"run": RUN, "measurements": {"7-12": {}}}),
        "record needs a Dee",
    )
    expect_raises(
        ValueError,
        lambda: svc.op_record({"dee_key": DEE_BARCODE, "run": RUN, "measurements": {}}),
        "record refuses empty measurements",
    )
    expect_raises(
        ValueError,
        lambda: svc.op_record(
            {"dee_key": DEE_BARCODE, "run": RUN, "measurements": []}
        ),
        "measurements must be an object",
    )
    expect_raises(
        ValueError,
        lambda: svc.op_record(
            {"dee_key": DEE_BARCODE, "run": RUN,
             "measurements": {"7-12": "not an object"}}
        ),
        "per-position values must be an object",
    )
    # A position that is not on this Dee must be an error, never skipped: the
    # run cannot produce that measurement again.
    expect_raises(
        ValueError,
        lambda: svc.op_record(
            {"dee_key": DEE_BARCODE, "run": RUN,
             "measurements": {"7-12": {"ch_dead": 1}, "99-99": {"ch_dead": 2}}}
        ),
        "unknown position refused, not silently dropped",
    )
    expect_raises(
        ValueError,
        lambda: svc.op_record(
            {"dee_key": DEE_BARCODE, "measurements": {"7-12": {"ch_dead": 1}}}
        ),
        "record needs a run number",
    )
    check(len(svc.coll.docs) == 0, "nothing stored when a request is refused")

    # The error should say what the Dee actually has, so the operator can fix it.
    try:
        svc.op_record({"dee_key": DEE_BARCODE, "run": RUN,
                       "measurements": {"99-99": {"ch_dead": 2}}})
        msg = ""
    except ValueError as e:
        msg = str(e)
    check("7-12" in msg and "15-26" in msg,
          "the refusal lists the positions that are integrated")

    # --- the reply envelope -------------------------------------------------
    class Msg:
        def __init__(self, obj):
            self.payload = json.dumps(obj).encode()

    client = FakeClient()
    svc.on_message(client, None, Msg({"id": "t1", "op": "gaps"}))
    topic, reply = client.published[-1]
    check(topic == "cmsdb/result", "replies on cmsdb/result")
    check(reply["id"] == "t1", "reply carries the token back")
    check(reply["ok"] is True, "gaps succeeds")
    check(reply["op"] == "gaps", "reply names the op")

    svc.on_message(client, None, Msg({"id": "t2", "op": "nonsense"}))
    _topic, reply = client.published[-1]
    check(reply["ok"] is False, "unknown op fails")
    check("no such op" in reply["error"], "error says the op is unknown")
    check("gaps" in reply["error"], "error lists the ops that exist")
    check(reply["id"] == "t2", "failed reply still carries the token")

    svc.on_message(client, None, Msg({"id": "t3", "op": "dee"}))
    _topic, reply = client.published[-1]
    check(reply["ok"] is False, "a handler error becomes a failed reply")

    client.published.clear()
    svc.on_message(client, None, type("M", (), {"payload": b"not json"})())
    check(len(client.published) == 1, "malformed JSON still gets a reply")
    check(client.published[0][1]["ok"] is False, "malformed JSON replies not-ok")

    print(f"{_checks - len(_failures)}/{_checks} checks passed")
    for f in _failures:
        print(f"  FAIL: {f}")
    return 1 if _failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
