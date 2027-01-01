#!/usr/bin/env python3
"""Build the "Sector Test" panel, on the existing Global View dashboard tab.

One press configures every FC7 in the sector and starts its test; the tests
then run in parallel, one per FC7. Per-FC7 and per-module work stays on the
Ph2_ACF tab - this panel is the whole-sector path.

Node ids are md5-derived from stable names, so re-running this produces the
same ids and a redeploy is an update rather than a second copy of the panel.

What it talks to:

    out  ph2_acf/commands/configure_fpga   {fc7_id, xml_file, firmware_name}
    out  ph2_acf/commands/run_calibration  {fc7_id, xml_file, calibration}
    out  /SY4527/cmd/ivscan                {vmax, channels:[{slot,channel,module}]}
    in   cablingmap/output                 arms the panel from a `published` event
    in   ph2_acf/output/fc7_<N>            per-FC7 progress
    in   /SY4527/iv/state                  chains the calibrations after an IV scan

Three deliberate restrictions, each of which exists because the alternative
can damage hardware or lose data:

  * Only a `published` cablingmap event arms the panel. A `files` event means
    the XMLs are staged, not loadable by the DAQ - the same rule the Ph2_ACF
    tab's XML dropdown already follows (doc/cablingmap.md 1b.1).
  * An FC7 whose firmware is missing is skipped and named, not given a
    different image. fc7_detail.firmware_present answers this; `null` means
    "could not be checked" and is treated as not loadable.
  * With IV scan ticked, the scan runs FIRST and alone, and the calibrations
    start only if it ends `done` with bias confirmed down. A DAQ test must not
    begin while HV is ramping, and after a failed HV operation it must not
    begin at all.

This is node-red-dashboard 3.6.6, i.e. dashboard 1.x with AngularJS: no table
node, so the FC7 table is a ui_template.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys

# Config nodes the deployed flow already uses. Referenced, never redefined:
# this panel adds nodes, it does not touch anyone else's.
LIVE_BROKER = "f5b1ac36.5f63b"
GLOBAL_VIEW_UI_TAB = "48b344b7.f0736c"   # dashboard tab "Global View"

# Free dashboard orders on Global View are 4, 5 and 8+ (Shift=1, CAEN=2,
# Global Status=3, Load Configs=6, Power Control=7). The panel goes last, at
# 8, so the tab reads in workflow order: generate, load, power, then test.
GROUP_ORDER = 8
GROUP_WIDTH = 24


def nid(name: str) -> str:
    return hashlib.md5(f"sector-panel:{name}".encode()).hexdigest()[:16]


TAB = nid("flow-tab")
G_SECTOR = nid("group-sector")

TPL_FC7 = nid("fc7-template")
DD_TEST = nid("test-dropdown")
SW_IV = nid("iv-switch")
DD_VMAX = nid("vmax-dropdown")
BTN_CONF = nid("configure-button")
BTN_START = nid("start-button")
TXT_STATUS = nid("status-text")
TPL_PROG = nid("progress-template")

MQ_CM_IN = nid("cablingmap-in")
FN_ARM = nid("arm-function")
FN_STORE_TEST = nid("store-test")
FN_STORE_IV = nid("store-iv")
FN_STORE_VMAX = nid("store-vmax")
FN_CONF = nid("configure-function")
FN_START = nid("start-function")
FN_IV_WATCH = nid("iv-watch")
FN_PROGRESS = nid("progress-function")
MQ_PH2_OUT = nid("ph2-out")
MQ_CAEN_OUT = nid("caen-out")
MQ_IV_IN = nid("iv-in")
PH2_IN = [nid(f"ph2-in-fc7-{i}") for i in range(1, 5)]

# --------------------------------------------------------------------------
# The generic test names the operator picks from, and the concrete Ph2_ACF
# suite each one becomes for a 2S or a PS board. Every value here was checked
# against `runCalibration --help` on the live container: 2SquickTest,
# PSquickTest, 2SfullTest, PSfullTest and pedenoise all exist as suite names.
#
# pedenoise is type-agnostic upstream, so both variants are the same string.
# It is the name the operator asked for; PSpedestalcalibrationandpedenoise
# also exists but does more than pedestal and noise.
TEST_MAP = {
    "QuickTest": {"2S": "2SquickTest", "PS": "PSquickTest"},
    "FullTest": {"2S": "2SfullTest", "PS": "PSfullTest"},
    "Pedestal & Noise": {"2S": "pedenoise", "PS": "pedenoise"},
}

# The same three the CAEN IV Scan tab offers, in the same order, so the two
# paths cannot disagree about what a choice means. control_ps.py refuses
# anything beyond -800 V of its own accord, which is the real limit.
#
# -350 is first and is the default when nothing is chosen: it is the naked
# sensor limit, so an unset dropdown under-biases rather than over-biases.
IV_VMAX_CHOICES = [("-350", "-350 V (naked)"),
                   ("-600", "-600 V"),
                   ("-800", "-800 V (encapsulated)")]
IV_VMAX_DEFAULT = "-350"

# --------------------------------------------------------------------------
# Shared javascript. `resolve` is the generic -> concrete step and `serviceable`
# is the firmware check; both are needed by more than one function node, and
# dashboard 1.x function nodes cannot import, so they are injected as text.
HELPERS = """
// ---- injected helpers (build_sector_panel.py) ----
var TEST_MAP = %(test_map)s;

