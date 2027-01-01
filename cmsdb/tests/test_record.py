"""Checks for record building and the CMS projection.  Pure; no database, no network.

Run:  python3 -m cmsdb.tests.test_record
"""

from ..payload import (
    CMS_TEST_RESULT_COLUMNS,
    MODULE_MAPPING,
    UNMAPPED,
    describe_gaps,
    mapped_columns,
    project,
    unmapped_columns,
)
from ..record import RecordError, build_record, content_hash, set_state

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


RUN = {"run_number": 1234, "calibration": "pedenoise", "fc7_id": 1}
DEE = {"serial_number": "SERIAL00033", "barcode": "BARCODE00033"}
MODULES = [
    {
        "serial_number": "40014_serial",
        "kind_of_part": "PS Module",
        "position": "7-12",
        "sensor_temp_degc": -18.4,
        "ch_dead": 3,
        "lpgbt_temp_degc": 21.1,
    },
    {
        "serial_number": "10006_serial",
        "kind_of_part": "2S Module",
        "position": "15-26",
        "sensor_temp_degc": -17.9,
        "ch_dead": 0,
    },
]
ENV = {"chamber_temp_degc": -22.0, "humidity_pct": 1.2}


def build(**over):
    kw = dict(run=RUN, dee=DEE, modules=MODULES, environment=ENV)
    kw.update(over)
    return build_record(**kw)


