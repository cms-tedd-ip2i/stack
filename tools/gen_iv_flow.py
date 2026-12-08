#!/usr/bin/env python3
"""Generate an importable Node-RED flow for the IV scan.

Emits a standalone flow (new workspace tab + new dashboard tab) that can be
imported into the existing operator dashboard without touching any of the
3198 nodes already there.  Reuses the existing mqtt-broker config node, so no
new broker connection is created.
"""
import json
import os
import sys

import yaml

DCS = sys.argv[1]
OUT = sys.argv[2]

BROKER = "f5b1ac36.5f63b"        # existing "MQTT" config node (mosquitto:1883)
UI_BASE = "d27ad4cda9966b45"     # existing ui_base
Z = "ivscan0000000001"           # new workspace tab
UI_TAB = "ivscan0000000002"
UI_GROUP_CTL = "ivscan0000000003"
UI_GROUP_PLOT = "ivscan0000000004"

# ---------------------------------------------------------------- module list
with open(DCS) as fh:
    cfg = yaml.safe_load(fh)

def channel_of(block):
    """dcs.yaml and dcs_sector2.yaml spell it `channel`; dcs_sector5.yaml
    spells it `chan`. Accept both rather than silently dropping a sector."""
    for key in ("channel", "chan"):
        if key in block:
            return block[key]
    return None


modules = []
skipped = []
for key, entry in cfg.get("channels", {}).items():
    hv = entry.get("hv") or {}
    channel = channel_of(hv)
    if "board" not in hv or channel is None:
        skipped.append(key)
        continue
    modules.append({
        "module": str(entry.get("module", "ch%s" % key)),
        "slot": int(hv["board"]),
        "channel": int(channel),
        "on": False,
    })
if skipped:
    raise SystemExit("channels with no usable hv mapping: %s" % skipped)
if not modules:
    raise SystemExit("no modules found in %s" % DCS)
modules.sort(key=lambda m: (m["slot"], m["channel"]))
print("modules from dcs.yaml: %d" % len(modules))

