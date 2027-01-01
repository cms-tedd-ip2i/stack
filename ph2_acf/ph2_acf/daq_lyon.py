#!/usr/bin/env python3

import argparse
import sys
import time
import subprocess
import json
import shutil
import traceback
import threading
import re
import shlex
import os
import signal
import faulthandler
from os.path import exists, join, basename
import paho.mqtt.client as mqtt
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Dump every thread's Python stack into the container log on demand:
#
#     docker exec ph2acf-ph2_acf-1 kill -USR1 1
#
# Job threads have been seen to pile up with no hardware process left to
# supervise, and /proc only reports the kernel wait channel ("futex"), which
# cannot distinguish a join from a lock acquisition from an MQTT publish.
# This registration is inert until the signal arrives.
faulthandler.register(signal.SIGUSR1, all_threads=True, chain=False)

# Colour sequences are kept in the text sent to Node-RED, so they have to be
# stripped before output lines are compared against the markers below.
ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")

# Last line Ph2_ACF prints when a calibration has shut down cleanly:
#   07.12.2026 18:45:22: |139674566692096|I| Halted
# It is printed after "Run <n> stopped", the DQM ROOT file is closed and the
# interfaces are destroyed - i.e. all output has been written - but the process
# does not then exit. See _stream_command for what that costs if ignored.
#
# "monitoronly" is deliberately NOT special-cased: it is a continuous monitoring
# mode that is meant to keep running, and it only prints this on shutdown too.
CALIBRATION_DONE_MARKERS = ("Halted",)

# --------------------------------------------------------------------------
# Which calibrations exist is Ph2_ACF's business, not ours. `runCalibration
# --help` prints its own catalogue, so we read it at startup instead of
# keeping a list here that silently goes stale: when a test is added
# upstream, it appears in the dashboard with no edit on this side.
#
# Inside the -c block the catalogue is laid out purely by tab depth:
#   1 tab   a category ("2S Module Calibrations"), and the ---- rules
#   2 tabs  a suite ("2SfullTest")
#   3 tabs  a calibration ("PedeNoise: Measure noise and Pedestal/pulse peak")
# Both a suite name and a single calibration name are valid values for -c.
#
# Running --help starts nothing: it prints usage and exits before any
# hardware is touched.
# --------------------------------------------------------------------------
# Ph2_ACF allocates run numbers here, with an unlocked read-then-append.
# See _open_run_number_gate for what that costs when a whole sector starts
# at once, and what is done about it.
RUN_NUMBERS_FILE = os.environ.get(
    "RUN_NUMBERS_FILE", "/opt/Ph2_ACF/RunNumbers.dat")

# POTATO grades one module at a time, so the builder that splits a run into
# per-module files lives beside the shared files rather than in the image.
POTATO_BUILDER = os.environ.get(
    "POTATO_BUILDER", "/opt/data/potato/potato_builder.py")
RUN_NUMBER_GATE_TIMEOUT = float(os.environ.get("RUN_NUMBER_GATE_TIMEOUT", "180"))

CATALOGUE_CMD = "runCalibration --help"
CATALOGUE_RULE_RE = re.compile(r"^-{10,}$")
CATALOGUE_CALIB_RE = re.compile(r"^(?P<name>\S+?):\s*(?P<desc>.*)$")
CATALOGUE_LOGPREFIX_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4} [\d:]+: \|\d+\|\w\| ")


def _tab_depth(line):
    n = 0
    while n < len(line) and line[n] == "\t":
        n += 1
    return n