def main():
    # --- happy path --------------------------------------------------------
    r = build()
    check(r["module_count"] == 2, "counts modules")
    check(r["state"] == "recorded", "starts recorded")
    check(r["upload"] is None, "nothing uploaded yet")
    check(r["environment"] == ENV, "environment kept")
    check(all("hash" in m for m in r["modules"]), "every module gets a hash")

    # Per-run values must not be copied onto modules.
    check(
        all("humidity_pct" not in m for m in r["modules"]),
        "humidity is not flattened onto modules",
    )

    # --- inputs are copied, not aliased ------------------------------------
    env = dict(ENV)
    r2 = build(environment=env)
    env["humidity_pct"] = 99
    check(r2["environment"]["humidity_pct"] == 1.2, "environment is copied, not aliased")
    mods = [dict(MODULES[0])]
    r3 = build(modules=mods)
    mods[0]["sensor_temp_degc"] = 0
    check(r3["modules"][0]["sensor_temp_degc"] == -18.4, "modules are copied, not aliased")

    # --- identity is required ----------------------------------------------
    expect_raises(RecordError, lambda: build(run={}), "run needs a number")
    expect_raises(RecordError, lambda: build(run={"run_number": ""}), "blank run number")
    expect_raises(RecordError, lambda: build(dee={}), "dee needs a serial")
    expect_raises(RecordError, lambda: build(modules=[]), "needs a module")
    expect_raises(RecordError, lambda: build(modules=None), "None modules")
    expect_raises(
        RecordError,
        lambda: build(modules=[{"kind_of_part": "PS Module"}]),
        "module needs a serial",
    )
    expect_raises(
        RecordError,
        lambda: build(modules=[{"serial_number": "x"}]),
        "module needs a kind",
    )
    expect_raises(
        RecordError,
        lambda: build(modules=[MODULES[0], dict(MODULES[0])]),
        "duplicate serial refused",
    )
    expect_raises(
        RecordError,
        lambda: build(modules=[{"serial_number": "bad serial", "kind_of_part": "PS Module"}]),
        "implausible serial refused",
    )
    expect_raises(RecordError, lambda: build(run="nope"), "run must be a dict")

    # --- hashing -----------------------------------------------------------
    h = content_hash(1234, "40014_serial", "pedenoise")
    check(h == content_hash(1234, "40014_serial", "pedenoise"), "hash is stable")
    check(h == content_hash("1234", "40014_serial", "pedenoise"), "hash ignores int/str")
    check(h != content_hash(1235, "40014_serial", "pedenoise"), "hash varies by run")
    check(h != content_hash(1234, "10006_serial", "pedenoise"), "hash varies by module")
    check(h != content_hash(1234, "40014_serial", "2SquickTest"), "hash varies by test")
    check(len(h) == 64, "hash is sha256 hex")

    # --- states -------------------------------------------------------------
    s = set_state(r, "local_only", "no CMS column for humidity")
    check(s["state"] == "local_only", "state set")
    check(s["upload"]["detail"].startswith("no CMS"), "detail recorded")
    check(r["state"] == "recorded", "set_state does not mutate the original")
    expect_raises(RecordError, lambda: set_state(r, "uploaded"), "unknown state refused")

    # --- the mapping covers the table exactly -------------------------------
    mapped_cols = [c for c, _k, _n in MODULE_MAPPING]
    check(
        sorted(mapped_cols) == sorted(CMS_TEST_RESULT_COLUMNS),
        "every CMS column appears in the mapping, and nothing else",
    )
    check(len(mapped_cols) == len(set(mapped_cols)), "no column mapped twice")
    check(
        set(mapped_columns()) | set(unmapped_columns()) == set(CMS_TEST_RESULT_COLUMNS),
        "mapped and unmapped partition the table",
    )
    check(
        not (set(mapped_columns()) & set(unmapped_columns())),
        "a column is mapped or unmapped, not both",
    )
    check(
        all(n for _c, _k, n in MODULE_MAPPING),
        "every mapping entry carries a reason",
    )

    # --- projection ----------------------------------------------------------
    p = project(r)
    check(len(p["rows"]) == 2, "one row per module")
    check(
        all(set(row) == set(CMS_TEST_RESULT_COLUMNS) for row in p["rows"]),
        "rows carry exactly the CMS columns",
    )
    row = p["rows"][0]
    check(row["SERIAL_NUMBER"] == "40014_serial", "serial projected")
    check(row["KIND_OF_PART"] == "PS Module", "kind projected")
    check(row["SENSOR_TEMP_DEGC"] == "-18.4", "sensor temp projected as string")
    check(row["CH_DEAD"] == "3", "dead channels projected")
    check(len(row["HASH"]) == 64, "hash projected")
    check(
        all(row[c] == "" for c in unmapped_columns()),
        "unmapped columns are blank, never guessed",
    )

    # A zero must survive: 0 dead channels is a result, not a missing value.
    check(p["rows"][1]["CH_DEAD"] == "0", "zero dead channels is not blanked")

    # --- what could not be uploaded ------------------------------------------
    lo = p["local_only"]
    check(lo["environment"] == ENV, "environment reported as local-only")
    check(
        lo["modules"]["40014_serial"] == {"lpgbt_temp_degc": 21.1},
        "unmapped module measurement reported",
    )
    check(
        "10006_serial" not in lo.get("modules", {}),
        "a module with nothing extra is not listed",
    )
    # Structural fields are not measurements and must not be reported as gaps.
    check(
        "position" not in str(lo.get("modules", {})),
        "position is not reported as an unuploaded measurement",
    )
    check(p["uploadable"] is False, "nothing is uploadable yet")

    # --- gaps are explained --------------------------------------------------
    g = describe_gaps()
    check(g["ready_to_upload"] is False, "gaps say not ready")
    check(g["environment_uploadable"] is False, "gaps say environment has no column")
    check(len(g["unmapped"]) == len(unmapped_columns()), "gaps list every unmapped column")
    check(all(e["reason"] for e in g["unmapped"]), "every gap has a reason")
    check(bool(g["why_not"]), "gaps explain why not")

    # --- empty / None handling ------------------------------------------------
    sparse = build(
        modules=[{"serial_number": "x_serial", "kind_of_part": "PS Module",
                  "sensor_temp_degc": None}],
        environment={},
    )
    ps = project(sparse)
    check(ps["rows"][0]["SENSOR_TEMP_DEGC"] == "", "None becomes blank, not 'None'")
    check("environment" not in ps["local_only"], "empty environment not reported")

    print(f"{_checks - len(_failures)}/{_checks} checks passed")
    for f in _failures:
        print(f"  FAIL: {f}")
    return 1 if _failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