# ------------------------------------------------------------------ templates
CONTROL_HTML = """
<style>
.ivwrap { font-family: inherit; font-size: 13px; }
.ivwrap .ivrow { margin-bottom: 10px; }
.ivwrap .ivmods { max-height: 230px; overflow-y: auto; border: 1px solid #9993;
                  border-radius: 4px; padding: 6px; }
.ivwrap label.ivmod { display: inline-block; width: 160px; padding: 2px 0; }
.ivwrap button { margin-right: 6px; padding: 5px 12px; border: 0; border-radius: 3px;
                 cursor: pointer; font-size: 13px; }
.ivwrap .ivgo   { background: #1976d2; color: #fff; }
.ivwrap .ivstop { background: #c62828; color: #fff; }
.ivwrap .ivsel  { background: #9993; }
.ivwrap .ivstate { margin-top: 10px; padding: 6px 8px; border-radius: 3px; background: #9992; }
.ivwrap .ivfixed { opacity: 0.7; font-size: 12px; }
</style>

<div class="ivwrap">
  <div class="ivrow">
    <b>Maximum bias</b>
    <select ng-model="vmax" ng-disabled="busy">
      <option value="-350">-350 V (naked)</option>
      <option value="-600">-600 V</option>
      <option value="-800">-800 V (encapsulated)</option>
    </select>
    <span class="ivfixed">
      &nbsp;fixed as in GIPHT: -10&nbsp;V steps to -200&nbsp;V, then -20&nbsp;V;
      1000&nbsp;ms settling, 3 readouts. Compliance and trip stay as the DCS config sets them.
    </span>
  </div>

  <div class="ivrow ivfixed">
    mapping: <b>__SOURCE__</b>
  </div>

  <div class="ivrow">
    <button class="ivsel" ng-click="selectAll(true)"  ng-disabled="busy">All</button>
    <button class="ivsel" ng-click="selectAll(false)" ng-disabled="busy">None</button>
    <span>{{count()}} of {{modules.length}} modules selected</span>
  </div>

  <div class="ivmods">
    <label class="ivmod" ng-repeat="m in modules">
      <input type="checkbox" ng-model="m.on" ng-disabled="busy">
      {{m.module}} <small>({{m.slot}}/{{m.channel}})</small>
    </label>
  </div>

  <div class="ivrow" style="margin-top:10px">
    <button class="ivgo"   ng-click="start()" ng-disabled="busy">Start IV scan</button>
    <button class="ivstop" ng-click="abort()">ABORT</button>
  </div>

  <div class="ivstate">
    <b>{{state}}</b>
    <span ng-if="busy"> &mdash; rung {{index}}/{{total}} ({{percent}}%), setpoint {{setpoint}} V</span>
    <div ng-if="window"><small>{{window}}</small></div>
    <div ng-if="note"><small>{{note}}</small></div>
  </div>
</div>

<script>
(function(scope){
  scope.modules = __MODULES__;
  scope.vmax = "-600";
  scope.state = "idle";
  scope.busy = false;
  scope.percent = 0; scope.index = 0; scope.total = 0; scope.setpoint = 0;
  scope.window = ""; scope.note = "";

  scope.count = function(){
    return (scope.modules || []).filter(function(m){ return m.on; }).length;
  };
  scope.selectAll = function(v){
    (scope.modules || []).forEach(function(m){ m.on = v; });
  };
  scope.start = function(){
    var sel = (scope.modules || []).filter(function(m){ return m.on; })
      .map(function(m){ return {slot: m.slot, channel: m.channel, module: m.module}; });
    if (!sel.length) { scope.note = "Select at least one module first."; return; }
    scope.note = "";
    // Must be wrapped in payload: scope.send() sends the object AS the
    // message, so a bare {action:...} arrives with msg.payload undefined.
    scope.send({ payload: { action: "start", vmax: parseFloat(scope.vmax), channels: sel } });
  };
  scope.abort = function(){
    scope.note = "";
    scope.send({ payload: { action: "abort" } });
  };

  scope.$watch('msg', function(msg){
    if (!msg || !msg.topic) { return; }
    var p = msg.payload || {};
    if (msg.topic.indexOf('/progress') >= 0) {
      scope.percent = p.percent; scope.index = (p.index || 0) + 1;
      scope.total = p.total; scope.setpoint = p.setpoint;
      return;
    }
    if (msg.topic.indexOf('/state') >= 0 && p.state) {
      scope.state = p.state;
      // Still busy while the bias ramps down: the worker thread is alive, so
      // a second Start would only be rejected by the controller.
      scope.busy = (p.state === 'running' || p.state === 'rampdown');
      if (p.state === 'running') {
        scope.total = p.rungs; scope.index = 0; scope.percent = 0;
        scope.window = 'started ' + p.start + ' UTC';
        scope.note = '';
      } else if (p.state === 'rampdown') {
        scope.note = 'ramping bias back to 0 V, waiting for VMon to confirm\\u2026';
      } else if (p.state === 'done' || p.state === 'aborted' || p.state === 'error') {
        // The two timestamps the exporter needs for --iv-start / --iv-stop.
        scope.window = 'IV window (UTC): ' + p.start + '  ->  ' + p.stop;
        scope.note = (p.reason ? p.reason + ' - ' : '') +
                     (p.bias_down ? 'bias confirmed back at 0 V'
                                  : 'BIAS NOT CONFIRMED DOWN, check the HV tab');
      } else if (p.reason) {
        scope.note = p.reason;
      }
    }
  });
})(scope);
</script>
"""

