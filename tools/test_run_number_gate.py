#!/usr/bin/env python3
"""Does the run-number gate actually stop the collision?

Drives the real gate methods from daq_lyon with a stand-in allocator that
does exactly what Ph2_ACF does - read the last number, pause, append one
more - and checks that four FC7s started at once get four distinct numbers.

Runs the same four threads with the gate disabled, to show the test can
fail. Only a temporary file is written.
"""
import importlib.util
import sys
import tempfile
import threading
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("daq", "/tmp/daq_lyon_new.py")
daq = importlib.util.module_from_spec(spec)
sys.modules["daq"] = daq
spec.loader.exec_module(daq)

N_FC7 = 4
ALLOC_DELAY = 0.02      # the gap between Ph2_ACF's read and its append


class Stub:
    """Just the gate machinery from the real controller."""
    _run_number_lines = daq.Ph2ACFController._run_number_lines
    _open_run_number_gate = daq.Ph2ACFController._open_run_number_gate

    def __init__(self):
        self._run_number_gate = threading.Lock()


def allocate_like_ph2acf(path):
    """Utils/Utilities.cc returnAndIncreaseRunNumber, faithfully."""
    last = -1
    for line in path.read_text().splitlines():
        if line.strip():
            last = int(line)
    n = last + 1
    time.sleep(ALLOC_DELAY)          # the unprotected window
    with open(path, "a") as fh:
        fh.write(f"{n}\n")
    return n


def run(gated):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "RunNumbers.dat"
        path.write_text("\n".join(str(i) for i in range(195, 200)) + "\n")
        daq.RUN_NUMBERS_FILE = str(path)
        daq.RUN_NUMBER_GATE_TIMEOUT = 10

        stub = Stub()
        got, lock = [], threading.Lock()

        def one_fc7():
            # Exactly the sequence _stream_command now follows.
            if gated:
                stub._run_number_gate.acquire()
            before = stub._run_number_lines() if gated else None
            try:
                n = allocate_like_ph2acf(path)
                if gated:
                    stub._open_run_number_gate(before)
            finally:
                if gated:
                    stub._run_number_gate.release()
            with lock:
                got.append(n)

        threads = [threading.Thread(target=one_fc7) for _ in range(N_FC7)]
        t0 = time.time()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return sorted(got), time.time() - t0


print(f"{N_FC7} FC7s starting at once\n")
ok = True

numbers, elapsed = run(gated=False)
distinct = len(set(numbers)) == len(numbers)
print(f"  without the gate: {numbers}  in {elapsed:.2f}s")
print(f"                    {'all distinct' if distinct else 'COLLIDED'}")
if distinct:
    print("  (the test did not reproduce the race this time; it is timing "
          "dependent)")

numbers, elapsed = run(gated=True)
distinct = len(set(numbers)) == len(numbers)
print(f"\n  with the gate:    {numbers}  in {elapsed:.2f}s")
print(f"                    {'all distinct' if distinct else 'COLLIDED'}")
ok = distinct

expected = list(range(200, 200 + N_FC7))
if numbers != expected:
    print(f"  expected {expected}")
    ok = False

print(f"\n{'PASS' if ok else 'FAIL'}: the gate gives every FC7 its own run number")
sys.exit(0 if ok else 1)
