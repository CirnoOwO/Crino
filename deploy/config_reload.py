"""Host-only reload of explicitly enrolled Compose installations."""
import http.client
import json
from pathlib import Path
import re
import socket
import ssl
import threading
import time
import tomllib

if __package__:
    from . import configure as cfg, dotfile
    from .live_settings import Quiet, Transaction, digest, encode, private_dir, stamp
else:
    import configure as cfg
    import dotfile
    from live_settings import Quiet, Transaction, digest, encode, private_dir, stamp

BOT = "private/cirno.toml"
POLICY = "private/maintenance.toml"
NAMES = "maintenance/route/mentions.json"
WEB = "access/private/login.json"
BLOG = "addons/settings/public-blog.json"
PANEL = ".env"
TUNING = {"CIRNO_" + key.upper() for key in cfg.TUNING}
RULES = {
    BOT: (TUNING | {"CODEX_MODEL", "CIRNO_OWNER_NAME"}, "cirno"),
    POLICY: ({"CIRNO_MAINT_ALIASES"}, "maint-listener"),
    WEB: ({"CIRNO_WEB_PORT"}, "web"),
    BLOG: ({"CIRNO_BLOG_HOST"}, None),
    PANEL: ({"CIRNO_QQ_WEB_PORT"}, "qq-web"),
}


def decode(name, text):
    if name.endswith(".toml"):
        return tomllib.loads(text)
    if name == PANEL:
        result = {}
        for row in text.splitlines():
            if not row.strip() or row.lstrip().startswith("#"):
                continue
            # This is the generated, non-secret Compose subset only.
            k, sep, v = row.partition("=")
            if not sep or k in result or k not in cfg.COMPOSE or not re.fullmatch("'[^']*'", v):
                raise ValueError
            result[k] = v[1:-1]
        return result
    return cfg.json_value(text)


def equivalent(first, second):
    return json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def project(name, actual, generated, fields):
    """Patch individual leaves. Never import unrelated changes from a linked file."""
    desired = dict(actual)
    if name == BOT:
        for key in fields:
            if key == "CODEX_MODEL":
                model = generated["codex"]["model"]
                if not re.fullmatch(r"[a-zA-Z0-9][\w./:-]*", model, re.ASCII):
                    raise ValueError
                desired["codex"] = dict(desired["codex"], model=model)
            else:
                field = key.removeprefix("CIRNO_").lower()
                desired[field] = generated[field]
    else:
        field = {POLICY: "text_aliases", WEB: "port", BLOG: "host", PANEL: "CIRNO_QQ_WEB_PORT"}[name]
        desired[field] = generated[field]
    if not equivalent(desired, generated):
        raise ValueError
    return desired


def probe_web(path):
    config = cfg.json_value(dotfile.private_text(path))
    context = ssl.create_default_context(cafile=str(path.with_name("lan.crt")))
    conn = http.client.HTTPSConnection(config["host"], config["port"], timeout=4, context=context)
    try:
        conn.request("GET", "/")
        answer = conn.getresponse()
        if answer.status != 200 or "text/html" not in answer.getheader("Content-Type", ""):
            raise ValueError
    finally:
        conn.close()


