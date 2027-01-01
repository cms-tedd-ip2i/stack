// Tests for the Sector Test panel's function nodes, taken verbatim out of the
// generated flow file so what is tested is what Node-RED runs.
//
//   docker cp sector_panel.json test_sector_panel.js runlog_harness:/tmp/
//   docker exec runlog_harness node /tmp/test_sector_panel.js /tmp/sector_panel.json
//
// No MQTT, no hardware: every function is driven directly with stubbed
// flow context, and what it returns is inspected.

const fs = require('fs');

const NODES = JSON.parse(fs.readFileSync(
    process.argv[2] || '/tmp/sector_panel.json', 'utf8'));

const byName = {};
NODES.forEach((n) => { if (n.type === 'function') { byName[n.name] = n; } });

let checks = 0, failures = 0;
function ok(cond, what) {
    checks++;
    if (cond) { console.log('  ok    ' + what); }
    else { failures++; console.log('  FAIL  ' + what); }
}
function eq(got, want, what) {
    const g = JSON.stringify(got), w = JSON.stringify(want);
    checks++;
    if (g === w) { console.log('  ok    ' + what); }
    else {
        failures++;
        console.log('  FAIL  ' + what);
        console.log('          got  ' + g);
        console.log('          want ' + w);
    }
}

// -- the runtime a function node sees ------------------------------------
function makeCtx(initial) {
    const store = Object.assign({}, initial);
    return {
        flow: {
            get: (k) => store[k],
            set: (k, v) => { store[k] = v; }
        },
        store: store,
        node: {
            status: () => {}, warn: () => {}, error: () => {}, log: () => {}
        }
    };
}

function run(name, msg, initial) {
    const n = byName[name];
    if (!n) { throw new Error('no function node named ' + name); }
    const ctx = makeCtx(initial || {});
    const fn = new Function('msg', 'flow', 'node', 'context', 'global',
                            'RED', 'util', n.func);
    const out = fn(msg, ctx.flow, ctx.node, {}, {}, {}, {});
    return { out: out, store: ctx.store };
}

// -- the live sector 5, as the cablingmap listener really publishes it ----
// fc7_2 is the real case of a correctly derived image that is not on the DAQ.
const DETAIL = {
    fc7_1: {
        fc7: 1, file: 'sector_test_s5_fc7_1_2S.xml', ip: '192.168.1.101',
        groups: 12, types: { '2S': 12 }, type: '2S',
        firmware: '2s_12m_cic2_l12octa_l8quad',
        firmware_present: true, firmware_reason: ''
    },
    fc7_2: {
        fc7: 2, file: 'sector_test_s5_fc7_2_PS10G.xml', ip: '192.168.1.104',
        groups: 8, types: { PS10G: 8 }, type: 'PS10G',
        firmware: 'ps_8m_10g_cic2_l12octa_l8quad',
        firmware_present: false,
        firmware_reason: 'ps_8m_10g_cic2_l12octa_l8quad.bin is not in /opt/data'
    },
    fc7_3: {
        fc7: 3, file: 'sector_test_s5_fc7_3_2S.xml', ip: '192.168.1.105',
        groups: 2, types: { '2S': 2 }, type: '2S',
        firmware: '2s_12m_cic2_l12octa_l8quad',
        firmware_present: true, firmware_reason: ''
    }
};
const ARMED = { sector_detail: DETAIL, sector_spec: { sector: '5' } };

// A PS board that IS serviceable, to prove PS resolution rather than infer it.
const DETAIL_PS = {
    fc7_2: Object.assign({}, DETAIL.fc7_2, {
        firmware_present: true, firmware_reason: '',
        firmware: 'ps_8m_5g_cic2_l12octa_l8quad', type: 'PS5G'
    })
};

