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
from os.path import exists, join, basename
import paho.mqtt.client as mqtt
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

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


class Ph2ACFController:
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
        self.mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_message = self.on_message
        self._connect_with_retry(connect_retries, retry_delay)
        self.mqtt_client.loop_start()
        self._jobs = {}
        self._jobs_lock = threading.Lock()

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
            thread.start()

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
    def _terminate_process(process, grace=15):
        """Stop a finished-but-unexiting command, and everything it spawned.

        The whole process GROUP is signalled, not just `process`. The command
        runs as `bash -c "source setup.sh && runCalibration ..."`, so bash is
        the direct child and runCalibration is its child; killing bash alone
        would orphan runCalibration, which keeps the FC7 held and leaves the
        next run failing for a reason that is no longer visible anywhere.
        """
        if process.poll() is not None:
            return
        try:
            pgid = os.getpgid(process.pid)
        except ProcessLookupError:
            return

        try:
            os.killpg(pgid, signal.SIGTERM)
            process.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            logger.warning("pid %s ignored SIGTERM after %ss; sending SIGKILL", process.pid, grace)
        except ProcessLookupError:
            return

        try:
            os.killpg(pgid, signal.SIGKILL)
            process.wait(timeout=5)
        except Exception:
            logger.exception("could not kill process group %s", pgid)

    def _stream_command(self, fc7_id, command, title, completion_markers=()):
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
                process.stdout.close()
                self._publish_event(
                    fc7_id, "end", return_code=0, line="Command completed successfully."
                )
                return 0

            process.stdout.close()
            return_code = process.wait()

            if return_code == 0:
                self._publish_event(fc7_id, "end", return_code=0, line="Command completed successfully.")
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

    def on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            logger.info(f"Connected to MQTT Broker: {self.mqtt_host}")
            client.subscribe("ph2_acf/commands/#")
        else:
            logger.error(f"Failed to connect to MQTT Broker. Return code: {rc}")
            sys.exit(1)

    def on_message(self, client, userdata, msg):
        try:
            logger.info(f"Received message on {msg.topic}: {msg.payload.decode()}")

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

                    if not xml_file_path:
                        self._publish_event(
                            fc7_id,
                            "error",
                            line="XML file path not provided.",
                        )
                        return

                    if calibration not in self.ALLOWED_CALIBRATIONS:
                        self._publish_event(
                            fc7_id,
                            "error",
                            line=(
                                f"Unsupported calibration '{calibration}'. "
                                f"Allowed values: "
                                f"{', '.join(sorted(self.ALLOWED_CALIBRATIONS))}"
                            ),
                        )
                        return

                    xml_file_dest = self.copy_xml_file(xml_file_path)
                    if xml_file_dest:
                        job_name = f"calibration:{calibration}"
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
            self._stream_command(
                fc7_id,
                activate_command,
                f"Activate firmware on {fc7_id}",
            )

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

    def run_calibration(self, fc7_id, xml_file, calibration):
        if not xml_file:
            return -1

        if calibration not in self.ALLOWED_CALIBRATIONS:
            self._publish_event(
                fc7_id,
                "error",
                line=f"Unsupported calibration: {calibration}",
            )
            return -1

        command = (
            f"runCalibration -f {shlex.quote(xml_file)} "
            f"-c {shlex.quote(calibration)}"
        )
        return self._stream_command(
            fc7_id,
            command,
            f"{calibration} test",
            completion_markers=CALIBRATION_DONE_MARKERS,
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
