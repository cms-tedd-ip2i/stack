"""Build and validate a test-result record.

The record is deliberately a *superset* of what the CMS construction database
accepts.  Its test tables are fixed per kind-of-part, and new fields are
requested from the database managers -- so if the stack could only record what
CMS currently takes, adding a measurement here would be blocked on a process
elsewhere.  Instead the record holds everything measured, and payload.py
projects the subset CMS accepts at upload time, reporting the rest as
local-only rather than dropping it silently.

Two levels, because the measurements sit at two levels:

  per run     chamber temperature, humidity, dew point -- properties of the
              cold box during the run, not of any one module.
  per module  sensor temperature, dead channels, optical parameters -- the
              things the construction database stores against a serial number.

Flattening those together would make the chamber look like a property of each
module, which is how you end up uploading the same number nine times.

Nothing here touches the database or the network; it is pure, so it is tested
without either.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

# Identifying fields, without which a record cannot mean anything.  A module
# measurement with no serial number cannot be filed against a part, and a run
# with no number cannot be traced back to its data.
REQUIRED_RUN = ("run_number",)
REQUIRED_DEE = ("serial_number",)
REQUIRED_MODULE = ("serial_number", "kind_of_part")

# States a record moves through.  "local_only" is not a failure: it is the
# honest state of a record whose measurements have no CMS column yet.
STATES = ("recorded", "submitted", "rejected", "local_only")

_SERIAL_OK = re.compile(r"^[A-Za-z0-9_.:+-]+$")


class RecordError(ValueError):
    """The record is not well formed.  Raised rather than stored."""


def _now():
    return datetime.now(tz=timezone.utc).isoformat()


def _require(d, fields, what):
    if not isinstance(d, dict):
        raise RecordError(f"{what} must be a dict, got {type(d).__name__}")
    missing = [f for f in fields if not str(d.get(f) or "").strip()]
    if missing:
        raise RecordError(f"{what} is missing {', '.join(missing)}")


def content_hash(run_number, serial, calibration):
    """A stable per-module hash, for spotting a resubmission of the same thing.

    Mirrors the HASH column the construction database carries on a test result.
    Deliberately covers only identity -- run, module, calibration -- and not the
    measured values, so that re-uploading a corrected measurement for the same
    test is recognisable as the same test rather than a new one.
    """
    blob = json.dumps(
        {
            "run_number": str(run_number),
            "serial_number": str(serial),
            "calibration": str(calibration or ""),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def build_record(
    *,
    run,
    dee,
    modules,
    environment=None,
    site=None,
    operator=None,
    created=None,
):
    """Assemble one record from a run and the modules it covered.

    ``modules`` are the rows from parts.modules_on_dee, each optionally carrying
    measured values alongside the construction-database fields.  The serial
    numbers must come from the parts lookup: this stack cannot invent them, and
    a wrong serial files a measurement against someone else's module.
    """
    _require(run, REQUIRED_RUN, "run")
    _require(dee, REQUIRED_DEE, "dee")

    if not modules:
        raise RecordError("a record needs at least one module")

    calibration = str(run.get("calibration") or "").strip()
    run_number = run["run_number"]

    seen = set()
    out_modules = []
    for i, m in enumerate(modules):
        _require(m, REQUIRED_MODULE, f"module {i}")
        serial = str(m["serial_number"]).strip()
        if not _SERIAL_OK.match(serial):
            raise RecordError(f"module {i} has an implausible serial {serial!r}")
        if serial in seen:
            raise RecordError(f"module {serial!r} appears twice")
        seen.add(serial)

        entry = dict(m)
        entry["serial_number"] = serial
        entry["hash"] = content_hash(run_number, serial, calibration)
        out_modules.append(entry)

    record = {
        "created": created or _now(),
        "state": "recorded",
        "site": site or "",
        "operator": operator or "",
        "run": dict(run),
        "dee": dict(dee),
        # Per-run, not per-module.  See the module docstring.
        "environment": dict(environment or {}),
        "modules": out_modules,
        "module_count": len(out_modules),
        "upload": None,
    }
    return record


def set_state(record, state, detail=None):
    """Move a record to a new state, recording when and why."""
    if state not in STATES:
        raise RecordError(f"unknown state {state!r}; expected one of {STATES}")
    record = dict(record)
    record["state"] = state
    record["upload"] = {
        "at": _now(),
        "state": state,
        "detail": detail or "",
    }
    return record
