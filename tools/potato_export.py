#!/usr/bin/env python3
"""Export Tracker DCS monitoring data into GIPHT-compatible YAML sidecars.

Background
----------
GIPHT (on lyocms36) runs Ph2_ACF and then feeds the output to POTATO via the
standalone `potatoconverters` repo (POTATOGiphtFormatter.py).  That formatter
does NOT read a database: for every directory that contains a `Results.root`
it picks up plain YAML sidecars next to it --

    Monitor*.yml                      HV / LV / Environment time series
    summary_AnalyseMonitorData*.yml   (optional)
    MonitorDQM*.root                  (optional, DQM histograms)
    IV_*.yml                          (optional, IV scan)

This script writes the `Monitor*.yml` sidecar for a Tracker DCS run, so the
unmodified GIPHT -> POTATO converter can grade a Tracker DCS test.  Nothing
from GIPHT or POTATO needs to be installed here.

Where the numbers come from
---------------------------
* test window + run metadata : `Detector/Calibration*Timestamp_Detector` and
  friends, read out of `Results.root` with ROOT inside the Ph2_ACF container
  (the only place ROOT exists on mu03).  NOTE: the Ph2_ACF container runs in
  UTC while the mu03 host is CET, so these strings are UTC.  Everything this
  script emits is UTC, consistently.
* HV / LV voltage + current  : InfluxDB measurement `SY4527`, tags
  slot(=board) / number(=channel), fields `vreq` / `ireq` (the *monitored*
  values; `vset` / `iset` are the setpoints).
* Environment T / RH / dewpoint : InfluxDB measurement `labview`, i.e. the
  LabVIEW data posted to web_server.  Until LabVIEW is repointed at
  http://lyoilcdaq02.in2p3.fr:5000/data this measurement is empty; the script
  then emits an empty Environment section and says so rather than failing.

Units
-----
POTATO expects currents in ampere.  The CAEN SY4527 reports HV current in the
unit of its active imRange (uA for the `Low` range configured in
config_files/dcs.yaml) and LV current in ampere.  The defaults below therefore
scale HV by 1e-6 and LV by 1.0.  Override with --hv-current-scale /
--lv-current-scale if the crate is reconfigured, and sanity-check the first
export against a known-good GIPHT file (GIPHT HV currents sit around 1e-9 A
with HV off and ~1e-6 A with HV on).

Usage
-----
    ./potato_export.py --run-dir ph2_acf_persisted/Results/Run_197 \
                       --module-id 2S_40_6_KIT-10025 \
                       --dcs-module 14-35

Only the standard library plus PyYAML is required; it runs on mu03's system
python3 (3.9) where the Results live.
"""

import argparse
import csv
import datetime as dt
import io
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is required: python3 -m pip install --user pyyaml")


TIME_FORMAT = "%Y-%m-%d %H:%M:%S"  # must match potatoconverters/Histogrammer.py

DETECTOR_KEYS = (
    "CalibrationStartTimestamp_Detector",
    "CalibrationStopTimestamp_Detector",
    "CalibrationName_Detector",
    "GitTag_Detector",
    "GitCommitHash_Detector",
    "HostName_Detector",
    "Username_Detector",
)

# LabVIEW column names, as they appear in web_server_files/header.csv and
# therefore as InfluxDB field keys on measurement `labview`.  There are two
# sensor blocks (1_ and 2_); --env-sensor picks one.
ENV_FIELD_TEMPLATES = {
    "Temperatures": "{s}_T [°C]",
    "Humidities": "{s}_Igro. [%]",
    "Dewpoints": "{s}_Tr [°C]",
}


def log(msg):
    print(msg, file=sys.stderr)


# --------------------------------------------------------------------------- #
# Results.root metadata
# --------------------------------------------------------------------------- #

ROOT_MACRO = r"""
void potato_meta(){
  TFile *f = TFile::Open("%(path)s");
  if(!f || f->IsZombie()){ printf("ERROR open failed\n"); return; }
  const char* keys[] = {%(keys)s};
  for(auto n : keys){
    TObjString *o = (TObjString*)f->Get(Form("Detector/%%s", n));
    if(o) printf("%%s\t%%s\n", n, o->GetString().Data());
  }
}
"""