function sectorDetail() {
    return flow.get("sector_detail") || {};
}

// An FC7 is serviceable when we know its XML and have an image that is
// actually on disk. firmware_present === null means "could not be checked",
// which must read as no: the alternative is asking the DAQ to load a file
// that may not be there.
function serviceable(d) {
    return !!(d && d.file && d.firmware && d.firmware_present === true);
}

function why(d) {
    if (!d) { return "not in the published sector"; }
    if (!d.file) { return "no XML"; }
    if (!d.firmware) { return d.firmware_reason || "no firmware derived"; }
    if (d.firmware_present !== true) {
        return d.firmware_reason || "firmware not found on the DAQ";
    }
    return "";
}

// 2S and PS take different suites. fc7_detail.type is the concrete module
// type (2S / PS5G / PS10G), and only the family matters here.
function resolve(generic, type) {
    var row = TEST_MAP[generic];
    if (!row || !type) { return null; }
    if (String(type).toUpperCase().indexOf("PS") === 0) { return row.PS; }
    if (String(type).toUpperCase().indexOf("2S") === 0) { return row["2S"]; }
    return null;
}

function ids(detail) {
    return Object.keys(detail).sort();
}
// ---- end helpers ----
"""


def helpers() -> str:
    return HELPERS % {"test_map": json.dumps(TEST_MAP)}


# --------------------------------------------------------------------------
FN_ARM_BODY = helpers() + """
// Arm the panel from the cablingmap listener.
//
// ONLY a `published` event arms it. `files` means the XMLs exist in staging
// and nothing more; the DAQ cannot load them until they are published to
// /opt/data, so arming on `files` would offer an operator a Configure button
// that fails per board for a reason nowhere on screen.
var ev = msg.payload;
if (typeof ev === "string") {
    try { ev = JSON.parse(ev); } catch (e) { return null; }
}
if (!ev || !ev.event) { return null; }

if (ev.event === "files") {
    return [null, {payload: "Configs generated but not published yet - "
                            + "press 'Publish XMLs to DAQ' to arm the sector."}];
}
if (ev.event !== "published") { return null; }

var detail = ev.fc7_detail || {};
if (!Object.keys(detail).length) {
    return [null, {payload: "Published event carried no per-FC7 detail; "
                            + "regenerate the configs to get it."}];
}

flow.set("sector_detail", detail);
flow.set("sector_spec", ev.spec || {});

var rows = ids(detail).map(function (k) {
    var d = detail[k];
    return {
        fc7: k,
        type: d.type || "mixed",
        modules: d.groups,
        xml: d.file,
        firmware: d.firmware || "-",
        ok: serviceable(d),
        note: why(d)
    };
});
var spec = ev.spec || {};
var ready = rows.filter(function (r) { return r.ok; }).length;

node.status({fill: ready === rows.length ? "green" : "yellow", shape: "dot",
             text: ready + "/" + rows.length + " FC7 ready"});

