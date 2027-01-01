#!/usr/bin/env python3
"""Add a Shift group to the Global View tab.

Who is on shift and on which bench, published as a RETAINED message on
tracker_dcs/shift so that

  * runlog.py on mu03 stamps every run document with it, and
  * the dashboard repopulates itself after a reload or a restart.

Retained rather than Node-RED flow context on purpose: contextStorage is
commented out in settings.js (line 315), so flow.set() is memory-only and a
name typed into the dashboard would not survive a Node-RED restart.

Reads flows.json, writes flows.shift.json.
"""
import json
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else "live.json"
DST = sys.argv[2] if len(sys.argv) > 2 else "flows.shift.json"

FLOW = "54d7ac08cec67bf3"
UI_TAB = "48b344b7.f0736c"
BROKER = "f5b1ac36.5f63b"
TOPIC = "tracker_dcs/shift"

GRP = "shiftgroup000001"
IN_OP = "shiftop000000001"
IN_ST = "shiftst000000001"
BANNER = "shiftbanner00001"
FN_PUB = "shiftpub00000001"
FN_APPLY = "shiftapply000001"
MQTT_OUT = "shiftout00000001"
MQTT_IN = "shiftin000000001"
TICK = "shifttick0000001"

# Global View group order, with Shift first: an operator should see whose name
# is on the runs before anything else on the page.
GROUP_ORDER = {
    GRP: 1,
    "b2c690d2d799a18b": 2,   # CAEN SY4527
    "820b72d056f890c3": 3,   # Global Status
    "f9a4f618ee694776": 6,   # Load Configs
    "glbpwrgroup00001": 7,   # Power Control
}

PUB_FUNC = r"""
// One of the two fields changed. Publish the whole shift, retained.
var shift = flow.get('Shift') || {};
var field = msg.topic || '';
var value = String(msg.payload === undefined || msg.payload === null
                   ? '' : msg.payload).trim();

if (field === 'operator') { shift.operator = value; }
else if (field === 'station') { shift.station = value; }
else { return null; }

// The recorder refuses a shift with no timestamp, and refuses a stale one:
// a run with no operator is a correct record, a run with yesterday's
// operator is not.
shift.since = new Date().toISOString();
flow.set('Shift', shift);

node.status({
    fill: shift.operator ? 'green' : 'grey',
    shape: 'dot',
    text: (shift.operator || '(nobody)') + ' / ' + (shift.station || '-')
});

// retain: true is the point of the whole arrangement - the broker then hands
// this to the recorder and to the next browser without anyone retyping it.
return { topic: 'tracker_dcs/shift', payload: shift, retain: true };
""".strip()

APPLY_FUNC = r"""
// Render the shift: from the retained message, or from flow context on a tick.
// Output 0 -> Operator field, 1 -> Station field, 2 -> the banner.

// Keep this in step with SHIFT_MAX_AGE_H on the recorder (runlog.py).
var MAX_AGE_H = 12;

var tick = (msg.topic === 'tick');
var s = tick ? (flow.get('Shift') || {}) : (msg.payload || {});
if (!tick) { flow.set('Shift', s); }

var operator = String(s.operator || '').trim();
var station = String(s.station || '').trim();
var age = s.since ? (Date.now() - Date.parse(s.since)) / 3600000 : null;
var line;

if (!operator && !station) {
    line = 'No operator set - runs will be recorded unattributed';
} else {
    line = 'Operator: ' + (operator || '(not set)') +
           '   |   Station: ' + (station || '(not set)');
    if (age === null || isNaN(age)) {
        line += '   |   no timestamp, so the recorder will ignore this';
    } else if (age > MAX_AGE_H) {
        line += '   |   set ' + Math.round(age) +
                ' h ago - TOO OLD, runs are recorded unattributed';
    } else if (age < 1) {
        line += '   |   set ' + Math.max(0, Math.round(age * 60)) + ' min ago';
    } else {
        line += '   |   set ' + age.toFixed(1) + ' h ago';
    }
}

node.status({
    fill: operator ? 'green' : 'grey',
    shape: 'dot',
    text: operator || '(nobody)'
});

// A tick only refreshes the banner. Writing the input fields every five
// minutes would overwrite whatever someone is in the middle of typing.
if (tick) { return [null, null, { payload: line }]; }
return [{ payload: operator }, { payload: station }, { payload: line }];
""".strip()


