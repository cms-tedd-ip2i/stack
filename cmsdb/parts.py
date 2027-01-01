"""Read-only access to the construction-database parts tree.

Answers one question for the DCS stack: *which modules are integrated on the
Dee with this barcode, and what are their serial numbers?*  The stack cannot
answer it alone -- Ph2_ACF never records a module serial -- so it has to be
asked of the database that owns the assembly record.

Two backends behind one interface:

  MockParts     a SQLite copy of the assembly software's mock.db (lyocms20).
                Realistically shaped, but the serials are generated.  Good for
                developing and testing the flow; never a source of real serials.

  CentralParts  the CMS construction database.  Deliberately not implemented --
                see the class docstring.

This module NEVER writes.  The parts tree is owned by the assembly software on
lyocms20; the DCS stack is a reader.  The SQLite connection is opened with
mode=ro so that a coding mistake here cannot corrupt a copy of their database.

Schema comes from vendor/mock_database.py, copied verbatim from lyocms20.  We
import the model only -- never that module's own module-level ``engine`` or
``DBSession``, which are hardcoded to a relative ``sqlite:///mock.db`` and would
create a stray database file in the working directory.
"""

from __future__ import annotations

import os
import re
from typing import Iterable

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .vendor.mock_database import Part

# A Dee in the construction database.
DEE_KIND = "TEDD DEE"

# Children of a Dee include Naked Fanouts, which are not modules and carry no
# POSITION.  Modules are exactly the kinds ending in "Module" ("PS Module",
# "2S Module").
_MODULE_KIND = re.compile(r"\bModule$")

# "7-12" -> ring 7, position 12.  Note these sort wrongly as strings: "7-10"
# precedes "7-6".  Always sort on the parsed pair.
_POSITION = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")

# The columns of a module row that the DCS stack has any use for.  Everything
# else in the parts table describes assembly, which is not our concern.
_MODULE_FIELDS = (
    "SERIAL_NUMBER",
    "BARCODE",
    "KIND_OF_PART",
    "POSITION",
    "SENSOR_SPACING",
    "PIGTAIL_LENGTH_CM",
    "LPGBT_BANDWIDTH",
    "STATUS",
    "MODULE_INTEGRATION_STATUS",
    "GRADE",
)

_DEE_FIELDS = (
    "SERIAL_NUMBER",
    "BARCODE",
    "KIND_OF_PART",
    "DEE_TYPE",
    "DEE_INTEGRATION_TYPE",
    "INTEGRATION_STATUS",
    "STATUS",
    "LOCATION",
)


class PartsError(RuntimeError):
    """Base class for lookup failures that callers are expected to handle."""


class PartsUnavailable(PartsError):
    """The backend could not be reached or is not configured."""


class DeeNotFound(PartsError):
    """No Dee matches the given barcode or serial."""


def parse_position(position):
    """Return ``(ring, index)`` for a position like ``"7-12"``.

    Returns ``None`` for blank or unparseable positions, which is normal: Naked
    Fanouts attached to a Dee have no position.
    """
    if not position:
        return None
    m = _POSITION.match(str(position))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def module_type(kind_of_part):
    """``"PS Module"`` -> ``"PS"``.  Returns ``None`` if not a module kind."""
    if not kind_of_part or not _MODULE_KIND.search(kind_of_part):
        return None
    return kind_of_part.rsplit(" ", 1)[0].strip() or None


def _row_to_dict(row, fields):
    out = {}
    for f in fields:
        v = getattr(row, f, None)
        out[f.lower()] = v if v is not None else ""
    return out


