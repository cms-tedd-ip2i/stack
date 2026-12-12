#!/usr/bin/env python3
"""Build POTATO-format ROOT files, one per module, for a finished Ph2_ACF run.

Runs inside the ph2_acf container, which has ROOT but no PyROOT and no pip
packages, so this uses the standard library only and hands the ROOT work to
make_potato.C.

POTATO grades module by module, so a run covering several optical groups
produces one file per module: the Ph2_ACF content is cut down to that module's
optical group, then the monitoring measured over the run is added.

What comes from where
    Ph2_ACF ROOT    the run's own Results.root
    HV / LV         SY4527 measurement, InfluxDB (the DCS stack)
    environment     labview measurement, InfluxDB (LABVIEW_INFLUX_URL, which
                    today is the old stack on lyovis12; once LabVIEW posts to
                    the live stack, drop the override and it follows)
    IV              iv_scan measurement, written by control_ps.py since 9 Dec
                    2026; runs before that have none and the IV block is left
                    out rather than faked
    module serial   modules.json, keyed by Dee position -- Ph2_ACF does not
                    record it, unlike GIPHT, so it is the one carried value

Called by daq_lyon.py on ph2_acf/commands/make_potato; also runnable by hand:

    python3 potato_builder.py --payload /tmp/req.json
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MACRO = os.path.join(HERE, "make_potato.C")
MODULE_MAP = os.path.join(HERE, "modules.json")

# TDatime counts seconds from this instant, and the ROOT macro expects that.
ROOT_EPOCH = datetime.datetime(1995, 1, 1)

DEFAULT_INFLUX = os.environ.get("SY4527_INFLUX_URL", "http://134.158.139.120:8087")
DEFAULT_ORG = os.environ.get("INFLUX_ORG", "cms-tedd")
DEFAULT_BUCKET = os.environ.get("INFLUX_BUCKET", "my-bucket")
PH2ACF_VERSION = os.environ.get("POTATO_PH2ACF_VERSION", "v1-00")


def log(message):
    sys.stdout.write("POTATO: %s\n" % message)
    sys.stdout.flush()


def parse_time(text):
    text = text.strip().replace("Z", "")
    if "." in text:
        head, _, tail = text.partition(".")
        text = head + "." + tail[:6]
    try:
        return datetime.datetime.fromisoformat(text)
    except ValueError:
        return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")


def root_seconds(when):
    return (when - ROOT_EPOCH).total_seconds()


def influx_csv(url, token, flux):
    """POST a Flux query, return the rows as dicts. Empty list on any failure."""
    request = urllib.request.Request(
        "%s/api/v2/query?org=%s" % (url.rstrip("/"), DEFAULT_ORG),
        data=flux.encode("utf-8"),
        headers={
            "Authorization": "Token %s" % token,
            "Accept": "application/csv",
            "Content-type": "application/vnd.flux",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = response.read().decode("latin-1")
    except (urllib.error.URLError, OSError) as exc:
        log("query failed against %s: %s" % (url, exc))
        return []
    return [r for r in csv.DictReader(io.StringIO(body.replace("\r", ""))) if r.get("_time")]


def query_channel(url, token, start, stop, slot, channel):
    """vreq / ireq / on for one CAEN channel, oldest first."""
    flux = (
        'from(bucket:"%s") |> range(start:%s, stop:%s)\n'
        ' |> filter(fn:(r)=>r._measurement=="SY4527" and '
        '(r._field=="vreq" or r._field=="ireq" or r._field=="on"))\n'
        ' |> filter(fn:(r)=> r.slot=="%s" and r.number=="%s")\n'
        ' |> pivot(rowKey:["_time"], columnKey:["_field"], valueColumn:"_value")\n'
        ' |> keep(columns:["_time","vreq","ireq","on"])\n' % (DEFAULT_BUCKET, start, stop, slot, channel)
    )
    rows = []
    for row in influx_csv(url, token, flux):
        try:
            rows.append((root_seconds(parse_time(row["_time"])),
                         float(row.get("ireq") or 0.0), float(row.get("vreq") or 0.0)))
        except ValueError:
            continue
    rows.sort()
    return rows


def query_environment(url, token, start, stop):
    """Temperature, humidity and dew point from the LabVIEW stream.

    The field names carry a degree sign in a non-UTF-8 byte, so they are matched
    by prefix rather than compared exactly.
    """
    flux = (
        'from(bucket:"%s") |> range(start:%s, stop:%s)\n'
        ' |> filter(fn:(r)=>r._measurement=="labview" and r._field =~ /^1_(T |Tr |Igro)/)\n'
        ' |> aggregateWindow(every:10s, fn:mean, createEmpty:false)\n'
        ' |> keep(columns:["_time","_field","_value"])\n' % (DEFAULT_BUCKET, start, stop)
    )
    merged = {}
    for row in influx_csv(url, token, flux):
        field = row["_field"]
        key = "T" if field.startswith("1_T ") else \
            "RH" if field.startswith("1_Igro") else \
            "DP" if field.startswith("1_Tr") else None
        if key is None:
            continue
        try:
            when = root_seconds(parse_time(row["_time"]))
            merged.setdefault(when, {})[key] = float(row["_value"])
        except ValueError:
            continue
    rows = [(t, v["T"], v["RH"], v["DP"]) for t, v in sorted(merged.items())
            if {"T", "RH", "DP"} <= set(v)]
    return rows


def query_iv(url, token, start, stop, position):
    """The IV curve for one module, if a scan was recorded in the window."""
    flux = (
        'from(bucket:"%s") |> range(start:%s, stop:%s)\n'
        ' |> filter(fn:(r)=>r._measurement=="iv_scan" and r.module=="%s")\n'
        ' |> filter(fn:(r)=> r._field=="voltage" or r._field=="current_na")\n'
        ' |> pivot(rowKey:["_time"], columnKey:["_field"], valueColumn:"_value")\n'
        ' |> keep(columns:["_time","voltage","current_na"])\n' % (DEFAULT_BUCKET, start, stop, position)
    )
    rows = []
    for row in influx_csv(url, token, flux):
        try:
            rows.append((float(row["voltage"]), float(row["current_na"]),
                         parse_time(row["_time"])))
        except (ValueError, KeyError, TypeError):
            continue
    rows.sort()
    return rows


def query_module_temps(url, token, start, stop, optical_group):
    """The module's own temperatures, per optical group.

    POTATO reads SENSOR_TEMP_C out of the ROOT rather than from our CSV, so
    these go into the file as the graphs it looks for. They are not the box
    air: a module runs well above the air around it, and the grading cuts are
    temperature dependent, so the two must not be confused.
    """
    fields = {"sensor": "Sensor_OG%s_temp" % optical_group,
              "lpgbt": "LpGBT_OG%s_temp" % optical_group}
    out = {}
    for key, field in fields.items():
        flux = (
            'from(bucket:"%s") |> range(start:%s, stop:%s)\n'
            ' |> filter(fn:(r)=>r._measurement=="ph2acf_temperature" and r._field=="%s")\n'
            ' |> keep(columns:["_time","_value"])\n' % (DEFAULT_BUCKET, start, stop, field)
        )
        rows = []
        for row in influx_csv(url, token, flux):
            try:
                rows.append((root_seconds(parse_time(row["_time"])), float(row["_value"])))
            except (ValueError, KeyError, TypeError):
                continue
        rows.sort()
        out[key] = rows
    return out


def nearest(series, when, column=1):
    """The sample of `series` closest in time to `when`; "" if there is none."""
    if not series:
        return ""
    best = min(series, key=lambda row: abs(row[0] - when))
    return round(best[column], 4)


def write_csv(path, rows):
    with open(path, "w") as fh:
        for row in rows:
            fh.write(",".join("%.6f" % v for v in row) + "\n")


def write_pairs(path, pairs):
    with open(path, "w") as fh:
        for key, value in pairs.items():
            fh.write("%s\t%s\n" % (key, str(value).replace("\n", " ")))


def at(rows, column, which):
    if not rows:
        return ""
    return round(rows[0 if which == "start" else -1][column], 4)


# The configuration version the DB records alongside the ROOT. GIPHT sends
# v1-00 and nothing in our chain varies it, so it is a constant until the
# schema says otherwise.
DB_CONF_VERSION = "v1-00"

DB_HEADER = ("#NameLabel,%s\n#Date,%s\n#Comment,%s\n#Location,%s\n"
             "#Inserter,%s\n#RunType,%s\n\n")


def db_header(entry, payload, started, comment):
    """The six lines every record py4dbupload reads begins with.

    #Location is the database's own location code -- "Lyon" for this
    institute -- and not the free text "IP2I Lyon" that the run log carries.
    The loader validates it against registered locations, so the two must not
    be conflated.
    """
    return DB_HEADER % (
        entry["serial"],
        started.strftime("%Y-%m-%d %H:%M:%S"),
        comment,
        payload.get("db_location", "Lyon"),
        payload.get("operator", ""),
        payload.get("run_type", ""),
    )


def write_db_csvs(outdir, root_name, entry, payload, started, iv_db,
                  env_t, env_rh, station, task):
    """The two files py4dbupload ingests: one IV record, one ROOT record.

    They are written beside the ROOT file because the ModuleTest uploader
    resolves ROOT_FILE relative to the CSV's own directory, and are prefixed
    with the serial so that a sector's eight modules do not collide.

    The IV file is written only when there are points to put in it: an empty
    record would still upload, and a module recorded as measured with no
    measurement in it is worse than an absent one.
    """
    # No comma: the loader splits these header lines on commas, so a comma in
    # the comment silently truncates it.
    comment = payload.get("comment", "TEDD cold test on Dee Prod 9").replace(",", ";")
    written = []

    if iv_db:
        path = os.path.join(outdir, "%s_IV_DB_CSV_FILE.csv" % entry["serial"])
        with open(path, "w") as fh:
            fh.write(db_header(entry, payload, started, comment))
            fh.write("STATION, AV_TEMP_DEGC, AV_RH_PRCNT\n")
            fh.write("%s,%s,%s\n\n" % (station, round(env_t, 4), round(env_rh, 4)))
            fh.write("VOLTS, CURRNT_NAMP, TEMP_DEGC, RH_PRCNT, TIME\n")
            for volts, amps, point_t, point_rh, when in iv_db:
                fh.write("%s,%s,%s,%s,%s\n"
                         % (round(volts, 4), round(amps, 2), point_t, point_rh,
                            when.strftime("%Y-%m-%d %H:%M:%S")))
        written.append(path)

    path = os.path.join(outdir, "%s_ModuleTest_DB_CSV_FILE.csv" % entry["serial"])
    with open(path, "w") as fh:
        fh.write(db_header(entry, payload, started, comment))
        fh.write("ROOT_FILE, ROOT_DATE, ROOT_VER, ROOT_CONF_VER, "
                 "ROOT_TEMP_DEGC,ROOT_CAL_NAME\n")
        fh.write("%s,%s,%s,%s,%s,%s\n"
                 % (root_name, started.strftime("%Y-%m-%d %H:%M:%S"),
                    PH2ACF_VERSION, DB_CONF_VERSION, round(env_t, 2), task))
    written.append(path)
    return written


XML_SEARCH = ("/opt/data", "/opt/Ph2_ACF/settings", "/opt/data/potato")


def resolve_xml(name):
    if os.path.isabs(name) and os.path.exists(name):
        return name
    for folder in XML_SEARCH:
        candidate = os.path.join(folder, os.path.basename(name))
        if os.path.exists(candidate):
            return candidate
    return None


def xml_modules(path):
    """[(optical group, Dee position)] for one FC7, read from its XML.

    The generator writes the module above each OpticalGroup as a comment:

        <!-- 2S module 13-24 (ring 13) on FC7 2.4 -> FMC L8 -->
        <OpticalGroup Id="3" ...>

    and the Id is NOT the position's index in any list, so this mapping has to
    be read rather than inferred. Ph2_ACF rewrites Configuration.xml in the run
    directory without the comments, which is why the source XML is used.
    """
    text = open(path, encoding="latin-1").read()
    pairs = []
    # The comment itself contains "->", so it cannot be matched with [^>].
    pattern = re.compile(
        r"<!--.*?module\s+(\S+)\s+\(ring.*?-->\s*<OpticalGroup\s+Id=\"(\d+)\"",
        re.S)
    for position, group in pattern.findall(text):
        pairs.append((int(group), position))
    return pairs


def board_target(path):
    """The FC7's address in a connection uri, which identifies the board."""
    match = re.search(r"target=([0-9.]+)", open(path, encoding="latin-1").read())
    return match.group(1) if match else None


