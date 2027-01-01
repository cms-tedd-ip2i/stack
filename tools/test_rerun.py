#!/usr/bin/env python3
"""What command does run_calibration actually build?

No MQTT, no Ph2_ACF: a stub stands in for the controller and captures the
command string instead of running it. This is the check that `-r` reaches
runCalibration intact and that `-f` is untouched.
"""
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("daq", "/tmp/daq_lyon_new.py")
daq = importlib.util.module_from_spec(spec)
sys.modules["daq"] = daq
spec.loader.exec_module(daq)

CATALOGUE = daq.parse_calibration_catalogue(
    open("/tmp/runcal_help.txt", errors="replace").read())


class Stub:
    """Only what run_calibration touches."""
    ALLOWED_CALIBRATIONS = daq.Ph2ACFController.ALLOWED_CALIBRATIONS

    def __init__(self):
        self.calibration_catalogue = CATALOGUE
        self.command = None
        self.events = []

    allowed_calibrations = daq.Ph2ACFController.allowed_calibrations
    run_calibration = daq.Ph2ACFController.run_calibration

    def _publish_event(self, fc7_id, kind, line=None):
        self.events.append((kind, line))

    def _stream_command(self, fc7_id, command, label, completion_markers=None,
                        serialise_run_number=False):
        self.command = command
        self.serialised = serialise_run_number
        return 0


def check(label, expect_cmd=None, expect_error=False, **kw):
    s = Stub()
    rc = s.run_calibration("fc7_2", kw.pop("xml_file", None),
                           kw.pop("calibration"), **kw)
    ok = True
    if expect_error:
        ok = rc == -1 and s.command is None and bool(s.events)
        detail = s.events[0][1] if s.events else "(no event)"
    else:
        ok = s.command == expect_cmd
        detail = s.command
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    print(f"         {detail}")
    return ok


print("command construction")
results = [
    # the user's case: rerun run 33's configuration, noise only
    check("rerun from a run number",
          "runCalibration -r 33 -c pedenoise",
          calibration="pedenoise", run_number=33),
    check("rerun, suite name",
          "runCalibration -r 197 -c 2SfullTest",
          calibration="2SfullTest", run_number=197),
    # the existing path must be untouched
    check("from an xml file, as before",
          "runCalibration -f /opt/Ph2_ACF/settings/s5.xml -c 2SquickTest",
          xml_file="/opt/Ph2_ACF/settings/s5.xml", calibration="2SquickTest"),
    # a name the old hardcoded list refused but Ph2_ACF offers
    check("a calibration the old list did not have",
          "runCalibration -r 12 -c PedeNoise",
          calibration="PedeNoise", run_number=12),
    # and the guards
    check("unknown calibration is refused",
          expect_error=True, calibration="nonsense", run_number=5),
    check("no xml and no run number is refused",
          expect_error=True, calibration="pedenoise"),
]

# shlex.quote must survive a hostile run number reaching the shell
s = Stub()
s.run_calibration("fc7_2", None, "pedenoise", run_number="33; rm -rf /")
injected = s.command
safe = injected is None or "'33; rm -rf /'" in injected
print(f"  {'ok  ' if safe else 'FAIL'} a shell-injecting run number is quoted")
print(f"         {injected}")
results.append(safe)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
