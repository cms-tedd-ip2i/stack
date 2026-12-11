#!/usr/bin/env python3
"""MQTT front end for the cablingmap config generator.

Lets the Node-RED dashboard generate a sector's configs: the operator picks
double disc / dee type / side / top-bottom / sector and presses one button,
and this runs generate_configs.py and streams the result back.

Deliberately modelled on ph2_acf/ph2_acf/daq_lyon.py -- same paho API version,
same connect-retry reasoning, same structured-event payloads -- so the
dashboard side is built the way the existing Ph2_ACF tab is built.

Topics
------
in   cablingmap/commands/generate   {"double_disc":4,"dee_type":"even",
                                     "side":"plus","topbottom":"bottom",
                                     "sector":1}
in   cablingmap/commands/status     (any payload) -> republish last result
out  cablingmap/output              {"event":"start|line|end|error|files",...}
out  cablingmap/output/dcs_yaml     the generated dcs.yaml, as text

The generated files stay in the staging directory. Nothing here promotes a
file into config_files/ or ph2_acf/settings/: dcs.yaml decides which SY4527
channel powers which module, so replacing it stays a reviewed manual step.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import re
from pathlib import Path

import paho.mqtt.client as mqtt

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("cablingmap-listener")

GENERATOR = Path(__file__).resolve().parent / "generate_configs.py"

COMMAND_TOPIC = "cablingmap/commands/generate"
PUBLISH_TOPIC = "cablingmap/commands/publish"
STATUS_TOPIC = "cablingmap/commands/status"
OUTPUT_TOPIC = "cablingmap/output"
DCS_TOPIC = "cablingmap/output/dcs_yaml"

# Where daq_lyon.py looks for an XML. It resolves the name it is given as
# /opt/data/<basename> and copies it to /opt/Ph2_ACF/settings/ itself
# (daq_lyon.py:357), so THIS directory is the DAQ's source of truth - putting a
# file only in ph2_acf/settings/ is not enough to make a test able to load it.
DAQ_DIR = os.environ.get("CABLINGMAP_DAQ_DIR", "/opt/data")

# ---------------------------------------------------------------------------
# Per-FC7 detail for the Global View sector panel
#
# The panel configures every FC7 in a sector in one press, so it cannot stop
# and ask which .bin each board wants. The generator derives that from the
# cabling map and its own `firmware` config section and records it in the
# manifest; this is the transport, plus the one question the generator cannot
# answer - whether the named image is actually loadable right now.


def fc7_detail(manifest, daq_dir=None):
    """Per-FC7 facts the sector panel needs, keyed like fc7_map.

    fc7_map stays {fc7_id: filename}: the Ph2_ACF tab's XML dropdown reads its
    values directly, so its shape is load-bearing. This is the additive
    companion - same keys, a dict per FC7.

    `firmware_present` is checked against the DAQ's own directory, not
    ph2_acf/settings/, because DAQ_DIR is where daq_lyon.py resolves a
    firmware name from. An image that exists only in the repo is not
    loadable, and the panel has to be able to say so before an operator
    presses Configure. It is checked here rather than at generation time
    because it can change afterwards - someone copies a .bin across - and
    because what matters is whether it is there now.

    `firmware_present` is None when it could not be checked (no DAQ_DIR, or no
    image to look for), which the panel must treat as "unknown", not as "yes".
    """
    root = Path(daq_dir) if daq_dir else None
    detail = {}
    for entry in manifest.get("xml") or []:
        types = entry.get("types") or {}
        firmware = entry.get("firmware")
        reason = entry.get("firmware_reason") or ""
        if firmware is None and not reason:
            # A manifest generated before firmware derivation existed. Say so
            # instead of guessing, so the operator regenerates rather than
            # wondering why every board looks unservable.
            reason = ("this config was generated before firmware derivation; "
                      "regenerate it to get one")
        present = None
        if firmware and root is not None:
            present = (root / f"{firmware}.bin").is_file()
            if not present:
                reason = (f"{firmware}.bin is not in {root}; copy it there "
                          f"before configuring this FC7")
        detail[f"fc7_{entry.get('fc7')}"] = {
            "fc7": entry.get("fc7"),
            "file": entry.get("file"),
            "ip": entry.get("ip"),
            "groups": entry.get("groups"),
            # The generated XML records the physical module beside each
            # OpticalGroup. Keep this mapping with the published sector event
            # so Global View can bias only the enabled FC7s' HV channels.
            "modules": sorted(set(re.findall(
                r"<!--\s+\S+ module (\S+) \(ring",
                (root / entry["file"]).read_text() if root and
                (root / entry["file"]).is_file() else ""))),
            "types": types,
            # The single module type when there is one, so the dashboard can
            # resolve a generic calibration name ("QuickTest") to its PS or 2S
            # variant without re-deriving anything.
            "type": (sorted(types)[0] if len(types) == 1 else None),
            "firmware": firmware,
            "firmware_present": present,
            "firmware_reason": reason,
        }
    return detail

# Touched only while the broker connection is up, so the compose healthcheck
# can tell "process alive" from "actually listening".
#
# daq_lyon.py is healthchecked with `pgrep -f`, but that idiom cannot be
# reused here: this image is python:3.11-slim, which ships no procps, so
# pgrep does not exist. A heartbeat file needs no extra packages and says
# something stronger than "the process exists".
HEARTBEAT = "/tmp/cablingmap_listener.alive"
HEARTBEAT_INTERVAL = 30


class CablingMapListener:

    def __init__(self, mqtt_host, mqtt_port=1883, staging="/work/staging",
                 config=None, src=None, connect_retries=30, retry_delay=5):
        self.mqtt_host = mqtt_host
        self.mqtt_port = int(mqtt_port)
        self.staging = Path(staging)
        self.config = config
        self.src = src
        self._lock = threading.Lock()
        self._busy = False
        self._last = None

        self._connected = False

        self.mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_disconnect = self.on_disconnect
        self.mqtt_client.on_message = self.on_message
        self._connect_with_retry(connect_retries, retry_delay)
        self.mqtt_client.loop_start()

        threading.Thread(target=self._heartbeat_loop, daemon=True).start()

    def _heartbeat_loop(self):
        """Touch the heartbeat file while connected; let it go stale if not."""
        while True:
            if self._connected:
                try:
                    Path(HEARTBEAT).touch()
                except OSError as exc:
                    logger.warning("could not touch heartbeat: %s", exc)
            time.sleep(HEARTBEAT_INTERVAL)

    def on_disconnect(self, client, userdata, *args, **kwargs):
        self._connected = False
        logger.warning("Disconnected from MQTT broker; paho will retry.")

    # -- connection ------------------------------------------------------
    def _connect_with_retry(self, retries, delay):
        """Retry instead of crash-looping.

        The broker is on the services host, not in this compose project, so
        there is no `depends_on` guarantee that it is up: a reboot there, a
        mosquitto restart or a network blip would otherwise kill this
        container at startup. Same 30 x 5 s as daq_lyon.py.
        """
        for attempt in range(1, retries + 1):
            try:
                logger.info("Connecting to MQTT broker %s:%d (attempt %d/%d)...",
                            self.mqtt_host, self.mqtt_port, attempt, retries)
                self.mqtt_client.connect(self.mqtt_host, self.mqtt_port, 60)
                logger.info("Connected to MQTT broker.")
                return
            except OSError as exc:
                if attempt == retries:
                    raise
                logger.warning("MQTT connect failed (%s); retrying in %ds",
                               exc, delay)
                time.sleep(delay)

    def on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            logger.info("Connected to MQTT Broker: %s", self.mqtt_host)
            self._connected = True
            try:
                Path(HEARTBEAT).touch()
            except OSError:
                pass
            client.subscribe("cablingmap/commands/#")
        else:
            logger.error("Failed to connect to MQTT Broker. Return code: %s", rc)
            sys.exit(1)

    # -- events ----------------------------------------------------------
    def _publish_event(self, event, **fields):
        payload = {
            "event": event,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            **fields,
        }
        self.mqtt_client.publish(OUTPUT_TOPIC, json.dumps(payload),
                                 qos=0, retain=False)

    # -- dispatch --------------------------------------------------------
    def on_message(self, client, userdata, msg):
        try:
            raw = msg.payload.decode(errors="replace")
            logger.info("Received message on %s: %s", msg.topic, raw[:400])

            if msg.topic == STATUS_TOPIC:
                if self._last:
                    self.mqtt_client.publish(OUTPUT_TOPIC,
                                             json.dumps(self._last))
                else:
                    self._publish_event("idle", line="No run yet.")
                return

            if msg.topic == PUBLISH_TOPIC:
                threading.Thread(target=self._publish_to_daq,
                                 daemon=True).start()
                return

            if msg.topic != COMMAND_TOPIC:
                return

            try:
                spec = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError as exc:
                self._publish_event("error", line=f"Invalid JSON payload: {exc}")
                return
            if not isinstance(spec, dict):
                self._publish_event("error",
                                    line="Payload must be a JSON object.")
                return

            # One generation at a time. Two concurrent runs would write the
            # same staging filenames and interleave their output.
            with self._lock:
                if self._busy:
                    self._publish_event(
                        "busy", line="A generation is already running.")
                    return
                self._busy = True

            threading.Thread(target=self._run_guarded, args=(spec,),
                             daemon=True).start()

        except Exception as exc:  # never let the network thread die
            logger.exception("Error in on_message")
            self._publish_event("error", line=f"{type(exc).__name__}: {exc}")

    def _run_guarded(self, spec):
        try:
            self._generate(spec)
        except Exception as exc:
            logger.exception("generation failed")
            self._publish_event("error", line=f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._busy = False

    # -- publishing the XMLs to where the DAQ reads them ------------------
    def _publish_to_daq(self):
        """Copy the staged XMLs into the directory daq_lyon.py reads.

        Separate from generation, and deliberately a second button: generating
        is harmless, making a config loadable by the DAQ is not. Only the XMLs
        move. dcs.yaml never does - it decides which SY4527 channel powers
        which module, so it keeps its diff-reviewed manual promotion.
        """
        try:
            manifest_path = self.staging / "generated.json"
            if not manifest_path.is_file():
                self._publish_event(
                    "error", line="Nothing to publish: generate first.")
                return
            manifest = json.loads(manifest_path.read_text())
            entries = manifest.get("xml") or []
            if not entries:
                self._publish_event("error",
                                    line="Nothing to publish: no XMLs staged.")
                return

            daq = Path(DAQ_DIR)
            if not daq.is_dir():
                self._publish_event(
                    "error",
                    line=f"{daq} is not mounted; cannot publish to the DAQ.")
                return

            copied, replaced, fc7_map = [], [], {}
            for entry in entries:
                name = entry.get("file")
                src = self.staging / name
                if not src.is_file():
                    self._publish_event("error",
                                        line=f"staged file missing: {name}")
                    return
                dst = daq / name
                existed = dst.exists()
                shutil.copyfile(src, dst)
                (replaced if existed else copied).append(name)
                fc7_map[f"fc7_{entry.get('fc7')}"] = name

            spec = manifest.get("spec") or {}
            line = (f"Published {len(entries)} XML(s) to {daq}: "
                    f"{len(copied)} new, {len(replaced)} replaced. "
                    f"They are now selectable in the Ph2_ACF tab.")
            result = {
                "event": "published",
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "line": line, "fc7_map": fc7_map, "spec": spec,
                "fc7_detail": fc7_detail(manifest, daq),
                "new": copied, "replaced": replaced, "daq_dir": str(daq),
            }
            self._last = result
            self.mqtt_client.publish(OUTPUT_TOPIC, json.dumps(result))
            logger.info(line)
        except Exception as exc:
            logger.exception("publish failed")
            self._publish_event("error",
                                line=f"Publish failed: {type(exc).__name__}: {exc}")

    # -- the work --------------------------------------------------------
    @staticmethod
    def _argv_from_spec(spec, outdir, config, src):
        """Map the dashboard payload onto generate_configs.py flags.

        Accepts the operator-facing names the dashboard sends (double_disc,
        dee_type) as well as the raw upstream ones, so either works.
        """
        argv = [sys.executable, str(GENERATOR), "--outdir", str(outdir)]
        if config:
            argv += ["--config", str(config)]
        if src:
            argv += ["--src", str(src)]

        aliases = {
            "double_disc": "--double-disc", "doubledisc": "--double-disc",
            "dd": "--double-disc", "dee_type": "--dee-type",
            "deetype": "--dee-type", "dee": "--dee-type",
            "section": "--section", "layer": "--layer",
            "surfaces": "--surfaces", "side": "--side",
            "topbottom": "--topbottom", "top_bottom": "--topbottom",
            "sector": "--sector",
        }
        unknown = []
        for key, value in spec.items():
            flag = aliases.get(str(key).strip().lower())
            if flag is None:
                unknown.append(key)
                continue
            if value is None or str(value).strip() == "":
                continue
            argv += [flag, str(value)]
        return argv, unknown

    def _generate(self, spec):
        outdir = self.staging
        argv, unknown = self._argv_from_spec(spec, outdir, self.config, self.src)
        if unknown:
            self._publish_event(
                "error",
                line=f"Unknown parameter(s) in payload: {', '.join(map(str, unknown))}")
            return

        self._publish_event("start", spec=spec,
                            command=" ".join(argv[1:]),
                            line="Generating configuration files...")

        lines = []
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
            # The generator chdir()s into the read-only upstream tree, so give
            # it a cwd that definitely exists and that it does not write to.
            cwd="/tmp",
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not line:
                continue
            lines.append(line)
            self._publish_event("line", line=line)
        rc = proc.wait()

        if rc != 0:
            result = {"event": "end", "return_code": rc,
                      "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "line": f"Generation FAILED (exit {rc}).",
                      "output": lines}
            self._last = result
            self.mqtt_client.publish(OUTPUT_TOPIC, json.dumps(result))
            return

        # Hand the dashboard the manifest, so it can list what was produced
        # without reading the filesystem (it runs on the other host).
        manifest = {}
        manifest_path = outdir / "generated.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text())
            except json.JSONDecodeError:
                pass

        xml_files = [x.get("file") for x in manifest.get("xml", [])]
        dcs_file = (manifest.get("dcs") or {}).get("file")

        # fc7 -> filename, so the dashboard can offer exactly the files just
        # generated and preselect the one belonging to the chosen FC7.
        fc7_map = {f"fc7_{x.get('fc7')}": x.get("file")
                   for x in manifest.get("xml", [])}

        self._publish_event(
            "files", dcs=dcs_file, xml=xml_files, manifest=manifest,
            fc7_map=fc7_map, fc7_detail=fc7_detail(manifest, DAQ_DIR),
            staging=str(outdir),
            line=f"Generated {dcs_file} and {len(xml_files)} XML file(s) "
                 f"in {outdir}. Press 'Publish XMLs to DAQ' to make them "
                 f"loadable by Ph2_ACF.")

        # The CAEN control path reads dcs.yaml on the services host, which has
        # its own checkout, so publish the text too. The dashboard stages it
        # there; it is NOT written into config_files/ by anything here.
        if dcs_file:
            dcs_path = outdir / dcs_file
            if dcs_path.is_file():
                self.mqtt_client.publish(DCS_TOPIC, dcs_path.read_text(),
                                         qos=0, retain=False)

        result = {"event": "end", "return_code": 0,
                  "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "line": "Generation completed. Review the diff before "
                          "promoting any file.",
                  "dcs": dcs_file, "xml": xml_files, "output": lines}
        self._last = result
        self.mqtt_client.publish(OUTPUT_TOPIC, json.dumps(result))


def main():
    host = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
    port = os.environ.get("MQTT_PORT", "1883")
    staging = os.environ.get("CABLINGMAP_STAGING", "/work/staging")
    config = os.environ.get("CABLINGMAP_CONFIG") or None
    src = os.environ.get("CABLINGMAP_SRC") or None

    listener = CablingMapListener(host, port, staging=staging,
                                  config=config, src=src)
    logger.info("Listening on cablingmap/commands/# ; staging=%s", staging)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        logger.info("Shutting down.")
        listener.mqtt_client.loop_stop()


if __name__ == "__main__":
    main()
