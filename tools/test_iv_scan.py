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
    import threading
    obj = cp.PowerSupply.__new__(cp.PowerSupply)   # skip crate-map __init__
    obj.device = device
    obj.name = "SY4527"
    obj.client = None
    obj._iv_thread = None
    obj._iv_abort = threading.Event()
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


class Median(unittest.TestCase):
    """A single IMon spike must not move the reported point."""

    def test_odd_count_ignores_one_outlier(self):
        self.assertEqual(cp.median([0.35, 0.37, 9.9]), 0.37)
        self.assertEqual(cp.median([9.9, 0.37, 0.35]), 0.37)

    def test_mean_would_have_been_dragged(self):
        vals = [0.35, 0.37, 9.9]
        mean = sum(vals) / len(vals)
        self.assertGreater(mean, 3.0)                 # the old behaviour
        self.assertLess(cp.median(vals), 0.4)         # the new one

    def test_even_count_averages_the_middle_pair(self):
        self.assertAlmostEqual(cp.median([1.0, 2.0, 3.0, 4.0]), 2.5)

    def test_single_reading(self):
        self.assertEqual(cp.median([0.42]), 0.42)


class Arrival(unittest.TestCase):
    """A rung must not be measured while the channel is still ramping."""

    def setUp(self):
        cp.IV_ARRIVAL_POLL_S = 0.01
        cp.IV_ARRIVAL_TIMEOUT_S = 0.2

    def test_waits_until_vmon_arrives(self):
        class Ramping(object):
            def __init__(self):
                self.v = 0.0
            def get_ch_param(self, slot, chans, param):
                self.v = min(600.0, self.v + 150.0)
                return [self.v]
        dev = Ramping()
        self.assertEqual(ps(dev)._wait_for_setpoint(SEL[:1], 600.0), [])
        self.assertAlmostEqual(dev.v, 600.0)

    def test_reports_a_channel_that_never_arrives(self):
        class Stuck(object):
            def get_ch_param(self, slot, chans, param):
                return [120.0]
        late = ps(Stuck())._wait_for_setpoint(SEL[:1], 600.0)
        self.assertEqual(late, [(13, 4)])


class RangeMeasurementGuards(unittest.TestCase):
    """It writes a hardware setting, so the guards and the restore matter."""

    class Crate(object):
        def __init__(self, pw=0, vmon=0.0, imrange=0, i0set=500.0,
                     fail_on=None):
            self.state = {"Pw": pw, "VMon": vmon, "ImRange": imrange,
                          "I0Set": i0set}
            self.writes = []
            self.fail_on = fail_on

        def get_ch_param(self, slot, chans, name):
            return [self.state.get(name, 0.0)]

        def get_ch_param_prop(self, slot, channel, name):
            low = self.state["ImRange"] == 1
            class P(object):
                minval = 0.0
                maxval = 35.5 if low else 355.0
                exp = -6
            return P()

        def set_ch_param(self, slot, chans, name, value):
            if self.fail_on == name:
                raise RuntimeError("CAENHV_SetChParam failed")
            self.writes.append((name, value))
            self.state[name] = value

    def test_refuses_a_powered_channel(self):
        crate = self.Crate(pw=1)
        ps(crate).measure_im_range(13, 2)
        self.assertEqual(crate.writes, [])

    def test_refuses_a_biased_channel(self):
        crate = self.Crate(pw=0, vmon=250.0)
        ps(crate).measure_im_range(13, 2)
        self.assertEqual(crate.writes, [])

    def test_never_energises_unless_v0set_is_zero(self):
        crate = self.Crate(pw=0, vmon=0.0, imrange=0, i0set=500.0)
        crate.state["V0Set"] = 600.0        # refuse to switch this on
        real_set = crate.set_ch_param
        def guarded(slot, chans, name, value):
            if name == "V0Set":             # pretend the write does not stick
                crate.writes.append((name, value))
                return
            return real_set(slot, chans, name, value)
        crate.set_ch_param = guarded
        ps(crate).measure_im_range(13, 2)
        self.assertNotIn("Pw", [n for n, v in crate.writes if v == 1])

    def test_power_is_left_off(self):
        crate = self.Crate(pw=0, vmon=0.0, imrange=0, i0set=500.0)
        crate.state["V0Set"] = 0.0
        ps(crate).measure_im_range(13, 2)
        self.assertEqual(crate.state["Pw"], 0)
        pw = [v for n, v in crate.writes if n == "Pw"]
        self.assertEqual(pw[-1], 0)         # last word on Pw is "off"

    def test_measures_both_states_and_restores(self):
        crate = self.Crate(pw=0, vmon=0.0, imrange=0, i0set=500.0)
        ps(crate).measure_im_range(13, 2)
        ranges = [v for n, v in crate.writes if n == "ImRange"]
        self.assertEqual(ranges, [0, 1, 0])          # High, Low, back to High
        self.assertEqual(crate.state["ImRange"], 0)
        self.assertAlmostEqual(crate.state["I0Set"], 500.0)

    def test_restores_even_when_the_measurement_throws(self):
        crate = self.Crate(pw=0, vmon=0.0, imrange=0, i0set=500.0)
        ps(crate).get_ch_param_prop = None
        crate.get_ch_param_prop = lambda *a: (_ for _ in ()).throw(
            RuntimeError("boom"))
        ps(crate).measure_im_range(13, 2)
        self.assertEqual(crate.state["ImRange"], 0)
        self.assertAlmostEqual(crate.state["I0Set"], 500.0)