class Installation:
    automatic = set().union(*(value[0] for value in RULES.values()))

    def __init__(self, host, aliases):
        self.host = host
        self.source = host.APP / "private/.env"
        self.aliases = aliases

    def path(self, name):
        if name == PANEL:
            panel = self.host.compose_env()
            if not panel or panel.resolve() != panel or (self.host.APP / PANEL).resolve() != panel:
                raise ValueError
            return panel
        if name not in RULES and name != NAMES:
            raise ValueError
        return self.host.APP / name

    def load(self):
        private_dir(self.source.parent)
        settings = cfg.Settings(self.source)
        return {k: digest(v) for k, v in settings.values.items()}, settings

    def plan(self, settings, fields):
        files = settings.build()
        updates = {}
        for name, (keys, _) in RULES.items():
            selected = keys & (settings.values.keys() if fields is None else fields)
            if not selected:
                continue
            path = self.path(name)
            before = dotfile.private_text(path)
            actual, generated = decode(name, before), decode(name, files[name])
            if equivalent(actual, generated):
                continue
            if fields is None:
                raise ValueError
            desired = project(name, actual, generated, selected)
            if name == PANEL:
                if settings.values.get("COMPOSE_PROFILES") != "qq-web":
                    raise ValueError
                after = re.sub(r"(?m)^CIRNO_QQ_WEB_PORT='[0-9]+'$",
                               "CIRNO_QQ_WEB_PORT='" + desired["CIRNO_QQ_WEB_PORT"] + "'", before)
            elif name.endswith(".toml"):
                after = cfg.toml(desired)
            else:
                after = encode(desired)
            if not equivalent(decode(name, after), desired):
                raise ValueError
            updates[name] = (before, after)
            if name == POLICY and desired.get("natural"):
                raw = dotfile.private_text(self.path(NAMES))
                route = cfg.json_value(raw)
                if route["group"] != desired.get("group_id"):
                    raise ValueError
                route["aliases"] = self.aliases(desired)
                updates[NAMES] = (raw, encode(route))
        return updates

    def actions(self, files):
        return {RULES[name][1] for name in files if name != NAMES and RULES[name][1]}

    def busy(self, actions):
        if "cirno" not in actions:
            return False
        config = decode(BOT, dotfile.private_text(self.path(BOT)))
        state = Path(config["state_dir"]).relative_to("/app/data")
        if ".." in state.parts:
            raise ValueError
        queue = self.host.APP / "data" / state / "qq-art-queue.json"
        if queue.is_symlink() or queue.resolve() != queue:
            raise ValueError
        return queue.exists() and (queue.stat().st_size > 32 or json.loads(queue.read_bytes()) != [])

    def probe(self, service):
        run = self.host.run
        if service == "web":
            probe_web(self.path(WEB))
        elif service == "qq-web":
            values = decode(PANEL, dotfile.private_text(self.path(PANEL)))
            with socket.create_connection((values["CIRNO_QQ_WEB_LISTEN"],
                                           int(values["CIRNO_QQ_WEB_PORT"])), timeout=3):
                pass
        elif service == "cirno":
            run("exec", "cirno", "python3", "/app/health.py", timeout=12)
            run("exec", "cirno", "python3", "/app/probe.py", timeout=40)
            run("exec", "cirno", "codex", "login", "status", timeout=18)
        elif service == "maint-listener":
            run("compose", "exec", "-T", service, "test", "-f", "/tmp/ready", timeout=8)

    def activate(self, files, *, rollback, attempting=None, attempted=None):
        services = self.actions(files)
        if rollback:
            services &= attempted
        if not services:
            return
        run = self.host.run
        run("compose", "config", "--quiet", timeout=20)
        # Directory mounts observe atomic replacement on restart. File mounts
        # and Compose environment variables require a new container.
        failures = []
        for service in sorted(services):
            try:
                if not rollback:
                    attempting(service)
                if service == "web":
                    run("compose", "restart", "--no-deps", service, timeout=60)
                else:
                    run("compose", "up", "-d", "--no-deps", "--no-build", "--pull", "never",
                        "--force-recreate", "--wait", "--wait-timeout", "90", service, timeout=150)
                for attempt in range(10):
                    try:
                        self.probe(service)
                        break
                    except Exception:
                        if attempt == 9:
                            raise
                        time.sleep(1)
            except Exception:
                if not rollback:
                    raise
                failures.append(service)
        if failures:
            raise RuntimeError


def locked_apply(tx, token):
    import fcntl
    host = tx.site.host
    with (host.ROOT / "publish/lock").open("r") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        state = host.read(host.STATE)
        publication = state.get("publication") or {}
        if (host.JOURNAL.exists() or host.ACTIVE_JOB is not None or
                any(state.get(k) for k in ("pending", "job", "paused")) or
                (publication and not publication.get("done")) or
                publication.get("note", {}).get("status") == "waiting"):
            return "busy"
        return tx.update(token)


def watch(tx, submit):
    saves = Quiet()
    while True:
        time.sleep(1)
        token = stamp(tx.site.source)
        if not saves.ready(token, time.monotonic()):
            continue
        try:
            future = submit(locked_apply, tx, token)
            if future is None:
                continue
            status = future.result()
            if status in ("busy", "retry"):
                time.sleep(3)
                continue
            print("Cirno config reload:", status, flush=True)
            saves.done = token
        except Exception:
            print("Cirno config reload deferred", flush=True)
            time.sleep(10)


def start(host, aliases, submit):
    tx = Transaction(Installation(host, aliases), host.ROOT / "reload")
    private_dir(tx.folder)
    if not tx.current.is_file():
        raise ValueError
    threading.Thread(target=watch, args=(tx, submit), daemon=True).start()
