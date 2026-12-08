// Tests for the Shift group's function nodes, taken verbatim out of the
// flows file so what is tested is what Node-RED runs.
//
//   docker cp test_shift.js stack-nodered-1:/tmp/
//   docker exec stack-nodered-1 node /tmp/test_shift.js /tmp/flows.json

const fs = require('fs');

const FLOWS = process.argv[2] || '/tmp/flows.json';
const ID_PUB = 'shiftpub00000001';
const ID_APPLY = 'shiftapply000001';
const TOPIC = 'tracker_dcs/shift';

const flows = JSON.parse(fs.readFileSync(FLOWS, 'utf8'));
const byId = {};
flows.forEach((n) => { if (n && n.id) { byId[n.id] = n; } });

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

function run(src, msg, store) {
    store = store || {};
    let status = null;
    const flow = { get: (k) => store[k], set: (k, v) => { store[k] = v; } };
    const node = {
        send: () => {}, warn: () => {}, error: () => {},
        status: (s) => { status = s; }, log: () => {},
    };
    // eslint-disable-next-line no-new-func
    const fn = new Function('msg', 'flow', 'node', 'global', 'context', src);
    return { returned: fn(msg, flow, node, flow, flow), status, store };
}

const PUB = byId[ID_PUB].func;
const APPLY = byId[ID_APPLY].func;

function hoursAgo(h) {
    return new Date(Date.now() - h * 3600000).toISOString();
}

// --- publishing ----------------------------------------------------------

console.log('\n# publish');
{
    const store = {};
    const r = run(PUB, { topic: 'operator', payload: 'A. Purohit' }, store);
    eq(r.returned.topic, TOPIC, 'the operator field publishes to the shift topic');
    eq(r.returned.payload.operator, 'A. Purohit', 'the operator is in the payload');
    ok(r.returned.retain === true, 'the message is retained');
    ok(typeof r.returned.payload.since === 'string', 'a timestamp is stamped on');
    ok(!isNaN(Date.parse(r.returned.payload.since)), 'the timestamp parses');
}
{
    // The second field must not wipe the first.
    const store = {};
    run(PUB, { topic: 'operator', payload: 'A. Purohit' }, store);
    const r = run(PUB, { topic: 'station', payload: 'cold box' }, store);
    eq(r.returned.payload.operator, 'A. Purohit', 'setting the station keeps the operator');
    eq(r.returned.payload.station, 'cold box', 'the station is in the payload');
}
{
    const r = run(PUB, { topic: 'operator', payload: '  A. Purohit  ' }, {});
    eq(r.returned.payload.operator, 'A. Purohit', 'the operator is trimmed');
}
{
    const r = run(PUB, { topic: 'something else', payload: 'x' }, {});
    eq(r.returned, null, 'an unexpected topic publishes nothing');
}
{
    // Clearing the field is a legitimate act: it means nobody is on shift.
    const store = { Shift: { operator: 'A. Purohit', since: hoursAgo(1) } };
    const r = run(PUB, { topic: 'operator', payload: '' }, store);
    eq(r.returned.payload.operator, '', 'clearing the operator publishes an empty one');
}
{
    const r = run(PUB, { topic: 'operator', payload: 42 }, {});
    eq(r.returned.payload.operator, '42', 'a non-string payload does not throw');
}

// --- rendering -----------------------------------------------------------

console.log('\n# render');
{
    const r = run(APPLY, { payload: { operator: 'A. Purohit', station: 'cold box', since: hoursAgo(0.25) } }, {});
    eq(r.returned[0].payload, 'A. Purohit', 'the operator field is filled');
    eq(r.returned[1].payload, 'cold box', 'the station field is filled');
    ok(/A\. Purohit/.test(r.returned[2].payload), 'the banner names the operator');
    ok(/cold box/.test(r.returned[2].payload), 'the banner names the station');
    ok(/15 min ago/.test(r.returned[2].payload), 'a fresh shift is reported in minutes');
}
{
    const r = run(APPLY, { payload: { operator: 'A. Purohit', since: hoursAgo(3.5) } }, {});
    ok(/3\.5 h ago/.test(r.returned[2].payload), 'an older shift is reported in hours');
    ok(!/TOO OLD/.test(r.returned[2].payload), '3.5 h is not too old');
}
{
    const r = run(APPLY, { payload: { operator: 'A. Purohit', since: hoursAgo(14) } }, {});
    ok(/TOO OLD/.test(r.returned[2].payload), 'a 14 h old shift is called out');
    ok(/unattributed/.test(r.returned[2].payload),
        'and says what will actually happen to the runs');
}
{
    const r = run(APPLY, { payload: {} }, {});
    ok(/No operator set/.test(r.returned[2].payload), 'an empty shift says so');
    ok(/unattributed/.test(r.returned[2].payload), 'and warns what that means');
    eq(r.returned[0].payload, '', 'the operator field is cleared');
}
{
    const r = run(APPLY, { payload: { operator: 'A. Purohit' } }, {});
    ok(/no timestamp/.test(r.returned[2].payload),
        'a shift with no timestamp is flagged, since the recorder drops it');
}
{
    const r = run(APPLY, { payload: { operator: 'A. Purohit', since: hoursAgo(1) } }, {});
    ok(/\(not set\)/.test(r.returned[2].payload), 'a missing station is shown as not set');
}