return [
    {payload: {kind: "sector", rows: rows, spec: spec,
               title: "Sector " + (spec.sector !== undefined ? spec.sector : "?")
                      + " - " + rows.length + " FC7, " + ready + " ready"}},
    {payload: "Sector armed: " + ready + " of " + rows.length
              + " FC7(s) ready to configure."}
];
"""

FN_CONF_BODY = helpers() + """
// Fan out one configure_fpga per serviceable FC7.
//
// An FC7 we cannot serve is SKIPPED and named, not given another image: the
// firmwares differ by lpGBT line rate and a near miss trains at the wrong
// rate. Skipping rather than refusing the whole sector is deliberate too -
// one board missing a .bin should not stop the others being tested.
var detail = sectorDetail();
var keys = ids(detail);
if (!keys.length) {
    return [null, {payload: "No sector armed. Generate and publish the "
                            + "configs first."}];
}

var out = [], skipped = [];
keys.forEach(function (k) {
    var d = detail[k];
    if (!serviceable(d)) { skipped.push(k + " (" + why(d) + ")"); return; }
    out.push({
        topic: "ph2_acf/commands/configure_fpga",
        payload: {fc7_id: k, xml_file: d.file, firmware_name: d.firmware}
    });
});

var line = "Configuring " + out.length + " FC7(s): "
           + out.map(function (m) { return m.payload.fc7_id; }).join(", ");
if (skipped.length) { line += ". SKIPPED " + skipped.join("; "); }
if (!out.length) {
    line = "Nothing to configure. " + skipped.join("; ");
    node.status({fill: "red", shape: "ring", text: "nothing serviceable"});
    return [null, {payload: line}];
}

flow.set("sector_configured", out.map(function (m) { return m.payload.fc7_id; }));
node.status({fill: "blue", shape: "dot", text: out.length + " configure sent"});
return [out, {payload: line}];
"""

_FN_START_TAIL = """
// Start the sector: either the IV scan first, or the calibrations now.
//
// The two are never concurrent. An IV scan ramps the bias over minutes, and a
// calibration started underneath it would be reading a sensor whose bias is
// moving. So with IV ticked this sends the scan alone and parks the
// calibration list; `FN_IV_WATCH` releases it, and only on a clean finish.
var detail = sectorDetail();
var keys = ids(detail);
if (!keys.length) {
    return [null, null, {payload: "No sector armed. Generate and publish the "
                                  + "configs first."}];
}

var generic = flow.get("sector_test");
if (!generic) {
    return [null, null, {payload: "Pick a test first."}];
}

// Resolve the generic name per board before anything is sent, so a sector
// with a board we have no suite for fails here rather than half way through.
var jobs = [], skipped = [];
keys.forEach(function (k) {
    var d = detail[k];
    if (!serviceable(d)) { skipped.push(k + " (" + why(d) + ")"); return; }
    var concrete = resolve(generic, d.type);
    if (!concrete) {
        skipped.push(k + " (no " + generic + " for a " + (d.type || "mixed")
                     + " board)");
        return;
    }
    jobs.push({fc7_id: k, xml_file: d.file, calibration: concrete});
});

if (!jobs.length) {
    node.status({fill: "red", shape: "ring", text: "nothing to run"});
    return [null, null, {payload: "Nothing to run. " + skipped.join("; ")}];
}

var note = jobs.map(function (j) {
    return j.fc7_id + ":" + j.calibration;
}).join(", ");
if (skipped.length) { note += ". SKIPPED " + skipped.join("; "); }

flow.set("sector_progress", {});

if (flow.get("sector_iv") === true) {
    var channels = ivChannels();
    if (!channels.length) {
        return [null, null, {payload: "IV scan is ticked but no DCS config is "
                     + "loaded, so there are no HV channels to scan. Load one "
                     + "in 'Load Configs', or untick IV scan."}];
    }
    // Unset means the naked-sensor limit, so a dropdown nobody touched
    // under-biases rather than over-biases. Always said out loud below.
    var vmax = Number(flow.get("sector_vmax") || %(vmax_default)s);
    flow.set("sector_pending", jobs);
    node.status({fill: "yellow", shape: "dot",
                 text: "IV " + vmax + "V on " + channels.length + " ch"});
    return [
        null,
        {topic: "/SY4527/cmd/ivscan",
         payload: JSON.stringify({vmax: vmax, channels: channels})},
        {payload: "IV scan started to " + vmax + " V on " + channels.length
                  + " channel(s) from "
                  + (flow.get("ConfigFile") || "the loaded config")
                  + ". Calibrations (" + note + ") will start when it finishes."}
    ];
}

