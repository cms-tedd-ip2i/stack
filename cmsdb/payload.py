"""Project a stored record onto the columns the CMS construction DB accepts.

THIS IS THE PLACEHOLDER.  What the DCS stack should upload has not been
decided; when it is, this file is the one that changes.  Everything around it
-- the parts lookup, the record store, the MQTT front end, the dashboard -- is
independent of the answer.

Two rules this file exists to enforce:

1. We cannot invent columns.  The construction database's test tables are fixed
   per kind-of-part; a payload carrying a column it does not know is rejected
   *in full*, not field by field.  So the output here is restricted to
   CMS_TEST_RESULT_COLUMNS by construction, and anything else is reported as
   local-only rather than appended hopefully.

2. We do not guess semantics.  A column whose meaning is not established is
   left UNMAPPED and reported, because filing a wrong number against a real
   module's serial number in the real database is worse than filing nothing.

CMS_TEST_RESULT_COLUMNS is copied from the TestResult model in
vendor/mock_database.py, which is itself copied from lyocms20.  If that model
gains a column, this list and the mapping below need revisiting together.
"""

from __future__ import annotations

# Verbatim from vendor/mock_database.py, class TestResult, minus the surrogate
# primary key ID which the loader assigns.
CMS_TEST_RESULT_COLUMNS = (
    "HASH",
    "KIND_OF_PART",
    "SERIAL_NUMBER",
    "OPTIC_TXM_T",
    "OPTIC_TXM_V",
    "OPTIC_TXM_X",
    "OPTIC_TXM_TX",
    "OPTIC_TXM_RX",
    "OPTIC_TXM_TEST",
    "SENSOR_TEMP_DEGC",
    "SENSOR_TEMP_TEST",
    "CH_DEAD",
    "CH_DEAD_TEST",
)

# Sentinel: this column exists in the construction database, but what the DCS
# stack should put in it is not settled.  Distinct from "we have no value yet",
# which is an empty string.
UNMAPPED = None

# ---------------------------------------------------------------------------
# THE MAPPING.  Record key -> CMS column.  Edit this, and only this, when the
# content of a submission is decided.
#
# Each entry is (cms_column, record_key_or_UNMAPPED, note).  The note says why,
# so the next person does not have to re-derive it.
# ---------------------------------------------------------------------------
MODULE_MAPPING = (
    # Settled: these come straight from identity, not from measurement.
    ("HASH", "hash", "computed by record.content_hash"),
    ("SERIAL_NUMBER", "serial_number", "from the parts lookup, never invented here"),
    ("KIND_OF_PART", "kind_of_part", "from the parts lookup"),
    # Confident: the stack measures these per module today.
    ("SENSOR_TEMP_DEGC", "sensor_temp_degc", "module sensor temperature"),
    ("CH_DEAD", "ch_dead", "dead channel count from the noise scan"),
    # Not settled.  The _TEST columns sit beside each measurement and most
    # likely hold a verdict or the name of the test that produced it, but that
    # is an inference, not something established -- so they stay unmapped
    # rather than being filled with a guess.
    ("SENSOR_TEMP_TEST", UNMAPPED, "meaning of the _TEST columns not established"),
    ("CH_DEAD_TEST", UNMAPPED, "meaning of the _TEST columns not established"),
    ("OPTIC_TXM_TEST", UNMAPPED, "meaning of the _TEST columns not established"),
    # Not produced: optical TX parameters are not measured by this stack yet.
    ("OPTIC_TXM_T", UNMAPPED, "optical TX not measured by the DCS stack"),
    ("OPTIC_TXM_V", UNMAPPED, "optical TX not measured by the DCS stack"),
    ("OPTIC_TXM_X", UNMAPPED, "optical TX not measured by the DCS stack"),
    ("OPTIC_TXM_TX", UNMAPPED, "optical TX not measured by the DCS stack"),
    ("OPTIC_TXM_RX", UNMAPPED, "optical TX not measured by the DCS stack"),
)

# Per-run environment has NO column in the TestResult table: it describes the
# cold box, not a part. Recorded and kept, never uploaded as a module
# measurement. If CMS later accepts run conditions, that is a different table
# and a different payload, not extra columns here.
ENVIRONMENT_HAS_NO_CMS_COLUMN = True

# Record keys that are structural rather than measured, so their absence from
# the upload is not a gap worth reporting.
_NOT_MEASUREMENTS = frozenset(
    {
        "serial_number",
        "kind_of_part",
        "hash",
        "barcode",
        "position",
        "ring",
        "ring_index",
        "module_type",
        "status",
        "module_integration_status",
        "grade",
        "sensor_spacing",
        "pigtail_length_cm",
        "lpgbt_bandwidth",
    }
)


def mapped_columns():
    """Columns we can currently fill."""
    return tuple(c for c, k, _ in MODULE_MAPPING if k is not UNMAPPED)


def unmapped_columns():
    """Columns the construction DB has that we deliberately leave blank."""
    return tuple(c for c, k, _ in MODULE_MAPPING if k is UNMAPPED)


def describe_gaps():
    """What stands between a record and a real submission.

    Meant for the dashboard: an operator should be able to see that a result is
    stored but not uploadable, and why, without reading this file.
    """
    return {
        "mapped": list(mapped_columns()),
        "unmapped": [
            {"column": c, "reason": note} for c, k, note in MODULE_MAPPING if k is UNMAPPED
        ],
        "environment_uploadable": not ENVIRONMENT_HAS_NO_CMS_COLUMN,
        "ready_to_upload": False,
        "why_not": (
            "the mapping from DCS measurements to construction-database columns "
            "is not decided, and the central backend has no non-interactive "
            "credential"
        ),
    }


def project(record):
    """Turn a stored record into per-module CMS rows, plus what was left out.

    The rows are a *preview*: nothing uploads from here, because the central
    backend refuses to run.  Their purpose is to be reviewed, and later diffed
    against a real submission once one exists.
    """
    rows = []
    local_only = {}

    for module in record.get("modules") or []:
        row = {}
        for column, key, _note in MODULE_MAPPING:
            if key is UNMAPPED:
                row[column] = ""
                continue
            value = module.get(key, "")
            row[column] = "" if value is None else str(value)
        # Restricted by construction: a column outside the known set would have
        # the whole submission rejected.
        assert set(row) <= set(CMS_TEST_RESULT_COLUMNS), "unknown column in payload"
        rows.append(row)

        # Anything measured that found no column.
        used = {k for _c, k, _n in MODULE_MAPPING if k is not UNMAPPED}
        extras = {
            k: v
            for k, v in module.items()
            if k not in used and k not in _NOT_MEASUREMENTS and v not in ("", None)
        }
        if extras:
            local_only.setdefault("modules", {})[module["serial_number"]] = extras

    env = {k: v for k, v in (record.get("environment") or {}).items() if v not in ("", None)}
    if env:
        local_only["environment"] = env

    return {
        "rows": rows,
        "columns": list(CMS_TEST_RESULT_COLUMNS),
        "local_only": local_only,
        "unmapped_columns": list(unmapped_columns()),
        "uploadable": False,
        "gaps": describe_gaps(),
    }
