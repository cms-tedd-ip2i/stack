"""Checks for the read-only parts path.  Needs no lab access.

Run:  python3 -m cmsdb.tests.test_parts
"""

import os
import sqlite3
import tempfile

from ..parts import (
    DeeNotFound,
    MockParts,
    CentralParts,
    PartsError,
    PartsUnavailable,
    module_type,
    open_parts,
    parse_position,
)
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
    except Exception as e:  # noqa: BLE001 - we want the wrong type reported
        _failures.append(f"{label} (raised {type(e).__name__}: {e})")
        return
    _failures.append(f"{label} (did not raise)")


def main():
    tmp = tempfile.mkdtemp(prefix="cmsdb-test-")
    db = build(os.path.join(tmp, "fixture.db"))
    parts = MockParts(db)

    # --- position parsing -------------------------------------------------
    check(parse_position("7-12") == (7, 12), "parse 7-12")
    check(parse_position(" 9 - 16 ") == (9, 16), "parse with spaces")
    check(parse_position("") is None, "parse blank -> None")
    check(parse_position(None) is None, "parse None -> None")
    check(parse_position("garbage") is None, "parse garbage -> None")

    # --- module kinds -----------------------------------------------------
    check(module_type("PS Module") == "PS", "PS Module -> PS")
    check(module_type("2S Module") == "2S", "2S Module -> 2S")
    check(module_type("Naked Fanout") is None, "Naked Fanout is not a module")
    check(module_type("PS Carrier") is None, "PS Carrier is not a module")
    check(module_type("TEDD DEE") is None, "TEDD DEE is not a module")
    check(module_type("") is None, "blank kind is not a module")

    # --- Dee lookup -------------------------------------------------------
    dee = parts.dee(DEE_BARCODE)
    check(dee["serial_number"] == DEE_SERIAL, "barcode finds the Dee")
    check(dee["dee_type"] == "tedd1_dd12_odd", "Dee carries DEE_TYPE")
    check(parts.dee(DEE_SERIAL)["barcode"] == DEE_BARCODE, "serial also finds it")
    check(parts.dee(f"  {DEE_BARCODE}  ")["serial_number"] == DEE_SERIAL,
          "whitespace is trimmed")
    expect_raises(DeeNotFound, lambda: parts.dee("NOPE"), "unknown key raises")
    expect_raises(DeeNotFound, lambda: parts.dee(""), "blank key raises")
    expect_raises(DeeNotFound, lambda: parts.dee(None), "None key raises")
    # A module's own barcode must not resolve as a Dee.
    expect_raises(DeeNotFound, lambda: parts.dee("40003BARCO"),
                  "a module barcode is not a Dee")

    # --- modules on the Dee -----------------------------------------------
    mods = parts.modules_on_dee(dee)
    check(len(mods) == 9, f"nine modules, not twelve (got {len(mods)})")
    kinds = {m["kind_of_part"] for m in mods}
    check("Naked Fanout" not in kinds, "fanouts excluded")
    check("PS Carrier" not in kinds, "carriers excluded")
    serials = [m["serial_number"] for m in mods]
    check("40003_carrier" not in serials, "grandchildren not walked")
    check("unused_0_serial" not in serials, "unparented parts not matched")

    # Numeric ordering: 7-6 must come before 7-10, which string sorting breaks.
    positions = [m["position"] for m in mods]
    check(positions[0] == "7-6", f"7-6 sorts first (got {positions[0]})")
    check(
        positions == ["7-6", "7-10", "7-12", "9-14", "9-16",
                      "11-18", "13-22", "13-24", "15-26"],
        f"positions in ring order (got {positions})",
    )

    by_pos = {m["position"]: m for m in mods}
    check(by_pos["7-12"]["module_type"] == "PS", "7-12 is PS")
    check(by_pos["15-26"]["module_type"] == "2S", "15-26 is 2S")
    check(by_pos["7-12"]["ring"] == 7, "ring parsed")
    check(by_pos["7-12"]["ring_index"] == 12, "ring index parsed")
    check(by_pos["7-12"]["lpgbt_bandwidth"] == "10Gbps", "PS carries lpGBT bandwidth")

    # The eight real Prod 9 positions must all be present.
    real = {"7-10", "7-12", "9-14", "9-16", "11-18", "13-22", "13-24", "15-26"}
    check(real <= set(positions), "all eight Prod 9 positions present")

    # --- the empty-parent guard -------------------------------------------
    # 17608 real rows have an empty-string parent; a blank serial must refuse
    # rather than match them all.
    expect_raises(
        PartsError,
        lambda: parts.modules_on_dee({"serial_number": "", "kind_of_part": "TEDD DEE"}),
        "blank serial refuses to list children",
    )
    expect_raises(
        PartsError,
        lambda: parts.modules_on_dee({"serial_number": DEE_SERIAL, "kind_of_part": ""}),
        "blank kind refuses to list children",
    )

    # An empty Dee is fine, just empty.
    empty = parts.dee("BARCODE00034")
    check(parts.modules_on_dee(empty) == [], "Dee with nothing on it gives []")

    # --- lookup() ---------------------------------------------------------
    res = parts.lookup(DEE_BARCODE)
    check(res["module_count"] == 9, "lookup reports nine")
    check(res["backend"] == "mock", "lookup names the backend")
    check(res["serials_are_real"] is False, "lookup flags serials as not real")
    check("snapshot_taken" in res, "lookup reports snapshot age")
    check(res["dee"]["serial_number"] == DEE_SERIAL, "lookup returns the Dee")

    # --- read-only ---------------------------------------------------------
    # The file is a copy of the assembly software's database; nothing here may
    # write to it.
    def _write():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.execute("update parts set STATUS='Bad' where SERIAL_NUMBER=?", (DEE_SERIAL,))
        con.commit()

    expect_raises(sqlite3.OperationalError, _write, "read-only connection refuses writes")

    # --- backends ----------------------------------------------------------
    expect_raises(PartsUnavailable, CentralParts, "Central backend refuses clearly")
    expect_raises(
        PartsUnavailable,
        lambda: open_parts("central"),
        "open_parts('central') refuses",
    )
    expect_raises(
        PartsUnavailable,
        lambda: open_parts("nonsense"),
        "unknown backend refuses",
    )
    expect_raises(
        PartsUnavailable,
        lambda: MockParts(os.path.join(tmp, "missing.db")),
        "missing database says where to get it",
    )
    check(open_parts("mock", db).backend == "mock", "open_parts returns the mock")

    print(f"{_checks - len(_failures)}/{_checks} checks passed")
    for f in _failures:
        print(f"  FAIL: {f}")
    return 1 if _failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