// dcs channels as the Load Configs path parses them into flow context.
const CFG_CHANNELS = {
    '0': { hv: { board: 12, chan: 0 }, lv: { board: 0, chan: 0 }, module: '14-59' },
    '10': { hv: { board: 12, chan: 10 }, lv: { board: 1, chan: 2 }, module: '12-51' },
    '12': { hv: { board: 13, chan: 0 }, lv: { board: 1, chan: 4 }, module: '4-25' }
};

// ========================================================================
console.log('arm sector from published event');
{
    const r = run('arm sector from published event',
                  { payload: { event: 'files', fc7_detail: DETAIL } }, {});
    ok(r.out[0] === null, 'a `files` event does NOT arm the panel');
    ok(/not published yet/.test(r.out[1].payload),
       '  and says the configs are only staged');
    ok(r.store.sector_detail === undefined, '  and stores nothing');
}
{
    const r = run('arm sector from published event',
                  { payload: { event: 'published', fc7_detail: DETAIL,
                               spec: { sector: '5' } } }, {});
    ok(!!r.store.sector_detail, 'a `published` event arms the panel');
    eq(r.out[0].payload.rows.map((x) => x.fc7), ['fc7_1', 'fc7_2', 'fc7_3'],
       '  all three FC7s are listed');
    eq(r.out[0].payload.rows.map((x) => x.ok), [true, false, true],
       '  fc7_2 is marked not ready');
    ok(/is not in \/opt\/data/.test(r.out[0].payload.rows[1].note),
       '  and carries the generator/listener reason verbatim');
    ok(/Sector 5/.test(r.out[0].payload.title), '  title names the sector');
    ok(/2 of 3/.test(r.out[1].payload), '  status says 2 of 3 ready');
    eq(r.out[0].payload.kind, 'sector', '  payload is tagged kind=sector');
}
{
    const r = run('arm sector from published event',
                  { payload: JSON.stringify({ event: 'published',
                                              fc7_detail: DETAIL }) }, {});
    ok(!!r.store.sector_detail, 'a JSON string payload is parsed too');
}
{
    const r = run('arm sector from published event',
                  { payload: { event: 'published', fc7_detail: {} } }, {});
    ok(r.out[0] === null, 'published with no fc7_detail does not arm');
    ok(/regenerate/.test(r.out[1].payload), '  and says to regenerate');
}
{
    const r = run('arm sector from published event', { payload: 'not json' }, {});
    ok(r.out === null, 'junk is ignored');
}

console.log('\nconfigure all FC7s');
{
    const r = run('fan out configure to every FC7', {}, {});
    ok(r.out[0] === null, 'refuses with no sector armed');
    ok(/Generate and publish/.test(r.out[1].payload), '  and says what to do');
}
{
    const r = run('fan out configure to every FC7', {}, ARMED);
    eq(r.out[0].map((m) => m.topic),
       ['ph2_acf/commands/configure_fpga', 'ph2_acf/commands/configure_fpga'],
       'one configure_fpga per serviceable FC7');
    eq(r.out[0].map((m) => m.payload.fc7_id), ['fc7_1', 'fc7_3'],
       '  fc7_2 is skipped, not given another image');
    eq(r.out[0][0].payload,
       { fc7_id: 'fc7_1', xml_file: 'sector_test_s5_fc7_1_2S.xml',
         firmware_name: '2s_12m_cic2_l12octa_l8quad' },
       '  payload matches the Ph2_ACF tab contract');
    ok(/SKIPPED fc7_2/.test(r.out[1].payload), '  and fc7_2 is named');
}
{
    const only_bad = { sector_detail: { fc7_2: DETAIL.fc7_2 } };
    const r = run('fan out configure to every FC7', {}, only_bad);
    ok(r.out[0] === null, 'sends nothing when no board is serviceable');
    ok(/Nothing to configure/.test(r.out[1].payload), '  and says so');
}
{
    const unknown = { sector_detail: { fc7_1: Object.assign(
        {}, DETAIL.fc7_1, { firmware_present: null }) } };
    const r = run('fan out configure to every FC7', {}, unknown);
    ok(r.out[0] === null, 'firmware_present null is treated as NOT loadable');
}