def find_results_dir(payload, xml_path):
    """The run directory this FC7's data landed in.

    A sector run starts several boards at once, so there is a Run_N directory
    per FC7 and the right one has to be identified rather than guessed. The
    run's own Configuration.xml keeps the board address, so it is matched
    against the source XML's.
    """
    if payload.get("results_dir"):
        return payload["results_dir"]

    root = payload.get("results_root", "/opt/Ph2_ACF/Results")
    # The payload's times are UTC; .timestamp() on a naive datetime would read
    # them as the host's local time, which here is an hour off.
    def epoch(text):
        return (parse_time(text) - datetime.datetime(1970, 1, 1)).total_seconds()

    begin = epoch(payload["start"]) - 120
    end = epoch(payload["stop"]) + 900
    wanted = board_target(xml_path)

    best, best_mtime = None, None
    for name in os.listdir(root):
        if not name.startswith("Run_"):
            continue
        path = os.path.join(root, name)
        config = os.path.join(path, "Configuration.xml")
        root_file = os.path.join(path, "Results.root")
        if not os.path.exists(root_file) or not os.path.exists(config):
            continue
        # The ROOT file's own mtime, not the directory's: writing the POTATO
        # files into the run directory would otherwise move it out of range.
        mtime = os.path.getmtime(root_file)
        if not (begin <= mtime <= end):
            continue
        if wanted and board_target(config) != wanted:
            continue
        if best_mtime is None or mtime > best_mtime:
            best, best_mtime = path, mtime
    return best