flow.set("sector_pending", null);
node.status({fill: "green", shape: "dot", text: jobs.length + " started"});
return [
    jobs.map(function (j) {
        return {topic: "ph2_acf/commands/run_calibration", payload: j};
    }),
    null,
    {payload: "Started " + jobs.length + " test(s) in parallel: " + note}
];

// The HV channels to scan come from the DCS config the operator LOADED, via
// the flow variable the existing Load Configs path already parses it into.
// Not from the generated-but-unpromoted file: this ramps real bias, and the
// only mapping safe to drive it with is the one applied to the crate.
function ivChannels() {
    var cfg = flow.get("ConfigChannels");
    if (!cfg) { return []; }
    var out = [];
    Object.keys(cfg).forEach(function (pos) {
        var block = cfg[pos] || {};
        var hv = block.hv || {};
        var chan = (hv.chan !== undefined) ? hv.chan : hv.channel;
        if (hv.board === undefined || chan === undefined) { return; }
        out.push({slot: Number(hv.board), channel: Number(chan),
                  module: block.module || String(pos)});
    });
    return out;
}
"""

FN_START_BODY = helpers() + (_FN_START_TAIL
                             % {"vmax_default": IV_VMAX_DEFAULT})

FN_IV_WATCH_BODY = helpers() + """
// Release the parked calibrations after an IV scan, and only on a clean end.
//
// control_ps.py publishes state: running -> rampdown -> done|aborted|error,
// and the terminal message carries bias_down. Anything other than a `done`
// with bias confirmed down means the HV did not end where it should, so the
// calibrations are dropped rather than started: the operator reads why and
// decides, which is not a decision a dashboard should make by itself.
var p = msg.payload;
if (typeof p === "string") {
    try { p = JSON.parse(p); } catch (e) { return null; }
}
if (!p || !p.state) { return null; }

var pending = flow.get("sector_pending");
if (p.state === "running" || p.state === "rampdown") {
    if (pending) {
        node.status({fill: "yellow", shape: "ring", text: "IV " + p.state});
    }
    return null;
}
if (!pending || !pending.length) { return null; }

flow.set("sector_pending", null);

if (p.state !== "done") {
    node.status({fill: "red", shape: "ring", text: "IV " + p.state});
    return [null, {payload: "IV scan ended '" + p.state + "'"
                   + (p.reason ? " (" + p.reason + ")" : "")
                   + ". Calibrations NOT started."}];
}
if (p.bias_down !== true) {
    node.status({fill: "red", shape: "ring", text: "bias not down"});
    return [null, {payload: "IV scan finished but bias was NOT confirmed down. "
                   + "Calibrations NOT started - check the HV before running "
                   + "anything."}];
}

node.status({fill: "green", shape: "dot",
             text: "IV done, " + pending.length + " started"});
return [
    pending.map(function (j) {
        return {topic: "ph2_acf/commands/run_calibration", payload: j};
    }),
    {payload: "IV scan done and bias is down. Started " + pending.length
              + " test(s) in parallel: "
              + pending.map(function (j) {
                    return j.fc7_id + ":" + j.calibration;
                }).join(", ")}
];
"""

FN_PROGRESS_BODY = """
// Collect each FC7's latest line into one object for the progress panel.
// daq_lyon publishes start / line / end / error per FC7 on its own topic, and
// the tests run at the same time, so this is the only place the operator can
// see them side by side.
var ev = msg.payload;
if (typeof ev === "string") {
    try { ev = JSON.parse(ev); } catch (e) { return null; }
}
if (!ev || !ev.fc7_id) { return null; }

var prog = flow.get("sector_progress") || {};
var row = prog[ev.fc7_id] || {fc7: ev.fc7_id, state: "", line: "", since: ""};

if (ev.event === "start") {
    row.state = "running";
    row.line = ev.title || ev.command || "started";
    row.since = ev.timestamp || "";
} else if (ev.event === "line") {
    if (row.state !== "running") { row.state = "running"; }
    if (ev.line) { row.line = String(ev.line).slice(-160); }
} else if (ev.event === "end") {
    row.state = (ev.return_code === 0) ? "done" : "failed";
    row.line = ev.line || "";
    row.since = ev.timestamp || row.since;
} else if (ev.event === "error") {
    row.state = "error";
    row.line = ev.line || "";
    row.since = ev.timestamp || row.since;
} else {
    return null;
}