console.log('\nstart the sector');
{
    const r = run('start the sector', {}, {});
    ok(r.out[2] && /No sector armed/.test(r.out[2].payload),
       'refuses with no sector armed');
}
{
    const r = run('start the sector', {}, ARMED);
    ok(r.out[2] && /Pick a test/.test(r.out[2].payload),
       'refuses with no test chosen');
}
{
    const st = Object.assign({ sector_test: 'QuickTest' }, ARMED);
    const r = run('start the sector', {}, st);
    eq(r.out[0].map((m) => m.topic),
       ['ph2_acf/commands/run_calibration', 'ph2_acf/commands/run_calibration'],
       'QuickTest fans out one run_calibration per board');
    eq(r.out[0].map((m) => m.payload.calibration),
       ['2SquickTest', '2SquickTest'], '  2S boards get 2SquickTest');
    eq(r.out[0][0].payload,
       { fc7_id: 'fc7_1', xml_file: 'sector_test_s5_fc7_1_2S.xml',
         calibration: '2SquickTest' },
       '  payload matches the Ph2_ACF tab contract');
    ok(r.out[1] === null, '  nothing is sent to the CAEN');
}
{
    const st = { sector_test: 'QuickTest', sector_detail: DETAIL_PS };
    const r = run('start the sector', {}, st);
    eq(r.out[0].map((m) => m.payload.calibration), ['PSquickTest'],
       'a PS board gets PSquickTest');
}
{
    const st = { sector_test: 'FullTest', sector_detail: DETAIL_PS };
    const r = run('start the sector', {}, st);
    eq(r.out[0].map((m) => m.payload.calibration), ['PSfullTest'],
       'FullTest on PS gives PSfullTest');
}
{
    const st = Object.assign({ sector_test: 'FullTest' }, ARMED);
    const r = run('start the sector', {}, st);
    eq(r.out[0].map((m) => m.payload.calibration), ['2SfullTest', '2SfullTest'],
       'FullTest on 2S gives 2SfullTest');
}
{
    const st = Object.assign({ sector_test: 'Pedestal & Noise' }, ARMED);
    const r = run('start the sector', {}, st);
    eq(r.out[0].map((m) => m.payload.calibration), ['pedenoise', 'pedenoise'],
       'Pedestal & Noise is pedenoise on 2S');
    const ps = run('start the sector', {},
                   { sector_test: 'Pedestal & Noise', sector_detail: DETAIL_PS });
    eq(ps.out[0].map((m) => m.payload.calibration), ['pedenoise'],
       '  and pedenoise on PS');
}
{
    const mixed = { sector_test: 'QuickTest', sector_detail: { fc7_4: {
        fc7: 4, file: 'x.xml', groups: 12, types: { '2S': 6, PS5G: 6 },
        type: null, firmware: null, firmware_present: null,
        firmware_reason: 'mixed module types' } } };
    const r = run('start the sector', {}, mixed);
    ok(r.out[0] === null, 'a mixed-type board starts nothing');
    ok(/Nothing to run/.test(r.out[2].payload), '  and says so');
}

