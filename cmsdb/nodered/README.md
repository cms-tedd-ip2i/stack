# The CMS DB dashboard tab

`cmsdb_group.json` is a Node-RED flow fragment: one flow tab (**CMS DB**), one
dashboard tab (**CMS DB**, order 22, after Run Log), three dashboard groups and
the thirteen nodes that talk to the `cmsdb` service over
`cmsdb/query` → `cmsdb/result`.

It is **not deployed**. Importing it into the live flows is a manual step,
described below, because the dashboard on `lyoilcdaq02` is edited by hand and an
automated deploy would overwrite work that is not in git.

## What the tab does

| Group | Contents |
| --- | --- |
| Dee | barcode box, **Look up**, **Mapping**, **Reload records**, status line |
| Modules integrated on this Dee | one row per module, in ring order |
| Stored test results | the records table, and the detail panel below it |

Scanning or typing a Dee barcode (`BARCODE00033`, or the serial) asks the
service for the modules integrated on that Dee and lists them by position. That
is the serial-number path: Ph2_ACF never records a module serial, so the only
way the stack can name a module is to read the assembly record and join on
**position**, which both sides hold.

A looked-up Dee is published to `global.cmsdb_dee` (and a clicked module to
`global.cmsdb_selected_module`) so the DAQ tabs can resolve a position to a
serial without asking again. Global, not flow: flow context does not cross a tab
boundary. Both carry `serials_are_real` with them — while the mock snapshot is
the backend, the serials are generated and must not be quoted as module
identities.

## What it deliberately does not do

**There is no upload button.** Two things are missing and neither is ours to
decide: the mapping from DCS measurements to construction-database columns, and
a non-interactive CERN SSO credential. The **Mapping** button shows exactly
which CMS columns a record fills, which it cannot, and why. Adding an upload
button before those are settled would point the stack at
`https://cmsdca.cern.ch/trk_loader/trker/cmsr`, which is **production**.

**It does not record.** The panel only reads; `check_flow.js` asserts that it
can never emit the service's `record` op. Measurements come from a run, keyed by
position, and a dashboard that let an operator type them would be inventing
data.

## Check it before importing

The panel's logic is all in the two function nodes. There is no Node-RED here to
run them in, so the harness runs them in the stack's own image. From the stack
root on `lyocmsmu03`:

```
docker run --rm -v "$PWD/cmsdb/nodered:/w:ro" --entrypoint node \
    stack-nodered:latest /w/check_flow.js
```

It exercises both function nodes against fixture replies and checks the wiring:
that the panel only asks for ops `cmsdb/service.py` answers, that it never
records, that a mock backend is labelled as one, that a refusal reaches the
status line, and that an unreadable reply is reported rather than thrown.

## Importing

1. **Back up the live flows first**, on the Node-RED host (`lyoilcdaq02`). They
   are the only copy of hand edits:
   ```
   curl -s -H "Node-RED-API-Version: v2" localhost:1880/flows > ~/flows-$(date +%Y%m%d-%H%M).json
   ```
2. In the Node-RED editor: menu → Import → clipboard, paste
   `cmsdb_group.json`, and import **to a new flow**.
3. The two MQTT nodes reference the broker config node already in the flows
   (`f5b1ac36.5f63b`, `mosquitto:1883`). The fragment deliberately does not
   define a broker: a second config node pointed at the same mosquitto would
   give the dashboard its own client id and double every subscription. If the
   import shows the broker as unknown, set both MQTT nodes to the existing
   **MQTT** broker rather than creating one.
4. Deploy with **Modified Flows**, not Full. A full deploy restarts every node
   in the dashboard, including the HV and LV tabs.
5. The dashboard tab is `order: 22`. Nothing else uses 22 today; if the sidebar
   order has changed since, fix it in the dashboard sidebar rather than here.

After a deploy the editor is the source of truth. To keep this file current,
export the **CMS DB** flow tab from the editor and overwrite
`cmsdb_group.json`; do not hand-edit the JSON.

## Requires

The `cmsdb` service running and reachable on the same broker:

```
docker compose --profile cmsdb up -d
docker exec cmsdb-cmsdb-1 python -m cmsdb.probe gaps
```

If the probe answers, the tab will. If the service is down the panel shows its
status line and empty tables — it does not fail loudly, because a dashboard that
blocks on one absent service is worse than one that says nothing yet.
