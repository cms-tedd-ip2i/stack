#!/usr/bin/env python3
"""Rework the Global View power controls.

  * split the single "Power on/off" switch into LV on/off, HV on/off and
    All on/off buttons
  * stop the config dropdown from configuring the crate the moment it is
    picked; a "Configure" button now sends /SY4527/cmd/setgrp

Reads flows.json, writes flows.new.json.
"""
import json
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else "flows.json"
DST = sys.argv[2] if len(sys.argv) > 2 else "flows.new.json"

FLOW = "54d7ac08cec67bf3"          # the tab the config/power nodes live on
UI_TAB = "48b344b7.f0736c"         # dashboard tab "Global View"
GRP_CFG = "f9a4f618ee694776"       # dashboard group "Load Configs"
GRP_PWR = "glbpwrgroup00001"       # new dashboard group "Power Control"

FN_POWER = "28268abb528acac7"      # "function 19" - builds the switch commands
YAML = "b5d217b238265ead"          # yaml parser fed by the file-in node
MQTT_SETGRP = "6cc0b6b9eeb75f1f"   # mqtt out, topic /SY4527/cmd/setgrp
SWITCH = "59b1530c4a41aea7"        # the old "Power on/off" ui_switch

TXT_PWR = "glbpwrstatus0001"
TXT_CFG = "cfgstatus0000001"
FN_STASH = "cfgstash00000001"
FN_SEND = "cfgsend000000001"
BTN_CFG = "cfgbtn0000000001"

POWER_FUNC = r"""
// Power the channels of the loaded configuration on or off.
//
// msg.payload is one of: lv_on lv_off hv_on hv_off all_on all_off
// Output 0 -> /SY4527/cmd/switch/<slot>/<channel>  ("on" / "off")
// Output 1 -> dashboard status text

var channels = flow.get('ConfigChannels') || {};
var cmd = String(msg.payload === undefined ? '' : msg.payload).toLowerCase();

// LV cables are swapped with respect to the CAEN numbering.
var LV_SWAP = { 0: 3, 3: 0, 1: 2, 2: 1, 4: 7, 7: 4, 5: 6, 6: 5 };

function lvChannel(ch) {
    return LV_SWAP.hasOwnProperty(ch) ? LV_SWAP[ch] : ch;
}

// The DCS configs spell these two different ways depending on the file.
function chanOf(cfg) {
    if (!cfg) { return null; }
    if (cfg.chan !== undefined && cfg.chan !== null) { return cfg.chan; }
    if (cfg.channel !== undefined && cfg.channel !== null) { return cfg.channel; }
    return null;
}

function boardOf(cfg) {
    if (!cfg) { return null; }
    if (cfg.board !== undefined && cfg.board !== null) { return cfg.board; }
    if (cfg.slot !== undefined && cfg.slot !== null) { return cfg.slot; }
    return null;
}

function orderedIds() {
    var ids = Object.keys(channels);
    ids.sort(function (a, b) {
        var ha = (channels[a] || {}).hv || {};
        var hb = (channels[b] || {}).hv || {};
        var ba = boardOf(ha), bb = boardOf(hb);
        if (ba !== bb) { return (ba || 0) - (bb || 0); }
        return (chanOf(ha) || 0) - (chanOf(hb) || 0);
    });
    return ids;
}

function switchKind(kind, on, delayMs) {
    var ids = orderedIds();
    var sent = 0;
    for (var i = 0; i < ids.length; i++) {
        var cfg = channels[ids[i]] || {};
        var block = (kind === 'hv') ? cfg.hv : cfg.lv;
        var board = boardOf(block);
        var ch = chanOf(block);
        if (board === null || ch === null) { continue; }
        if (kind === 'lv') { ch = lvChannel(ch); }
        sent++;
        // A fresh message per send: the old code mutated one shared object.
        (function (topic, payload) {
            setTimeout(function () {
                node.send({ topic: topic, payload: payload });
            }, delayMs);
        })('/SY4527/cmd/switch/' + board + '/' + ch, on ? 'on' : 'off');
    }
    return sent;
}

var KNOWN = ['lv_on', 'lv_off', 'hv_on', 'hv_off', 'all_on', 'all_off'];
if (KNOWN.indexOf(cmd) === -1) {
    node.warn('Unknown power command: ' + JSON.stringify(msg.payload));
    node.status({ fill: 'red', shape: 'ring', text: 'bad command' });
    return null;
}

if (Object.keys(channels).length === 0) {
    node.warn('No configuration loaded - pick a file from the dropdown first');
    node.status({ fill: 'red', shape: 'ring', text: 'no config loaded' });
    return [null, { payload: 'No configuration loaded' }];
}

// LV before HV when powering on, HV before LV when powering off.
var GAP_MS = 10000;
var n = 0;
var note = '';

if (cmd === 'lv_on') {
    n = switchKind('lv', true, 0);
    note = 'LV on';
} else if (cmd === 'lv_off') {
    n = switchKind('lv', false, 0);
    note = 'LV off';
} else if (cmd === 'hv_on') {
    n = switchKind('hv', true, 0);
    note = 'HV on';
} else if (cmd === 'hv_off') {
    n = switchKind('hv', false, 0);
    note = 'HV off';
} else if (cmd === 'all_on') {
    n = switchKind('lv', true, 0);
    n += switchKind('hv', true, GAP_MS);
    note = 'All on (LV now, HV in 10 s)';
} else if (cmd === 'all_off') {
    n = switchKind('hv', false, 0);
    n += switchKind('lv', false, GAP_MS);
    note = 'All off (HV now, LV in 10 s)';
}

node.status({ fill: 'blue', shape: 'dot', text: cmd + ' -> ' + n + ' ch' });
return [null, { payload: note + ' - ' + n + ' channel' + (n === 1 ? '' : 's') }];
""".strip()