def parse_calibration_catalogue(text):
    """{"categories": {cat: {suite: [{name, desc}]}}, "all": [...]}."""
    categories = {}
    category = suite = None
    started = False

    for raw in text.splitlines():
        line = CATALOGUE_LOGPREFIX_RE.sub("", ANSI_SGR_RE.sub("", raw)).rstrip()
        if not started:
            if line.startswith("-c <value>") or "--calibration" in line:
                started = True
            continue

        body = line.strip()
        if body and _tab_depth(line) == 0 and line.startswith("-"):
            break                      # back at column 0: another option
        if not body or CATALOGUE_RULE_RE.match(body):
            continue

        depth = _tab_depth(line)
        if depth <= 1:
            if body.endswith(":"):     # the option's own description line
                continue
            category = body
            categories.setdefault(category, {})
            suite = None
        elif depth == 2 and category is not None:
            suite = body
            categories[category].setdefault(suite, [])
        elif depth >= 3 and category is not None and suite is not None:
            m = CATALOGUE_CALIB_RE.match(body)
            name, desc = (m.group("name"), m.group("desc")) if m else (body, "")
            categories[category][suite].append(
                {"name": name, "desc": desc.strip()})

    names = set()
    for groups in categories.values():
        for suite_name, members in groups.items():
            names.add(suite_name)
            names.update(c["name"] for c in members)

    return {"categories": categories, "all": sorted(names)}