PLOT_HTML = """
<style>
.ivplot { font-family: inherit; font-size: 12px; }
.ivplot svg { width: 100%; height: 360px; }
.ivplot .ivlegend span { display: inline-block; margin-right: 10px; }
.ivplot .ivswatch { display: inline-block; width: 10px; height: 10px; margin-right: 3px; }
.ivplot .ivstatus { margin-top: 4px; opacity: 0.85; }
.ivplot .ivwarn { color: #d32f2f; font-weight: 600; }
.ivplot .ivok { color: #388e3c; }
</style>

<div class="ivplot">
  <svg viewBox="0 0 700 360" preserveAspectRatio="none">
    <!-- grid and tick labels -->
    <g ng-repeat="t in yticks">
      <line x1="70" ng-attr-y1="{{t.pos}}" x2="680" ng-attr-y2="{{t.pos}}"
            stroke="currentColor" stroke-width="0.4" opacity="0.18"/>
      <line x1="66" ng-attr-y1="{{t.pos}}" x2="70" ng-attr-y2="{{t.pos}}"
            stroke="currentColor" stroke-width="1"/>
      <text x="62" ng-attr-y="{{t.pos + 4}}" text-anchor="end"
            fill="currentColor">{{t.label}}</text>
    </g>
    <g ng-repeat="t in xticks">
      <line ng-attr-x1="{{t.pos}}" y1="20" ng-attr-x2="{{t.pos}}" y2="300"
            stroke="currentColor" stroke-width="0.4" opacity="0.18"/>
      <line ng-attr-x1="{{t.pos}}" y1="300" ng-attr-x2="{{t.pos}}" y2="305"
            stroke="currentColor" stroke-width="1"/>
      <text ng-attr-x="{{t.pos}}" y="320" text-anchor="middle"
            fill="currentColor">{{t.label}}</text>
    </g>
    <!-- axes -->
    <line x1="70" y1="300" x2="680" y2="300" stroke="currentColor" stroke-width="1"/>
    <line x1="70" y1="20"  x2="70"  y2="300" stroke="currentColor" stroke-width="1"/>
    <text x="375" y="344" text-anchor="middle" fill="currentColor">Voltage [-V]</text>
    <text x="16" y="160" text-anchor="middle" fill="currentColor"
          transform="rotate(-90 16 160)">{{ilabel}}</text>
    <!-- curves, with a marker on every rung so a missing point is visible -->
    <g ng-repeat="s in series">
      <polyline ng-attr-points="{{s.points}}" fill="none"
                ng-attr-stroke="{{s.colour}}" stroke-width="1.6"/>
      <circle ng-repeat="m in s.marks" ng-attr-cx="{{m.x}}" ng-attr-cy="{{m.y}}"
              r="2" ng-attr-fill="{{s.colour}}"/>
    </g>
  </svg>
  <div class="ivlegend">
    <span ng-repeat="s in series">
      <i class="ivswatch" ng-style="{background: s.colour}"></i>{{s.module}}
      ({{s.n}} pts)
    </span>
    <span ng-if="!series.length">waiting for IV points&hellip;</span>
  </div>
  <div class="ivstatus" ng-if="status">{{status}}</div>
  <div class="ivstatus" ng-if="bias" ng-class="biasOk ? 'ivok' : 'ivwarn'">{{bias}}</div>
</div>

<script>
(function(scope){
  // Self-contained SVG plot: no charting library, so nothing extra has to be
  // present in the node-red image for this to render.
  var COLOURS = ['#1976d2','#d32f2f','#388e3c','#f57c00','#7b1fa2','#0097a7',
                 '#c2185b','#5d4037','#455a64','#afb42b'];
  var X0 = 70, X1 = 680, Y0 = 300, Y1 = 20;   // plot frame
  var data = {};          // module -> [{v, i}]
  var runStart = null;    // start time of the scan on screen
  var target = 0;         // requested |vmax|, so the axis spans the full ramp
  scope.series = [];
  scope.xticks = []; scope.yticks = [];
  scope.status = ''; scope.bias = ''; scope.biasOk = true;
  scope.ilabel = 'Current [-uA]';

  // A round tick interval that gives roughly `count` divisions: 1, 2, 2.5 or
  // 5 times a power of ten, so the labels read as numbers a person would
  // choose rather than as fractions of whatever the maximum happened to be.
  function niceStep(range, count){
    if (!(range > 0)) { return 1; }
    var raw = range / count;
    var mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
    var norm = raw / mag;
    var step;
    // Rounding breakpoints, not ceilings: picking the next step UP whenever
    // norm just exceeded 1 chose 200 for a 509 uA range and left the axis
    // with three labels.  1.5 / 3 / 7 round to the nearest nice number
    // instead, which keeps five or six divisions across the range.
    if (norm < 1.5)      { step = 1; }
    else if (norm < 3)   { step = 2; }
    else if (norm < 7)   { step = 5; }
    else                 { step = 10; }
    return step * mag;
  }

  function fmt(value, step){
    if (step >= 1)    { return value.toFixed(0); }
    if (step >= 0.1)  { return value.toFixed(1); }
    if (step >= 0.01) { return value.toFixed(2); }
    return value.toPrecision(2);
  }

  function ticks(max, count, lo, hi, negative){
    var step = niceStep(max, count);
    var out = [];
    // 1e-9 guards the last tick against falling off through float error.
    for (var v = 0; v <= max + 1e-9; v += step) {
      out.push({
        pos: (lo + (hi - lo) * (v / max)).toFixed(1),
        label: (negative && v > 0 ? '-' : '') + fmt(v, step)
      });
      if (out.length > 40) { break; }
    }
    return out;
  }

  function redraw(){
    var vmax = 0, imax = 0;
    Object.keys(data).forEach(function(m){
      data[m].forEach(function(p){
        if (p.v > vmax) vmax = p.v;
        if (p.i > imax) imax = p.i;
      });
    });
    // The axis runs to the voltage that was REQUESTED, not to the highest one
    // measured.  VMon lags the setpoint by a few volts, so scaling to the
    // measurement made the top rung land exactly on the frame and read as if
    // it were missing.
    if (target > vmax) { vmax = target; }
    if (vmax <= 0) vmax = 1;
    if (imax <= 0) imax = 1;
    scope.xticks = ticks(vmax, 6, X0, X1, true);
    scope.yticks = ticks(imax, 5, Y0, Y1, false);
    scope.series = Object.keys(data).sort().map(function(m, k){
      var marks = data[m].map(function(p){
        return { x: (X0 + (X1 - X0) * (p.v / vmax)).toFixed(1),
                 y: (Y0 - (Y0 - Y1) * (p.i / imax)).toFixed(1) };
      });
      return { module: m, colour: COLOURS[k % COLOURS.length],
               n: data[m].length, marks: marks,
               points: marks.map(function(p){ return p.x + ',' + p.y; }).join(' ') };
    });
  }

  function add(points){
    points.forEach(function(pt){
      // A rung measured after the crate had already killed the channel is a
      // zero from a dead channel, not a measurement.  The controller drops
      // these now; this guards against an older one still sending them.
      if (pt.tripped) { return; }
      var name = pt.module || (pt.slot + '/' + pt.channel);
      if (!data[name]) { data[name] = []; }
      // Every channel's current monitor sits on its own stable DC offset, and
      // the 0 V rung measures it.  Plot the pedestal-subtracted current, which
      // is what makes the turn-on visible; current_na stays the raw reading
      // for POTATO, which grades what GIPHT would have written.
      var na = pt.current_na_corrected;
      if (na === null || na === undefined) {
        na = pt.current_na || 0;
      } else {
        scope.ilabel = 'Current [-uA], pedestal subtracted';
      }
      data[name].push({
        v: Math.abs(pt.voltage || 0),
        i: Math.abs(na) / 1000.0                   // nA -> uA, as POTATO plots
      });
    });
  }

  function biasText(p){
    var worst = null;
    (p.rampdown || []).forEach(function(e){
      if (e.voltage === null || e.voltage === undefined) { return; }
      if (worst === null || Math.abs(e.voltage) > Math.abs(worst)) { worst = e.voltage; }
    });
    if (p.bias_down) {
      return 'Bias returned to 0 V (highest channel ' +
             (worst === null ? '?' : Math.abs(worst).toFixed(1)) + ' V).';
    }
    return 'WARNING: bias NOT confirmed below ' + (p.safe_v || 10) +
           ' V - highest channel still at ' +
           (worst === null ? 'unknown' : Math.abs(worst).toFixed(1) + ' V') +
           '. Check the HV tab.';
  }

  scope.$watch('msg', function(msg){
    if (!msg || !msg.topic) { return; }
    var p = msg.payload || {};

    if (msg.topic.indexOf('/state') >= 0) {
      if (p.state === 'running') {
        data = {}; scope.series = [];      // new scan, clear the plot
        runStart = p.start || null;
        target = Math.abs(p.vmax || 0);
        scope.status = 'scanning to -' + target.toFixed(0) + ' V, ' +
                       (p.rungs || '?') + ' rungs';
        scope.bias = ''; scope.biasOk = true;
      } else if (p.state === 'rampdown') {
        scope.status = 'scan finished, ramping bias back to 0 V\u2026';
        scope.bias = ''; scope.biasOk = true;
      } else if (p.state === 'done' || p.state === 'aborted' || p.state === 'error') {
        var trips = (p.tripped || []).map(function(t){
          return t.module + ' at -' + Math.abs(t.setpoint).toFixed(0) + ' V';
        });
        scope.status = 'scan ' + p.state + ': ' + (p.points || 0) + ' points over ' +
                       (p.rungs || 0) + ' rungs' +
                       (p.reason ? ' - ' + p.reason : '') +
                       (trips.length ? ' - TRIPPED: ' + trips.join(', ') : '');
        scope.biasOk = !!p.bias_down;
        scope.bias = biasText(p);
      }
      return;
    }

    // The authoritative series, published once at the end of the scan.  It
    // replaces whatever the live /point stream managed to deliver, so a point
    // dropped by an Angular digest cannot leave a gap in the saved-looking
    // curve on screen.
    if (msg.topic.indexOf('/curve') >= 0 && p.points) {
      data = {};
      target = Math.abs(p.vmax || target);
      add(p.points);
      redraw();
      return;
    }

    if (msg.topic.indexOf('/point') < 0 || !p.points) { return; }
    // Reset on the first rung of a scan, and on any change of start time.
    // Keying the reset off the 'running' state message alone was not enough:
    // that message can be coalesced away by a digest, and then a second scan
    // appended to the first, so the polyline ran back from the end of one
    // curve to the origin of the next and drew a stray diagonal.
    if (p.index === 0 || (p.start && p.start !== runStart)) {
      data = {}; scope.series = [];
    }
    if (p.start) { runStart = p.start; }
    add(p.points);
    redraw();
  });
})(scope);
</script>
"""

