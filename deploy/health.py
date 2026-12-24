"""Check both Kovi sockets in this container, even with a shared network namespace."""
import os
import sys
import time
from pathlib import Path


def gateway_ready(root=Path("/proc")):
    # SnowLuma shares this network namespace. Check LISTEN without probing QQ.
    for row in (root / "net/tcp").read_text().splitlines()[1:]:
        fields = row.split()
        if len(fields) >= 4 and fields[1] == "0100007F:0BB9" and fields[3] == "0A":
            return True
    return False


def start(args):
    # Compose can start containers before OneBot binds. Keep CLI checks immediate.
    if not args:
        while not gateway_ready():
            time.sleep(1)
    os.execvp("cirno", ["cirno", *args])



def connection_count(root=Path("/proc"), binary=Path("/usr/local/bin/cirno")):
    inodes = set()
    for proc in root.glob("[0-9]*"):
        try:
            # A QQ restart execs /proc/self/exe. Linux then reports "exe" as comm.
            # Match the binary's device and inode, never an arbitrary process name.
            if not (proc / "exe").samefile(binary):
                continue
            for entry in (proc / "fd").iterdir():
                try:
                    dest = str(entry.readlink())
                    if dest.startswith("socket:["):
                        inodes.add(dest[8:-1])
                except OSError:
                    continue
        except OSError:
            continue
    live = set()
    for row in (root / "net/tcp").read_text().splitlines()[1:]:
        cols = row.split()
        if len(cols) >= 10 and cols[9] in inodes and cols[2] == "0100007F:0BB9" and cols[3] == "01":
            live.add(cols[9])
    return len(live)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--start"]:
        start(sys.argv[2:])
    live = connection_count()
    print("Kovi OneBot connections", live)
    raise SystemExit(0 if live >= 2 else 1)
