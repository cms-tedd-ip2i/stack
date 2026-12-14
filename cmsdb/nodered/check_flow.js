#!/usr/bin/env node
/*
 * Exercise the two function nodes of the CMS DB panel outside Node-RED.
 *
 * The panel's whole logic lives in "build query" and "route reply"; a typo in
 * either is a broken tab that only shows itself after a deploy into live flows.
 * Run this before importing:
 *
 *   docker run --rm -v "$PWD/cmsdb/nodered:/w:ro" --entrypoint node \
 *       stack-nodered:latest /w/check_flow.js
 */
'use strict';

const fs = require('fs');
const path = require('path');

const flows = JSON.parse(
    fs.readFileSync(path.join(__dirname, 'cmsdb_group.json'), 'utf8'));

// The ops cmsdb/service.py answers.  A query for anything else is a bug here,
// not there.
const SERVICE_OPS = ['dee', 'gaps', 'record', 'submissions', 'submission', 'payload'];
// The dashboard reads.  Recording is the DAQ's job: a record op from this tab
// would mean the panel had started inventing measurements.
const FORBIDDEN_OPS = ['record'];

let failures = 0;
function check(name, cond, detail) {
    if (cond) {
        console.log('  ok   ' + name);
    } else {
        failures += 1;
        console.log('  FAIL ' + name + (detail ? '  <- ' + detail : ''));
    }
}

function nodeByName(name) {
    const n = flows.find(function (x) { return x.type === 'function' && x.name === name; });
    if (!n) { throw new Error('no function node named ' + name); }
    return n;
}

function compile(n) {
    // eslint-disable-next-line no-new-func
    return new Function('msg', 'flow', 'global', 'node', 'context', 'env', n.func);
}

function ctx() {
    const store = {};
    return {
        get: function (k) { return store[k]; },
        set: function (k, v) { store[k] = v; },
        _store: store
    };
}

const stubNode = {
    status: function () {},
    warn: function () {},
    error: function () {},
    log: function () {}
};

function queriesOf(ret) {
    // Output 0 of build query is an array of {payload: json} messages.
    const out = (ret && ret[0]) || [];
    return out.map(function (m) { return JSON.parse(m.payload); });
}

