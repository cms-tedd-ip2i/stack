#!/usr/bin/env python3
"""Is the run-number allocation actually racy? Model it and see.

A faithful model of Utils/Utilities.cc:

    int returnAndIncreaseRunNumber(std::string cFileName)
    {
        int cRunNumber = returnPreviousRunNumber(cFileName) + 1;   // read
        std::ofstream cRunLog;
        cRunLog.open(cFileName, std::fstream::app);                // then write
        cRunLog << cRunNumber << "\\n";
        cRunLog.close();
        return cRunNumber;
    }

Read, then append, with nothing in between to stop anyone else reading the
same value. Two calibrations that start together therefore both get N+1 and
both write their results into Results/Run_<N+1>.

This writes only to a temporary file.
"""
import tempfile
import threading
from pathlib import Path

N_PARALLEL = 4          # one per FC7 in a sector
TRIALS = 200


def previous_run_number(path: Path) -> int:
    last = -1
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                last = int(line)
            except ValueError:
                pass
    return last


def return_and_increase(path: Path, stagger: float) -> int:
    n = previous_run_number(path) + 1
    if stagger:
        # Stand in for the work between the read and the append.
        threading.Event().wait(stagger)
    with open(path, "a") as fh:
        fh.write(f"{n}\n")
    return n


def trial(stagger: float) -> bool:
    """True if every thread got a distinct run number."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "RunNumbers.dat"
        path.write_text("\n".join(str(i) for i in range(195, 200)) + "\n")
        got, lock = [], threading.Lock()

        def one():
            n = return_and_increase(path, stagger)
            with lock:
                got.append(n)

        threads = [threading.Thread(target=one) for _ in range(N_PARALLEL)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return len(set(got)) == len(got)


print(f"{N_PARALLEL} calibrations starting together, {TRIALS} trials each\n")
for label, stagger in (("as the C++ does it", 0.0),
                       ("with a 1 ms gap between read and write", 0.001)):
    collided = sum(0 if trial(stagger) else 1 for _ in range(TRIALS))
    verdict = "COLLIDES" if collided else "no collision seen"
    print(f"  {verdict:18} {collided:3}/{TRIALS} trials  ({label})")

print("""
A collision means two FC7s were handed the same run number, so both wrote
into the same Results/Run_N and one overwrote the other's Configuration.xml
and Results.root. Serialising the allocation is what stops it.""")