class Ph2ACFController:
    # Kept only as the floor if the catalogue cannot be read - see
    # _discover_calibrations. The live list comes from Ph2_ACF itself.
    ALLOWED_CALIBRATIONS = {
        "LPGBTID",
        "MinimalTest",
        "PSquickTest",
        "PSfullTestPart1",
        "PSfullTestPart2",
        "PSfullTest",
        "monitoronly",
        "2SquickTest",
        "2SfullTest",
    }

    def __init__(self, args, mqtt_host, mqtt_port=1883,
                 connect_retries=30, retry_delay=5):
        self.args = args
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port
        self.calibration_catalogue = self._discover_calibrations()
        self.mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_message = self.on_message
        self._connect_with_retry(connect_retries, retry_delay)
        self.mqtt_client.loop_start()
        self._jobs = {}
        self._job_names = {}
        self._processes = {}
        self._stop_requested = {}
        self._jobs_lock = threading.Lock()
        # Held from launching a calibration until it has taken its run
        # number, so a sector started in one go cannot hand two FC7s the
        # same one. Not held for the run itself.
        self._run_number_gate = threading.Lock()

    def _discover_calibrations(self):
        """Read the catalogue out of runCalibration --help, once, at startup.

        Falls back to ALLOWED_CALIBRATIONS if that cannot be done, so a
        change in the help layout degrades to the old behaviour instead of
        leaving the DAQ unable to run anything.
        """
        try:
            result = subprocess.run(
                ["bash", "-lc",
                 self._with_ph2_environment(f"{CATALOGUE_CMD} 2>&1")],
                capture_output=True, text=True, timeout=120,
            )
            catalogue = parse_calibration_catalogue(result.stdout
                                                    + result.stderr)
            if catalogue["all"]:
                logger.info(
                    "Calibration catalogue: %d values in %d categories",
                    len(catalogue["all"]), len(catalogue["categories"]),
                )
                return catalogue
            logger.warning(
                "runCalibration --help produced no catalogue; "
                "falling back to the built-in list")
        except Exception as exc:
            logger.warning("Could not read the calibration catalogue (%s); "
                           "falling back to the built-in list", exc)
        return {"categories": {"Built-in": {"": [
                    {"name": n, "desc": ""}
                    for n in sorted(self.ALLOWED_CALIBRATIONS)]}},
                "all": sorted(self.ALLOWED_CALIBRATIONS)}

    def allowed_calibrations(self):
        return set(self.calibration_catalogue.get("all")
                   or self.ALLOWED_CALIBRATIONS)

    def _connect_with_retry(self, retries, delay):
        """Connect to the broker, retrying before giving up.

        When the broker ran in the same compose project, `depends_on:
        condition: service_healthy` guaranteed it was already up. With the
        broker on another host that guarantee is gone: a reboot of the services
        host, a restart of mosquitto or a brief network blip would otherwise
        kill this container on startup. Retrying makes the DAQ wait instead of
        crash-looping, and 30 x 5 s sits inside the 180 s healthcheck
        start_period so a slow broker does not also mark the service unhealthy.
        """
        for attempt in range(1, retries + 1):
            try:
                logger.info(
                    "Connecting to MQTT broker %s:%d (attempt %d/%d)...",
                    self.mqtt_host, self.mqtt_port, attempt, retries,
                )
                self.mqtt_client.connect(self.mqtt_host, self.mqtt_port, 60)
                logger.info("Connected to MQTT broker.")
                return
            except OSError as exc:
                # socket.gaierror and ConnectionRefusedError are both OSError.
                if attempt == retries:
                    raise
                logger.warning("MQTT connect failed (%s); retrying in %ds", exc, delay)
                time.sleep(delay)

    def _publish_event(self, fc7_id, event, **fields):
        """Publish a structured event for the Node-RED live terminal."""
        payload = {
            "event": event,
            "fc7_id": fc7_id,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            **fields,
        }
        self.mqtt_client.publish(
            f"ph2_acf/output/{fc7_id}",
            json.dumps(payload),
            qos=0,
            retain=False,
        )

    def _start_job(self, fc7_id, name, target, *args):
        """Run a long command outside the MQTT network thread."""
        if not fc7_id:
            self.mqtt_client.publish("ph2_acf/output", "FC7 id not provided.")
            return

        with self._jobs_lock:
            job = self._jobs.get(fc7_id)
            if job and job.is_alive():
                self._publish_event(
                    fc7_id,
                    "error",
                    line=f"Another command is already running on {fc7_id}.",
                )
                return

            thread = threading.Thread(
                target=target,
                args=args,
                name=f"{name}-{fc7_id}",
                daemon=True,
            )
            self._jobs[fc7_id] = thread
            self._job_names[fc7_id] = name
            self._stop_requested[fc7_id] = threading.Event()
            thread.start()

    def stop_job(self, fc7_id, monitoronly=False):
        """Stop a calibration; acknowledge only after its process has exited."""
        with self._jobs_lock:
            job = self._jobs.get(fc7_id)
            name = self._job_names.get(fc7_id)
            if not job or not job.is_alive():
                self._publish_event(fc7_id, "stopped",
                                    calibration="monitoronly" if monitoronly else name,
                                    line="No active calibration running.")
                return
            if not name or not name.startswith("calibration:") or (
                    monitoronly and name != "calibration:monitoronly"):
                self._publish_event(fc7_id, "error", line=(
                    "Cannot stop calibration: %s is running." % name))
                return
            self._stop_requested[fc7_id].set()
        threading.Thread(target=self._finish_stop, args=(fc7_id, job, name),
                         daemon=True).start()

    def _finish_stop(self, fc7_id, job, name):
        deadline = time.time() + 10
        while job.is_alive() and time.time() < deadline:
            with self._jobs_lock:
                process = self._processes.get(fc7_id)
            if process:
                self._terminate_process(process, grace=5)
                break
            time.sleep(0.1)
        job.join(timeout=20)
        if job.is_alive():
            # The thread has outlived its process. Holding the registration
            # buys nothing -- there is no hardware process left to supervise --
            # while keeping it refuses every later command on this FC7, because
            # nothing else in this file ever removes an entry from self._jobs.
            # Release the board and say so, rather than wedging the sector
            # until the container is restarted.
            with self._jobs_lock:
                if self._jobs.get(fc7_id) is job:
                    self._jobs.pop(fc7_id, None)
                    self._job_names.pop(fc7_id, None)
                orphan = self._processes.pop(fc7_id, None)
            if orphan is not None:
                self._terminate_process(orphan, grace=1)
                try:
                    # Closing the pipe is what unblocks a reader parked in
                    # readline; the thread is a daemon and unwinds on its own.
                    if orphan.stdout is not None:
                        orphan.stdout.close()
                except OSError:
                    pass
            self._publish_event(
                fc7_id, "stopped", calibration=name.split(":", 1)[1],
                line=("%s did not exit cleanly; its process was killed and the "
                      "FC7 released." % name))
        else:
            self._publish_event(fc7_id, "stopped", calibration=name.split(":", 1)[1],
                                line="Calibration stopped; FC7 released.")

    @staticmethod
    def _with_ph2_environment(command):
        """Run a Ph2_ACF executable with the runtime environment from setup.sh."""
        setup = "/opt/Ph2_ACF/setup.sh"
        return f"source {shlex.quote(setup)} >/dev/null 2>&1 && {command}"

    @staticmethod
    def _is_completion_line(line, markers):
        """True when this output line means the command has finished its work."""
        # Markers are compared against the text only: the line still carries the
        # ANSI SGR sequences that the Node-RED terminal renders as colour.
        text = ANSI_SGR_RE.sub("", line).strip()
        return any(text.endswith(marker) for marker in markers)

    @staticmethod
    def _terminate_process(process, grace=5):
        """Stop a finished-but-unexiting command, and everything it spawned.

        The whole process GROUP is signalled, not just `process`. The command
        runs as `bash -c "source setup.sh && runCalibration ..."`, so bash is
        the direct child and runCalibration is its child; killing bash alone
        would orphan runCalibration, which keeps the FC7 held and leaves the
        next run failing for a reason that is no longer visible anywhere.
        """
        # start_new_session=True makes the Popen PID the process-group ID.
        # Bash may exit before runCalibration; the child can remain in this
        # group as an orphan, so do not return just because Popen has exited.
        pgid = process.pid
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.time() + grace
        while time.time() < deadline:
            process.poll()  # reap the group leader if it exited
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                logger.warning("cannot inspect process group %s after SIGTERM", pgid)
                return
            time.sleep(0.1)
        logger.warning("process group %s remains after SIGTERM; sending SIGKILL", pgid)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            logger.exception("could not kill process group %s", pgid)

    def _run_number_lines(self):
        try:
            with open(RUN_NUMBERS_FILE) as fh:
                return sum(1 for line in fh if line.strip())
        except OSError:
            return None

    def _open_run_number_gate(self, before):
        """Release the gate once this calibration has taken its run number.

        Ph2_ACF allocates with an unlocked read-then-append
        (Utils/Utilities.cc, returnAndIncreaseRunNumber), so two calibrations
        started together both read N, both claim N+1, and both write into
        Results/Run_N+1 - the second silently overwriting the first's
        Configuration.xml and Results.root. Modelled with four threads, that
        collides in most attempts, which is exactly the "start the whole
        sector at once" case.

        So the gate is held from launching a calibration until RunNumbers.dat
        has grown by a line, and then released: allocation is serialised, and
        the calibrations themselves still run in parallel. It is released on
        a timeout as well - a sector that will not start is worse than a
        small chance of the race it is guarding against, and the timeout is
        logged loudly.

        This only covers calibrations started through here. A runCalibration
        launched by hand at the same moment still races.
        """
        deadline = time.time() + RUN_NUMBER_GATE_TIMEOUT
        while time.time() < deadline:
            now = self._run_number_lines()
            if before is None or (now is not None and now > before):
                return
            time.sleep(0.1)
        logger.warning(
            "Run number not allocated within %ss; releasing the gate anyway. "
            "If another calibration is starting now they may collide.",
            RUN_NUMBER_GATE_TIMEOUT)

    def _stream_command(self, fc7_id, command, title, completion_markers=(),
                        serialise_run_number=False):
        """Stream merged stdout/stderr one line at a time over MQTT.

        `completion_markers` are output lines that mean the command has done its
        work even though the process is still alive. Ph2_ACF's runCalibration
        does exactly that: it prints its shutdown banner ending in "Halted" and
        then never exits, so stdout stays open, the readline loop below never
        reaches EOF, and the job thread never finishes. The FC7 then stays
        registered in self._jobs for ever and every later command is refused
        with "Another command is already running on <fc7>", which is only
        recoverable by restarting the container. On seeing a marker we stop
        reading and shut the process group down ourselves.
        """
        wrapped_command = self._with_ph2_environment(command)
        self._publish_event(fc7_id, "start", title=title, command=command)
        logger.info("Running command: %s", wrapped_command)

        # Only the launch is serialised, never the run itself.
        gate = self._run_number_gate if serialise_run_number else None
        if gate is not None:
            gate.acquire()
        gate_open = False
        lines_before = self._run_number_lines() if gate is not None else None

        try:
            process = subprocess.Popen(
                wrapped_command,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                executable="/bin/bash",
                # Own session/process group, so _terminate_process can signal
                # the command and its children together.
                start_new_session=True,
            )
            with self._jobs_lock:
                self._processes[fc7_id] = process
                stopping = self._stop_requested.get(fc7_id)
            if stopping and stopping.is_set():
                self._terminate_process(process, grace=5)

            if gate is not None:
                self._open_run_number_gate(lines_before)
                gate.release()
                gate_open = True

            assert process.stdout is not None
            finished_early = False
            for line in iter(process.stdout.readline, ""):
                # Preserve ANSI SGR colour sequences. JSON/MQTT transports ESC safely,
                # and the Node-RED terminal converts those sequences to HTML spans.
                output_line = line.rstrip("\n").rstrip("\r")
                self._publish_event(fc7_id, "line", line=output_line)
                if completion_markers and self._is_completion_line(output_line, completion_markers):
                    finished_early = True
                    break

            if finished_early:
                logger.info("completion marker seen; stopping %s", command)
                self._publish_event(
                    fc7_id,
                    "line",
                    line="Test finished - releasing the board so the next command can run.",
                )
                self._terminate_process(process)
                process.wait(timeout=5)
                process.stdout.close()
                self._publish_event(
                    fc7_id, "end", return_code=0, line="Command completed successfully."
                )
                return 0

            process.stdout.close()
            try:
                # Never wait unbounded. If the group leader is gone but a child
                # still holds the group open, this call would park the job
                # thread for ever and take the FC7 with it.
                return_code = process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                logger.warning("%s did not exit within 30s; killing its group",
                               command)
                self._terminate_process(process, grace=1)
                return_code = process.poll()
                if return_code is None:
                    return_code = -9
            # A shell can exit while runCalibration remains in its process
            # group. Never leave that child running behind a finished job.
            self._terminate_process(process, grace=1)

            if return_code == 0:
                self._publish_event(fc7_id, "end", return_code=0, line="Command completed successfully.")
            else:
                stop_event = self._stop_requested.get(fc7_id)
                if stop_event is not None and stop_event.is_set():
                    # Our own SIGTERM comes back as a negative return code.
                    # Calling that a failure tells the operator the board
                    # faulted when in fact they stopped it themselves.
                    self._publish_event(
                        fc7_id,
                        "end",
                        return_code=return_code,
                        line="Command stopped on request.",
                    )
                else:
                    self._publish_event(
                        fc7_id,
                        "end",
                        return_code=return_code,
                        line=f"Command failed with return code {return_code}.",
                    )
            return return_code
        except Exception as exc:
            logger.exception("Error while running %s", command)
            self._publish_event(fc7_id, "error", line=f"{type(exc).__name__}: {exc}")
            return -1
        finally:
            if "process" in locals():
                # Exceptions in stream handling must not leave the hardware
                # process alive after the job thread has finished.
                self._terminate_process(process, grace=1)
            with self._jobs_lock:
                if self._processes.get(fc7_id) is locals().get("process"):
                    self._processes.pop(fc7_id, None)
            # A launch that threw before the gate opened must not strand it,
            # or the rest of the sector never starts.
            if gate is not None and not gate_open:
                gate.release()

    def on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            logger.info(f"Connected to MQTT Broker: {self.mqtt_host}")
            client.subscribe("ph2_acf/commands/#")
        else:
            logger.error(f"Failed to connect to MQTT Broker. Return code: {rc}")
            sys.exit(1)

    def _make_potato(self, payload):
        """Assemble the POTATO files for a finished run, one per module.

        Runs off the MQTT thread: a sector of twelve modules takes a while and
        nothing else may wait on it.
        """
        request = "/tmp/potato_request.json"
        def progress(state, **fields):
            event = {"run_id": payload.get("run_id", ""), "state": state,
                     "total": payload.get("module_total", 0), **fields}
            self.mqtt_client.publish("ph2_acf/potato/progress", json.dumps(event))
        try:
            with open(request, "w") as handle:
                json.dump(payload, handle)
            progress("running", processed=0, created=0)
            process = subprocess.Popen(
                [sys.executable, "-u", POTATO_BUILDER, "--payload", request],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1)
            timer = threading.Timer(3600, process.kill)
            timer.start()
            try:
                for line in process.stdout:
                    line = line.strip()
                    if line.startswith("POTATO_PROGRESS "):
                        try:
                            event = json.loads(line[len("POTATO_PROGRESS "):])
                            self.mqtt_client.publish("ph2_acf/potato/progress",
                                                     json.dumps(event))
                        except ValueError:
                            logger.warning("Invalid POTATO progress: %s", line)
                    elif line:
                        self.mqtt_client.publish("ph2_acf/output", line)
                code = process.wait()
            finally:
                timer.cancel()
                process.stdout.close()
            if code != 0:
                progress("error", reason="POTATO builder exited with code %s" % code)
        except Exception as exc:
            logger.error("POTATO build failed: %s", exc)
            progress("error", reason=str(exc))
            self.mqtt_client.publish(
                "ph2_acf/output", "POTATO: build failed: %s" % exc)

    def on_message(self, client, userdata, msg):
        try:
            logger.info(f"Received message on {msg.topic}: {msg.payload.decode()}")

            if msg.topic == "ph2_acf/commands/stop_monitoronly":
                try:
                    payload = json.loads(msg.payload.decode())
                    fc7_id = payload.get("fc7_id")
                    if fc7_id:
                        self.stop_job(fc7_id, monitoronly=True)
                except (ValueError, TypeError) as exc:
                    logger.error("Invalid stop_monitoronly request: %s", exc)
                return

            if msg.topic == "ph2_acf/commands/stop_calibration":
                try:
                    payload = json.loads(msg.payload.decode())
                    fc7_id = payload.get("fc7_id")
                    if fc7_id:
                        self.stop_job(fc7_id)
                except (ValueError, TypeError) as exc:
                    logger.error("Invalid stop_calibration request: %s", exc)
                return

            if msg.topic == "ph2_acf/commands/configure_fpga":
                try:
                    payload = json.loads(msg.payload.decode())
                    fc7_id = payload.get("fc7_id")
                    xml_file_path = payload.get("xml_file")
                    firmware_name = payload.get("firmware_name")

                    if not xml_file_path or not firmware_name:
                        error_msg = "XML file path or firmware name not provided."
                        logger.error(error_msg)
                        self.mqtt_client.publish("ph2_acf/output", error_msg)
                        return

                    xml_file_dest = self.copy_xml_file(xml_file_path)
                    firmware_path = join('/opt/data', firmware_name)
                    if xml_file_dest:
                        self._start_job(fc7_id, "configure", self.configure_fpga, fc7_id, xml_file_dest, firmware_path)
                except json.JSONDecodeError as e:
                    logger.error(f"Invalid JSON payload: {e}")
                    self.mqtt_client.publish("ph2_acf/output", f"Invalid JSON payload: {e}")

            # The dashboard's "Make POTATO files" switch sends the
            # run's modules here once the test has finished.
            if msg.topic == "ph2_acf/commands/make_potato":
                try:
                    payload = json.loads(msg.payload.decode())
                except (ValueError, TypeError) as exc:
                    self.mqtt_client.publish(
                        "ph2_acf/output", "Invalid make_potato request: %s" % exc)
                    return
                threading.Thread(target=self._make_potato,
                                 args=(payload,), daemon=True).start()
                return

            # What tests exist is Ph2_ACF's answer to give, so the dashboard
            # asks rather than carrying a copy of the list. Read-only.
            if msg.topic == "ph2_acf/commands/list_calibrations":
                self.mqtt_client.publish(
                    "ph2_acf/output/calibrations",
                    json.dumps(self.calibration_catalogue),
                )
                return

            if msg.topic in (
                "ph2_acf/commands/lpgbt_id",
                "ph2_acf/commands/run_calibration",
            ):
                try:
                    payload = json.loads(msg.payload.decode())
                    fc7_id = payload.get("fc7_id")
                    xml_file_path = payload.get("xml_file")

                    # Keep the old LPGBTID topic backward-compatible.
                    calibration = (
                        "LPGBTID"
                        if msg.topic == "ph2_acf/commands/lpgbt_id"
                        else payload.get("calibration")
                    )

                    if not fc7_id:
                        self.mqtt_client.publish(
                            "ph2_acf/output",
                            "FC7 identifier not provided.",
                        )
                        return

                    # Rerun from a previous run: Ph2_ACF reuses the hardware
                    # description saved in that run's result directory, so no
                    # XML is copied and none is needed.
                    run_number = payload.get("run_number")
                    if run_number is not None:
                        try:
                            run_number = int(run_number)
                        except (TypeError, ValueError):
                            self._publish_event(
                                fc7_id, "error",
                                line=f"Invalid run number: {run_number!r}")
                            return
                        if run_number < 0:
                            self._publish_event(
                                fc7_id, "error",
                                line=f"Invalid run number: {run_number}")
                            return

                    if run_number is None and not xml_file_path:
                        self._publish_event(
                            fc7_id,
                            "error",
                            line="Neither an XML file path nor a run number "
                                 "was provided.",
                        )
                        return

                    allowed = self.allowed_calibrations()
                    if calibration not in allowed:
                        self._publish_event(
                            fc7_id,
                            "error",
                            line=(
                                f"Unsupported calibration '{calibration}'. "
                                f"{len(allowed)} values are available; ask "
                                f"ph2_acf/commands/list_calibrations for them."
                            ),
                        )
                        return

                    job_name = f"calibration:{calibration}"
                    if run_number is not None:
                        self._start_job(
                            fc7_id,
                            job_name,
                            self.run_calibration,
                            fc7_id,
                            None,
                            calibration,
                            run_number,
                        )
                        return

                    xml_file_dest = self.copy_xml_file(xml_file_path)
                    if xml_file_dest:
                        self._start_job(
                            fc7_id,
                            job_name,
                            self.run_calibration,
                            fc7_id,
                            xml_file_dest,
                            calibration,
                        )
                except json.JSONDecodeError as e:
                    logger.error(f"Invalid JSON payload: {e}")
                    self.mqtt_client.publish(
                        "ph2_acf/output",
                        f"Invalid JSON payload: {e}",
                    )
        except Exception as e:
            logger.error(f"Error in on_message: {e}")
            traceback.print_exc()

    def copy_xml_file(self, xml_file_path):
        try:
            if not xml_file_path:
                error_msg = "XML file path is empty."
                logger.error(error_msg)
                self.mqtt_client.publish("ph2_acf/output", error_msg)
                return None

            xml_filename = basename(xml_file_path)
            #src_path = join('/shared_xml_files', xml_filename)
            src_path = join('/opt/data', xml_filename)
            dest_path = join('/opt/Ph2_ACF/settings', xml_filename)

            if not exists(src_path):
                error_msg = f"XML file {xml_filename} not found in shared volume."
                logger.error(error_msg)
                self.mqtt_client.publish("ph2_acf/output", error_msg)
                return None

            shutil.copy(src_path, dest_path)
            logger.info(f"Copied {xml_filename} to {dest_path}")
            return dest_path
        except Exception as e:
            logger.error(f"Error copying XML file: {e}")
            traceback.print_exc()
            self.mqtt_client.publish("ph2_acf/output", f"Error copying XML file: {e}")
            return None

    def configure_fpga(self, fc7_id, xml_file, firmware_name):
        if not xml_file or not firmware_name:
            return

        frm_name_bs = firmware_name.split("/")[-1]

        try:
            # First query the currently loaded firmware using the Ph2_ACF runtime environment.
            list_command = f"fpgaconfig -c {shlex.quote(xml_file)} -l"
            wrapped_list = self._with_ph2_environment(list_command)
            logger.info("Checking loaded firmware: %s", wrapped_list)

            result = subprocess.run(
                wrapped_list,
                shell=True,
                check=True,
                capture_output=True,
                text=True,
                executable="/bin/bash",
            )
            check_output = (result.stdout or "") + (result.stderr or "")

            self._publish_event(
                fc7_id,
                "line",
                line=f"Loaded firmware query:\n{check_output.strip()}",
            )

            if frm_name_bs in check_output:
                self._publish_event(
                    fc7_id,
                    "line",
                    line=f"Firmware {firmware_name} is already loaded.",
                )
            else:
                load_command = (
                    f"fpgaconfig -c {shlex.quote(xml_file)} "
                    f"-f {shlex.quote(firmware_name + '.bin')} "
                    f"-i {shlex.quote(frm_name_bs)}"
                )
                rc = self._stream_command(
                    fc7_id,
                    load_command,
                    f"Upload firmware to {fc7_id}",
                )
                if rc != 0:
                    return

            activate_command = (
                f"fpgaconfig -c {shlex.quote(xml_file)} "
                f"-i {shlex.quote(frm_name_bs)}"
            )
            rc = self._stream_command(
                fc7_id,
                activate_command,
                f"Activate firmware on {fc7_id}",
            )
            if rc == 0:
                self._publish_event(fc7_id, "configured",
                                    line="FPGA configured successfully.")

        except subprocess.CalledProcessError as exc:
            error_output = (exc.stdout or "") + (exc.stderr or "")
            self._publish_event(
                fc7_id,
                "error",
                line=f"fpgaconfig failed: {error_output.strip()}",
            )
        except Exception as exc:
            logger.exception("Error in configure_fpga")
            self._publish_event(fc7_id, "error", line=f"Error: {exc}")

    def run_calibration(self, fc7_id, xml_file, calibration, run_number=None):
        """Run a calibration from an XML file, or from a previous run.

        With run_number set, Ph2_ACF is given -r instead of -f and reuses the
        hardware description saved in that run's result directory. That is
        only meaningful when the SAME modules are still connected: the saved
        description names the modules the run was taken with, so reusing it
        against different hardware tests the wrong thing. Nothing here can
        verify that, so the caller must - see doc/runlog.md.
        """
        if run_number is None and not xml_file:
            # Previously a silent -1, which left the dashboard showing a job
            # that simply never produced anything.
            self._publish_event(
                fc7_id,
                "error",
                line="No hardware description: neither an XML file nor a "
                     "run number to take one from.",
            )
            return -1

        if calibration not in self.allowed_calibrations():
            self._publish_event(
                fc7_id,
                "error",
                line=f"Unsupported calibration: {calibration}",
            )
            return -1

        if run_number is not None:
            source = f"-r {shlex.quote(str(run_number))}"
        else:
            source = f"-f {shlex.quote(xml_file)}"
        command = f"runCalibration {source} -c {shlex.quote(calibration)}"
        return self._stream_command(
            fc7_id,
            command,
            f"{calibration} test",
            completion_markers=CALIBRATION_DONE_MARKERS,
            # Every calibration takes a run number; FC7s started together
            # would otherwise collide on it.
            serialise_run_number=True,
        )

    def calib_fpgaid(self, fc7_id, xml_file):
        """Backward-compatible LPGBTID wrapper."""
        return self.run_calibration(fc7_id, xml_file, "LPGBTID")

    def run(self):
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Stopping...")
        except Exception as e:
            logger.error(f"Error in run: {e}")
            traceback.print_exc()
        finally:
            self.mqtt_client.loop_stop()
            self.mqtt_client.disconnect()

def main():
    try:
        parser = argparse.ArgumentParser(description="Ph2_ACF Controller")
        args, unknown = parser.parse_known_args()

        # Broker location is environment-driven so Ph2_ACF can run on a
        # different host from the rest of the stack (see doc/split_stack.md).
        # These defaults reproduce the single-host compose behaviour exactly.
        mqtt_host = os.environ.get("MQTT_BROKER", "mosquitto")
        mqtt_port = int(os.environ.get("MQTT_PORT", "1883"))

        ph2_acf_controller = Ph2ACFController(args, mqtt_host, mqtt_port)
        ph2_acf_controller.run()
    except Exception as e:
        logger.error(f"Error in main: {e}")
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    logger.info("Starting Ph2_ACF Controller...")
    main()
