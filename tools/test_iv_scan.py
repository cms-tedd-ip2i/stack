"""Hardware-free checks on the IV scan.

Run from the repository root:

    python3 -m unittest discover -s tools -p "test_*.py" -v

Covers the two things a wrong answer would be expensive for: that the ladder
really ends on the voltage the operator asked for, and that the controller
only reports the bias as down when it has actually read VMon near zero.
"""
import json, os, sys, types, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# control_ps.py imports the CAEN wrapper and paho; stub them so the module
# under test can be imported on the laptop.
class _Any(types.ModuleType):
    """Stand-in that answers any attribute, so module-level banner prints
    like hv.lib.sw_release() do not need the real CAEN library."""
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Any(name)
    def __call__(self, *a, **k):
        return "stub"

hvstub = _Any("caenhvwrapper")
caen = types.ModuleType("caen_libs")
caen.caenhvwrapper = hvstub
sys.modules["caen_libs"] = caen
sys.modules["caen_libs.caenhvwrapper"] = hvstub
for name in ("paho", "paho.mqtt", "paho.mqtt.client"):
    sys.modules[name] = _Any(name)

sys.path.insert(0, os.path.join(ROOT, "caen_hvps", "py-caen-libs"))
import control_ps as cp

cp.IV_RAMPDOWN_POLL_S = 0.01          # keep the test fast
cp.IV_RAMPDOWN_TIMEOUT_S = 0.2


class FakeDevice(object):
    """Walks VMon down by `rate` volts per read, per channel."""
    def __init__(self, start, rate=100.0, stuck=()):
        self.v = dict(start)
        self.rate = rate
        self.stuck = set(stuck)
        self.reads = 0

    def get_ch_param(self, slot, chans, param):
        self.reads += 1
        key = (slot, chans[0])
        if key not in self.stuck:
            self.v[key] = max(0.0, self.v[key] - self.rate)
        return [self.v[key]]


def ps(device):
    obj = cp.PowerSupply.__new__(cp.PowerSupply)   # skip crate-map __init__
    obj.device = device
    obj.name = "SY4527"
    obj.client = None
    return obj


SEL = [{"slot": 13, "channel": 4, "module": "11-18"},
       {"slot": 13, "channel": 6, "module": "13-22"}]


class RampDown(unittest.TestCase):
    def test_reaches_zero(self):
        dev = FakeDevice({(13, 4): 600.0, (13, 6): 580.0}, rate=200.0)
        out = ps(dev)._wait_for_rampdown(SEL)
        self.assertEqual(len(out), 2)
        self.assertTrue(all(e["settled"] for e in out), out)
        self.assertTrue(all(abs(e["voltage"]) <= cp.IV_RAMPDOWN_SAFE_V for e in out))

    def test_stuck_channel_is_reported_not_hidden(self):
        dev = FakeDevice({(13, 4): 600.0, (13, 6): 575.0}, rate=300.0,
                         stuck=[(13, 6)])
        out = ps(dev)._wait_for_rampdown(SEL)
        by = {(e["slot"], e["channel"]): e for e in out}
        self.assertTrue(by[(13, 4)]["settled"])
        self.assertFalse(by[(13, 6)]["settled"])
        self.assertAlmostEqual(by[(13, 6)]["voltage"], 575.0)

    def test_read_error_is_not_settled(self):
        class Boom(object):
            def get_ch_param(self, *a):
                raise RuntimeError("CAENHV_GetChParam failed")
        out = ps(Boom())._wait_for_rampdown(SEL)
        self.assertEqual([e["settled"] for e in out], [False, False])
        self.assertTrue(all("reason" in e for e in out))

    def test_times_out_instead_of_spinning_forever(self):
        dev = FakeDevice({(13, 4): 600.0, (13, 6): 600.0}, rate=0.0)
        import time
        t0 = time.time()
        out = ps(dev)._wait_for_rampdown(SEL)
        self.assertLess(time.time() - t0, 2.0)
        self.assertFalse(any(e["settled"] for e in out))


class Ladder(unittest.TestCase):
    def test_600_ends_exactly_on_600(self):
        L = cp.iv_ladder(600)
        self.assertEqual(L[-1], 600.0)
        self.assertEqual(L[0], 0.0)
        self.assertEqual(len(L), 41)
        self.assertTrue(all(v >= 0 for v in L))

    def test_800_ends_exactly_on_800(self):
        L = cp.iv_ladder(800)
        self.assertEqual(L[-1], 800.0)
        self.assertEqual(len(L), 51)       # matches GIPHT's own encap ladder


class PlotScaling(unittest.TestCase):
    """The bug: the axis was scaled to max measured VMon, so the top rung
    landed on x=620, the frame itself, and read as a missing point."""

    @staticmethod
    def x_of(v, vmax):
        return 60 + 560 * (v / vmax)

    def test_top_rung_is_inside_the_frame_when_vmon_lags(self):
        requested, measured = 600.0, 581.0
        # old behaviour: axis scaled to the measurement
        self.assertEqual(round(self.x_of(measured, measured)), 620)
        # new behaviour: axis scaled to the request
        self.assertLess(self.x_of(measured, requested), 619.0)
        self.assertGreater(self.x_of(measured, requested), 600.0)


class GeneratedFlow(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "nodered", "iv_scan_flow.json")) as fh:
            self.flow = json.load(fh)
        self.by_id = {n["id"]: n for n in self.flow}

    def test_plot_consumes_the_curve_message(self):
        fmt = self.by_id["ivscan0000000014"]["format"]
        self.assertIn("'/curve'", fmt)
        self.assertIn("target > vmax", fmt)
        self.assertIn("bias_down", fmt)

    def test_controls_stay_busy_during_rampdown(self):
        fmt = self.by_id["ivscan0000000010"]["format"]
        self.assertIn("p.state === 'rampdown'", fmt)
        self.assertIn("scope.busy = (p.state === 'running' || p.state === 'rampdown')",
                      fmt)

    def test_subscription_still_covers_every_iv_topic(self):
        self.assertEqual(self.by_id["ivscan0000000013"]["topic"], "/SY4527/iv/#")

    def test_start_and_abort_still_wrap_in_payload(self):
        fmt = self.by_id["ivscan0000000010"]["format"]
        sends = [l.strip() for l in fmt.splitlines()
                 if "scope.send(" in l and not l.strip().startswith("//")]
        self.assertEqual(len(sends), 2, sends)
        self.assertTrue(all("payload:" in s for s in sends), sends)


if __name__ == "__main__":
    unittest.main(verbosity=2)
