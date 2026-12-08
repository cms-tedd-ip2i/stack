#!/usr/bin/env python3
"""Build the "Run Log" dashboard tab.

Node ids are md5-derived from stable names, so re-running this produces the
same ids and a redeploy is an update rather than a second copy of the tab.

The tab talks to runlog/api.py over MQTT:

    out  runlog/query   {"id", "op", ...}
    in   runlog/result  {"id", "op", "ok", "data"}

Replies are routed by `op`, not by `id` - each op has exactly one place in the
UI it can land, and the dashboard has one operator. `id` is still sent (and
echoed) so that correlation is possible later without a protocol change.

This is node-red-dashboard 3.6.6, i.e. dashboard 1.x with AngularJS: there is
no table node, so the run table is a ui_template.

    --broker-host mosquitto            for the live services host
    --broker-host lyoilcdaq02.in2p3.fr for a harness running elsewhere
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys

# The broker config node the rest of the deployed flow already uses.
LIVE_BROKER = "f5b1ac36.5f63b"


def nid(name: str) -> str:
    return hashlib.md5(f"runlog-tab:{name}".encode()).hexdigest()[:16]


TAB = nid("flow-tab")
UI_TAB = nid("ui-tab")
G_PICK = nid("group-pick")
G_TABLE = nid("group-table")
G_DETAIL = nid("group-detail")

DAY_DD = nid("day-dropdown")
REFRESH = nid("refresh-button")
MOD_IN = nid("module-input")
MOD_BTN = nid("module-button")
STATUS_TXT = nid("status-text")
TABLE_TPL = nid("table-template")
DETAIL_TPL = nid("detail-template")

INIT = nid("init-inject")
FN_ASK = nid("ask-function")
FN_ROUTE = nid("route-function")
MQ_OUT = nid("mqtt-out")
MQ_IN = nid("mqtt-in")
HARNESS_BROKER = nid("harness-broker")

# --------------------------------------------------------------------------
# The run table. Rows arrive as {rows: [...], title: "..."}; a click sends the
# run number back out.
# --------------------------------------------------------------------------
TABLE_FORMAT = r"""
<style>
.rl-t{width:100%;border-collapse:collapse;font-size:12px;
      font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.rl-t th{text-align:left;padding:4px 6px;border-bottom:2px solid #0094CE;
         white-space:nowrap;font-weight:600}
.rl-t td{padding:3px 6px;border-bottom:1px solid #e8e8e8;white-space:nowrap}
.rl-t tbody tr{cursor:pointer}
.rl-t tbody tr:hover{background:#eaf6fc}
.rl-t tbody tr.rl-sel{background:#0094CE;color:#fff}
.rl-t tbody tr.rl-sel .rl-pill{box-shadow:0 0 0 1px #fff}
.rl-pill{padding:1px 6px;border-radius:8px;font-size:11px;white-space:nowrap}
.rl-ok{background:#2e7d32;color:#fff}
.rl-err{background:#c62828;color:#fff}
.rl-unk{background:#9e9e9e;color:#fff}
.rl-cap{font-size:12px;margin:0 0 6px 0;color:#555}
.rl-scroll{max-height:250px;overflow:auto}
</style>

<p class="rl-cap">{{title}}</p>
<div class="rl-scroll">
  <table class="rl-t">
    <thead>
      <tr>
        <th>Run</th><th>Time</th><th>Operator</th><th>Station</th>
        <th>Status</th><th>Calibration</th>
        <th>FC7</th><th>OG</th><th>Event</th><th>Modules</th>
        <th>Files</th><th>ROOT</th><th>Log</th><th>Source</th>
      </tr>
    </thead>
    <tbody>
      <tr ng-repeat="r in rows" ng-click="pick(r)"
          ng-class="{'rl-sel': r.run === selected}">
        <td>{{r.run}}</td>
        <td>{{r.time || '-'}}</td>
        <!-- Blank, not '-', when nobody was on shift: a run taken before the
             shift fields existed is not the same as a run with no operator,
             and a dash in every old row would read as data. -->
        <td>{{r.operator}}</td>
        <td>{{r.station}}</td>
        <td><span class="rl-pill" ng-class="pill(r.status)">{{r.status}}</span></td>
        <td>{{r.calibration || '-'}}</td>
        <td>{{r.fc7 || '-'}}</td>
        <td>{{r.n_og || '-'}}</td>
        <td>{{r.event_type || '-'}}</td>
        <td>{{r.n_modules ? r.modules.join(', ') : '-'}}</td>
        <td>{{r.n_files}}</td>
        <td>{{r.root_mb ? r.root_mb + ' MB' : '-'}}</td>
        <td>{{r.log_lines || '-'}}</td>
        <td>{{r.source}}</td>
      </tr>
    </tbody>
  </table>
</div>
<p class="rl-cap" ng-if="!rows.length">Nothing to show.</p>

<script>
(function(scope) {
    scope.rows = [];
    scope.selected = null;
    scope.title = 'Pick a day.';

    scope.pill = function(s) {
        if (s === 'ok') { return 'rl-ok'; }
        if (s === 'error') { return 'rl-err'; }
        return 'rl-unk';
    };

    scope.pick = function(r) {
        scope.selected = r.run;
        scope.send({topic: 'run', payload: {run: r.run}});
    };

    scope.$watch('msg', function(msg) {
        // A widget's own outgoing message comes back here as `msg`, so a
        // reply is only a reply if the router tagged it one. Without this
        // the table wipes itself every time a row is clicked.
        if (!msg || !msg.payload || msg.payload.kind !== 'rows') { return; }
        scope.rows = msg.payload.rows || [];
        scope.title = msg.payload.title || '';
        scope.selected = null;
    });
})(scope);
</script>
"""

# --------------------------------------------------------------------------
# The detail panel: one run, plus an on-demand viewer for its log and configs.
# --------------------------------------------------------------------------
DETAIL_FORMAT = r"""
<style>
.rl-d{font-size:13px}
.rl-hd{font-size:15px;margin:0 0 8px 0}
.rl-pill{padding:1px 6px;border-radius:8px;font-size:11px}
.rl-ok{background:#2e7d32;color:#fff}
.rl-err{background:#c62828;color:#fff}
.rl-unk{background:#9e9e9e;color:#fff}
.rl-kv{display:grid;grid-template-columns:150px 1fr;gap:2px 10px;
       font-size:12px;margin-bottom:10px}
.rl-kv b{font-weight:600;color:#555}
.rl-kv span{overflow-wrap:anywhere}
.rl-mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
         font-size:11px}
.rl-btns{margin:8px 0}
.rl-btns button{font-size:12px;padding:4px 10px;margin:0 6px 6px 0;
                border:1px solid #0094CE;background:#fff;color:#0094CE;
                border-radius:3px;cursor:pointer}
.rl-btns button:hover:enabled{background:#0094CE;color:#fff}
.rl-btns button:disabled{opacity:.35;cursor:default;border-color:#aaa;color:#aaa}
.rl-vh{font-size:12px;color:#555;margin:6px 0 4px 0}
.rl-pre{max-height:420px;overflow:auto;background:#1e1e1e;color:#e6e6e6;
        padding:8px;border-radius:3px;font-size:11px;line-height:1.35;
        white-space:pre;margin:0}
.rl-mt{width:100%;border-collapse:collapse;font-size:11px;margin-bottom:10px}
.rl-mt th,.rl-mt td{text-align:left;padding:2px 6px;border-bottom:1px solid #e8e8e8}
.rl-warn{color:#b26a00;font-size:12px}
.rl-cap{font-size:12px;margin:0 0 6px 0;color:#555}
</style>

<div class="rl-d">
  <p class="rl-cap" ng-if="!d">Select a run in the table above.</p>

  <div ng-if="d">
    <p class="rl-hd">
      <b>Run {{d.row.run}}</b>
      &middot; {{d.row.day}} <span ng-if="d.row.time">{{d.row.time}}</span>
      &middot; <span class="rl-pill" ng-class="pill(d.row.status)">{{d.row.status}}</span>
      <span ng-if="d.row.duration_s">&middot; {{d.row.duration_s}} s</span>
      &middot; {{d.source}}
    </p>

    <div class="rl-kv">
      <b>Calibration</b><span>{{d.request.calibration || '-'}}</span>
      <b>Requested XML</b><span>{{d.request.xml_file || '-'}}</span>
      <b>FC7</b><span>{{d.row.fc7 || '-'}}</span>
      <b>Crate target</b><span>{{target()}}</span>
      <b>Event type</b><span>{{d.hardware.event_type || '-'}}</span>
      <b>Optical groups</b><span>{{ogs()}}</span>
      <b>Modules</b><span>{{d.row.n_modules ? d.row.modules.join(', ') : 'none recorded'}}</span>
      <b>Sector</b><span>{{sector()}}</span>
      <b>Taken by</b><span>{{shift()}}</span>
      <b>Output directory</b><span class="rl-mono">{{d.outputs.dir}}</span>
      <b>Stored files</b><span>{{d.outputs.n_files}} in GridFS</span>
      <b ng-if="d.outputs.root">ROOT file</b>
      <span ng-if="d.outputs.root" class="rl-mono">{{d.outputs.root.path}}
        ({{(d.outputs.root.bytes/1e6).toFixed(1)}} MB, on disk, not stored)</span>
      <b>Config used</b>
      <span class="rl-mono">{{d.config.xml_used ? d.config.xml_used.name : '-'}}
        <span ng-if="d.config.xml_used">({{d.config.xml_used.bytes}} B, sha {{d.config.xml_used.sha256.slice(0,12)}})</span>
      </span>
      <b>Ingested</b><span>{{d.ingested_at}}</span>
    </div>

    <p class="rl-warn" ng-if="d.note">{{d.note}}</p>

    <table class="rl-mt" ng-if="d.module_detail.length">
      <thead><tr><th>Module</th><th>Type</th><th>Ring</th><th>FC7</th>
                 <th>Channel</th><th>FMC</th></tr></thead>
      <tbody>
        <tr ng-repeat="m in d.module_detail">
          <td>{{m.module}}</td><td>{{m.type}}</td><td>{{m.ring}}</td>
          <td>{{m.fc7}}</td><td>{{m.channel}}</td><td>{{m.fmc}}</td>
        </tr>
      </tbody>
    </table>

    <div class="rl-btns">
      <button ng-click="ask('log', {})" ng-disabled="!d.log_lines">
        Log ({{d.log_lines}} lines)</button>
      <button ng-click="ask('config', {which: 'xml_used'})"
              ng-disabled="!has('xml_used')">Config used</button>
      <button ng-click="ask('config', {which: 'xml_requested'})"
              ng-disabled="!has('xml_requested')">Config requested</button>
      <button ng-click="ask('config', {which: 'dcs'})"
              ng-disabled="!has('dcs')">dcs.yaml</button>
      <button ng-click="close()" ng-if="view">Close</button>
    </div>

    <div ng-if="view">
      <p class="rl-vh">{{vtitle}}</p>
      <pre class="rl-pre">{{vtext}}</pre>
    </div>
  </div>
</div>

<script>
(function(scope) {
    scope.d = null;
    scope.view = false;
    scope.vtitle = '';
    scope.vtext = '';

    scope.pill = function(s) {
        if (s === 'ok') { return 'rl-ok'; }
        if (s === 'error') { return 'rl-err'; }
        return 'rl-unk';
    };

    scope.ogs = function() {
        var h = scope.d && scope.d.hardware;
        if (!h || !h.optical_groups || !h.optical_groups.length) { return '-'; }
        return h.optical_groups.map(function(g) {
            return g.id + ' (' + g.fmc + ')';
        }).join(', ');
    };

    scope.target = function() {
        var h = scope.d && scope.d.hardware;
        if (!h || !h.target_ip) { return '-'; }
        return h.target_ip + (h.target_port ? ':' + h.target_port : '');
    };

    // The cablingmap spec is an object; show it as the generator's own
    // wording rather than as raw JSON.
    scope.sector = function() {
        var s = scope.d && scope.d.sector;
        if (!s) { return '-'; }
        if (typeof s === 'string') { return s; }
        var bits = [];
        for (var k in s) {
            if (s[k] !== null && s[k] !== undefined && s[k] !== '') {
                bits.push(k + ' ' + s[k]);
            }
        }
        return bits.length ? bits.join(', ') : '-';
    };

    // Who took the run, where. Any of the three may be unset - on runs from
    // before the shift was recorded, all three are - so say that plainly
    // rather than printing a row of dashes that looks like recorded data.
    scope.shift = function() {
        var r = (scope.d && scope.d.row) || {};
        var who = [];
        if (r.operator) { who.push(r.operator); }
        if (r.station) { who.push('at ' + r.station); }
        if (r.location) { who.push('(' + r.location + ')'); }
        return who.length ? who.join(' ') : 'no shift recorded';
    };

    scope.has = function(k) {
        return !!(scope.d && scope.d.config && scope.d.config[k]
                  && scope.d.config[k].has_content);
    };

    scope.ask = function(op, extra) {
        if (!scope.d) { return; }
        var q = {op: op, run: scope.d.row.run};
        for (var k in extra) { q[k] = extra[k]; }
        scope.vtitle = 'loading...';
        scope.vtext = '';
        scope.view = true;
        scope.send({topic: 'view', payload: q});
    };

    scope.close = function() {
        scope.view = false;
        scope.vtext = '';
        scope.vtitle = '';
    };

    scope.$watch('msg', function(msg) {
        // Same trap as the table: this panel's own "fetch the log" message
        // also carries an `op`, so only a tagged reply counts.
        if (!msg || !msg.payload || msg.payload.kind !== 'detail') { return; }
        var op = msg.payload.op;
        var data = msg.payload.data;

        if (op === 'run') {
            scope.d = data;
            scope.view = false;
            scope.vtext = '';
            scope.vtitle = '';
            return;
        }
        if (op === 'log') {
            scope.view = true;
            scope.vtitle = 'Run ' + data.run + ' log, ' + data.lines + ' line(s)'
                + (data.truncated ? ' (truncated to the tail)' : '');
            scope.vtext = data.text || '(the log is empty)';
            return;
        }
        if (op === 'config') {
            scope.view = true;
            scope.vtitle = data.name + ' - ' + data.bytes + ' B, sha256 '
                + data.sha256 + (data.truncated ? ' (truncated)' : '');
            scope.vtext = data.text || '(empty)';
            return;
        }
    });
})(scope);
</script>
"""

# --------------------------------------------------------------------------
ASK_FUNC = r"""
// Every UI action lands here and becomes one runlog/query message.
// msg.topic says which action it was.
const t = msg.topic || '';

function q(op, extra) {
    const out = {
        op: op,
        id: Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)
    };
    for (const k in (extra || {})) { out[k] = extra[k]; }
    return {payload: JSON.stringify(out)};
}

if (t === 'init' || t === 'refresh') {
    const day = flow.get('rl_day');
    const out = [q('days'), q('stats')];
    out.push(day ? q('runs', {day: day}) : q('runs'));
    return [out];
}

if (t === 'day') {
    const day = msg.payload;
    if (!day) { return null; }
    flow.set('rl_day', day);
    return [[q('runs', {day: day})]];
}

if (t === 'module') {
    // Typed into the box: remember it, and search as soon as there is
    // something to search for.
    const mod = (msg.payload === undefined || msg.payload === null)
        ? '' : String(msg.payload).trim();
    flow.set('rl_module', mod);
    if (!mod) { return null; }
    return [[q('module', {module: mod})]];
}

if (t === 'modulebtn') {
    const mod = String(flow.get('rl_module') || '').trim();
    if (!mod) {
        node.status({fill: 'yellow', shape: 'ring', text: 'type a module first'});
        return null;
    }
    return [[q('module', {module: mod})]];
}

if (t === 'run') {
    const run = msg.payload && msg.payload.run;
    if (run === undefined || run === null) { return null; }
    return [[q('run', {run: run})]];
}

if (t === 'view') {
    // The detail panel already built the query.
    const p = msg.payload || {};
    if (!p.op) { return null; }
    return [[q(p.op, p)]];
}

return null;
"""

ROUTE_FUNC = r"""
// One runlog/result message in; out to whichever part of the tab owns it.
//   0 day dropdown   1 run table   2 detail panel   3 status line
let m = msg.payload;
if (typeof m === 'string') {
    try { m = JSON.parse(m); }
    catch (e) { return [null, null, null, {payload: 'unreadable reply from the run log'}]; }
}
if (!m || typeof m !== 'object') { return null; }

if (!m.ok) {
    node.status({fill: 'red', shape: 'dot', text: String(m.error || 'failed')});
    return [null, null, null, {payload: 'error: ' + (m.error || 'unknown')}];
}

const d = m.data;
node.status({fill: 'green', shape: 'dot', text: m.op});

if (m.op === 'days') {
    const opts = (d || []).map(function (x) {
        let label = x.day + '  (' + x.runs + (x.runs === 1 ? ' run' : ' runs');
        if (x.error) { label += ', ' + x.error + ' failed'; }
        label += ')';
        const o = {};
        // Runtime options are {label: value} pairs, NOT the editor's
        // {label:..., value:...} objects.
        o[label] = x.day;
        return o;
    });
    return [{options: opts}, null, null, null];
}

if (m.op === 'stats') {
    const bits = [d.runs + ' run(s) logged'];
    if (d.newest_run !== null && d.newest_run !== undefined) {
        bits.push('newest Run_' + d.newest_run + ' on ' + d.newest_day);
    }
    bits.push(d.modules + ' module(s) seen');
    return [null, null, null, {payload: bits.join(' - ')}];
}

if (m.op === 'runs') {
    const day = flow.get('rl_day');
    const rows = d || [];
    return [null, {payload: {
        kind: 'rows',
        rows: rows,
        title: (day ? day : 'most recent') + ' - ' + rows.length + ' run(s)'
    }}, null, null];
}

if (m.op === 'module') {
    return [null, {payload: {
        kind: 'rows',
        rows: d.runs || [],
        title: 'module ' + d.module + ' - ' + d.n + ' run(s)'
    }}, null, null];
}

if (m.op === 'run' || m.op === 'log' || m.op === 'config') {
    return [null, null, {payload: {kind: 'detail', op: m.op, data: d}}, null];
}

return null;
"""


def build(broker: str, broker_host: str | None) -> list[dict]:
    """The tab's nodes. `broker` is the config node id to wire mqtt to."""
    nodes: list[dict] = [
        {"id": TAB, "type": "tab", "label": "Run Log", "disabled": False,
         "info": "Browse the MongoDB run log. Talks to runlog/api.py over "
                 "MQTT (runlog/query -> runlog/result). Read-only: the only "
                 "topic published here is runlog/query, which can only read.",
         "env": []},

        {"id": UI_TAB, "type": "ui_tab", "name": "Run Log", "icon": "history",
         "order": 21, "disabled": False, "hidden": False},

        {"id": G_PICK, "type": "ui_group", "name": "Browse", "tab": UI_TAB,
         "order": 1, "disp": True, "width": "6", "collapse": False,
         "className": ""},
        {"id": G_TABLE, "type": "ui_group", "name": "Runs", "tab": UI_TAB,
         "order": 2, "disp": True, "width": "24", "collapse": False,
         "className": ""},
        {"id": G_DETAIL, "type": "ui_group", "name": "Run detail",
         "tab": UI_TAB, "order": 3, "disp": True, "width": "30",
         "collapse": False, "className": ""},

        # ---------------------------------------------------------- controls
        {"id": DAY_DD, "type": "ui_dropdown", "z": TAB, "name": "Day",
         "label": "Day", "tooltip": "Days that have runs, newest first",
         "place": "pick a day", "group": G_PICK, "order": 1, "width": 6,
         "height": 1,
         # false: options arrive as msg.options with no payload, and an echo
         # of that would re-trigger the query it came from.
         "passthru": False, "multiple": False, "options": [],
         "payload": "", "topic": "day", "topicType": "str", "className": "",
         "x": 220, "y": 100, "wires": [[FN_ASK]]},

        {"id": REFRESH, "type": "ui_button", "z": TAB, "name": "Refresh",
         "group": G_PICK, "order": 2, "width": 3, "height": 1,
         "passthru": False, "label": "Refresh", "tooltip": "",
         "color": "", "bgcolor": "", "className": "", "icon": "refresh",
         "payload": "", "payloadType": "str", "topic": "refresh",
         "topicType": "str", "x": 220, "y": 160, "wires": [[FN_ASK]]},

        {"id": MOD_IN, "type": "ui_text_input", "z": TAB, "name": "Module",
         "label": "Module", "tooltip": "e.g. 7-10 - every run it has seen",
         "group": G_PICK, "order": 3, "width": 4, "height": 1,
         "passthru": False, "mode": "text", "delay": 0, "topic": "module",
         "sendOnBlur": True, "className": "", "topicType": "str",
         "x": 220, "y": 220, "wires": [[FN_ASK]]},

        {"id": MOD_BTN, "type": "ui_button", "z": TAB, "name": "Find module",
         "group": G_PICK, "order": 4, "width": 2, "height": 1,
         "passthru": False, "label": "Find", "tooltip": "",
         "color": "", "bgcolor": "", "className": "", "icon": "search",
         "payload": "", "payloadType": "str", "topic": "modulebtn",
         "topicType": "str", "x": 220, "y": 280, "wires": [[FN_ASK]]},

        {"id": STATUS_TXT, "type": "ui_text", "z": TAB, "group": G_PICK,
         "order": 5, "width": 6, "height": 2, "name": "Status",
         "label": "", "format": "{{msg.payload}}", "layout": "col-center",
         "className": "", "style": False, "font": "", "fontSize": 12,
         "color": "#000000", "x": 1120, "y": 400, "wires": []},

        # ------------------------------------------------------------- views
        {"id": TABLE_TPL, "type": "ui_template", "z": TAB, "group": G_TABLE,
         "name": "run table", "order": 1, "width": 24, "height": 7,
         "format": TABLE_FORMAT, "storeOutMessages": False,
         "fwdInMessages": False, "resendOnRefresh": True,
         "templateScope": "local", "className": "",
         "x": 1120, "y": 220, "wires": [[FN_ASK]]},

        {"id": DETAIL_TPL, "type": "ui_template", "z": TAB, "group": G_DETAIL,
         "name": "run detail", "order": 1, "width": 30, "height": 20,
         "format": DETAIL_FORMAT, "storeOutMessages": False,
         "fwdInMessages": False, "resendOnRefresh": True,
         "templateScope": "local", "className": "",
         "x": 1120, "y": 310, "wires": [[FN_ASK]]},

        # ------------------------------------------------------------- logic
        {"id": INIT, "type": "inject", "z": TAB,
         "name": "on start: days + stats",
         "props": [{"p": "topic", "vt": "str"}], "repeat": "",
         "crontab": "", "once": True, "onceDelay": "5", "topic": "init",
         "x": 220, "y": 40, "wires": [[FN_ASK]]},

        {"id": FN_ASK, "type": "function", "z": TAB, "name": "build query",
         "func": ASK_FUNC, "outputs": 1, "timeout": 0, "noerr": 0,
         "initialize": "", "finalize": "", "libs": [],
         "x": 560, "y": 160, "wires": [[MQ_OUT]]},

        {"id": MQ_OUT, "type": "mqtt out", "z": TAB, "name": "runlog/query",
         "topic": "runlog/query", "qos": "0", "retain": "false",
         "respTopic": "", "contentType": "", "userProps": "",
         "correl": "", "expiry": "", "broker": broker,
         "x": 830, "y": 160, "wires": []},

        {"id": MQ_IN, "type": "mqtt in", "z": TAB, "name": "runlog/result",
         "topic": "runlog/result", "qos": "0", "datatype": "auto",
         "broker": broker, "nl": False, "rap": True, "rh": 0,
         "inputs": 0, "x": 230, "y": 400, "wires": [[FN_ROUTE]]},

        {"id": FN_ROUTE, "type": "function", "z": TAB, "name": "route reply",
         "func": ROUTE_FUNC, "outputs": 4, "timeout": 0, "noerr": 0,
         "initialize": "", "finalize": "", "libs": [],
         "x": 560, "y": 400,
         "wires": [[DAY_DD], [TABLE_TPL], [DETAIL_TPL], [STATUS_TXT]]},
    ]

    if broker_host:
        nodes.append(
            {"id": broker, "type": "mqtt-broker", "name": "MQTT",
             "broker": broker_host, "port": "1883", "clientid": "",
             "autoConnect": True, "usetls": False, "protocolVersion": "4",
             "keepalive": "60", "cleansession": True,
             "autoUnsubscribe": True, "birthTopic": "", "birthQos": "0",
             "birthPayload": "", "birthMsg": {}, "closeTopic": "",
             "closeQos": "0", "closePayload": "", "closeMsg": {},
             "willTopic": "", "willQos": "0", "willPayload": "",
             "willMsg": {}, "userProps": "", "sessionExpiry": ""})

    return nodes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="where to write the nodes")
    ap.add_argument("--broker-host",
                    help="create our own broker config node pointing here "
                         "(for a harness); omit to reuse the live one")
    a = ap.parse_args()

    if a.broker_host:
        nodes = build(HARNESS_BROKER, a.broker_host)
    else:
        nodes = build(LIVE_BROKER, None)

    ids = [n["id"] for n in nodes]
    if len(ids) != len(set(ids)):
        sys.exit("duplicate node id - a name collided")

    # Every wire must land on a node we define.
    known = set(ids)
    for n in nodes:
        for port in n.get("wires", []):
            for target in port:
                if target not in known:
                    sys.exit(f"{n['id']} wires to unknown {target}")
        for ref in ("group", "tab", "broker", "z"):
            # On an mqtt-broker config node `broker` is a hostname, not a
            # reference to another node.
            if ref == "broker" and n.get("type") == "mqtt-broker":
                continue
            val = n.get(ref)
            if val and val not in known and val != LIVE_BROKER:
                sys.exit(f"{n['id']}.{ref} -> unknown {val}")

    with open(a.out, "w") as fh:
        json.dump(nodes, fh, indent=1)
    print(f"{len(nodes)} nodes -> {a.out}")
    print(f"  tab   {TAB}")
    print(f"  ui    {UI_TAB}")
    print(f"  mqtt  out={MQ_OUT} in={MQ_IN} broker="
          f"{HARNESS_BROKER if a.broker_host else LIVE_BROKER}")


if __name__ == "__main__":
    main()