// --- the five-minute tick ------------------------------------------------

console.log('\n# tick');
{
    const store = { Shift: { operator: 'A. Purohit', station: 'bench', since: hoursAgo(2) } };
    const r = run(APPLY, { topic: 'tick' }, store);
    eq(r.returned[0], null, 'a tick does not write the operator field');
    eq(r.returned[1], null, 'a tick does not write the station field');
    ok(/A\. Purohit/.test(r.returned[2].payload), 'a tick refreshes the banner');
    ok(/2\.0 h ago/.test(r.returned[2].payload), 'the tick re-ages the banner');
}
{
    const r = run(APPLY, { topic: 'tick' }, {});
    ok(/No operator set/.test(r.returned[2].payload),
        'a tick with nothing stored still renders');
}
{
    // A retained message must land in context so the tick can re-render it.
    const store = {};
    run(APPLY, { payload: { operator: 'A. Purohit', since: hoursAgo(1) } }, store);
    eq(store.Shift.operator, 'A. Purohit', 'the retained message is kept in context');
}

// --- the loop that must not happen ---------------------------------------

console.log('\n# wiring');
{
    ['shiftop000000001', 'shiftst000000001'].forEach((id) => {
        ok(byId[id].passthru === false,
            id + ' does not re-emit, so render -> field -> publish cannot loop');
    });
    eq(byId['shiftout00000001'].retain, 'true', 'the mqtt out node retains');
    eq(byId['shiftout00000001'].topic, TOPIC, 'the mqtt out node has the right topic');
    eq(byId['shiftin000000001'].topic, TOPIC, 'the mqtt in node has the right topic');
    eq(byId['shiftin000000001'].datatype, 'json', 'the mqtt in node parses JSON');
    eq(byId['shiftin000000001'].broker, byId['shiftout00000001'].broker,
        'in and out use the same broker');

    const apply = byId[ID_APPLY];
    eq(apply.outputs, 3, 'the render node has three outputs');
    eq(apply.wires.length, 3, 'and three wires');
    eq(apply.wires, [['shiftop000000001'], ['shiftst000000001'], ['shiftbanner00001']],
        'wired to operator, station, banner in that order');

    ['shiftop000000001', 'shiftst000000001'].forEach((id) => {
        eq(byId[id].wires[0], [ID_PUB], id + ' feeds the publisher');
    });
    eq(byId[ID_PUB].wires[0], ['shiftout00000001'], 'the publisher feeds the mqtt out');

    const tick = byId['shifttick0000001'];
    eq(tick.topic, 'tick', 'the inject sends topic "tick"');
    eq(tick.repeat, '300', 'the inject repeats every 5 min');
}
{
    // The dashboard's staleness cutoff has to agree with the recorder's, or
    // the banner says one thing and Mongo records another.
    const m = /MAX_AGE_H\s*=\s*(\d+)/.exec(APPLY);
    ok(m && m[1] === '12', 'the banner cutoff is 12 h, matching SHIFT_MAX_AGE_H');
}
{
    const tab = '48b344b7.f0736c';
    const groups = flows.filter((n) => n.type === 'ui_group' && n.tab === tab);
    const orders = groups.map((g) => g.order).sort((a, b) => a - b);
    eq(orders.length, new Set(orders).size, 'no two Global View groups share an order');
    const shift = groups.find((g) => g.id === 'shiftgroup000001');
    ok(shift && shift.order === Math.min.apply(null, orders),
        'Shift sorts to the top of the tab');
    ok(groups.length === 5, 'the tab has five groups');
}

console.log('\n' + (failures ? failures + ' of ' + checks + ' checks FAILED'
    : 'all ' + checks + ' checks passed'));
process.exit(failures ? 1 : 0);