def build_module(payload, position, optical_group, results_dir, catalogue, tokens, outdir):
    entry = catalogue.get(position)
    if entry is None:
        log("%s: no serial in modules.json, skipped" % position)
        return None

    start, stop = payload["start"], payload["stop"]
    hv_slot, hv_chan = entry["hv"]
    lv_slot, lv_chan = entry["lv"]

    hv = query_channel(tokens["sy4527_url"], tokens["sy4527"], start, stop, hv_slot, hv_chan)
    lv = query_channel(tokens["sy4527_url"], tokens["sy4527"], start, stop, lv_slot, lv_chan)
    env = query_environment(tokens["labview_url"], tokens["labview"], start, stop)
    iv = query_iv(tokens["sy4527_url"], tokens["sy4527"], start, stop, position)
    temps = query_module_temps(tokens["sy4527_url"], tokens["sy4527"],
                               start, stop, optical_group)

    env_t = sum(r[1] for r in env) / len(env) if env else 0.0
    env_rh = sum(r[2] for r in env) / len(env) if env else 0.0

    # Two things happen per point here. Reverse bias is written negative, as
    # GIPHT writes it and as POTATO's breakdown fit expects, while iv_scan
    # records the magnitudes the CAEN reports. And each point carries the
    # environment measured nearest to it in time rather than the run average:
    # the database stores TEMP_DEGC and RH_PRCNT per point, and a slow ramp
    # outlasts a change in the box.
    iv_rows, iv_db = [], []
    for voltage, current, when in iv:
        seconds = root_seconds(when)
        point_t = nearest(env, seconds, 1)
        point_rh = nearest(env, seconds, 2)
        if point_t == "":
            point_t, point_rh = round(env_t, 4), round(env_rh, 4)
        volts, amps = -abs(voltage), -abs(current)
        iv_rows.append((volts, amps, point_rh, point_t))
        iv_db.append((volts, amps, point_t, point_rh, when))

    workdir = os.path.join(outdir, "_work_%s" % position.replace("-", "_"))
    os.makedirs(workdir, exist_ok=True)
    write_csv(os.path.join(workdir, "hv.csv"), hv)
    write_csv(os.path.join(workdir, "lv.csv"), lv)
    write_csv(os.path.join(workdir, "env.csv"), env)
    write_csv(os.path.join(workdir, "iv.csv"), iv_rows)
    write_csv(os.path.join(workdir, "sensor.csv"), temps["sensor"])
    write_csv(os.path.join(workdir, "lpgbt.csv"), temps["lpgbt"])

    started = parse_time(start)
    tstart = int(env[0][1]) if env else 0
    temp = "+%dC" % tstart if tstart > 0 else "%dC" % tstart

    write_pairs(os.path.join(workdir, "Info.csv"), {
        "Setup": "TEDD cold test, Dee Prod 9, IP2I Lyon",
        "Tasks": "['%s']" % payload.get("task", "monitoronly"),
        "Task": payload.get("task", "monitoronly"),
        "Module_ID": entry["serial"],
        "Module_Slot": "OpticalGroup%s" % optical_group,
        "Module_Parts": "",
        "Date": started.strftime("%d-%m-%Y %H:%M:%S"),
        "LocalRunNumber": os.path.basename(results_dir.rstrip("/")).replace("Run_", ""),
        "Location": payload.get("location", "IP2I Lyon"),
        "Operator": payload.get("operator", ""),
        "Station_Name": payload.get("station", ""),
        # Info is ours to describe the run; the DB header's #RunType is the one
        # that must stay empty until the central value is agreed.
        "Run_Type": payload.get("run_type") or "mod_on_dee (local label)",
        "Ph2_ACF_Test": payload.get("task", "monitoronly"),
        "Ph2_ACF_Version": PH2ACF_VERSION,
        "Result_Folder": os.path.basename(results_dir.rstrip("/")),
        "Timezone": "UTC",
        "Comment": ("Dee position %s, optical group %s, %s. Serial from "
                    "modules.json: Ph2_ACF does not record it."
                    % (position, optical_group,
                       os.path.basename(results_dir.rstrip("/")))),
    })

    write_pairs(os.path.join(workdir, "Summary.csv"), {
        "HV Current at start of Module Test (uA)": at(hv, 1, "start"),
        "HV Current at stop of Module Test (uA)": at(hv, 1, "stop"),
        "LV Current at start of Module Test (A)": at(lv, 1, "start"),
        "LV Current at stop of Module Test (A)": at(lv, 1, "stop"),
        "Environment T at start of Module Test (C)": at(env, 1, "start"),
        "Environment T at stop of Module Test (C)": at(env, 1, "stop"),
        "RH at start of Module Test (%)": at(env, 2, "start"),
        "RH at stop of Module Test (%)": at(env, 2, "stop"),
        "HV Current at start of IV (uA)": round(iv[0][1] / 1000.0, 4) if iv else "",
        "HV Current at stop of IV (uA)": round(iv[-1][1] / 1000.0, 4) if iv else "",
        "Environment T at start of IV (C)": round(env_t, 3) if iv else "",
        "Environment T at stop of IV (C)": round(env_t, 3) if iv else "",
        "RH at start of IV (%)": round(env_rh, 3) if iv else "",
        "RH at stop of IV (%)": round(env_rh, 3) if iv else "",
    })

    out = os.path.join(outdir, "%s_%s_%s_%s.root"
                       % (entry["serial"], started.strftime("%Y-%m-%d_%Hh%Mm%Ss"),
                          temp, PH2ACF_VERSION))
    source = os.path.join(results_dir, "Results.root")
    command = ["root", "-l", "-b", "-q",
               '%s("%s","%s","OpticalGroup_%s","%s")'
               % (MACRO, source, out, optical_group, workdir)]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in result.stdout.decode("utf-8", "replace").splitlines():
        if "POTATO" in line or "Error" in line:
            log(line.strip())
    if not os.path.exists(out):
        log("%s: ROOT produced no file" % position)
        return None
    log("%s -> %s  (HV %d, LV %d, ENV %d, IV %d, SENSOR %d)"
        % (position, os.path.basename(out), len(hv), len(lv), len(env),
           len(iv), len(temps["sensor"])))

    written = write_db_csvs(outdir, os.path.basename(out), entry, payload,
                            started, iv_db, env_t, env_rh,
                            payload.get("station", ""),
                            payload.get("task", "monitoronly"))
    log("%s    db: %s" % (position, ", ".join(os.path.basename(p) for p in written)))
    if not iv_db:
        log("%s    no IV in the window, so no IV record to upload" % position)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload", required=True,
                        help="JSON file describing the run and its modules")
    args = parser.parse_args()

    with open(args.payload) as fh:
        payload = json.load(fh)
    with open(MODULE_MAP) as fh:
        catalogue = json.load(fh)

    tokens = {
        "sy4527_url": DEFAULT_INFLUX,
        # The DCS InfluxDB runs on lyoilcdaq02 and has its own token, which is
        # not the one in mu03's own my.env -- hence a separate variable.
        "sy4527": os.environ.get("SY4527_INFLUXDB_TOKEN", ""),
        "labview_url": os.environ.get("LABVIEW_INFLUX_URL", DEFAULT_INFLUX),
        "labview": os.environ.get("LABVIEW_INFLUXDB_TOKEN",
                                  os.environ.get("SY4527_INFLUXDB_TOKEN", "")),
    }
    if not tokens["sy4527"]:
        log("SY4527_INFLUXDB_TOKEN is not set; no monitoring can be read")
        return 1

    # The run type and the location code belong to the central database, not
    # to this stack, so they are configuration rather than defaults in code.
    # An unset run type is left empty on purpose: the loader rejects it, which
    # is the right outcome -- guessing one would file cold-test results under
    # a reception run type and quietly mix the two in every later query.
    payload.setdefault("run_type", os.environ.get("POTATO_RUN_TYPE", ""))
    payload.setdefault("db_location", os.environ.get("POTATO_DB_LOCATION", "Lyon"))
    if not payload["run_type"]:
        log("POTATO_RUN_TYPE is not set: the DB files will carry an empty "
            "#RunType and the loader will refuse them until the OT run type "
            "for a Dee sector test is agreed")
    for field in ("operator", "station"):
        if not payload.get(field):
            log("no %s in the payload: #%s will be empty"
                % (field, "Inserter" if field == "operator" else "Station"))

    outdir = payload.get("out_dir") or os.path.join(
        payload.get("results_root", "/opt/Ph2_ACF/Results"), "potato")
    os.makedirs(outdir, exist_ok=True)

    log("window %s .. %s, %d FC7(s)"
        % (payload["start"], payload["stop"], len(payload.get("jobs", []))))
    made = []
    processed = 0
    total = max(0, int(payload.get("module_total", 0)))
    def report(state, position=""):
        event = {"run_id": payload.get("run_id", ""), "state": state,
                 "processed": processed, "total": total,
                 "created": len(made), "module": position}
        sys.stdout.write("POTATO_PROGRESS " + json.dumps(event) + "\n")
        sys.stdout.flush()
    report("running")
    for job in payload.get("jobs", []):
        xml = resolve_xml(job.get("xml_file", ""))
        if not xml:
            log("%s: cannot find %s, skipped" % (job.get("fc7_id"), job.get("xml_file")))
            continue
        pairs = xml_modules(xml)
        if not pairs:
            log("%s: no module comments in %s, skipped" % (job.get("fc7_id"), xml))
            continue
        results_dir = find_results_dir(payload, xml)
        if not results_dir:
            log("%s: no run directory in the window for this board, skipped"
                % job.get("fc7_id"))
            continue
        log("%s: %s, %d module(s) in the XML"
            % (job.get("fc7_id"), os.path.basename(results_dir), len(pairs)))
        for optical_group, position in pairs:
            built = build_module(payload, position, optical_group, results_dir,
                                 catalogue, tokens, outdir)
            if built:
                made.append(built)
            processed += 1
            report("running", position)
    report("done" if total and len(made) == total else
           "partial" if made else "error")
    log("%d file(s) in %s" % (len(made), outdir))
    return 0 if made else 1


if __name__ == "__main__":
    sys.exit(main())