COMMAND_FUNC = """
// Turn the dashboard action into the MQTT command control_ps.py expects.
// Accept the action either wrapped in payload or at the top level, so a
// template that calls scope.send({action:...}) still works.
var p = (msg.payload && msg.payload.action) ? msg.payload : msg;
if (p.action === 'abort') {
    return { topic: '/SY4527/cmd/ivabort', payload: 'abort' };
}
if (p.action === 'start') {
    if (!p.channels || !p.channels.length) {
        node.warn('IV scan: no channels selected, nothing sent');
        return null;
    }
    // vmax is validated again on the controller side, which refuses
    // anything beyond -800 V.
    return {
        topic: '/SY4527/cmd/ivscan',
        payload: JSON.stringify({ vmax: p.vmax, channels: p.channels })
    };
}
return null;
"""

nodes = [
    {"id": Z, "type": "tab", "label": "CAEN IV Scan (%s)" % os.path.basename(DCS), "disabled": False, "info":
     "IV curve for selected modules, driven by the ivscan command in "
     "control_ps.py. Step pattern and timing are fixed to GIPHT's values; only "
     "the maximum bias and the module selection are operator inputs."},

    {"id": UI_TAB, "type": "ui_tab", "name": "IV Scan", "icon": "show_chart",
     "order": 17, "disabled": False, "hidden": False},

    {"id": UI_GROUP_CTL, "type": "ui_group", "name": "IV scan", "tab": UI_TAB,
     "order": 1, "disp": True, "width": "24", "collapse": False, "className": ""},

    {"id": UI_GROUP_PLOT, "type": "ui_group", "name": "IV curve", "tab": UI_TAB,
     "order": 2, "disp": True, "width": "24", "collapse": False, "className": ""},

    {"id": "ivscan0000000010", "type": "ui_template", "z": Z,
     "group": UI_GROUP_CTL, "name": "IV scan controls", "order": 1,
     "width": "24", "height": "11",
     "format": (CONTROL_HTML.replace("__MODULES__", json.dumps(modules))
                .replace("__SOURCE__", "%s - %d modules" % (os.path.basename(DCS), len(modules)))),
     "storeOutMessages": False, "fwdInMessages": False,
     "resendOnRefresh": False, "templateScope": "local", "className": "",
     "x": 200, "y": 100, "wires": [["ivscan0000000011"]]},

    {"id": "ivscan0000000011", "type": "function", "z": Z,
     "name": "build ivscan / ivabort", "func": COMMAND_FUNC, "outputs": 1,
     "noerr": 0, "initialize": "", "finalize": "", "libs": [],
     "x": 480, "y": 100, "wires": [["ivscan0000000012"]]},

    {"id": "ivscan0000000012", "type": "mqtt out", "z": Z, "name": "SY4527 cmd",
     "topic": "", "qos": "1", "retain": "false", "respTopic": "",
     "contentType": "", "userProps": "", "correl": "", "expiry": "",
     "broker": BROKER, "x": 740, "y": 100, "wires": []},

    {"id": "ivscan0000000013", "type": "mqtt in", "z": Z, "name": "SY4527 iv",
     "topic": "/SY4527/iv/#", "qos": "1", "datatype": "json", "broker": BROKER,
     "nl": False, "rap": True, "rh": 0, "inputs": 0,
     "x": 150, "y": 220, "wires": [["ivscan0000000010", "ivscan0000000014"]]},

    {"id": "ivscan0000000014", "type": "ui_template", "z": Z,
     "group": UI_GROUP_PLOT, "name": "IV curve", "order": 1,
     "width": "24", "height": "9", "format": PLOT_HTML,
     "storeOutMessages": False, "fwdInMessages": False,
     "resendOnRefresh": False, "templateScope": "local", "className": "",
     "x": 460, "y": 220, "wires": [[]]},
]

# ------------------------------------------------------------------ validation
ids = [n["id"] for n in nodes]
assert len(ids) == len(set(ids)), "duplicate node ids"

internal = set(ids)
for n in nodes:
    for group in n.get("wires", []):
        for target in group:
            assert target in internal, "wire to unknown node %s" % target
    for ref, label in (("group", "ui_group"), ("tab", "ui_tab")):
        if ref in n:
            assert n[ref] in internal, "%s reference %s not in flow" % (label, n[ref])

with open(OUT, "w") as fh:
    json.dump(nodes, fh, indent=2)
print("wrote %s (%d nodes)" % (OUT, len(nodes)))