class MockParts:
    """The assembly software's SQLite mock database, opened read-only.

    ``path`` is a *copy* of lyocms20's mock.db.  Because it is a snapshot, it
    goes stale whenever modules are integrated on lyocms20; ``snapshot_taken``
    reports the copy's modification time so the dashboard can show its age
    rather than implying the data is live.
    """

    backend = "mock"

    def __init__(self, path):
        self.path = os.path.abspath(path)
        if not os.path.isfile(self.path):
            raise PartsUnavailable(
                f"parts database not found at {self.path}; copy mock.db from "
                f"lyocms20:/localhome/daqtedd/assembly-software/"
            )
        # mode=ro: opening read-only means nothing in this process can write to
        # a copy of the assembly software's database, whatever we get wrong.
        self._engine = create_engine(f"sqlite:///file:{self.path}?mode=ro&uri=true")
        self._session = sessionmaker(bind=self._engine)

    @property
    def snapshot_taken(self):
        """Modification time of the snapshot, as a UTC ISO-8601 string."""
        from datetime import datetime, timezone

        ts = os.path.getmtime(self.path)
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    def _dee_row(self, session, *, barcode=None, serial=None):
        q = session.query(Part).filter(Part.KIND_OF_PART == DEE_KIND)
        if barcode:
            q = q.filter(Part.BARCODE == barcode)
        elif serial:
            q = q.filter(Part.SERIAL_NUMBER == serial)
        else:
            raise ValueError("need a barcode or a serial")
        return q.first()

    def dee(self, key):
        """Look a Dee up by barcode, falling back to serial.

        Node-RED passes whatever was scanned or typed into one field, so this
        accepts either rather than making the operator say which it is.
        """
        key = (key or "").strip()
        if not key:
            raise DeeNotFound("no barcode or serial given")
        with self._session() as session:
            row = self._dee_row(session, barcode=key)
            if row is None:
                row = self._dee_row(session, serial=key)
            if row is None:
                raise DeeNotFound(
                    f"no {DEE_KIND} with barcode or serial {key!r} in {self.backend}"
                )
            return _row_to_dict(row, _DEE_FIELDS)

    def modules_on_dee(self, dee):
        """Modules integrated on ``dee``, ordered by position.

        Only direct children whose kind ends in "Module": a Dee's children also
        include Naked Fanouts, and each module in turn has its own carrier as a
        child, neither of which belongs in a list of integrated modules.
        """
        serial = (dee.get("serial_number") or "").strip()
        kind = (dee.get("kind_of_part") or "").strip()
        if not serial or not kind:
            # Most rows in the parts table carry an empty-string parent, so a
            # blank serial here would match thousands of unrelated parts.
            raise PartsError("dee has no serial number; refusing to list children")

        with self._session() as session:
            rows = (
                session.query(Part)
                .filter(Part.PART_PARENT_SERIAL == serial)
                .filter(Part.PART_PARENT_KOP == kind)
                .all()
            )
            modules = []
            for row in rows:
                mtype = module_type(row.KIND_OF_PART)
                if mtype is None:
                    continue
                d = _row_to_dict(row, _MODULE_FIELDS)
                d["module_type"] = mtype
                pos = parse_position(d["position"])
                d["ring"] = pos[0] if pos else None
                d["ring_index"] = pos[1] if pos else None
                modules.append(d)

        # Numeric sort; unparseable positions last, then by serial so the order
        # is stable rather than whatever SQLite returned.
        modules.sort(
            key=lambda m: (
                m["ring"] is None,
                m["ring"] or 0,
                m["ring_index"] or 0,
                m["serial_number"],
            )
        )
        return modules

    def lookup(self, key):
        """One call for Node-RED: barcode or serial in, Dee and modules out."""
        dee = self.dee(key)
        modules = self.modules_on_dee(dee)
        return {
            "backend": self.backend,
            "snapshot_taken": self.snapshot_taken,
            "serials_are_real": False,
            "dee": dee,
            "modules": modules,
            "module_count": len(modules),
        }


class CentralParts:
    """The CMS construction database.  Not implemented, on purpose.

    Reads would go through RHAPI at https://cmsdca.cern.ch/trk_rhapi, which
    needs a CERN SSO session.  The assembly software obtains one through a Qt
    password dialog (``CentralDBInterface.login``), which cannot work in a
    headless container.

    Filling this in therefore needs a decision nobody here can make alone: a
    non-interactive credential for the construction database, which has to come
    from whoever administers that access.  Raising is better than a stub that
    silently returns nothing, because only Central can supply *real* module
    serials -- the mock's are generated.
    """

    backend = "central"

    def __init__(self, *_args, **_kwargs):
        raise PartsUnavailable(
            "the CMS construction database backend is not implemented: reads "
            "need a non-interactive CERN SSO credential, which does not exist "
            "yet. Use the mock backend, whose serials are NOT real."
        )


def open_parts(backend=None, path=None):
    """Return a parts backend.  Defaults to the mock, never to Central."""
    backend = (backend or os.environ.get("CMSDB_PARTS_BACKEND") or "mock").lower()
    if backend == "mock":
        path = path or os.environ.get("CMSDB_PARTS_DB") or "/opt/cmsdb/mock.db"
        return MockParts(path)
    if backend == "central":
        return CentralParts()
    raise PartsUnavailable(f"unknown parts backend {backend!r}")