class Pedestal(unittest.TestCase):
    """The 0 V rung is the channel's DC offset and must be subtracted
    without disturbing the raw value POTATO grades."""

    def test_zero_rung_becomes_the_pedestal(self):
        import threading
        published = []

        class Crate(object):
            def __init__(self):
                self.v = 0.0
            def set_ch_param(self, slot, chans, name, value):
                if name == "V0Set":
                    self.v = value
            def get_ch_param(self, slot, chans, name):
                if name == "VMon":
                    return [self.v]
                if name == "IMon":
                    # a -0.33 uA offset plus 2 nA per volt of real leakage
                    return [-0.33 + 0.002 * self.v]
                if name == "Pw":
                    return [1]          # stays powered: no trip
                return [0.0]

        obj = ps(Crate())
        obj._iv_publish = lambda suffix, payload: published.append((suffix, payload))
        cp.IV_SETTLING_S = 0.0
        cp.IV_ARRIVAL_POLL_S = 0.0
        cp.IV_RAMPDOWN_POLL_S = 0.0
        obj._iv_worker([{"slot": 13, "channel": 4, "module": "11-18"}],
                       [0.0, 100.0, 200.0])
        curve = [p for s, p in published if s == "curve"][0]["points"]
        self.assertEqual(len(curve), 3)
        self.assertAlmostEqual(curve[0]["pedestal_na"], -330.0, places=3)
        # raw keeps the offset, as GIPHT writes it
        self.assertAlmostEqual(curve[0]["current_na"], -330.0, places=3)
        self.assertAlmostEqual(curve[2]["current_na"], 70.0, places=3)
        # corrected removes it, so the real 2 nA/V shows through
        self.assertAlmostEqual(curve[0]["current_na_corrected"], 0.0, places=3)
        self.assertAlmostEqual(curve[1]["current_na_corrected"], 200.0, places=3)
        self.assertAlmostEqual(curve[2]["current_na_corrected"], 400.0, places=3)


class Trip(unittest.TestCase):
    """A tripped channel must stop being stepped."""

    class Crate(object):
        def __init__(self, trip_above):
            self.v = 0.0
            self.trip_above = trip_above
            self.setpoints = []
        def set_ch_param(self, slot, chans, name, value):
            if name == "V0Set":
                self.v = value
                if value > 0:
                    self.setpoints.append(value)
        def get_ch_param(self, slot, chans, name):
            if name == "VMon":
                return [0.0 if self.v > self.trip_above else self.v]
            if name == "IMon":
                return [0.0 if self.v > self.trip_above else 0.001 * self.v]
            if name == "Pw":
                return [0 if self.v > self.trip_above else 1]
            if name == "Status":
                return [8]
            return [0.0]

    def test_scan_stops_stepping_after_a_trip(self):
        crate = self.Crate(trip_above=200.0)
        published = []
        obj = ps(crate)
        obj._iv_publish = lambda suffix, payload: published.append((suffix, payload))
        cp.IV_SETTLING_S = 0.0
        cp.IV_ARRIVAL_POLL_S = 0.0
        cp.IV_ARRIVAL_TIMEOUT_S = 0.05
        cp.IV_STABLE_POLL_S = 0.0
        cp.IV_STABLE_MAX_S = 0.05
        cp.IV_RAMPDOWN_POLL_S = 0.0
        obj._iv_worker([{"slot": 13, "channel": 0, "module": "7-12"}],
                       [0.0, 100.0, 200.0, 300.0, 400.0, 500.0])
        # 300 V trips it; 400 and 500 must never be written
        self.assertIn(300.0, crate.setpoints)
        self.assertNotIn(400.0, crate.setpoints)
        self.assertNotIn(500.0, crate.setpoints)
        state = [p for s, p in published if s == "state"][-1]
        self.assertEqual(len(state["tripped"]), 1)
        self.assertEqual(state["tripped"][0]["module"], "7-12")
        self.assertAlmostEqual(state["tripped"][0]["setpoint"], 300.0)

        # The rung the trip happened on is read AFTER the crate killed the
        # channel, so it comes back as 0 V / 0 uA.  Keeping it drew a line
        # from the breakdown straight back to the origin.
        curve = [p for s, p in published if s == "curve"][0]["points"]
        self.assertTrue(curve, "no points at all")
        setpoints = [pt["setpoint"] for pt in curve]
        self.assertNotIn(300.0, setpoints, "the dead rung was kept: %s" % setpoints)
        self.assertEqual(max(setpoints), 200.0)
        # and nothing in the curve is a zero-voltage reading except the
        # pedestal rung at the very start
        zeros = [pt for pt in curve[1:] if abs(pt["voltage"]) < 1e-9]
        self.assertEqual(zeros, [], "zero-voltage points after the start: %s" % zeros)


