#!/usr/bin/env python3
"""Turn a Ph2_ACF run directory into one MongoDB document.

Shared by runlog.py (live, driven by MQTT) and backfill.py (historic runs),
so a backfilled run and a live one are the same shape.

What goes where
---------------
* Results.root  -> **path only**, plus size and sha256. It is the bulk of a
  run (53 MB for Run_197 against ~1 MB of everything else) and it is already
  on disk; copying it into Mongo would buy nothing.
* every other file in the run directory -> GridFS, with a sha256. GridFS
  rather than inline, because a run holds ~80 per-chip dumps of 24 kB and a
  BSON document is capped at 16 MB; this keeps the run document small enough
  to read in a shell while still holding the bytes.
* the input XML and dcs.yaml -> inline in the document. They are a few kB,
  they are what you actually want to see when you open a run, and they are
  the thing most likely to have been overwritten on disk since.

Module serial numbers are parsed out of the XML comments the cablingmap
generator writes. They are stored at the top level because the CMS
construction database is keyed on module traceability, not on run number:
a log that cannot answer "every test this module has seen" is a log that has
to be rebuilt before it can ever be exported upward.
"""
from __future__ import annotations

import datetime
import hashlib
import re
from pathlib import Path

# <!-- 2S module 12-50 (ring 12) on FC7 1.1 -> FMC L8 -->
MODULE_COMMENT = re.compile(
    r"<!--\s*(?P<type>\S+)\s+module\s+(?P<module>\S+)\s*"
    r"\(ring\s+(?P<ring>\d+)\)\s*on\s+FC7\s+(?P<fc7>\d+)\.(?P<chan>\d+)"
    r"\s*->\s*FMC\s+(?P<fmc>\S+)\s*-->")

# Anything matching this keeps its bytes out of Mongo.
BULK_SUFFIXES = {".root"}

# Ph2_ACF saves the detector config it ran with as Configuration.xml. That is
# the one worth keeping: BE0_Config.xml next to it is a back-end register
# dump, not a description of what was connected.
USED_CONFIG = "Configuration.xml"

