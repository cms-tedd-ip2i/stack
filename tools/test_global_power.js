// Tests for the Global View power / configure function nodes.
//
// The function bodies are taken verbatim out of the flows file, so what is
// tested here is exactly what Node-RED runs.
//
//   docker cp test_global_power.js stack-nodered-1:/tmp/
//   docker exec stack-nodered-1 node /tmp/test_global_power.js /tmp/flows.json

const fs = require('fs');

const FLOWS = process.argv[2] || '/tmp/flows.json';
const ID_POWER = '28268abb528acac7';
const ID_STASH = 'cfgstash00000001';
const ID_SEND = 'cfgsend000000001';

const flows = JSON.parse(fs.readFileSync(FLOWS, 'utf8'));
const byId = {};
flows.forEach((n) => { if (n && n.id) { byId[n.id] = n; } });

function body(id) {
    if (!byId[id]) { throw new Error('node ' + id + ' not in ' + FLOWS); }
    return byId[id].func;
}

// --- harness -------------------------------------------------------------

let failures = 0;
let checks = 0;

function ok(cond, what) {
    checks++;
    if (!cond) { failures++; console.log('FAIL  ' + what); }
    else { console.log('ok    ' + what); }
}

function eq(got, want, what) {
    ok(JSON.stringify(got) === JSON.stringify(want),
        what + '  (got ' + JSON.stringify(got) + ', want ' + JSON.stringify(want) + ')');
}

// Runs a function node body with stubbed flow context, node and setTimeout.
// Returns { sent, returned, warnings, status, timers }.
function run(src, msg, context) {
    const store = context || {};
    const sent = [];
    const warnings = [];
    const timers = [];
    let status = null;

    const flow = {
        get: (k) => store[k],
        set: (k, v) => { store[k] = v; },
    };
    const node = {
        send: (m) => { sent.push(m); },
        warn: (m) => { warnings.push(String(m)); },
        error: (m) => { warnings.push('ERROR ' + String(m)); },
        status: (s) => { status = s; },
        log: () => {},
    };
    const setTimeout_ = (fn, delay) => { timers.push({ fn, delay }); };

    // eslint-disable-next-line no-new-func
    const fn = new Function('msg', 'flow', 'node', 'setTimeout', 'global', 'context', src);
    const returned = fn(msg, flow, node, setTimeout_, flow, flow);

    // fire the queued timers in the order Node-RED would, grouping by delay
    timers.slice().sort((a, b) => a.delay - b.delay).forEach((t) => t.fn());

    return { sent, returned, warnings, status, timers, store };
}

const POWER = body(ID_POWER);
const STASH = body(ID_STASH);
const SEND = body(ID_SEND);

// A config spelled the dcs_sector5 way ("chan").
const CFG_CHAN = {
    ConfigChannels: {
        '7-10': { hv: { board: 13, chan: 4 }, lv: { board: 7, chan: 0 } },
        '7-12': { hv: { board: 13, chan: 0 }, lv: { board: 7, chan: 5 } },
    },
};
// A config spelled the dcs.yaml way ("channel").
const CFG_CHANNEL = {
    ConfigChannels: {
        'm1': { hv: { board: 13, channel: 2 }, lv: { board: 7, channel: 1 } },
    },
};

function topics(res) {
    return res.sent.map((m) => m.topic + ' ' + m.payload).sort();
}

// --- the LV cable swap ---------------------------------------------------

console.log('\n# LV cable swap');
const SWAP = { 0: 3, 1: 2, 2: 1, 3: 0, 4: 7, 5: 6, 6: 5, 7: 4 };
Object.keys(SWAP).forEach((ch) => {
    const cfg = { ConfigChannels: { m: { hv: { board: 13, chan: 0 }, lv: { board: 7, chan: Number(ch) } } } };
    const res = run(POWER, { payload: 'lv_on' }, cfg);
    eq(topics(res), ['/SY4527/cmd/switch/7/' + SWAP[ch] + ' on'],
        'LV channel ' + ch + ' is driven as ' + SWAP[ch]);
});