// ------------------------------------------------------------- build query
console.log('build query');
{
    const fn = compile(nodeByName('build query'));
    const flowCtx = ctx();
    const globalCtx = ctx();
    const run = function (msg) {
        return fn(msg, flowCtx, globalCtx, stubNode, ctx(), {get: function () {}});
    };

    let r = run({topic: 'init'});
    let ops = queriesOf(r).map(function (q) { return q.op; });
    check('init asks for the mapping and the records',
          ops.length === 2 && ops.indexOf('gaps') !== -1 && ops.indexOf('submissions') !== -1,
          JSON.stringify(ops));

    r = run({topic: 'barcode', payload: '  BARCODE00033  '});
    let qs = queriesOf(r);
    check('a scanned barcode becomes one dee query',
          qs.length === 1 && qs[0].op === 'dee' && qs[0].key === 'BARCODE00033',
          JSON.stringify(qs));
    check('the barcode is remembered', flowCtx.get('cmsdb_key') === 'BARCODE00033',
          String(flowCtx.get('cmsdb_key')));
    check('every query carries an id', qs[0].id && qs[0].id.length > 3, String(qs[0].id));

    r = run({topic: 'lookupbtn'});
    qs = queriesOf(r);
    check('the button re-asks for the remembered barcode',
          qs.length === 1 && qs[0].op === 'dee' && qs[0].key === 'BARCODE00033',
          JSON.stringify(qs));

    const empty = ctx();
    r = fn({topic: 'lookupbtn'}, empty, globalCtx, stubNode, ctx(), {get: function () {}});
    check('an empty box asks nothing and says so',
          (!r[0] || r[0].length === 0) && r[1] && /barcode/i.test(r[1].payload),
          JSON.stringify(r));

    r = run({topic: 'barcode', payload: '   '});
    check('a cleared box asks nothing', (!r[0] || r[0].length === 0), JSON.stringify(r));

    r = run({topic: 'record', payload: {id: '6b2012b98ff0edeec16db7f1'}});
    qs = queriesOf(r);
    check('one click on a record asks for the record and its CMS rows',
          qs.length === 2 &&
          qs.some(function (q) { return q.op === 'submission' && q.record_id === '6b2012b98ff0edeec16db7f1'; }) &&
          qs.some(function (q) { return q.op === 'payload' && q.record_id === '6b2012b98ff0edeec16db7f1'; }),
          JSON.stringify(qs));

    r = run({topic: 'record', payload: {}});
    check('a record click with no id asks nothing', r === null, JSON.stringify(r));

    globalCtx.set('cmsdb_dee', {serial_number: 'SERIAL00033', serials_are_real: false});
    r = run({topic: 'module', payload: {position: '7-12', serial_number: '40014_serial',
                                        kind_of_part: 'TEDD 2S Module'}});
    const sel = globalCtx.get('cmsdb_selected_module');
    check('picking a module publishes it globally, with the Dee it came from',
          sel && sel.position === '7-12' && sel.serial_number === '40014_serial' &&
          sel.dee_serial === 'SERIAL00033' && sel.serials_are_real === false,
          JSON.stringify(sel));
    check('picking a module asks the service nothing',
          (!r[0] || r[0].length === 0), JSON.stringify(r));

    r = run({topic: 'nonsense'});
    check('an unknown action does nothing', r === null, JSON.stringify(r));

    // Every op this node can emit must be one the service answers, and must not
    // be a write.
    const emitted = new Set();
    [{topic: 'init'}, {topic: 'gaps'}, {topic: 'submissions'},
     {topic: 'barcode', payload: 'X'}, {topic: 'lookupbtn'},
     {topic: 'record', payload: {id: 'abc'}},
     {topic: 'module', payload: {position: '7-12', serial_number: 's'}}
    ].forEach(function (m) {
        const res = run(m);
        queriesOf(res).forEach(function (q) { emitted.add(q.op); });
    });
    const unknown = [...emitted].filter(function (o) { return SERVICE_OPS.indexOf(o) === -1; });
    check('the panel only asks for ops the service answers', unknown.length === 0,
          JSON.stringify(unknown));
    const writes = [...emitted].filter(function (o) { return FORBIDDEN_OPS.indexOf(o) !== -1; });
    check('the panel never records', writes.length === 0, JSON.stringify(writes));
}

