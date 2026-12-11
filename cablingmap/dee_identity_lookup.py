#!/usr/bin/env python3
"""Read a Dee's mock integration identity and validate positions against CablingMap.

This command only reads mock.db. Its output is synthetic and must not be used
as a source for live run records.
"""

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HOST = "daqtedd@lyocms20.in2p3.fr"
KEY = "/home/daqtedd/.ssh/id_ed25519_lyocms20_dcs"
MAP = Path("/home/daqtedd/cablingmap_src/cablingmap-master/cablingMap.json")
BARCODE = re.compile(r"[A-Za-z0-9._+-]{1,128}\Z")
DEE_TYPE = re.compile(r"tedd([+-])_dd([1-5])_(odd|even)_(upper|lower)\Z", re.I)

REMOTE_QUERY = r'''
import json, sqlite3, sys
from pathlib import Path
db = Path("/localhome/daqtedd/assembly-software/mock.db")
con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
con.row_factory = sqlite3.Row
dee = [dict(r) for r in con.execute(
    "SELECT BARCODE,SERIAL_NUMBER,DEE_INTEGRATION_TYPE FROM parts "
    "WHERE KIND_OF_PART='TEDD DEE' AND BARCODE=?", (sys.argv[1],))]
if len(dee) != 1:
    raise SystemExit("expected one TEDD DEE for barcode; found " + str(len(dee)))
modules = [dict(r) for r in con.execute(
    "SELECT POSITION,BARCODE,SERIAL_NUMBER,KIND_OF_PART,MODULE_INTEGRATION_STATUS "
    "FROM parts WHERE PART_PARENT_SERIAL=? AND PART_PARENT_KOP='TEDD DEE' "
    "AND KIND_OF_PART IN ('PS Module','2S Module') ORDER BY POSITION",
    (dee[0]['SERIAL_NUMBER'],))]
print(json.dumps({"dee":dee[0],"modules":modules,"database":str(db),
                  "database_mtime_utc":__import__('datetime').datetime.fromtimestamp(
                      db.stat().st_mtime,__import__('datetime').timezone.utc).isoformat()}))
'''


def lookup(barcode):
    if not BARCODE.fullmatch(barcode):
        raise ValueError("barcode contains unsupported characters or has invalid length")
    command = ["ssh", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", "ConnectTimeout=8", "-i", KEY, "-x", HOST,
               "python3", "-", barcode]
    result = subprocess.run(command, input=REMOTE_QUERY, text=True,
                            capture_output=True, timeout=25, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "integration PC lookup failed")
    data = json.loads(result.stdout)
    dee = data["dee"]
    match = DEE_TYPE.fullmatch(dee["DEE_INTEGRATION_TYPE"] or "")
    if not match:
        raise ValueError("unrecognized Dee integration type")
    side, disc_text, odd_even, upper_lower = match.groups()
    disc = int(disc_text)
    section = "TEDD_1" if disc <= 2 else "TEDD_2"
    layer = disc if disc <= 2 else disc - 2
    surfaces = {1, 2} if odd_even.lower() == "odd" else {3, 4}
    with MAP.open() as stream:
        cabling = json.load(stream)
    positions = {row["assembly_position"] for row in cabling
                 if row.get("section") == section
                 and int(row.get("layer", -1)) == layer
                 and row.get("side") == side
                 and int(row.get("surface", -1)) in surfaces
                 and (float(row.get("phi", 0)) > 0) == (upper_lower.lower() == "upper")}
    modules = data["modules"]
    placed = [m for m in modules if m.get("POSITION")]
    duplicates = [p for p, count in Counter(m["POSITION"] for m in placed).items()
                  if count > 1]
    invalid = [m["POSITION"] for m in placed if m["POSITION"] not in positions]
    missing_ids = [m["POSITION"] for m in placed
                   if not m.get("BARCODE") or not m.get("SERIAL_NUMBER")]
    if duplicates or invalid or missing_ids:
        raise ValueError(f"invalid module mapping: duplicate={duplicates}, "
                         f"outside Dee geometry={invalid}, missing IDs={missing_ids}")
    return {
        "source": "integration-software mock.db", "synthetic": True,
        "read_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "database_mtime_utc": data["database_mtime_utc"],
        "dee": {"barcode": dee["BARCODE"], "serial": dee["SERIAL_NUMBER"],
                "integration_type": dee["DEE_INTEGRATION_TYPE"],
                "section": section, "layer": layer, "side": side,
                "surfaces": sorted(surfaces), "topbottom": "top" if upper_lower.lower() == "upper" else "bottom"},
        "modules": [{"position": m["POSITION"], "barcode": m["BARCODE"],
                     "serial": m["SERIAL_NUMBER"], "type": m["KIND_OF_PART"],
                     "integration_status": m["MODULE_INTEGRATION_STATUS"]}
                    for m in placed],
        "unplaced_module_count": len(modules) - len(placed),
        "cablingmap_valid_positions": len(positions),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dee_barcode", help="scanned TEDD Dee barcode")
    args = parser.parse_args()
    try:
        print(json.dumps(lookup(args.dee_barcode), indent=2))
    except (ValueError, RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"Dee lookup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
