"""One-time, host-local setup. Never print IDs, configuration or authorization tokens."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

os.umask(0o077)
root = Path.home() / "cirno"
private = root / "private"
dest = private / "persona"
src = Path(__file__).resolve().parent
for d in (private / "codex", dest, root / "data/workspace", root / "data/empty", root / "data/state"):
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
for path in (private / "cirno.toml", private / "kovi.conf.toml", root / "compose.yaml"):
    if path.exists():
        raise SystemExit("Existing install: refusing to replace private configuration")
ids = json.loads(subprocess.check_output([
    "sudo", "-n", "docker", "exec", "astrbot", "python", "-c",
    "import json;print(json.dumps(json.load(open('/AstrBot/data/cmd_config.json', encoding='utf-8-sig'))['admins_id']))"
]))
if len(ids)!=1 or not str(ids[0]).isdigit() or int(ids[0])<=0:
    raise SystemExit("Expected one numeric AstrBot administrator")
owner = int(ids[0])
files = list(Path(sys.argv[1]).glob("onebot_*.json"))
if len(files)!=1:
    raise SystemExit("Expected one OneBot profile")
nets = json.loads(files[0].read_text())["networks"]["wsServers"]
ws, = [s for s in nets if s.get("host")=="127.0.0.1" and s["port"]==3001 and s["role"]=="Universal"]
if not ws["accessToken"] or ws["path"]!="/" or ws["messageFormat"]!="array":
    raise SystemExit("Check the OneBot WebSocket settings")
for name in ["SOUL", "SOUL_LIGHT"]:
    if not (dest / (name+".md")).exists():
        shutil.copyfile(src.parent/"examples"/(name+".example.md"), dest/(name+".md"))
conf = (src.parent/"kovi.conf.example.toml").read_text().replace("123456789", str(owner))
conf = conf.replace('"change-me-to-a-strong-random-token"',json.dumps(ws["accessToken"]))
bot = (src/"cirno.template.toml").read_text().replace("123456789",str(owner))
(private/"kovi.conf.toml").write_text(conf)
(private/"cirno.toml").write_text(bot)
shutil.copyfile(src/"compose.yaml",root/"compose.yaml")
print("Created independent owner-only configuration")
shutil.copyfile(src/"health.py",root/"health.py")
for filename in ("probe.py", "switch.sh"):
    shutil.copyfile(src/filename,root/filename)