console.log('\nstart the sector, with IV scan first');
{
    const st = Object.assign({ sector_test: 'QuickTest', sector_iv: true },
                             ARMED);
    const r = run('start the sector', {}, st);
    ok(r.out[0] === null, 'no calibration is sent while IV is pending');
    ok(r.out[2] && /no DCS config is loaded/.test(r.out[2].payload),
       'refuses the IV scan with no loaded config');
    ok(r.out[1] === null, '  and sends nothing to the CAEN');
    ok(!r.store.sector_pending, '  and parks nothing');
}
{
    const st = Object.assign({ sector_test: 'QuickTest', sector_iv: true,
                               ConfigChannels: CFG_CHANNELS,
                               ConfigFile: '/f/dcs_sector5.yaml' }, ARMED);
    const r = run('start the sector', {}, st);
    ok(r.out[0] === null, 'the calibrations are NOT started with the scan');
    eq(r.out[1].topic, '/SY4527/cmd/ivscan', 'the IV scan goes to the CAEN');
    const iv = JSON.parse(r.out[1].payload);
    eq(iv.vmax, -350, '  an untouched dropdown means the naked-sensor limit');
    eq(iv.channels,
       [{ slot: 12, channel: 0, module: '14-59' },
        { slot: 12, channel: 10, module: '12-51' },
        { slot: 13, channel: 0, module: '4-25' }],
       '  channels come from the LOADED dcs config, as {slot,channel,module}');
    eq(r.store.sector_pending.map((j) => j.fc7_id), ['fc7_1', 'fc7_3'],
       '  the calibrations are parked');
    ok(/dcs_sector5.yaml/.test(r.out[2].payload),
       '  and the operator is told which config the channels came from');
    ok(/-350 V/.test(r.out[2].payload), '  and at what bias');
}
{
    const st = Object.assign({ sector_test: 'QuickTest', sector_iv: true,
                               sector_vmax: -800,
                               ConfigChannels: CFG_CHANNELS }, ARMED);
    const r = run('start the sector', {}, st);
    eq(JSON.parse(r.out[1].payload).vmax, -800, 'a chosen vmax is used');
}
{
    const st = Object.assign({ sector_test: 'QuickTest', sector_iv: true,
                               ConfigChannels: { '0': { lv: { board: 0, chan: 0 },
                                                        module: 'no-hv' } } },
                             ARMED);
    const r = run('start the sector', {}, st);
    ok(r.out[1] === null, 'a channel with no hv block is not scanned');
}
{
    const st = Object.assign({ sector_test: 'QuickTest', sector_iv: true,
        ConfigChannels: { '0': { hv: { board: 12, channel: 4 }, module: 'm' } } },
        ARMED);
    const r = run('start the sector', {}, st);
    eq(JSON.parse(r.out[1].payload).channels,
       [{ slot: 12, channel: 4, module: 'm' }],
       'the older `channel` spelling is accepted as well as `chan`');
}

console.log('\nrelease calibrations after a clean IV scan');
const PENDING = [{ fc7_id: 'fc7_1', xml_file: 'a.xml', calibration: '2SquickTest' },
                 { fc7_id: 'fc7_3', xml_file: 'b.xml', calibration: '2SquickTest' }];
{
    const r = run('release calibrations after a clean IV scan',
                  { payload: { state: 'running' } },
                  { sector_pending: PENDING });
    ok(r.out === null, 'nothing is released while the scan is running');
    eq(r.store.sector_pending.length, 2, '  and the jobs stay parked');
}
{
    const r = run('release calibrations after a clean IV scan',
                  { payload: { state: 'rampdown' } },
                  { sector_pending: PENDING });
    ok(r.out === null, 'nothing is released during ramp down');
}
{
    const r = run('release calibrations after a clean IV scan',
                  { payload: { state: 'done', bias_down: true } },
                  { sector_pending: PENDING });
    eq(r.out[0].map((m) => m.payload.fc7_id), ['fc7_1', 'fc7_3'],
       'a clean done with bias down releases both calibrations');
    eq(r.out[0][0].topic, 'ph2_acf/commands/run_calibration',
       '  on the run_calibration topic');
    ok(r.store.sector_pending === null, '  and the park is cleared');
    ok(/bias is down/.test(r.out[1].payload), '  and the operator is told');
}
{
    const r = run('release calibrations after a clean IV scan',
                  { payload: { state: 'done', bias_down: false } },
                  { sector_pending: PENDING });
    ok(r.out[0] === null, 'done with bias NOT down starts nothing');
    ok(/NOT confirmed down/.test(r.out[1].payload), '  and says why');
    ok(r.store.sector_pending === null, '  and does not retry later');
}
{
    for (const bad of ['aborted', 'error', 'rejected']) {
        const r = run('release calibrations after a clean IV scan',
                      { payload: { state: bad, reason: 'x' } },
                      { sector_pending: PENDING });
        ok(r.out[0] === null, "'" + bad + "' starts nothing");
        ok(/NOT started/.test(r.out[1].payload), '  and says so');
    }
}
{
    const r = run('release calibrations after a clean IV scan',
                  { payload: { state: 'done', bias_down: true } }, {});
    ok(r.out === null, 'a scan nobody parked work behind releases nothing');
}
{
    const r = run('release calibrations after a clean IV scan',
                  { payload: JSON.stringify({ state: 'done', bias_down: true }) },
                  { sector_pending: PENDING });
    ok(r.out[0].length === 2, 'a JSON string state payload is parsed');
}

