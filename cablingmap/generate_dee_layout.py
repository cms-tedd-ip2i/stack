#!/usr/bin/env python3
"""Export all CablingMap Dee positions and their sector assignments for Global View."""
import copy
import json
import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", category=RuntimeWarning)
SOURCE = Path("/opt/cablingmap")
sys.path.insert(0, str(SOURCE))
os.chdir(SOURCE)
from deeTestCabling import Dee, ePP1  # noqa: E402

raw = json.loads((SOURCE / "cablingMap.json").read_text())
layouts = {}
for disc in range(1, 6):
    section = "TEDD_1" if disc <= 2 else "TEDD_2"
    layer = disc if disc <= 2 else disc - 2
    for side in ("+", "-"):
        for surfaces in (12, 34):
            for topbottom in ("top", "bottom"):
                dee = Dee(section, side, layer, surfaces, topbottom)
                dee.setCabling(copy.deepcopy(raw))
                sectors_by_pos = {}
                for sector in range(1, 7):
                    for row in ePP1(dee, sector).modules:
                        if row is None:
                            continue
                        pos = row["assembly_position"]
                        sectors_by_pos.setdefault(pos, set()).add(sector)
                positions = {row["assembly_position"] for row in dee.cabling}
                if positions != set(sectors_by_pos):
                    raise ValueError(f"incomplete layout: {section} {layer} {side} {surfaces} {topbottom}; missing={positions-set(sectors_by_pos)} extra={set(sectors_by_pos)-positions}")
                key = f"{section}|{layer}|{surfaces}|{side}|{topbottom}"
                layouts[key] = [
                    {"position": row["assembly_position"], "surface": row["surface"],
                     "sectors": sorted(sectors_by_pos[row["assembly_position"]]),
                     "rho": float(row["rho"]), "phi": float(row["phi"]),
                     "type": row["type"]}
                    for row in dee.cabling
                ]

out = Path(sys.argv[1])
out.write_text(json.dumps({"source": "CablingMap", "layouts": layouts}, separators=(",", ":")))
print(len(layouts), "Dee layouts", sum(map(len, layouts.values())), "positions", out.stat().st_size, "bytes")
