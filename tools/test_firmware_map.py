#!/usr/bin/env python3
"""Which firmware does each FC7 get, and is it actually there?

Two halves, deliberately split: the generator derives the image name from the
cabling map and its own config, and the cablingmap listener passes that
through and answers the one question the generator cannot - whether the named
.bin is loadable right now.

No MQTT and no hardware. The rules are read from the shipped
cablingmap/cablingmap.yaml, so this fails if those rules drift from the
reasoning they were written from.

Run from the stack checkout:  python3 tools/test_firmware_map.py
"""
import importlib.util
import sys
import types as _types
from pathlib import Path

# tools/ sits beside cablingmap/ in the stack checkout, so the modules under
# test are found relative to this file rather than from a hardcoded path.
CABLINGMAP = Path(__file__).resolve().parent.parent / "cablingmap"

# mqtt_listener imports paho at module level; stub it so this runs anywhere.
fake = _types.ModuleType("paho.mqtt.client")
fake.Client = object
fake.MQTTv311 = 4
paho = _types.ModuleType("paho")
paho.mqtt = _types.ModuleType("paho.mqtt")
paho.mqtt.client = fake
sys.modules.setdefault("paho", paho)
sys.modules.setdefault("paho.mqtt", paho.mqtt)
sys.modules.setdefault("paho.mqtt.client", fake)

import tempfile  # noqa: E402
import yaml  # noqa: E402