STASH_FUNC = r"""
// The dropdown only loads and parses the file now; it no longer configures
// the crate. Keep the parsed config so the Configure button can send it.
var name = String(msg.filename || '').split('/').pop().replace(/\.ya?ml$/, '');

flow.set('ConfigPayload', msg.payload);
flow.set('ConfigFile', msg.filename || '');

node.status({ fill: 'grey', shape: 'dot', text: 'loaded ' + name });
return { payload: 'Selected: ' + name + ' - press Configure to apply' };
""".strip()

SEND_FUNC = r"""
// Output 0 -> /SY4527/cmd/setgrp, output 1 -> dashboard status text
var cfg = flow.get('ConfigPayload');

if (!cfg) {
    node.warn('No configuration selected - pick a file from the dropdown first');
    node.status({ fill: 'red', shape: 'ring', text: 'nothing selected' });
    return [null, { payload: 'No configuration selected' }];
}

var name = String(flow.get('ConfigFile') || '').split('/').pop().replace(/\.ya?ml$/, '');
var when = new Date().toLocaleTimeString();

node.status({ fill: 'green', shape: 'dot', text: 'sent ' + name });
return [{ payload: cfg }, { payload: 'Configured: ' + name + ' at ' + when }];
""".strip()


def ui_button(nid, label, order, payload, bg, fg, icon, group, x, y, target):
    return {
        "id": nid, "type": "ui_button", "z": FLOW, "name": label,
        "group": group, "order": order, "width": 6, "height": 1,
        "passthru": False, "label": label, "tooltip": "",
        "color": fg, "bgcolor": bg, "className": "", "icon": icon,
        "payload": payload, "payloadType": "str",
        "topic": "", "topicType": "str",
        "x": x, "y": y, "wires": [[target]],
    }


def ui_text(nid, group, order, x, y):
    return {
        "id": nid, "type": "ui_text", "z": FLOW, "group": group,
        "order": order, "width": 12, "height": 1, "name": "",
        "label": "", "format": "{{msg.payload}}", "layout": "row-left",
        "className": "", "style": False, "font": "", "fontSize": 14,
        "color": "#717171", "x": x, "y": y, "wires": [],
    }


