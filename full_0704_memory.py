"""Sample native fixture processes during gameplay on Linux CI."""

import csv
import subprocess
import sys
import time
from pathlib import Path


PROC = Path("/proc")
FIELDS = ("VmRSS", "RssAnon", "VmHWM")


def sample_children(pid):
    queue = [pid]
    for parent in queue:
        try:
            children = (PROC / str(parent) / "task" / str(parent) / "children").read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue
        queue.extend(int(child) for child in children.split())
        if parent == pid:
            continue
        try:
            status = (PROC / str(parent) / "status").read_text()
            values = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
            if values.get("Name", "").strip() != "horizon-client" or not all(field in values for field in FIELDS):
                continue
            command = (PROC / str(parent) / "cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError):
            continue
        role = "server" if b"--dedicated" in command else "client"
        yield (parent, role, *(int(values[field].split()[0]) for field in FIELDS))


def main(path, command):
    with path.open("w", encoding="utf-8", newline="") as stream:
        log = csv.writer(stream)
        log.writerow(("seconds", "pid", "role", "rss_kib", "anonymous_rss_kib", "peak_rss_kib"))
        with subprocess.Popen(command) as fixture:
            start = time.monotonic()
            while True:
                elapsed = round(time.monotonic() - start, 3)
                log.writerows((elapsed, *sample) for sample in sample_children(fixture.pid))
                stream.flush()
                try:
                    return fixture.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2:]))
