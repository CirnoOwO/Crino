"""One-time, host-local setup. Never print IDs, configuration or authorization tokens."""
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path


def bind_field(template, section, key, placeholder, value):
    """Replace one expected, unconfigured field and prove no other value changed."""
    error = "Unexpected template field: " + key
    try:
        expected = tomllib.loads(template)
        target = expected[section] if section else expected
        if (type(target[key]) is not type(placeholder) or target[key] != placeholder
                or type(value) is not type(placeholder) or value == placeholder):
            raise SystemExit(error)
        target[key] = value
        encoded = json.dumps(value, ensure_ascii=False).replace(chr(127), r"\u007f")
        text, count = re.subn(
            rf"(?m)^{re.escape(key)}[ \t]*=[^\n]*$", lambda _: f"{key} = {encoded}", template
        )
        if count != 1 or tomllib.loads(text) != expected:
            raise SystemExit(error)
        return text
    except (KeyError, TypeError, ValueError):
        raise SystemExit(error) from None


os.umask(0o077)
root = Path.home() / "cirno"
private = root / "private"
dest = private / "persona"
src = Path(__file__).resolve().parent
for d in (private / "codex", dest, root / "data/workspace", root / "data/empty", root / "data/state"):
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
for path in (private / "cirno.toml", private / "kovi.conf.toml", root / "compose.yaml"):
    if path.exists() or path.is_symlink():
        raise SystemExit("Existing install: refusing to replace private configuration")
ids = json.loads(subprocess.check_output([
    "sudo", "-n", "docker", "exec", "astrbot", "python", "-c",
    "import json;print(json.dumps(json.load(open('/AstrBot/data/cmd_config.json', encoding='utf-8-sig'))['admins_id']))"
]))
if (not isinstance(ids, list) or len(ids) != 1 or not str(ids[0]).isascii()
        or not str(ids[0]).isdigit() or len(str(ids[0])) > 19 or not 0 < int(ids[0]) < 2**63):
    raise SystemExit("Expected one numeric AstrBot administrator")
owner = int(ids[0])
files = list(Path(sys.argv[1]).glob("onebot_*.json"))
if len(files)!=1:
    raise SystemExit("Expected one OneBot profile")
nets = json.loads(files[0].read_text())["networks"]["wsServers"]
ws, = [s for s in nets if s.get("host")=="127.0.0.1" and s["port"]==3001 and s["role"]=="Universal"]
token = ws.get("accessToken")
if (not isinstance(token, str) or not token.strip()
        or ws["path"] != "/" or ws["messageFormat"] != "array"):
    raise SystemExit("Check the OneBot WebSocket settings")
conf = bind_field((src.parent/"kovi.conf.example.toml").read_text(), "config", "main_admin", 0, owner)
conf = bind_field(conf, "server", "access_token", "change-me-to-a-strong-random-token", token)
bot = bind_field((src/"cirno.template.toml").read_text(), None, "owner_qq", [], [owner])
for name in ["SOUL", "SOUL_LIGHT"]:
    if not (dest / (name+".md")).exists():
        shutil.copyfile(src.parent/"examples"/(name+".example.md"), dest/(name+".md"))
for filename, text in (("kovi.conf.toml", conf), ("cirno.toml", bot)):
    with (private / filename).open("x", encoding="utf-8") as stream:
        stream.write(text)
shutil.copyfile(src/"compose.yaml",root/"compose.yaml")
print("Created independent owner-only configuration")
shutil.copyfile(src/"health.py",root/"health.py")
for filename in ("probe.py", "switch.sh"):
    shutil.copyfile(src/filename,root/filename)