def read_detector_meta(run_dir, container, container_results):
    """Read the Detector/* TObjStrings out of Results.root using ROOT in the
    Ph2_ACF container (mu03 has no ROOT outside it)."""
    run_name = os.path.basename(os.path.normpath(run_dir))
    in_container = "%s/%s/Results.root" % (container_results.rstrip("/"), run_name)
    keys = ", ".join('"%s"' % k for k in DETECTOR_KEYS)
    macro = ROOT_MACRO % {"path": in_container, "keys": keys}

    script = (
        "cat > /tmp/potato_meta.C <<'POTATO_EOF'\n%s\nPOTATO_EOF\n"
        "root -l -b -q /tmp/potato_meta.C" % macro
    )
    try:
        out = subprocess.run(
            ["docker", "exec", container, "bash", "-lc", script],
            capture_output=True, text=True, timeout=180,
        )
    except FileNotFoundError:
        raise SystemExit("`docker` not found; pass --start/--stop explicitly instead")
    except subprocess.TimeoutExpired:
        raise SystemExit("timed out reading %s via ROOT in %s" % (in_container, container))

    if out.returncode != 0:
        raise SystemExit("docker exec failed (%s):\n%s" % (out.returncode, out.stderr.strip()))
    if "ERROR open failed" in out.stdout:
        raise SystemExit("ROOT could not open %s inside %s" % (in_container, container))

    meta = {}
    for line in out.stdout.splitlines():
        if "\t" in line:
            k, _, v = line.partition("\t")
            if k in DETECTOR_KEYS:
                meta[k] = v.strip()
    if not meta:
        raise SystemExit("no Detector/* strings found in %s" % in_container)
    return meta


# --------------------------------------------------------------------------- #
# InfluxDB
# --------------------------------------------------------------------------- #

