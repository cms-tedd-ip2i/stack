#!/usr/bin/env python3
"""Render-test the Run Log tab's untested branches.

Every run in the log right now is a backfill, so the UI paths for modules,
module_detail and the log viewer have no data to draw. This publishes
synthetic replies on runlog/result - the topic the dashboard *listens* to -
so those branches render.

Nothing is written to Mongo and no command topic is touched: runlog/result
feeds a display and nothing else.
"""
import json
import os
import sys
import time

import paho.mqtt.client as mqtt

BROKER = os.environ.get("MQTT_BROKER", "lyoilcdaq02.in2p3.fr")
PORT = int(os.environ.get("MQTT_PORT", "1883"))

MODULES = ["7-10", "7-12", "9-14", "9-16", "11-18", "13-22", "15-26", "13-24"]
DETAIL = [
    {"module": m, "type": "2S", "ring": 7 + 2 * i, "fc7": 1 + i // 4,
     "channel": i % 4, "fmc": "L8" if i % 2 else "L12"}
    for i, m in enumerate(MODULES)
]

LOG_TEXT = "\n".join(
    [f"[{time.strftime('%H:%M:%S')}] Ph2_ACF pedestal+noise, synthetic sample",
     "Initialising BeBoard 0 at 192.168.1.104:50001",
     "  OpticalGroup 3 (FMC L8)  -> 2S module 7-10",
     "  OpticalGroup 4 (FMC L12) -> 2S module 7-12"]
    + [f"  chip {i:02d}: occupancy 0.0{i:02d}, noise 4.{i:02d} e-" for i in range(40)]
    + ["Done. Results written to Results/Run_9999"])

RUN = {
    "row": {"run": 9999, "day": "2026-12-08", "time": "16:04:11",
            "duration_s": 183.4, "status": "ok", "calibration": "pedenoise",
            "fc7": "fc7_2", "modules": MODULES, "n_modules": len(MODULES),
            "n_og": 4, "event_type": "VR2S", "n_files": 82, "root_mb": 55.1,
            "log_lines": len(LOG_TEXT.splitlines()), "source": "live",
            "dir": "/home/daqtedd/.../Results/Run_9999"},
    "request": {"calibration": "pedenoise", "fc7_id": "fc7_2",
                "xml_file": "sector_test_s5_fc7_2_2S.xml"},
    "sector": {"section": "TEDD_2", "layer": 1, "sector": 5},
    "hardware": {"target_ip": "192.168.1.104", "target_port": 50001,
                 "event_type": "VR2S", "n_optical_groups": 4,
                 "optical_groups": [{"id": 3, "fmc": "L8"},
                                    {"id": 4, "fmc": "L12"},
                                    {"id": 5, "fmc": "L12"},
                                    {"id": 7, "fmc": "L12"}]},
    "module_detail": DETAIL,
    "config": {
        "xml_used": {"name": "Configuration.xml", "bytes": 35702,
                     "sha256": "b330dd94ac22" + "0" * 52, "has_content": True},
        "xml_requested": {"name": "sector_test_s5_fc7_2_2S.xml", "bytes": 21044,
                          "sha256": "aa11bb22cc33" + "0" * 52,
                          "has_content": True},
        "dcs": {"name": "dcs.yaml", "bytes": 1810,
                "sha256": "dd44ee55ff66" + "0" * 52, "has_content": True},
    },
    "outputs": {"dir": "/home/daqtedd/.../Results/Run_9999", "n_files": 82,
                "root": {"name": "Results.root", "bytes": 55100000,
                         "stored": False,
                         "path": "/home/daqtedd/.../Run_9999/Results.root"}},
    "log_lines": len(LOG_TEXT.splitlines()),
    "ingested_at": "2026-12-08T16:07:02",
    "source": "live", "note": None,
}

WHICH = sys.argv[1] if len(sys.argv) > 1 else "run"
PAYLOADS = {
    "run": {"id": "uiprobe", "op": "run", "ok": True, "data": RUN},
    "log": {"id": "uiprobe", "op": "log", "ok": True,
            "data": {"run": 9999, "text": LOG_TEXT, "truncated": False,
                     "lines": len(LOG_TEXT.splitlines())}},
    "err": {"id": "uiprobe", "op": "run", "ok": False,
            "error": "LookupError: no run 12345 in the log"},
}

cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
cl.connect(BROKER, PORT, 60)
cl.loop_start()
time.sleep(1)
cl.publish("runlog/result", json.dumps(PAYLOADS[WHICH]), qos=0)
time.sleep(1)
cl.loop_stop()
print(f"published a synthetic {WHICH!r} reply")