def _load(name):
    """Import a module by path; cablingmap/ is not a package."""
    spec = importlib.util.spec_from_file_location(
        name, CABLINGMAP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pick_firmware = _load("generate_configs").pick_firmware
fc7_detail = _load("mqtt_listener").fc7_detail

FAILED = []


def check(name, got, want):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        print(f"       got  {got!r}")
        print(f"       want {want!r}")
        FAILED.append(name)


# Read the real config, so the test fails if the shipped rules stop matching
# the reasoning they were written from.
RULES = yaml.safe_load(
    (CABLINGMAP / "cablingmap.yaml").read_text())["firmware"]

print("pick_firmware, against the shipped cablingmap.yaml rules")
check("2S 12 modules", pick_firmware(RULES, {"2S": 12}, 12)[0],
      "2s_12m_cic2_l12octa_l8quad")
check("2S 2 modules takes the same image",
      pick_firmware(RULES, {"2S": 2}, 2)[0], "2s_12m_cic2_l12octa_l8quad")
check("PS5G 8 modules", pick_firmware(RULES, {"PS5G": 8}, 8)[0],
      "ps_8m_5g_cic2_l12octa_l8quad")
check("PS5G 9 modules crosses to the 12m build",
      pick_firmware(RULES, {"PS5G": 9}, 9)[0],
      "ps_12m_5g_cic2_l12octa_l8quad")
check("PS5G 10 modules (the channels_per_fc7 cap)",
      pick_firmware(RULES, {"PS5G": 10}, 10)[0],
      "ps_12m_5g_cic2_l12octa_l8quad")
check("PS10G 8 modules", pick_firmware(RULES, {"PS10G": 8}, 8)[0],
      "ps_8m_10g_cic2_l12octa_l8quad")

# The refusals matter more than the hits: each is a wrong .bin that would
# otherwise be loaded onto real hardware.
print("\npick_firmware refusals")
name, reason = pick_firmware(RULES, {"PS10G": 9}, 9)
check("PS10G 9 modules has no image", name, None)
check("  and does not fall back to 5G", "5g" in (name or "").lower(), False)
check("  and says the rules stop at 8", "stop at 8" in reason, True)

name, reason = pick_firmware(RULES, {"2S": 6, "PS5G": 6}, 12)
check("mixed types refused", name, None)
check("  and names both", "2S, PS5G" in reason, True)

name, reason = pick_firmware(RULES, {"PS5G": 4, "PS10G": 4}, 8)
check("two PS line rates refused too", name, None)

check("empty types refused", pick_firmware(RULES, {}, 0)[0], None)
check("zero counts refused", pick_firmware(RULES, {"2S": 0}, 0)[0], None)

name, reason = pick_firmware(RULES, {"SS": 4}, 4)
check("unknown type refused", name, None)
check("  and points at the config", "add one to the generator config" in reason,
      True)

name, reason = pick_firmware({}, {"2S": 12}, 12)
check("missing firmware section refused", name, None)
check("  and says the section is missing",
      "no 'firmware' section" in reason, True)

print("\nfc7_detail, against the live sector 5 manifest shape")
MANIFEST = {"xml": [
    {"fc7": 1, "file": "sector_test_s5_fc7_1_2S.xml", "ip": "192.168.1.101",
     "groups": 12, "types": {"2S": 12},
     "firmware": "2s_12m_cic2_l12octa_l8quad", "firmware_reason": ""},
    {"fc7": 2, "file": "sector_test_s5_fc7_2_PS10G.xml", "ip": "192.168.1.104",
     "groups": 8, "types": {"PS10G": 8},
     "firmware": "ps_8m_10g_cic2_l12octa_l8quad", "firmware_reason": ""},
    {"fc7": 3, "file": "sector_test_s5_fc7_3_2S.xml", "ip": "192.168.1.105",
     "groups": 2, "types": {"2S": 2},
     "firmware": "2s_12m_cic2_l12octa_l8quad", "firmware_reason": ""},
]}

# A DAQ dir holding only the 2S image, so presence is exercised both ways
# without touching the real /opt/data.
fake_daq = Path(tempfile.mkdtemp(prefix="fake_daq_"))
(fake_daq / "2s_12m_cic2_l12octa_l8quad.bin").write_bytes(b"")

detail = fc7_detail(MANIFEST, fake_daq)
check("keys match fc7_map's", sorted(detail), ["fc7_1", "fc7_2", "fc7_3"])
check("fc7_1 firmware passed through", detail["fc7_1"]["firmware"],
      "2s_12m_cic2_l12octa_l8quad")
check("fc7_1 present", detail["fc7_1"]["firmware_present"], True)
check("fc7_1 no reason when all is well", detail["fc7_1"]["firmware_reason"],
      "")
check("fc7_1 type resolved for calibration naming", detail["fc7_1"]["type"],
      "2S")
check("fc7_1 ip passed through", detail["fc7_1"]["ip"], "192.168.1.101")
check("fc7_2 NOT present", detail["fc7_2"]["firmware_present"], False)
check("fc7_2 reason names the missing file",
      "ps_8m_10g_cic2_l12octa_l8quad.bin is not in"
      in detail["fc7_2"]["firmware_reason"], True)
check("fc7_3 type resolved", detail["fc7_3"]["type"], "2S")

print("\nfc7_detail edge cases")
check("no manifest is not a crash", fc7_detail({}, fake_daq), {})
check("no daq dir leaves presence unknown, not true",
      fc7_detail(MANIFEST)["fc7_1"]["firmware_present"], None)

OLD = {"xml": [{"fc7": 1, "file": "x.xml", "groups": 12,
                "types": {"2S": 12}}]}
old = fc7_detail(OLD, fake_daq)["fc7_1"]
check("pre-firmware manifest has no image", old["firmware"], None)
check("  presence stays unknown", old["firmware_present"], None)
check("  and it says to regenerate", "regenerate it" in old["firmware_reason"],
      True)

UNSERVABLE = {"xml": [{"fc7": 4, "file": "y.xml", "groups": 9,
                       "types": {"PS10G": 9}, "firmware": None,
                       "firmware_reason": "no PS10G firmware for 9 modules"}]}
uns = fc7_detail(UNSERVABLE, fake_daq)["fc7_4"]
check("generator's refusal survives transport", uns["firmware"], None)
check("  with its reason intact",
      uns["firmware_reason"], "no PS10G firmware for 9 modules")
check("  and presence is not claimed", uns["firmware_present"], None)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED: {', '.join(FAILED)}")
    sys.exit(1)
print("all passed")