// ------------------------------------------------------------- route reply
console.log('route reply');
{
    const fn = compile(nodeByName('route reply'));
    const globalCtx = ctx();
    const run = function (payload) {
        return fn({payload: payload}, ctx(), globalCtx, stubNode, ctx(), {get: function () {}});
    };

    const deeReply = {
        ok: true, op: 'dee', id: 'x',
        data: {
            backend: 'mock', snapshot_taken: '2026-12-14T15:52:23',
            serials_are_real: false, module_count: 2,
            dee: {serial_number: 'SERIAL00033', barcode: 'BARCODE00033',
                  dee_type: 'tedd2_dd5_odd', integration_status: 'In progress'},
            modules: [{position: '7-6', serial_number: 'a'},
                      {position: '7-12', serial_number: 'b'}]
        }
    };

    let r = run(deeReply);
    check('a dee reply goes to the module table only',
          r[0] && r[0].payload.kind === 'dee' && !r[1] && !r[2],
          JSON.stringify(r.map(Boolean)));
    check('the module table is told the serials are not real',
          r[0].payload.real === false, JSON.stringify(r[0].payload.real));
    check('the status line names the Dee and the backend',
          /SERIAL00033/.test(r[3].payload) && /MOCK/.test(r[3].payload),
          r[3].payload);
    const pub = globalCtx.get('cmsdb_dee');
    check('the Dee is published for the DAQ tabs',
          pub && pub.serial_number === 'SERIAL00033' && pub.modules.length === 2 &&
          pub.serials_are_real === false && pub.snapshot_taken === '2026-12-14T15:52:23',
          JSON.stringify(pub && pub.serial_number));
    check('a new Dee clears the previous module selection',
          globalCtx.get('cmsdb_selected_module') === null,
          JSON.stringify(globalCtx.get('cmsdb_selected_module')));

    // A real snapshot must say so, and must not shout MOCK.
    const real = JSON.parse(JSON.stringify(deeReply));
    real.data.serials_are_real = true;
    real.data.backend = 'central';
    r = run(real);
    check('a central reply is not labelled mock',
          r[0].payload.real === true && !/MOCK/.test(r[3].payload), r[3].payload);

    r = run({ok: true, op: 'submissions', data: {rows: [{id: '1'}], count: 1}});
    check('submissions go to the record table only',
          r[1] && r[1].payload.kind === 'rows' && r[1].payload.rows.length === 1 && !r[0] && !r[2],
          JSON.stringify(r.map(Boolean)));

    r = run({ok: true, op: 'submission', data: {id: '1', run: {run_number: 7}}});
    check('one record goes to the detail panel',
          r[2] && r[2].payload.kind === 'record' && r[2].payload.record.id === '1',
          JSON.stringify(r.map(Boolean)));

    r = run({ok: true, op: 'payload', data: {rows: [], columns: [], uploadable: false,
                                             local_only: [], gaps: []}});
    check('a payload preview goes to the detail panel',
          r[2] && r[2].payload.kind === 'payload', JSON.stringify(r.map(Boolean)));

    r = run({ok: true, op: 'gaps', data: {mapped: ['HASH'], unmapped: [],
                                          ready_to_upload: false, why_not: 'undecided'}});
    check('the mapping goes to the detail panel',
          r[2] && r[2].payload.kind === 'gaps' && r[2].payload.gaps.ready_to_upload === false,
          JSON.stringify(r.map(Boolean)));

    r = run({ok: false, op: 'dee', error: 'no part with barcode NOPE'});
    check('a refusal reaches the status line and nothing else',
          !r[0] && !r[1] && !r[2] && /NOPE/.test(r[3].payload), JSON.stringify(r));

    r = run('this is not json');
    check('an unreadable reply is reported, not thrown',
          r[3] && /unreadable/.test(r[3].payload), JSON.stringify(r));

    r = run(JSON.stringify({ok: true, op: 'submissions', data: {rows: [], count: 0}}));
    check('a reply that arrives as a string is parsed',
          r[1] && r[1].payload.kind === 'rows', JSON.stringify(r.map(Boolean)));

    r = run({ok: true, op: 'something_new', data: {}});
    check('an op this panel does not know is dropped quietly', r === null, JSON.stringify(r));

    r = run(null);
    check('an empty reply does nothing', r === null, JSON.stringify(r));
}

// ------------------------------------------------------------------ wiring
console.log('wiring');
{
    const byId = {};
    flows.forEach(function (n) { byId[n.id] = n; });
    const fnQuery = nodeByName('build query');
    const fnRoute = nodeByName('route reply');
    check('build query has one output per wire bundle',
          fnQuery.outputs === fnQuery.wires.length, String(fnQuery.outputs));
    check('route reply has one output per wire bundle',
          fnRoute.outputs === fnRoute.wires.length, String(fnRoute.outputs));
    check('query output 0 goes to the mqtt out node',
          byId[fnQuery.wires[0][0]].type === 'mqtt out' &&
          byId[fnQuery.wires[0][0]].topic === 'cmsdb/query',
          fnQuery.wires[0][0]);
    const mqttIn = flows.find(function (n) { return n.type === 'mqtt in'; });
    check('the subscription is cmsdb/result', mqttIn.topic === 'cmsdb/result', mqttIn.topic);
    check('both mqtt nodes use the stack broker config',
          byId[fnQuery.wires[0][0]].broker === mqttIn.broker, mqttIn.broker);
    check('no broker config node is redefined',
          !flows.some(function (n) { return n.type === 'mqtt-broker'; }));
    const tmpl = flows.filter(function (n) { return n.type === 'ui_template'; });
    check('every table resends on refresh',
          tmpl.every(function (n) { return n.resendOnRefresh === true; }));
    check('the detail panel sends nothing',
          tmpl.find(function (n) { return n.name === 'record detail and CMS rows'; })
              .wires[0].length === 0);
}

console.log('');
if (failures) {
    console.log(failures + ' check(s) failed');
    process.exit(1);
}
console.log('all checks passed');