def text_input(nid, label, order, topic, x, y):
    return {
        "id": nid, "type": "ui_text_input", "z": FLOW, "name": label,
        "label": label, "tooltip": "", "group": GRP, "order": order,
        "width": 6, "height": 1,
        # false: an incoming message sets the field but is NOT re-emitted.
        # With true, the retained message would be echoed straight back to
        # the publisher and the two would feed each other forever.
        "passthru": False,
        "mode": "text", "delay": 0, "topic": topic, "sendOnBlur": True,
        "className": "", "topicType": "str",
        "x": x, "y": y, "wires": [[FN_PUB]],
    }


def main():
    with open(SRC) as fh:
        flows = json.load(fh)
    by = {n["id"]: n for n in flows if isinstance(n, dict) and "id" in n}

    if GRP in by:
        raise SystemExit("the Shift group is already in %s" % SRC)
    for gid in GROUP_ORDER:
        if gid != GRP and gid not in by:
            raise SystemExit("group %s is not in %s - refusing to patch" % (gid, SRC))

    flows.append({
        "id": GRP, "type": "ui_group", "name": "Shift", "tab": UI_TAB,
        "order": GROUP_ORDER[GRP], "disp": True, "width": "12",
        "collapse": False, "className": "",
    })
    for gid, order in GROUP_ORDER.items():
        if gid != GRP:
            by[gid]["order"] = order

    flows.append(text_input(IN_OP, "Operator", 1, "operator", 140, 4060))
    flows.append(text_input(IN_ST, "Station", 2, "station", 140, 4100))

    flows.append({
        "id": BANNER, "type": "ui_text", "z": FLOW, "group": GRP,
        "order": 3, "width": 12, "height": 1, "name": "shift banner",
        "label": "", "format": "{{msg.payload}}", "layout": "row-left",
        "className": "", "style": False, "font": "", "fontSize": 14,
        "color": "#717171", "x": 900, "y": 4140, "wires": [],
    })

    flows.append({
        "id": FN_PUB, "type": "function", "z": FLOW, "name": "Publish shift",
        "func": PUB_FUNC, "outputs": 1, "timeout": 0, "noerr": 0,
        "initialize": "", "finalize": "", "libs": [],
        "x": 400, "y": 4080, "wires": [[MQTT_OUT]],
    })
    flows.append({
        "id": MQTT_OUT, "type": "mqtt out", "z": FLOW, "name": "shift (retained)",
        "topic": TOPIC, "qos": "1", "retain": "true", "respTopic": "",
        "contentType": "", "userProps": "", "correl": "", "expiry": "",
        "broker": BROKER, "x": 640, "y": 4080, "wires": [],
    })

    flows.append({
        "id": MQTT_IN, "type": "mqtt in", "z": FLOW, "name": "",
        "topic": TOPIC, "qos": "1", "datatype": "json", "broker": BROKER,
        "nl": False, "rap": True, "rh": 0, "inputs": 0,
        "x": 140, "y": 4180, "wires": [[FN_APPLY]],
    })
    flows.append({
        "id": TICK, "type": "inject", "z": FLOW, "name": "every 5 min",
        "props": [{"p": "topic", "vt": "str"}],
        "repeat": "300", "crontab": "", "once": True, "onceDelay": "5",
        "topic": "tick", "payload": "", "payloadType": "str",
        "x": 150, "y": 4220, "wires": [[FN_APPLY]],
    })
    flows.append({
        "id": FN_APPLY, "type": "function", "z": FLOW, "name": "Render shift",
        "func": APPLY_FUNC, "outputs": 3, "timeout": 0, "noerr": 0,
        "initialize": "", "finalize": "", "libs": [],
        "x": 420, "y": 4200, "wires": [[IN_OP], [IN_ST], [BANNER]],
    })

    with open(DST, "w") as fh:
        json.dump(flows, fh, indent=4)

    print("nodes: %d -> %d" % (len(by), len(flows)))


if __name__ == "__main__":
    main()
