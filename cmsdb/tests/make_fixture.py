"""Build a small parts database for testing, using the assembly software's own models.

Mirrors the real lyocms20 mock.db closely enough to catch the mistakes that
matter, without needing any lab access:

  * TEDD DEE SERIAL00033 / BARCODE00033, with the nine modules and three Naked
    Fanouts actually observed on it (2026-12-14).  The module positions are the
    real Prod 9 integration layout.
  * A carrier whose parent is a *module*, to prove we only take direct children
    of the Dee and do not walk further down the tree.
  * Parts with an empty-string parent, which is how most of the real table
    looks -- 17608 of them there.  A blank-parent query must not match these.
  * A second Dee with nothing integrated on it.

Run:  python3 -m cmsdb.tests.make_fixture /path/to/fixture.db
"""

import os
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ..vendor.mock_database import Base, Part

# (kind, serial, position) exactly as observed on SERIAL00033.  Note 7-6: it
# sorts before 7-10 numerically but after it as a string, which is the bug this
# row exists to catch.
DEE_CHILDREN = [
    ("Naked Fanout", "P0000001", ""),
    ("Naked Fanout", "P0000505", ""),
    ("Naked Fanout", "P0005567", ""),
    ("2S Module", "20008_serial", "11-18"),
    ("2S Module", "0_serial", "13-22"),
    ("2S Module", "10002_serial", "13-24"),
    ("2S Module", "10006_serial", "15-26"),
    ("PS Module", "40003_serial", "7-10"),
    ("PS Module", "40014_serial", "7-12"),
    ("PS Module", "40023_serial", "7-6"),
    ("PS Module", "40001_serial", "9-14"),
    ("PS Module", "40006_serial", "9-16"),
]

DEE_SERIAL = "SERIAL00033"
DEE_BARCODE = "BARCODE00033"


def build(path):
    if os.path.exists(path):
        os.remove(path)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    session.add(
        Part(
            KIND_OF_PART="TEDD DEE",
            SERIAL_NUMBER=DEE_SERIAL,
            BARCODE=DEE_BARCODE,
            DEE_TYPE="tedd1_dd12_odd",
            INTEGRATION_STATUS="Integrated",
            STATUS="Good",
            PART_PARENT_SERIAL="",
            PART_PARENT_KOP="",
        )
    )
    # A Dee with nothing on it yet.
    session.add(
        Part(
            KIND_OF_PART="TEDD DEE",
            SERIAL_NUMBER="SERIAL00034",
            BARCODE="BARCODE00034",
            DEE_TYPE="tedd1_dd12_even",
            INTEGRATION_STATUS="Stored",
            STATUS="Good",
            PART_PARENT_SERIAL="",
            PART_PARENT_KOP="",
        )
    )

    for kind, serial, position in DEE_CHILDREN:
        session.add(
            Part(
                KIND_OF_PART=kind,
                SERIAL_NUMBER=serial,
                BARCODE=f"{serial}BARCO",
                POSITION=position,
                SENSOR_SPACING="4.0" if kind.startswith("2S") else "1.8",
                PIGTAIL_LENGTH_CM="15",
                LPGBT_BANDWIDTH="10Gbps" if kind.startswith("PS") else "",
                STATUS="Good",
                MODULE_INTEGRATION_STATUS="Integrated",
                PART_PARENT_SERIAL=DEE_SERIAL,
                PART_PARENT_KOP="TEDD DEE",
            )
        )

    # A carrier hanging off a module, not off the Dee.  Must never appear in
    # modules_on_dee.
    session.add(
        Part(
            KIND_OF_PART="PS Carrier",
            SERIAL_NUMBER="40003_carrier",
            BARCODE="40003CARR",
            PART_PARENT_SERIAL="40003_serial",
            PART_PARENT_KOP="PS Module",
        )
    )

    # Unparented parts, as most of the real table is.
    for i in range(5):
        session.add(
            Part(
                KIND_OF_PART="2S Module",
                SERIAL_NUMBER=f"unused_{i}_serial",
                BARCODE=f"UNUSED{i}",
                STATUS="Good",
                MODULE_INTEGRATION_STATUS="Stored",
                PART_PARENT_SERIAL="",
                PART_PARENT_KOP="",
            )
        )

    session.commit()
    session.close()
    return path


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "fixture.db"
    print(f"wrote {build(out)}")