def influx_query(url, org, token, flux):
    req = urllib.request.Request(
        "%s/api/v2/query?org=%s" % (url.rstrip("/"), urllib.parse.quote(org)),
        data=flux.encode("utf-8"),
        headers={
            "Authorization": "Token %s" % token,
            "Content-Type": "application/vnd.flux",
            "Accept": "application/csv",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:400]
        raise SystemExit("InfluxDB HTTP %s: %s" % (exc.code, body))
    except urllib.error.URLError as exc:
        raise SystemExit("cannot reach InfluxDB at %s: %s" % (url, exc.reason))


def parse_annotated_csv(text):
    """Yield dicts from InfluxDB annotated CSV, handling the result-set breaks."""
    header = None
    for row in csv.reader(io.StringIO(text)):
        if not row or not any(c.strip() for c in row):
            header = None          # blank line separates result sets
            continue
        if row[0].startswith("#"):
            continue
        if header is None:
            header = row
            continue
        yield dict(zip(header, row))


def flux_str(value):
    return '"%s"' % str(value).replace("\\", "\\\\").replace('"', '\\"')


def query_series(args, token, measurement, field_map, extra_filter=""):
    """Query `measurement` over the window and return {outname: [str, ...]}
    plus aligned Timestamps, pivoted on _time so every row is complete."""
    fields = " or ".join("r._field == %s" % flux_str(f) for f in field_map.values())
    flux = (
        'from(bucket: %(bucket)s)\n'
        '  |> range(start: %(start)s, stop: %(stop)s)\n'
        '  |> filter(fn: (r) => r._measurement == %(meas)s)\n'
        '%(extra)s'
        '  |> filter(fn: (r) => %(fields)s)\n'
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
        '  |> sort(columns: ["_time"])\n'
        % {
            "bucket": flux_str(args.influx_bucket),
            "start": args.window_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "stop": args.window_stop.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "meas": flux_str(measurement),
            "extra": extra_filter,
            "fields": fields,
        }
    )
    if args.every:
        flux += '  |> aggregateWindow(every: %s, fn: mean, createEmpty: false)\n' % args.every

    text = influx_query(args.influx_url, args.influx_org, token, flux)

    out = {"Timestamps": []}
    for name in field_map:
        out[name] = []
    seen = 0
    for row in parse_annotated_csv(text):
        t = row.get("_time")
        if not t:
            continue
        values = {}
        complete = True
        for name, field in field_map.items():
            raw = row.get(field, "")
            if raw == "":
                complete = False
                break
            values[name] = raw
        if not complete:
            continue
        out["Timestamps"].append(parse_rfc3339(t).strftime(TIME_FORMAT))
        for name, raw in values.items():
            out[name].append(raw)
        seen += 1
    return out, seen


def query_iv_points(args, token, hv_slot, hv_chan, env):
    """Reconstruct the IV curve from what the CAEN status loop already recorded.

    control_ps.py publishes every channel's VMon/IMon/V0Set to /SY4527/status
    once a second, and telegraf writes all of it to InfluxDB.  An IV scan
    therefore needs no data writer of its own: the samples are already there,
    and the only thing to recover is which sample belongs to which rung of the
    ladder.

    `vset` (V0Set) is the giveaway -- it changes exactly once per rung and is
    constant while the channel settles.  So group consecutive samples by vset
    and keep the LAST one of each group, which is the most settled reading.
    That mirrors GIPHT, which reads the supply only after its settling time.

    Units: GIPHT's CAEN branch multiplies IMon by 1e3 to fill the IV file, i.e.
    the SY4527 reports microampere and POTATO's IV files are in NANOampere
    (POTATOGiphtFormatter then applies *1e-3 to plot microampere).  Note this
    is a different unit from Monitor*.yml, whose HV currents are in ampere.
    """
    field_map = {"Voltages": "vreq", "Currents": "ireq", "Setpoints": "vset"}
    series, _ = query_series(
        args, token, "SY4527", field_map,
        '  |> filter(fn: (r) => r.slot == %s and r.number == %s)\n'
        % (flux_str(hv_slot), flux_str(hv_chan)))

    rungs = group_rungs(series["Setpoints"])
    env_index = build_env_index(env)
    points = []
    for i in rungs:
        point = {
            "Timestamp": series["Timestamps"][i],
            "Voltage": float(series["Voltages"][i]),
            # microampere -> nanoampere, the unit POTATO's IV files use
            "Current": float(series["Currents"][i]) * 1e3,
        }
        nearest = nearest_env(env_index, point["Timestamp"])
        if nearest:
            point["Temperature"] = nearest["Temperatures"]
            point["Relative Humidity"] = nearest["Humidities"]
        points.append(point)
    return points, len(rungs)


IV_PNG_MACRO = r"""
void potato_iv_png(){
  const int n = %(n)d;
  double v[%(n)d] = {%(volts)s};
  double i[%(n)d] = {%(amps)s};
  TCanvas c("c", "IV", 900, 650);
  c.SetGrid();
  c.SetLeftMargin(0.13);
  TGraph g(n, v, i);
  g.SetTitle("IV Curve - %(module)s (run %(run)s);Voltage [-V];Current [-uA]");
  g.SetMarkerStyle(20);
  g.SetMarkerSize(0.8);
  g.SetMarkerColor(kBlue+1);
  g.SetLineColor(kBlue+1);
  g.Draw("ALP");
  c.SaveAs("%(out)s");
}
"""


def write_iv_png(args, run_name, module_id, run_number, points, host_path):
    """Save the IV curve as a PNG beside the YAML, the way GIPHT does.

    Drawn through ROOT in the Ph2_ACF container: it is already used to read
    Results.root, so this needs no plotting library on the host.  Signs are
    flipped to positive and current converted to microampere, matching the
    axis convention POTATO itself uses ("Voltage [-V]", "Current [-uA]").
    """
    volts = [abs(p["Voltage"]) for p in points]
    amps = [abs(p["Current"]) * 1e-3 for p in points]   # nA -> uA
    container_png = "%s/%s/%s" % (args.container_results.rstrip("/"),
                                  run_name, os.path.basename(host_path))
    macro = IV_PNG_MACRO % {
        "n": len(points),
        "volts": ", ".join("%.6g" % v for v in volts),
        "amps": ", ".join("%.6g" % a for a in amps),
        "module": module_id,
        "run": run_number,
        "out": container_png,
    }
    script = ("cat > /tmp/potato_iv_png.C <<'POTATO_EOF'\n%s\nPOTATO_EOF\n"
              "root -l -b -q /tmp/potato_iv_png.C" % macro)
    try:
        proc = subprocess.run(["docker", "exec", args.container, "bash", "-lc", script],
                              capture_output=True, text=True, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        log("  could not draw the IV png: %s" % exc)
        return
    # ROOT announces the file on stderr, not stdout.
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 or "has been created" not in output:
        log("  could not draw the IV png: %s" % output.strip()[:300])
        return
    log("wrote %s" % host_path)


def group_rungs(setpoints):
    """Index of the LAST sample of each run of equal consecutive setpoints.

    One rung of the ladder = one V0Set value held while the channel settles;
    its last sample is the most settled reading.  A setpoint the ladder visits
    twice non-consecutively yields two rungs, which is correct -- a ramp back
    down is a separate measurement, not the same point.
    """
    rungs = []
    previous = object()
    for i, setpoint in enumerate(setpoints):
        if setpoint == previous:
            rungs[-1] = i
        else:
            rungs.append(i)
            previous = setpoint
    return rungs


def build_env_index(env):
    """[(datetime, {field: value}), ...] sorted, for nearest-in-time lookup."""
    index = []
    for i, stamp in enumerate(env.get("Timestamps", [])):
        try:
            when = dt.datetime.strptime(stamp, TIME_FORMAT)
        except ValueError:
            continue
        index.append((when, {k: env[k][i] for k in ("Temperatures", "Humidities")
                             if k in env and i < len(env[k])}))
    index.sort(key=lambda row: row[0])
    return index


def nearest_env(index, stamp):
    if not index:
        return None
    try:
        when = dt.datetime.strptime(stamp, TIME_FORMAT)
    except ValueError:
        return None
    best = min(index, key=lambda row: abs((row[0] - when).total_seconds()))
    return best[1]


def parse_rfc3339(value):
    """Parse InfluxDB's RFC3339 timestamps (nanosecond precision, UTC)."""
    cleaned = re.sub(r"\.(\d{6})\d*", r".\1", value.rstrip("Z"))
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    raise ValueError("unrecognised timestamp %r" % value)


def scale(values, factor):
    if factor == 1.0:
        return values
    out = []
    for v in values:
        try:
            out.append("%.10g" % (float(v) * factor))
        except (TypeError, ValueError):
            out.append(v)
    return out


# --------------------------------------------------------------------------- #
# channel mapping
# --------------------------------------------------------------------------- #

def resolve_channels(args):
    """Return (hv_slot, hv_channel, lv_slot, lv_channel)."""
    explicit = (args.hv_slot, args.hv_channel, args.lv_slot, args.lv_channel)
    if all(v is not None for v in explicit):
        return explicit
    if any(v is not None for v in explicit):
        raise SystemExit("give all four of --hv-slot/--hv-channel/--lv-slot/--lv-channel, or none")

    if not args.dcs_module and args.dcs_channel is None:
        raise SystemExit("need --dcs-module or --dcs-channel (or the four explicit slot/channel options)")

    if not os.path.exists(args.dcs_config):
        raise SystemExit("dcs config not found: %s" % args.dcs_config)
    with open(args.dcs_config) as fh:
        cfg = yaml.safe_load(fh) or {}
    channels = cfg.get("channels", {})

    entry = None
    if args.dcs_channel is not None:
        entry = channels.get(str(args.dcs_channel))
        if entry is None:
            raise SystemExit("channel %s not in %s" % (args.dcs_channel, args.dcs_config))
    else:
        for key, value in channels.items():
            if str(value.get("module")) == args.dcs_module:
                entry = value
                log("  dcs.yaml: module %s is channel '%s'" % (args.dcs_module, key))
                break
        if entry is None:
            raise SystemExit(
                "module %r not in %s (known: %s)"
                % (args.dcs_module, args.dcs_config,
                   ", ".join(sorted(str(v.get("module")) for v in channels.values())))
            )

    hv, lv = entry.get("hv", {}), entry.get("lv", {})
    resolved = []
    for label, block in (("hv", hv), ("lv", lv)):
        channel = dcs_channel_of(block)
        if "board" not in block or channel is None:
            raise SystemExit("incomplete %s mapping in %s" % (label, args.dcs_config))
        resolved += [block["board"], channel]
    return tuple(resolved)


def dcs_channel_of(block):
    """The channel number of an hv/lv block, whichever key spelling is used.

    config_files/dcs.yaml and dcs_sector2.yaml spell it `channel`, while
    dcs_sector5.yaml spells it `chan`. Accepting both avoids silently
    dropping a whole sector's mapping.
    """
    for key in ("channel", "chan"):
        if key in block:
            return block[key]
    return None


# --------------------------------------------------------------------------- #
# summary
# --------------------------------------------------------------------------- #

def build_summary(hv, lv, env):
    """The subset of GIPHT's 16 Summary keys that Tracker DCS can fill in.

    The IV-related keys are deliberately absent: Tracker DCS has no IV scan
    (hvps_ctrl.py only does ramping), so there is nothing honest to put there.
    The formatter reads Summary with .get(), so missing keys are fine.
    """
    summary = {}

    def edge(series, key, factor=1.0):
        values = series.get(key, [])
        if not values:
            return None, None
        first, last = values[0], values[-1]
        if factor != 1.0:
            first, last = scale([first], factor)[0], scale([last], factor)[0]
        return first, last

    hv_first, hv_last = edge(hv, "Currents")
    if hv_first is not None:
        summary["HV Current at start of module test (A)"] = hv_first
        summary["HV Current at end of module test (A)"] = hv_last

    lv_first, lv_last = edge(lv, "Currents")
    if lv_first is not None:
        # GIPHT distinguishes configured/unconfigured by where in the test the
        # sample sits; without that bookkeeping only the honest edges are set.
        summary["LV Current module unconfigured (A)"] = lv_first
        summary["LV Current module configured end of module test (A)"] = lv_last

    t_first, t_last = edge(env, "Temperatures")
    if t_first is not None:
        summary["T at start of ModuleTest (T)"] = t_first
        summary["T at end of ModuleTest (T)"] = t_last

    rh_first, rh_last = edge(env, "Humidities")
    if rh_first is not None:
        summary["RH at start of ModuleTest (%)"] = rh_first
        summary["RH at end of ModuleTest (%)"] = rh_last

    return summary


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def write_via_container(container, container_path, text):
    """Write a file inside the container's own bind mount.

    Ph2_ACF runs as root and creates Results/Run_<N>/ as root:root 755, so the
    host account (daqtedd, uid 1000) cannot create the sidecar next to
    Results.root even though it owns Results/ itself.  mu03 has no passwordless
    sudo, so instead of changing ownership we hand the bytes to the container,
    which already owns the directory.
    """
    proc = subprocess.run(
        ["docker", "exec", "-i", container, "bash", "-c",
         "cat > %s" % shlex.quote(container_path)],
        input=text, capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        raise SystemExit("writing through %s failed: %s" % (container, proc.stderr.strip()))


def emit(args, run_dir, run_name, path, document):
    """Write a sidecar, falling back to the container when the run directory is
    root-owned (Ph2_ACF creates it from inside the container)."""
    text = yaml.safe_dump(document, default_flow_style=False, allow_unicode=True)
    try:
        with open(path, "w") as fh:
            fh.write(text)
        log("wrote %s" % path)
        return
    except PermissionError:
        pass
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(run_dir):
        raise SystemExit(
            "cannot write %s and it is not inside --run-dir, so it cannot be "
            "written through the container either" % path)
    container_path = "%s/%s/%s" % (args.container_results.rstrip("/"),
                                   run_name, os.path.basename(path))
    write_via_container(args.container, container_path, text)
    log("wrote %s (via %s, the run directory is root-owned)" % (path, args.container))


def read_token(args):
    token = os.environ.get("TRACKER_DCS_INFLUXDB_TOKEN")
    if token:
        return token.strip()
    path = os.path.expanduser(args.influx_token_file)
    if os.path.exists(path):
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line and line.split("=", 1)[0].isupper():
                    line = line.split("=", 1)[1].strip()
                return line
    raise SystemExit(
        "no InfluxDB token: set $TRACKER_DCS_INFLUXDB_TOKEN or create %s (chmod 600)" % path
    )


def parse_args(argv):
    p = argparse.ArgumentParser(
        description="Write GIPHT-compatible Monitor*.yml next to a Ph2_ACF Results.root",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--run-dir", required=True,
                   help="directory holding Results.root, e.g. ph2_acf_persisted/Results/Run_197")
    p.add_argument("--module-id", required=True,
                   help="module identifier for Info.ID and the filename, e.g. 2S_40_6_KIT-10025")

    g = p.add_argument_group("HV/LV channel mapping")
    g.add_argument("--dcs-config", default="config_files/dcs.yaml")
    g.add_argument("--dcs-module", help="module name as spelled in dcs.yaml, e.g. 14-35")
    g.add_argument("--dcs-channel", type=int, help="dcs.yaml channel key instead of --dcs-module")
    g.add_argument("--hv-slot", type=int)
    g.add_argument("--hv-channel", type=int)
    g.add_argument("--lv-slot", type=int)
    g.add_argument("--lv-channel", type=int)

    g = p.add_argument_group("InfluxDB")
    g.add_argument("--influx-url", default="http://lyoilcdaq02.in2p3.fr:8087",
                   help="note: 8087 on lyoilcdaq02, not 8086")
    g.add_argument("--influx-org", default="cms-tedd")
    g.add_argument("--influx-bucket", default="my-bucket")
    g.add_argument("--influx-token-file", default="~/.influx_token_lyoilcdaq02")

    g = p.add_argument_group("test window")
    g.add_argument("--container", default="ph2acf-ph2_acf-1",
                   help="container with ROOT, used to read Results.root")
    g.add_argument("--container-results", default="/opt/Ph2_ACF/Results")
    g.add_argument("--start", help="override start, UTC 'YYYY-MM-DD HH:MM:SS' (skips ROOT)")
    g.add_argument("--stop", help="override stop, UTC 'YYYY-MM-DD HH:MM:SS' (skips ROOT)")
    g.add_argument("--pad-minutes", type=float, default=3.0,
                   help="widen the window either side, as the POTATO README does")

    g = p.add_argument_group("data shaping")
    g.add_argument("--env-sensor", default="1", choices=["1", "2"],
                   help="LabVIEW sensor block to use for T/RH/dewpoint")
    g.add_argument("--hv-current-scale", type=float, default=1e-6,
                   help="SY4527 HV current -> ampere (uA in the Low imRange)")
    g.add_argument("--lv-current-scale", type=float, default=1.0)
    g.add_argument("--every", help="downsample with aggregateWindow, e.g. 5s")

    g = p.add_argument_group("IV curve (written as IV_<module>_<run>.yml)")
    g.add_argument("--iv-start", help="IV scan start, UTC 'YYYY-MM-DD HH:MM:SS'")
    g.add_argument("--iv-stop", help="IV scan stop, UTC 'YYYY-MM-DD HH:MM:SS'")
    g.add_argument("--iv-pad-seconds", type=float, default=30.0,
                   help="widen the IV window either side")
    g.add_argument("--no-iv-png", dest="iv_png", action="store_false",
                   help="skip the IV_<module>_<run>.png drawn next to the YAML")
    g.set_defaults(iv_png=True)

    p.add_argument("--output", help="default: <run-dir>/Monitor_<module-id>_<run>.yml")
    p.add_argument("--dry-run", action="store_true", help="print a summary, write nothing")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    run_dir = os.path.normpath(args.run_dir)
    if not os.path.isdir(run_dir):
        raise SystemExit("not a directory: %s" % run_dir)
    run_name = os.path.basename(run_dir)
    run_number = (re.search(r"(\d+)", run_name) or [None, run_name])[1]

    # ---- window + metadata -------------------------------------------------
    meta = {}
    if args.start and args.stop:
        start = dt.datetime.strptime(args.start, TIME_FORMAT)
        stop = dt.datetime.strptime(args.stop, TIME_FORMAT)
        log("window from --start/--stop (UTC): %s -> %s" % (args.start, args.stop))
    else:
        results_root = os.path.join(run_dir, "Results.root")
        if not os.path.exists(results_root):
            raise SystemExit("no Results.root in %s (or pass --start/--stop)" % run_dir)
        meta = read_detector_meta(run_dir, args.container, args.container_results)
        try:
            start = dt.datetime.strptime(meta["CalibrationStartTimestamp_Detector"], TIME_FORMAT)
            stop = dt.datetime.strptime(meta["CalibrationStopTimestamp_Detector"], TIME_FORMAT)
        except KeyError as exc:
            raise SystemExit("Results.root has no %s; pass --start/--stop" % exc)
        log("window from Results.root (UTC, the container runs in UTC): %s -> %s"
            % (start.strftime(TIME_FORMAT), stop.strftime(TIME_FORMAT)))
        log("  calibration=%s  Ph2_ACF=%s"
            % (meta.get("CalibrationName_Detector", "?"), meta.get("GitTag_Detector", "?")))

    pad = dt.timedelta(minutes=args.pad_minutes)
    args.window_start, args.window_stop = start - pad, stop + pad

    # ---- channel mapping ---------------------------------------------------
    hv_slot, hv_chan, lv_slot, lv_chan = resolve_channels(args)
    log("  HV = slot %s channel %s   LV = slot %s channel %s"
        % (hv_slot, hv_chan, lv_slot, lv_chan))

    token = read_token(args)

    # ---- HV / LV -----------------------------------------------------------
    def caen_filter(slot, number):
        return ('  |> filter(fn: (r) => r.slot == %s and r.number == %s)\n'
                % (flux_str(slot), flux_str(number)))

    field_map = {"Voltages": "vreq", "Currents": "ireq"}
    hv, n_hv = query_series(args, token, "SY4527", field_map, caen_filter(hv_slot, hv_chan))
    lv, n_lv = query_series(args, token, "SY4527", field_map, caen_filter(lv_slot, lv_chan))
    hv["Currents"] = scale(hv["Currents"], args.hv_current_scale)
    lv["Currents"] = scale(lv["Currents"], args.lv_current_scale)
    log("  HV: %d samples   LV: %d samples" % (n_hv, n_lv))
    for label, count in (("HV", n_hv), ("LV", n_lv)):
        if count == 0:
            log("  WARNING: no %s data in the window -- was the crate publishing to "
                "/SY4527/status while the test ran?" % label)

    # ---- Environment -------------------------------------------------------
    env_fields = {k: v.format(s=args.env_sensor) for k, v in ENV_FIELD_TEMPLATES.items()}
    env, n_env = query_series(args, token, "labview", env_fields)
    log("  Environment: %d samples (LabVIEW sensor block %s)" % (n_env, args.env_sensor))
    if n_env == 0:
        log("  WARNING: no `labview` data in the window. Temperature/humidity reach "
            "InfluxDB only once LabVIEW posts to http://lyoilcdaq02.in2p3.fr:5000/data; "
            "the Environment section is written empty and POTATO will show no "
            "environment curves until then.")

    # ---- assemble ----------------------------------------------------------
    document = {
        "Data": {"Environment": env, "HV": hv, "LV": lv},
        "Info": {"ID": args.module_id},
        "Summary": build_summary(hv, lv, env),
        "TaskList": {},
        "Tasks": [],
    }
    if meta:
        document["Info"].update({
            "Run": run_number,
            "Calibration": meta.get("CalibrationName_Detector", ""),
            "Ph2_ACF version": meta.get("GitTag_Detector", ""),
            "Ph2_ACF commit": meta.get("GitCommitHash_Detector", ""),
            "Start": start.strftime(TIME_FORMAT),
            "Stop": stop.strftime(TIME_FORMAT),
        })

    # ---- IV curve ----------------------------------------------------------
    # Separate window: the IV runs *before* the calibration, so it sits outside
    # the Results.root window entirely.
    iv_points = []
    if bool(args.iv_start) != bool(args.iv_stop):
        raise SystemExit("--iv-start and --iv-stop must be given together")
    if args.iv_start:
        iv_pad = dt.timedelta(seconds=args.iv_pad_seconds)
        calib_window = (args.window_start, args.window_stop)
        args.window_start = dt.datetime.strptime(args.iv_start, TIME_FORMAT) - iv_pad
        args.window_stop = dt.datetime.strptime(args.iv_stop, TIME_FORMAT) + iv_pad
        iv_env, n_iv_env = query_series(args, token, "labview", env_fields)
        iv_points, n_rungs = query_iv_points(args, token, hv_slot, hv_chan, iv_env)
        args.window_start, args.window_stop = calib_window
        log("  IV: %d ladder rungs from %s to %s UTC (%d environment samples)"
            % (n_rungs, args.iv_start, args.iv_stop, n_iv_env))
        if n_rungs and len(iv_points) < 5:
            log("  WARNING: only %d distinct HV setpoints in the IV window -- "
                "either the scan did not run or it was aborted early" % len(iv_points))
        if iv_points:
            volts = [p["Voltage"] for p in iv_points]
            amps = [p["Current"] for p in iv_points]
            log("  IV: V %.1f -> %.1f V, I %.3g -> %.3g nA"
                % (volts[0], volts[-1], amps[0], amps[-1]))

    out_path = args.output or os.path.join(
        run_dir, "Monitor_%s_%s.yml" % (args.module_id, run_number))

    if args.dry_run:
        log("\n--dry-run: would write %s" % out_path)
        log("  Data.HV          %d rows" % len(hv["Timestamps"]))
        log("  Data.LV          %d rows" % len(lv["Timestamps"]))
        log("  Data.Environment %d rows" % len(env["Timestamps"]))
        log("  Summary          %d keys" % len(document["Summary"]))
        if args.iv_start:
            log("  IV               %d points -> IV_%s_%s.yml"
                % (len(iv_points), args.module_id, run_number))
        return 0

    if iv_points:
        # The IV-related half of GIPHT's Summary, now that we have the scan.
        first, last = iv_points[0], iv_points[-1]
        document["Summary"]["HV Current at start of IV (A)"] = "%.6g" % (first["Current"] * 1e-9)
        document["Summary"]["HV Current at stop of IV (A)"] = "%.6g" % (last["Current"] * 1e-9)
        for key, label in (("Temperature", "T at %s of IV (T)"),
                           ("Relative Humidity", "RH at %s of IV (%%)")):
            if key in first:
                document["Summary"][label % "start"] = first[key]
                document["Summary"][label % "end"] = last[key]

    emit(args, run_dir, run_name, out_path, document)

    if iv_points:
        iv_path = os.path.join(run_dir, "IV_%s_%s.yml" % (args.module_id, run_number))
        # Note the shape difference from Monitor*.yml: POTATO reads IV with
        # pd.DataFrame(data['Data']), so Data is a LIST OF DICTS here, whereas
        # Monitor's Data.<section> is a dict of lists.
        emit(args, run_dir, run_name, iv_path,
             {"Data": iv_points, "Info": {"ID": args.module_id}, "Summary": {}})
        if args.iv_png:
            write_iv_png(args, run_name, args.module_id, run_number, iv_points,
                         os.path.join(run_dir, "IV_%s_%s.png"
                                      % (args.module_id, run_number)))

    # The POTATO filename GIPHT would produce, for reference.
    if meta:
        log("POTATO output would be named: %s_%s_%s_<T>C_%s_%s.root"
            % (args.module_id, start.strftime("%Y-%m-%d"), start.strftime("%Hh%Mm%Ss"),
               meta.get("CalibrationName_Detector", ""), meta.get("GitTag_Detector", "")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
