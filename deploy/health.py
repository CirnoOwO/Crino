"""Check both Kovi sockets in this container, even with a shared network namespace."""
from pathlib import Path

inodes = set()
for proc in Path("/proc").glob("[0-9]*"):
    try:
        if (proc/"comm").read_text().strip() != "cirno":
            continue
        for entry in (proc/"fd").iterdir():
            try:
                dest = str(entry.readlink())
                if dest.startswith("socket:["):
                    inodes.add(dest[8:-1])
            except OSError:
                continue
    except OSError:
        continue
live = 0
for row in Path("/proc/net/tcp").read_text().splitlines()[1:]:
    cols = row.split()
    if cols[9] in inodes and cols[2] == "0100007F:0BB9" and cols[3] == "01":
        live += 1
print("Kovi OneBot connections",live)
raise SystemExit(0 if live >= 2 else 1)