TARGET_RE = re.compile(r"target=(?P<ip>\d+\.\d+\.\d+\.\d+):(?P<port>\d+)")
OG_RE = re.compile(r'<OpticalGroup\s+Id="(?P<id>\d+)"[^>]*FMCId="(?P<fmc>[^"]+)"')
EVENT_RE = re.compile(r'eventType="(?P<ev>[^"]+)"')


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def sha256_of(path: Path, chunk=1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def parse_modules(xml_text: str) -> list[dict]:
    """Module records from the generator's XML comments.

    Returns [] for a hand-written XML that carries no comments; that is not an
    error, it just means this run cannot be indexed by module.
    """
    out = []
    for m in MODULE_COMMENT.finditer(xml_text):
        out.append({
            "module": m.group("module"),
            "type": m.group("type"),
            "ring": int(m.group("ring")),
            "fc7": int(m.group("fc7")),
            "channel": int(m.group("chan")),
            "fmc": m.group("fmc"),
        })
    return out


def parse_hwdescription(xml_text: str) -> dict:
    """Structural facts from a Ph2_ACF detector config.

    Deliberately regex rather than ElementTree: this runs over historic files
    of unknown vintage, and a run should still be logged if one of them does
    not parse as well-formed XML.

    This is what rescues a backfilled run. Even with no module comments it
    still says which FC7 answered, which optical groups were enabled and on
    which FMC - enough to tell two runs apart.
    """
    out = {}
    m = TARGET_RE.search(xml_text)
    if m:
        out["target_ip"] = m.group("ip")
        out["target_port"] = int(m.group("port"))
    m = EVENT_RE.search(xml_text)
    if m:
        out["event_type"] = m.group("ev")
    groups = [{"id": int(g.group("id")), "fmc": g.group("fmc")}
              for g in OG_RE.finditer(xml_text)]
    if groups:
        out["optical_groups"] = groups
        out["n_optical_groups"] = len(groups)
    return out


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


def inline_file(path: Path) -> dict | None:
    """A small file stored inline: name, size, hash and content."""
    if not path or not path.is_file():
        return None
    text = read_text(path)
    return {
        "name": path.name,
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": sha256_of(path),
        "content": text,
    }


def ingest_run_dir(run_dir: Path, fs, host_prefix: str | None = None) -> dict:
    """File manifest for one Results/Run_N directory.

    `fs` is a gridfs.GridFS; every non-bulk file is written to it. Pass
    fs=None to record the manifest without storing any bytes.
    """
    host_dir = str(run_dir)
    if host_prefix:
        host_dir = str(Path(host_prefix) / run_dir.name)

    out = {"dir": host_dir, "container_dir": str(run_dir),
           "files": [], "root": None, "bytes_total": 0, "bytes_stored": 0}

    for path in sorted(run_dir.iterdir()):
        if not path.is_file():
            continue
        size = path.stat().st_size
        out["bytes_total"] += size
        rec = {"name": path.name, "bytes": size, "sha256": sha256_of(path)}

        if path.suffix.lower() in BULK_SUFFIXES:
            # Path only. This is the deliberate exception.
            rec["stored"] = False
            rec["path"] = str(Path(host_dir) / path.name)
            out["root"] = rec
            continue

        if fs is not None:
            with open(path, "rb") as fh:
                rec["gridfs_id"] = fs.put(
                    fh, filename=f"{run_dir.name}/{path.name}",
                    sha256=rec["sha256"], run_dir=run_dir.name)
            rec["stored"] = True
            out["bytes_stored"] += size
        else:
            rec["stored"] = False
        out["files"].append(rec)

    return out


def run_number(run_dir: Path) -> int | None:
    m = re.fullmatch(r"Run_(\d+)", run_dir.name)
    return int(m.group(1)) if m else None


def build_document(run_dir: Path, fs, *, request=None, log_lines=None,
                   started=None, ended=None, status=None,
                   xml_path=None, dcs_path=None, sector=None,
                   host_prefix=None, shift=None, dee=None, location=None) -> dict:
    """One run document, from whatever is known about the run.

    `shift` is who was on shift when the run started - {"operator", "station",
    "since"} - and `location` is the test centre, which comes from the
    recorder's own environment rather than from anything typed on the
    dashboard. Both may be None: an unattributed run is a correct record of a
    run nobody claimed, and is much better than a guessed one.
    """
    outputs = ingest_run_dir(run_dir, fs, host_prefix) if run_dir else {}

    # Ph2_ACF writes the configuration it actually ran with into the run
    # directory. Prefer that over the requested file: they differ whenever
    # someone edits settings between selecting a config and pressing start.
    used = None
    if run_dir:
        cand = run_dir / USED_CONFIG
        if cand.is_file():
            used = inline_file(cand)

    xml = inline_file(Path(xml_path)) if xml_path else None

    # Ph2_ACF rewrites the config and drops comments, so the module names
    # survive only in the file that was handed to it. Fall back to the saved
    # one anyway, in case a future version keeps them.
    modules = []
    for source in (xml, used):
        if source and source.get("content"):
            modules = parse_modules(source["content"])
            if modules:
                break

    hardware = {}
    for source in (used, xml):
        if source and source.get("content"):
            hardware = parse_hwdescription(source["content"])
            if hardware:
                break

    shift = shift or {}
    dee = dee or {}
    doc = {
        "run": run_number(run_dir) if run_dir else None,
        "status": status,
        "started": started,
        "ended": ended,
        "day": (started or ended or utcnow()).strftime("%Y-%m-%d"),
        "request": request or {},
        "sector": sector,
        # Top level, not buried in `request`, because "every run this person
        # took" and "every run on that bench" are questions the log should
        # answer with an index rather than a scan.
        "operator": shift.get("operator") or None,
        "station": shift.get("station") or None,
        "location": location or None,
        "shift_set_at": shift.get("since") or None,
        "dee_identifier": dee.get("identifier") or None,
        "dee_set_at": dee.get("since") or None,
        "modules": [m["module"] for m in modules],
        "module_detail": modules,
        "hardware": hardware,
        "config": {
            "xml_requested": xml,
            "xml_used": used,
            "dcs": inline_file(Path(dcs_path)) if dcs_path else None,
        },
        "log": {"lines": len(log_lines or []), "text": "\n".join(log_lines or [])},
        "outputs": outputs,
        "ingested_at": utcnow(),
    }
    if started and ended:
        doc["duration_s"] = round((ended - started).total_seconds(), 1)
    return doc


def ensure_indexes(coll):
    """Indexes for the questions this log exists to answer."""
    coll.create_index("run")
    coll.create_index("started")
    coll.create_index("day")
    coll.create_index("modules")                       # every test a module saw
    coll.create_index("operator")                      # every run one person took
    coll.create_index("station")
    coll.create_index("location")
    coll.create_index("dee_identifier")
    coll.create_index("request.calibration")
    coll.create_index("config.xml_used.sha256")        # same config, which runs
    coll.create_index("hardware.target_ip")