class LvCableSwap(unittest.TestCase):
    """The LV cables are swapped in pairs; the mapping must not depend on
    how many parameters the DCS config happens to define."""

    def test_pairs_are_swapped(self):
        self.assertEqual(
            [cp.lv_cabled_channel(c) for c in range(8)],
            [3, 2, 1, 0, 7, 6, 5, 4])

    def test_mapping_is_its_own_inverse(self):
        for c in range(8):
            self.assertEqual(cp.lv_cabled_channel(cp.lv_cabled_channel(c)), c)

    def test_applying_it_once_is_what_matters(self):
        # The old code applied the swap once per LV global parameter from
        # inside the write loop.  With an even count it cancelled out and
        # every module's LV went to the channel the config named, unswapped.
        def old_style(channel, n_params):
            for _ in range(n_params):
                channel = cp.lv_cabled_channel(channel)
            return channel
        self.assertEqual(old_style(0, 9), 3)     # nine globals: right by luck
        self.assertEqual(old_style(0, 8), 0)     # eight: silently unswapped
        self.assertEqual(old_style(0, 10), 0)
        # the new code does not care how many parameters there are
        self.assertEqual(cp.lv_cabled_channel(0), 3)

    def test_unknown_and_missing_channels_pass_through(self):
        self.assertIsNone(cp.lv_cabled_channel(None))
        self.assertEqual(cp.lv_cabled_channel(11), 11)

    def test_every_sector5_lv_channel_maps_into_the_same_bank(self):
        import yaml, os
        cfg = yaml.safe_load(open(os.path.join(
            ROOT, "config_files", "dcs_sector5.yaml")))
        seen = []
        for entry in cfg.get("channels", {}).values():
            lv = entry.get("lv") or {}
            chan = lv.get("chan", lv.get("channel"))
            if chan is None:
                continue
            mapped = cp.lv_cabled_channel(chan)
            seen.append((chan, mapped))
            # a swap must stay inside its bank of four
            self.assertEqual(chan // 4, mapped // 4,
                             "channel %s left its bank" % chan)
        self.assertTrue(seen, "no LV channels found in dcs_sector5.yaml")
        # and no two modules may land on the same physical LV channel
        boards = {}
        for entry in cfg.get("channels", {}).values():
            lv = entry.get("lv") or {}
            chan = lv.get("chan", lv.get("channel"))
            if chan is None:
                continue
            key = (lv.get("board"), cp.lv_cabled_channel(chan))
            self.assertNotIn(key, boards,
                             "two modules map to LV %s" % (key,))
            boards[key] = True


class ConfigChannelKey(unittest.TestCase):
    """dcs.yaml says `channel`, dcs_sector5.yaml and the cablingmap
    generator say `chan`.  Reading one spelling made the other load as an
    empty config, which looks like success."""

    def test_both_spellings(self):
        self.assertEqual(cp.config_channel({"chan": 4}), 4)
        self.assertEqual(cp.config_channel({"channel": 4}), 4)

    def test_chan_wins_if_a_file_somehow_has_both(self):
        self.assertEqual(cp.config_channel({"chan": 4, "channel": 9}), 4)

    def test_missing_and_empty(self):
        self.assertIsNone(cp.config_channel({}))
        self.assertIsNone(cp.config_channel(None))
        self.assertIsNone(cp.config_channel({"board": 13}))

    def test_channel_zero_is_not_mistaken_for_absent(self):
        self.assertEqual(cp.config_channel({"chan": 0}), 0)
        self.assertEqual(cp.config_channel({"channel": 0}), 0)

    def test_every_real_dcs_config_resolves(self):
        import glob, os, yaml
        files = sorted(glob.glob(os.path.join(ROOT, "config_files", "dcs*.yaml")))
        self.assertTrue(files, "no dcs config files found")
        for path in files:
            cfg = yaml.safe_load(open(path)) or {}
            channels = cfg.get("channels") or {}
            if not channels:
                continue
            resolved = 0
            for entry in channels.values():
                hv = cp.config_channel(entry.get("hv") or {})
                lv = cp.config_channel(entry.get("lv") or {})
                if hv is not None or lv is not None:
                    resolved += 1
            self.assertEqual(resolved, len(channels),
                             "%s: only %d of %d channels resolved"
                             % (os.path.basename(path), resolved, len(channels)))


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