// LV channels outside the swap table are left alone.
{
    const cfg = { ConfigChannels: { m: { hv: { board: 13, chan: 0 }, lv: { board: 7, chan: 9 } } } };
    const res = run(POWER, { payload: 'lv_on' }, cfg);
    eq(topics(res), ['/SY4527/cmd/switch/7/9 on'], 'LV channel 9 is not swapped');
}

// --- LV only / HV only ---------------------------------------------------

console.log('\n# LV / HV only');
{
    const res = run(POWER, { payload: 'lv_on' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    eq(topics(res), ['/SY4527/cmd/switch/7/3 on', '/SY4527/cmd/switch/7/6 on'],
        'lv_on touches only the LV channels');
    eq(res.timers.map((t) => t.delay), [0, 0], 'lv_on sends with no delay');
}
{
    const res = run(POWER, { payload: 'lv_off' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    eq(topics(res), ['/SY4527/cmd/switch/7/3 off', '/SY4527/cmd/switch/7/6 off'],
        'lv_off turns the LV channels off');
}
{
    const res = run(POWER, { payload: 'hv_on' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    eq(topics(res), ['/SY4527/cmd/switch/13/0 on', '/SY4527/cmd/switch/13/4 on'],
        'hv_on touches only the HV channels, unswapped');
}
{
    const res = run(POWER, { payload: 'hv_off' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    eq(topics(res), ['/SY4527/cmd/switch/13/0 off', '/SY4527/cmd/switch/13/4 off'],
        'hv_off turns the HV channels off');
}

// --- both spellings of the channel key -----------------------------------

console.log('\n# config key spellings');
{
    const res = run(POWER, { payload: 'hv_on' }, JSON.parse(JSON.stringify(CFG_CHANNEL)));
    eq(topics(res), ['/SY4527/cmd/switch/13/2 on'], "hv_on reads the 'channel' spelling");
}
{
    const res = run(POWER, { payload: 'lv_on' }, JSON.parse(JSON.stringify(CFG_CHANNEL)));
    eq(topics(res), ['/SY4527/cmd/switch/7/2 on'], "lv_on reads the 'channel' spelling and swaps");
}
{
    const cfg = { ConfigChannels: { m: { hv: { slot: 13, chan: 1 } } } };
    const res = run(POWER, { payload: 'hv_on' }, cfg);
    eq(topics(res), ['/SY4527/cmd/switch/13/1 on'], "hv_on reads the 'slot' spelling");
}
{
    // a module with no LV block at all must not produce a bogus topic
    const cfg = { ConfigChannels: { m: { hv: { board: 13, chan: 1 } } } };
    const res = run(POWER, { payload: 'lv_on' }, cfg);
    eq(topics(res), [], 'a module with no LV block sends nothing');
}

// --- all on / all off ordering -------------------------------------------

console.log('\n# all on / all off');
{
    const res = run(POWER, { payload: 'all_on' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    const lv = res.timers.filter((t) => t.delay === 0).length;
    const hv = res.timers.filter((t) => t.delay === 10000).length;
    eq([lv, hv], [2, 2], 'all_on sends LV first, HV 10 s later');
    eq(topics(res).length, 4, 'all_on drives every channel');
    ok(topics(res).every((t) => t.endsWith(' on')), 'all_on only sends "on"');
}
{
    const res = run(POWER, { payload: 'all_off' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    const hv = res.timers.filter((t) => t.delay === 0).length;
    const lv = res.timers.filter((t) => t.delay === 10000).length;
    eq([hv, lv], [2, 2], 'all_off sends HV first, LV 10 s later');
    ok(topics(res).every((t) => t.endsWith(' off')), 'all_off only sends "off"');
}

// --- refusals ------------------------------------------------------------

console.log('\n# refusals');
{
    const res = run(POWER, { payload: 'lv_on' }, {});
    eq(topics(res), [], 'no config loaded sends nothing');
    ok(res.warnings.length === 1, 'no config loaded warns once');
    ok(res.status && res.status.fill === 'red', 'no config loaded shows a red status');
}
{
    const res = run(POWER, { payload: true }, JSON.parse(JSON.stringify(CFG_CHAN)));
    eq(topics(res), [], 'the old boolean payload is refused, not acted on');
    ok(res.warnings.length === 1, 'an unknown command warns');
}
{
    const res = run(POWER, { payload: 'LV_ON' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    eq(topics(res).length, 2, 'the command is case-insensitive');
}

// --- each send is its own message ----------------------------------------

console.log('\n# message isolation');
{
    const res = run(POWER, { payload: 'hv_on' }, JSON.parse(JSON.stringify(CFG_CHAN)));
    ok(res.sent.length === 2 && res.sent[0] !== res.sent[1],
        'each switch command is a separate message object');
    const uniq = new Set(res.sent.map((m) => m.topic));
    ok(uniq.size === 2, 'the two messages keep their own topics');
}

// --- the Configure button ------------------------------------------------

console.log('\n# configure');
{
    const store = {};
    const parsed = { channels: { m: { hv: { board: 13, chan: 0 } } }, global: { hv: {} } };
    const stash = run(STASH, { payload: parsed, filename: '/usr/src/node-red/files/dcs_sector5.yaml' }, store);
    eq(store.ConfigPayload, parsed, 'selecting a file stashes the parsed config');
    eq(store.ConfigFile, '/usr/src/node-red/files/dcs_sector5.yaml', 'selecting a file stashes the path');
    ok(/dcs_sector5/.test(stash.returned.payload), 'the status text names the file');
    ok(/Configure/.test(stash.returned.payload), 'the status text says to press Configure');

    const send = run(SEND, { payload: 'configure' }, store);
    ok(Array.isArray(send.returned) && send.returned.length === 2, 'Configure returns two outputs');
    eq(send.returned[0].payload, parsed, 'Configure publishes the stashed config');
    ok(send.returned[0].topic === undefined, 'Configure leaves the topic to the mqtt node');
    ok(/dcs_sector5/.test(send.returned[1].payload), 'the configured status names the file');
}
{
    const send = run(SEND, { payload: 'configure' }, {});
    eq(send.returned[0], null, 'Configure with nothing selected publishes nothing');
    ok(send.warnings.length === 1, 'Configure with nothing selected warns');
}

// --- wiring in the flows file --------------------------------------------

console.log('\n# wiring');
{
    const yaml = byId['b5d217b238265ead'];
    ok(yaml.wires[0].indexOf('6cc0b6b9eeb75f1f') === -1,
        'the dropdown no longer configures the crate directly');
    ok(yaml.wires[0].indexOf(ID_STASH) !== -1, 'the dropdown feeds the stash node');

    const sendNode = byId[ID_SEND];
    eq(sendNode.wires[0], ['6cc0b6b9eeb75f1f'], 'Configure feeds the setgrp publisher');

    ok(byId['59b1530c4a41aea7'] === undefined, 'the old Power on/off switch is gone');

    const buttons = flows.filter((n) => n.type === 'ui_button' && n.group === 'glbpwrgroup00001');
    eq(buttons.map((b) => b.payload).sort(),
        ['all_off', 'all_on', 'hv_off', 'hv_on', 'lv_off', 'lv_on'],
        'the six power buttons exist');
    ok(buttons.every((b) => b.wires[0].indexOf(ID_POWER) !== -1),
        'every power button feeds the power function');

    const cfgBtn = byId['cfgbtn0000000001'];
    ok(cfgBtn && cfgBtn.group === 'f9a4f618ee694776', 'Configure sits in the Load Configs group');
}

console.log('\n' + (failures ? failures + ' of ' + checks + ' checks FAILED' : 'all ' + checks + ' checks passed'));
process.exit(failures ? 1 : 0);