console.log('\nper-FC7 progress');
{
    let store = {};
    const feed = (p) => {
        const r = run('collect per-FC7 progress', { payload: p }, store);
        store = r.store;
        return r.out;
    };
    let out = feed({ fc7_id: 'fc7_1', event: 'start', title: '2SquickTest' });
    eq(out.payload.kind, 'progress', 'progress is tagged kind=progress');
    eq(out.payload.rows, [{ fc7: 'fc7_1', state: 'running',
                            line: '2SquickTest', since: '' }],
       'a start makes the board running');
    out = feed({ fc7_id: 'fc7_3', event: 'start', title: '2SquickTest' });
    eq(out.payload.rows.length, 2, 'both boards show at once');
    out = feed({ fc7_id: 'fc7_1', event: 'line', line: 'halfway' });
    eq(out.payload.rows[0].line, 'halfway', 'a line updates that board only');
    eq(out.payload.rows[1].line, '2SquickTest', '  and leaves the other alone');
    out = feed({ fc7_id: 'fc7_1', event: 'end', return_code: 0, line: 'ok' });
    eq(out.payload.rows[0].state, 'done', 'return_code 0 is done');
    out = feed({ fc7_id: 'fc7_3', event: 'end', return_code: 1, line: 'bad' });
    eq(out.payload.rows[1].state, 'failed', 'a non-zero return_code is failed');
    out = feed({ fc7_id: 'fc7_4', event: 'error',
                 line: 'Another command is already running on fc7_4.' });
    eq(out.payload.rows[2].state, 'error', 'an error event shows as error');
    ok(/already running/.test(out.payload.rows[2].line),
       '  with the daq_lyon busy message intact');
    ok(run('collect per-FC7 progress', { payload: { event: 'line' } }, {})
        .out === null, 'an event with no fc7_id is ignored');
}

console.log('\nIV max bias');
{
    ok(run('store IV max bias', { payload: '-600' }, {}).store.sector_vmax
       === -600, '-600 is accepted');
    ok(run('store IV max bias', { payload: '-900' }, {}).store.sector_vmax
       === undefined, '-900 is refused (beyond the hardware limit)');
    ok(run('store IV max bias', { payload: '350' }, {}).store.sector_vmax
       === undefined, 'a positive value is refused');
    ok(run('store IV max bias', { payload: 'x' }, {}).store.sector_vmax
       === undefined, 'junk is refused');
}

console.log('\nchosen test / IV flag');
{
    ok(run('store chosen test', { payload: 'FullTest' }, {}).store.sector_test
       === 'FullTest', 'the chosen test is stored');
    ok(run('store IV flag', { payload: true }, {}).store.sector_iv === true,
       'the IV switch stores true');
    ok(run('store IV flag', { payload: 'true' }, {}).store.sector_iv === true,
       '  and the string "true" too');
    ok(run('store IV flag', { payload: false }, {}).store.sector_iv === false,
       '  and false stays false');
}

console.log('\n' + checks + ' checks, ' + failures + ' failed');
process.exit(failures ? 1 : 0);