def main():
    with open(SRC) as fh:
        flows = json.load(fh)
    by = {n["id"]: n for n in flows if isinstance(n, dict) and "id" in n}

    for required in (FN_POWER, YAML, MQTT_SETGRP, SWITCH, GRP_CFG, UI_TAB):
        if required not in by:
            raise SystemExit("node %s is not in %s - refusing to patch" % (required, SRC))

    # 1. the yaml parser no longer feeds the setgrp publisher directly
    yaml_node = by[YAML]
    wires = list(yaml_node["wires"][0])
    if MQTT_SETGRP not in wires:
        raise SystemExit("yaml node no longer wires to the setgrp mqtt node")
    wires[wires.index(MQTT_SETGRP)] = FN_STASH
    yaml_node["wires"][0] = wires

    # 2. the power function takes named commands and reports back
    power = by[FN_POWER]
    power["name"] = "Power LV / HV channels"
    power["func"] = POWER_FUNC
    power["outputs"] = 2
    power["wires"] = [list(power["wires"][0]), [TXT_PWR]]

    # 3. drop the old on/off switch
    flows[:] = [n for n in flows if n.get("id") != SWITCH]

    # 4. new dashboard group for the power buttons
    flows.append({
        "id": GRP_PWR, "type": "ui_group", "name": "Power Control",
        "tab": UI_TAB, "order": 6, "disp": True, "width": "12",
        "collapse": False, "className": "",
    })

    light, dark = "#90caf9", "#1565c0"
    buttons = [
        ("glbpwrlvoff00001", "LV off", 1, "lv_off", light, "#0d2b45", "power-off", 140, 3780),
        ("glbpwrlvon000001", "LV on", 2, "lv_on", dark, "#ffffff", "flash", 140, 3820),
        ("glbpwrhvoff00001", "HV off", 3, "hv_off", light, "#0d2b45", "power-off", 140, 3860),
        ("glbpwrhvon000001", "HV on", 4, "hv_on", dark, "#ffffff", "flash", 140, 3900),
        ("glbpwralloff0001", "All off", 5, "all_off", "#b0bec5", "#0d2b45", "power-off", 140, 3940),
        ("glbpwrallon00001", "All on", 6, "all_on", "#546e7a", "#ffffff", "flash", 140, 3980),
    ]
    for nid, label, order, payload, bg, fg, icon, x, y in buttons:
        flows.append(ui_button(nid, label, order, payload, bg, fg, icon, GRP_PWR, x, y, FN_POWER))

    flows.append(ui_text(TXT_PWR, GRP_PWR, 7, 760, 3860))

    # 5. the Configure button and its plumbing
    flows.append({
        "id": FN_STASH, "type": "function", "z": FLOW,
        "name": "Stash selected config", "func": STASH_FUNC,
        "outputs": 1, "timeout": 0, "noerr": 0,
        "initialize": "", "finalize": "", "libs": [],
        "x": 760, "y": 3600, "wires": [[TXT_CFG]],
    })
    flows.append({
        "id": FN_SEND, "type": "function", "z": FLOW,
        "name": "Send group config", "func": SEND_FUNC,
        "outputs": 2, "timeout": 0, "noerr": 0,
        "initialize": "", "finalize": "", "libs": [],
        "x": 930, "y": 3660, "wires": [[MQTT_SETGRP], [TXT_CFG]],
    })
    flows.append(ui_button(BTN_CFG, "Configure", 8, "configure",
                           "#4e9a06", "#ffffff", "settings", GRP_CFG,
                           720, 3660, FN_SEND))
    flows.append(ui_text(TXT_CFG, GRP_CFG, 9, 1140, 3700))

    with open(DST, "w") as fh:
        json.dump(flows, fh, indent=4)

    print("nodes: %d -> %d" % (len(by), len(flows)))


if __name__ == "__main__":
    main()
