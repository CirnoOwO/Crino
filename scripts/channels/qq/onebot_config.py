"""Read the same four private Kovi fields for QQ tools and restart helpers."""
import json
from pathlib import Path
import re

try:
    import tomllib
except ImportError:  # Python 3.10 helper scripts
    tomllib = None


def _compat(raw):
    # Only the small subset used by the Kovi template, including escaped JSON strings.
    out = {"config": {}, "server": {}}
    group = None
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("["):
            group = line.partition("#")[0].strip().strip("[]")
            continue
        key, eq, value = line.partition("=")
        key = key.strip()
        if not eq or group not in out or key not in ("main_admin", "host", "port", "access_token"):
            continue
        if key in out[group]:
            raise ValueError("Duplicate OneBot setting")
        value = value.strip()
        if value.startswith('"'):
            value, end = json.JSONDecoder().raw_decode(value)
            tail = line.partition("=")[2].strip()[end:].strip()
            if tail and not tail.startswith("#"):
                raise ValueError("Invalid OneBot string")
        elif value.startswith("'"):
            value, end, tail = value[1:].partition("'")
            if not end or (tail.strip() and not tail.strip().startswith("#")):
                raise ValueError("Invalid OneBot string")
        else:
            value = value.partition("#")[0].strip()
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError("Invalid OneBot number")
        out[group][key] = value
    return out


def load(path):
    path = Path(path)
    raw = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    try:
        data = tomllib.loads(raw) if tomllib else _compat(raw)
        server = data.get("server", {})
        values = (data.get("config", {}).get("main_admin", ""), server.get("host", "127.0.0.1"),
                  server.get("port", 3011), server.get("access_token", ""))
        if not all(type(v) in (int, str) and str(v).isprintable() for v in values):
            raise ValueError
        return tuple(map(str, values))
    except (ValueError, AttributeError):
        raise ValueError("Invalid OneBot configuration") from None