prog[ev.fc7_id] = row;
flow.set("sector_progress", prog);

var rows = Object.keys(prog).sort().map(function (k) { return prog[k]; });
return {payload: {kind: "progress", rows: rows}};
"""

# --------------------------------------------------------------------------
# The per-FC7 table. Display only, so it never sends; it still checks the
# message kind, because a widget's own output can come back as `msg` and the
# Run Log table lost its rows to exactly that.
TPL_FC7_BODY = """
<style>
.stwrap { font-family: inherit; font-size: 13px; }
.stwrap table { width: 100%; border-collapse: collapse; }
.stwrap th, .stwrap td { padding: 3px 6px; text-align: left;
                         border-bottom: 1px solid #9992; }
.stwrap th { font-weight: 600; opacity: 0.8; }
.stwrap .ok   { color: #2e7d32; font-weight: 600; }
.stwrap .bad  { color: #c62828; font-weight: 600; }
.stwrap .note { font-size: 12px; opacity: 0.85; }
.stwrap .ttl  { margin-bottom: 6px; font-weight: 600; }
.stwrap .idle { opacity: 0.7; }
.stwrap code { font-size: 12px; }
</style>

<div class="stwrap">
  <div class="ttl">{{title || 'No sector armed'}}</div>
  <div class="idle" ng-if="!rows.length">
    Generate the configs and press <b>Publish XMLs to DAQ</b>; this panel arms
    itself from that.
  </div>
  <table ng-if="rows.length">
    <tr><th>FC7</th><th>Type</th><th>Mod</th><th>Firmware</th><th></th></tr>
    <tr ng-repeat="r in rows">
      <td>{{r.fc7}}</td>
      <td>{{r.type}}</td>
      <td>{{r.modules}}</td>
      <td><code>{{r.firmware}}</code></td>
      <td>
        <span ng-if="r.ok" class="ok">ready</span>
        <span ng-if="!r.ok" class="bad">skip</span>
        <span ng-if="!r.ok" class="note"> - {{r.note}}</span>
      </td>
    </tr>
  </table>
</div>

<script>
(function (scope) {
    scope.rows = [];
    scope.title = "";
    scope.$watch('msg', function (msg) {
        if (!msg || !msg.payload || msg.payload.kind !== 'sector') { return; }
        scope.rows = msg.payload.rows || [];
        scope.title = msg.payload.title || "";
    });
})(scope);
</script>
"""

TPL_PROG_BODY = """
<style>
.spwrap { font-family: inherit; font-size: 13px; }
.spwrap table { width: 100%; border-collapse: collapse; }
.spwrap th, .spwrap td { padding: 3px 6px; text-align: left;
                         border-bottom: 1px solid #9992; vertical-align: top; }
.spwrap th { font-weight: 600; opacity: 0.8; }
.spwrap .running { color: #1565c0; font-weight: 600; }
.spwrap .done    { color: #2e7d32; font-weight: 600; }
.spwrap .failed, .spwrap .error { color: #c62828; font-weight: 600; }
.spwrap .line { font-family: ui-monospace, monospace; font-size: 11px;
                opacity: 0.9; word-break: break-all; }
.spwrap .idle { opacity: 0.7; }
</style>

<div class="spwrap">
  <div class="idle" ng-if="!rows.length">No test running.</div>
  <table ng-if="rows.length">
    <tr><th>FC7</th><th>State</th><th>Last output</th></tr>
    <tr ng-repeat="r in rows">
      <td>{{r.fc7}}</td>
      <td><span class="{{r.state}}">{{r.state}}</span></td>
      <td class="line">{{r.line}}</td>
    </tr>
  </table>
</div>

<script>
(function (scope) {
    scope.rows = [];
    scope.$watch('msg', function (msg) {
        if (!msg || !msg.payload || msg.payload.kind !== 'progress') { return; }
        scope.rows = msg.payload.rows || [];
    });
})(scope);
</script>
"""


# --------------------------------------------------------------------------
def dropdown_options(values):
    return [{"label": v, "value": v, "type": "str"} for v in values]


def build(broker: str):
    n = []

    n.append({"id": TAB, "type": "tab", "label": "Sector Test",
              "disabled": False, "info": __doc__.strip()})

    n.append({"id": G_SECTOR, "type": "ui_group", "name": "Sector Test",
              "tab": GLOBAL_VIEW_UI_TAB, "order": GROUP_ORDER,
              "disp": True, "width": GROUP_WIDTH, "collapse": False})

    def ui(extra, **kw):
        base = {"z": TAB, "group": G_SECTOR, "width": GROUP_WIDTH, "height": 1}
        base.update(extra)
        base.update(kw)
        return base

    n.append(ui({"id": TPL_FC7, "type": "ui_template", "name": "sector FC7s",
                 "order": 1, "height": 5, "format": TPL_FC7_BODY,
                 "storeOutMessages": False, "fwdInMessages": True,
                 "resendOnRefresh": True, "templateScope": "local",
                 "className": "", "wires": [[]]}))

    n.append(ui({"id": DD_TEST, "type": "ui_dropdown", "name": "sector test",
                 "label": "Test", "tooltip": "", "place": "Select a test",
                 "order": 2, "width": 12, "passthru": False, "multiple": False,
                 "options": dropdown_options(list(TEST_MAP)), "topic": "",
                 "topicType": "str", "className": "",
                 "wires": [[FN_STORE_TEST]]}))

    n.append(ui({"id": SW_IV, "type": "ui_switch", "name": "iv first",
                 "label": "IV scan first", "tooltip": "", "order": 3,
                 "width": 12, "passthru": False, "decouple": "false",
                 "topic": "", "topicType": "str", "style": "", "onvalue": "true",
                 "onvalueType": "bool", "onicon": "", "oncolor": "",
                 "offvalue": "false", "offvalueType": "bool", "officon": "",
                 "offcolor": "", "animate": True, "className": "",
                 "wires": [[FN_STORE_IV]]}))

    n.append(ui({"id": DD_VMAX, "type": "ui_dropdown", "name": "iv vmax",
                 "label": "IV max bias", "tooltip": "", "place": "-350 V (naked)",
                 "order": 4, "width": 12, "passthru": False, "multiple": False,
                 "options": [{"label": lbl, "value": val, "type": "str"}
                             for val, lbl in IV_VMAX_CHOICES],
                 "topic": "", "topicType": "str", "className": "",
                 "wires": [[FN_STORE_VMAX]]}))

    n.append(ui({"id": BTN_CONF, "type": "ui_button",
                 "name": "configure all fc7",
                 "label": "Configure all FC7s", "tooltip": "",
                 "order": 5, "width": 12, "color": "", "bgcolor": "",
                 "className": "", "icon": "", "payload": "",
                 "payloadType": "str", "topic": "", "topicType": "str",
                 "wires": [[FN_CONF]]}))

    n.append(ui({"id": BTN_START, "type": "ui_button", "name": "start sector",
                 "label": "Start", "tooltip": "", "order": 6, "width": 12,
                 "color": "", "bgcolor": "", "className": "", "icon": "",
                 "payload": "", "payloadType": "str", "topic": "",
                 "topicType": "str", "wires": [[FN_START]]}))

    n.append(ui({"id": TXT_STATUS, "type": "ui_text", "name": "sector status",
                 "label": "", "format": "{{msg.payload}}", "layout": "col-center",
                 "order": 7, "width": GROUP_WIDTH, "className": "",
                 "wires": []}))

    n.append(ui({"id": TPL_PROG, "type": "ui_template", "name": "sector progress",
                 "order": 8, "height": 6, "format": TPL_PROG_BODY,
                 "storeOutMessages": False, "fwdInMessages": True,
                 "resendOnRefresh": True, "templateScope": "local",
                 "className": "", "wires": [[]]}))

    # -- logic ------------------------------------------------------------
    def fn(node_id, name, body, outputs, wires):
        return {"id": node_id, "type": "function", "z": TAB, "name": name,
                "func": body, "outputs": outputs, "timeout": 0,
                "noerr": 0, "initialize": "", "finalize": "", "libs": [],
                "wires": wires}

    n.append({"id": MQ_CM_IN, "type": "mqtt in", "z": TAB,
              "name": "cablingmap/output", "topic": "cablingmap/output",
              "qos": "0", "datatype": "auto-detect", "broker": broker,
              "nl": False, "rap": True, "rh": 0, "inputs": 0,
              "wires": [[FN_ARM]]})

    n.append(fn(FN_ARM, "arm sector from published event", FN_ARM_BODY, 2,
                [[TPL_FC7], [TXT_STATUS]]))

    n.append(fn(FN_STORE_TEST, "store chosen test", """
flow.set("sector_test", msg.payload);
node.status({fill: "blue", shape: "dot", text: String(msg.payload)});
return null;
""", 1, [[]]))

    n.append(fn(FN_STORE_IV, "store IV flag", """
// ui_switch sends a boolean; anything else is treated as off.
var on = (msg.payload === true || msg.payload === "true");
flow.set("sector_iv", on);
node.status({fill: on ? "yellow" : "grey", shape: "dot",
             text: on ? "IV scan first" : "no IV scan"});
return null;
""", 1, [[]]))

    n.append(fn(FN_STORE_VMAX, "store IV max bias", """
// Only ever one of the three the CAEN tab offers; control_ps.py validates it
// again and refuses anything beyond -800 V.
var v = Number(msg.payload);
if (!isFinite(v) || v > 0 || v < -800) {
    node.status({fill: "red", shape: "ring", text: "ignored " + msg.payload});
    return null;
}
flow.set("sector_vmax", v);
node.status({fill: "yellow", shape: "dot", text: v + " V"});
return null;
""", 1, [[]]))

    n.append(fn(FN_CONF, "fan out configure to every FC7", FN_CONF_BODY, 2,
                [[MQ_PH2_OUT], [TXT_STATUS]]))

    n.append(fn(FN_START, "start the sector", FN_START_BODY, 3,
                [[MQ_PH2_OUT], [MQ_CAEN_OUT], [TXT_STATUS]]))

    n.append(fn(FN_IV_WATCH, "release calibrations after a clean IV scan",
                FN_IV_WATCH_BODY, 2, [[MQ_PH2_OUT], [TXT_STATUS]]))

    n.append(fn(FN_PROGRESS, "collect per-FC7 progress", FN_PROGRESS_BODY, 1,
                [[TPL_PROG]]))

    # Topic comes from the message in both cases, which is why the fan-out can
    # use one node per destination family. Kept as two nodes so a DAQ payload
    # can never leave through the CAEN node or the other way round.
    n.append({"id": MQ_PH2_OUT, "type": "mqtt out", "z": TAB,
              "name": "ph2_acf commands", "topic": "", "qos": "0",
              "retain": "false", "respTopic": "", "contentType": "",
              "userProps": "", "correl": "", "expiry": "", "broker": broker,
              "wires": []})

    n.append({"id": MQ_CAEN_OUT, "type": "mqtt out", "z": TAB,
              "name": "SY4527 ivscan", "topic": "", "qos": "0",
              "retain": "false", "respTopic": "", "contentType": "",
              "userProps": "", "correl": "", "expiry": "", "broker": broker,
              "wires": []})

    n.append({"id": MQ_IV_IN, "type": "mqtt in", "z": TAB,
              "name": "/SY4527/iv/state", "topic": "/SY4527/iv/state",
              "qos": "0", "datatype": "auto-detect", "broker": broker,
              "nl": False, "rap": True, "rh": 0, "inputs": 0,
              "wires": [[FN_IV_WATCH]]})

    for i, node_id in enumerate(PH2_IN, start=1):
        n.append({"id": node_id, "type": "mqtt in", "z": TAB,
                  "name": f"ph2_acf/output/fc7_{i}",
                  "topic": f"ph2_acf/output/fc7_{i}", "qos": "0",
                  "datatype": "auto-detect", "broker": broker, "nl": False,
                  "rap": True, "rh": 0, "inputs": 0,
                  "wires": [[FN_PROGRESS]]})

    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--broker", default=LIVE_BROKER,
                    help="id of the mqtt-broker config node to use")
    ap.add_argument("-o", "--out", default="sector_panel.json")
    a = ap.parse_args()

    nodes = build(a.broker)
    ids = [n["id"] for n in nodes]
    if len(set(ids)) != len(ids):
        sys.exit("duplicate node id generated")

    with open(a.out, "w") as fh:
        json.dump(nodes, fh, indent=1)
    print(f"{len(nodes)} nodes -> {a.out}")
    print(f"flow tab {TAB}, ui_group {G_SECTOR} on Global View "
          f"(order {GROUP_ORDER})")
    for generic, row in TEST_MAP.items():
        print(f"  {generic:18} 2S -> {row['2S']:14} PS -> {row['PS']}")


if __name__ == "__main__":
    main()
