#!/usr/bin/env python3
"""Ingest Results/Run_* directories that predate the logger.

A backfilled run has no MQTT history, so it carries no request, no operator
log and no start time - only what the directory itself proves: the files, the
configuration Ph2_ACF saved, the modules named in it, and the mtime. It is
marked source="backfill" so nobody mistakes a reconstructed record for an
observed one.

Idempotent: a run already in the collection is skipped unless --replace.
"""
from __future__ import annotations

import argparse
import datetime
import os
import sys
from pathlib import Path

import gridfs
from pymongo import MongoClient

from ingest import build_document, ensure_indexes, run_number


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=os.environ.get("RESULTS_DIR",
                                                        "/data/Results"))
    ap.add_argument("--host-prefix", default=os.environ.get(
        "RESULTS_HOST_PREFIX") or None)
    ap.add_argument("--mongo-uri", default=os.environ.get(
        "MONGO_URI", "mongodb://mongo:27017"))
    ap.add_argument("--db", default=os.environ.get("MONGO_DB", "tracker_dcs"))
    ap.add_argument("--site", default=os.environ.get("SITE") or None,
                    help="test centre to record on these runs")
    ap.add_argument("--replace", action="store_true",
                    help="re-ingest runs already present")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would be ingested; store nothing")
    ap.add_argument("--apply", action="store_true",
                    help="actually ingest")
    a = ap.parse_args()

    # The compose default is --dry-run, so forgetting a flag must not silently
    # ingest 200 runs; and the reverse mistake - thinking you ingested when you
    # only previewed - is just as easy to make. Make the caller say which.
    if a.dry_run == a.apply:
        sys.exit("say which: --dry-run to preview, --apply to ingest")

    results = Path(a.results)
    if not results.is_dir():
        sys.exit(f"no such directory: {results}")

    client = MongoClient(a.mongo_uri, serverSelectionTimeoutMS=10000)
    client.admin.command("ping")
    db = client[a.db]
    coll, fs = db["runs"], gridfs.GridFS(db)
    ensure_indexes(coll)

    dirs = sorted((p for p in results.iterdir()
                   if p.is_dir() and run_number(p) is not None),
                  key=run_number)
    if a.limit:
        dirs = dirs[-a.limit:]

    done = skipped = 0
    for run_dir in dirs:
        n = run_number(run_dir)
        if not a.replace and coll.count_documents({"run": n}, limit=1):
            skipped += 1
            continue

        mtime = datetime.datetime.fromtimestamp(
            run_dir.stat().st_mtime, datetime.timezone.utc)
        # location, but never an operator: the site is a property of this
        # host and is as true of a 2024 run as of today's, while who pressed
        # the button is exactly what a backfilled run cannot know.
        doc = build_document(
            run_dir, None if a.dry_run else fs,
            request={}, log_lines=[], started=None, ended=mtime,
            status="unknown", host_prefix=a.host_prefix,
            shift=None, location=a.site)
        doc["source"] = "backfill"
        doc["note"] = ("reconstructed from the run directory; no MQTT history, "
                       "so no request, log or start time")

        nfiles = len(doc["outputs"].get("files", []))
        size = doc["outputs"].get("bytes_total", 0)
        mods = len(doc.get("modules", []))
        print(f"{run_dir.name:10s} {mtime:%Y-%m-%d %H:%M}  "
              f"{nfiles:3d} files  {size/1e6:6.1f} MB  {mods:2d} modules"
              f"{'  [dry run]' if a.dry_run else ''}")

        if not a.dry_run:
            if a.replace:
                coll.delete_many({"run": n})
            coll.insert_one(doc)
        done += 1

    print(f"\ningested {done}, skipped {skipped} already present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
