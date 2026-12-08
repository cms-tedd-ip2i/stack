#!/usr/bin/env python3
"""Ask Ph2_ACF which calibrations it has, instead of hardcoding a list.

`runCalibration --help` prints its own catalogue, grouped by module type and
then by suite. Parsing that means the list follows Ph2_ACF: when a new test
is added upstream, it appears here with no edit on our side.

    --help-file F   parse a saved help text instead of running the binary
    --json          emit the structure as JSON

Running `runCalibration --help` starts no calibration: it prints usage and
exits before touching any hardware.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*m")

# "08.12.2026 21:38:05: |1403...|I| " on the first line only
LOGPREFIX = re.compile(r"^\d{2}\.\d{2}\.\d{4} [\d:]+: \|\d+\|\w\| ")

HELP_CMD = ("source /opt/Ph2_ACF/setup.sh >/dev/null 2>&1; "
            "runCalibration --help 2>&1")

# Inside the -c block the catalogue is laid out purely by tab depth:
#   1 tab   a category ("2S Module Calibrations"), and the ---- rules
#   2 tabs  a suite ("2SfullTest")
#   3 tabs  a calibration ("PedeNoise: Measure noise and Pedestal/pulse peak")
RULE = re.compile(r"^-{10,}$")
CALIB = re.compile(r"^(?P<name>\S+?):\s*(?P<desc>.*)$")


def depth(line: str) -> int:
    n = 0
    while n < len(line) and line[n] == "\t":
        n += 1
    return n


def clean(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        line = ANSI.sub("", line)
        line = LOGPREFIX.sub("", line)
        out.append(line.rstrip())
    return out


def parse(text: str) -> dict:
    """{category: {suite: [{name, desc}, ...]}} plus a flat, sorted set."""
    cats: dict[str, dict[str, list]] = {}
    cat = suite = None
    in_calibs = False

    for line in clean(text):
        if not in_calibs:
            if line.startswith("-c <value>") or "--calibration" in line:
                in_calibs = True
            continue

        body = line.strip()
        # Back at column 0 on another option: the catalogue is over.
        if body and depth(line) == 0 and line.startswith("-"):
            break
        if not body or RULE.match(body):
            continue

        d = depth(line)
        if d <= 1:
            # "Calibration to run. List of available calibrations:" sits at
            # the same depth as a category; a real category never ends in ':'.
            if body.endswith(":"):
                continue
            cat = body
            cats.setdefault(cat, {})
            suite = None
        elif d == 2 and cat is not None:
            suite = body
            cats[cat].setdefault(suite, [])
        elif d >= 3 and cat is not None and suite is not None:
            m = CALIB.match(body)
            name, desc = (m.group("name"), m.group("desc")) if m else (body, "")
            cats[cat][suite].append({"name": name, "desc": desc.strip()})

    suites, calibs = set(), {}
    for cat, groups in cats.items():
        for suite, members in groups.items():
            suites.add(suite)
            for c in members:
                calibs.setdefault(c["name"], c["desc"])

    return {
        "categories": cats,
        "suites": sorted(suites),
        "calibrations": sorted(calibs),
        "descriptions": calibs,
        # What -c will accept: a suite name or a single calibration.
        "all": sorted(suites | set(calibs)),
    }


def from_container(container: str = "ph2acf-ph2_acf-1") -> str:
    res = subprocess.run(["docker", "exec", container, "bash", "-lc", HELP_CMD],
                         capture_output=True, text=True, timeout=120)
    return res.stdout + res.stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--help-file")
    ap.add_argument("--container", default="ph2acf-ph2_acf-1")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    text = (open(a.help_file).read() if a.help_file
            else from_container(a.container))
    got = parse(text)
    if not got["all"]:
        sys.exit("parsed no calibrations - has the --help layout changed?")

    if a.json:
        print(json.dumps(got, indent=1))
        return

    for cat, groups in got["categories"].items():
        print(f"\n=== {cat} ===")
        for suite, members in groups.items():
            print(f"  {suite}  ({len(members)})")
            for c in members:
                print(f"      {c['name']}")
    print(f"\n{len(got['suites'])} suites, "
          f"{len(got['calibrations'])} distinct calibrations, "
          f"{len(got['all'])} accepted -c values")


if __name__ == "__main__":
    main()
