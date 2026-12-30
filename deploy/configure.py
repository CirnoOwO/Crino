"""Build a private bot config tree offline. No Docker, login, network or live updates."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tomllib
from urllib.parse import urlsplit

if __package__:
    from . import dotfile, qq_web_proxy
else:
    import dotfile, qq_web_proxy

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
EXAMPLE = ROOT / ".env.example"
require = dotfile.require
Invalid = dotfile.Invalid

# These are the ONLY fields which may reach the Docker Compose input.
STACK = ("CIRNO_QQ_IMAGE", "CIRNO_QQ_STATE", "CIRNO_UI_ADDRESS", "CIRNO_EMOJI_NETWORK",
         "CIRNO_QQ_NETWORK", "CIRNO_EGRESS_NETWORK", "CIRNO_UI_NETWORK",
         "CIRNO_LOGIN_VOLUME", "CIRNO_CONFIG_VOLUME")
RELAY = ("CIRNO_QQ_WEB_LISTEN", "CIRNO_QQ_WEB_PORT", "CIRNO_QQ_WEB_ALLOWED", "CIRNO_QQ_WEB_TARGET_PORT")
COMPOSE = STACK + RELAY + ("CIRNO_PLUGIN_IMAGE", "COMPOSE_PROFILES", "CIRNO_PORTAL_DIR", "CIRNO_JOURNAL_DIR")
TUNING = ("timeout_secs", "stream_idle_timeout_secs", "debounce_text_ms",
          "debounce_max_ms", "soul_refresh_turns")
BASE = {"CIRNO_OWNER_QQ", "CIRNO_ONEBOT_TOKEN_FILE", "CIRNO_BOT_FILE", "CIRNO_KOVI_FILE",
        "CIRNO_KOVI_PLUGIN_FILE", "CIRNO_OWNER_NAME", "CIRNO_ALLOW_OWNER_GROUP_MENTIONS",
        "CODEX_MODEL", *("CIRNO_" + k.upper() for k in TUNING)}
NATIVE = {"OPENAI_API_KEY_FILE", "OPENAI_API_BASE", "OPENAI_MODEL", "ANTHROPIC_API_KEY_FILE",
          "ANTHROPIC_API_BASE", "ANTHROPIC_MODEL", "TELEGRAM_BOT_TOKEN_FILE", "TELEGRAM_API_BASE",
          "CIRNO_TELEGRAM_ENABLED", "CIRNO_TG_OWNER_IDS", "CIRNO_CHANNEL_BACKEND",
          "CIRNO_MODEL_BACKEND", "CODEX_BIN"}
COMPONENTS = {"CIRNO_" + key for key in """
SOUL_FILE SOUL_LIGHT_FILE MAINTENANCE_FILE MAINT_GROUP_ID MAINT_NATURAL MAINT_ALIASES
SERVICE_USER SERVICE_HOME WEB_LOGIN_FILE WEB_HOST WEB_PORT WEB_NETWORK WEB_USER WEB_PASSWORD_FILE
PORTAL_UID PLUGINS_FILE PLATFORM SKLAND_FILE NETEASE_FILE POWER_FILE SKLAND_SCAN_FILE
PUBLIC_BLOG_FILE BLOG_HOST EMOJI_ENDPOINT EMOJI_BASE EMOJI_AUTH_FILE
GITHUB_OWNER GITHUB_PROJECT COAUTHOR_ID COAUTHOR_LOGIN PRIVATE_PROJECT PUBLISH_DENY_FILE WORKSHOP_DIR
""".split()}


def number(value, key, minimum=1, limit=2**63):
    require(isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,18}", value)
            and minimum <= int(value) < limit, key)
    return int(value)


def flag(value, key):
    require(value in ("true", "false"), key)
    return value == "true"


def json_value(raw):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "JSON 中有重复字段")
        return dict(pairs)
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: require(False, "JSON 数值无效"))


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).replace(chr(127), r"\u007f")


def toml(data):
    """Round trip a typed TOML tree without interpolating into quoted text or comments."""
    def literal(value):
        if isinstance(value, list):
            return "[" + ", ".join(map(literal, value)) + "]"
        if isinstance(value, dict):
            return "{ " + ", ".join(encode(k) + " = " + literal(v) for k, v in value.items()) + " }"
        require(type(value) in (str, int, bool, float), "TOML 包含不受支持的值")
        return encode(value)

    def label(key):
        return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else encode(key)

    def table(obj, prefix=()):
        if prefix:
            yield "[" + ".".join(prefix) + "]"
        for k, v in obj.items():
            if not isinstance(v, dict):
                yield label(k) + " = " + literal(v)
        for k, v in obj.items():
            if isinstance(v, dict):
                yield from table(v, (*prefix, label(k)))

    raw = "\n".join(table(data)) + "\n"
    require(tomllib.loads(raw) == data, "TOML 回读不一致")
    return raw


def local_path(v, key):
    require(v.startswith("/") and re.fullmatch(r"/[a-zA-Z0-9_./-]+", v)
            and ".." not in v.split("/") and str(PurePosixPath(v)) == v and not v.startswith("//"), key)
    return PurePosixPath(v)


def endpoint(v, key, *, internal=False):
    u = urlsplit(v)
    require(u.hostname and u.username is None and u.password is None and not u.query
            and not u.fragment and not re.search(r"""[\s\\'"?#]""", v)
            and (u.port is None or u.port > 0)
            and (u.scheme == "https" or (internal and u.scheme == "http")), key)


class Settings:
    def __init__(self, path, native=False):
        self.native = native
        self.parent = dotfile.local(path).parent
        self.values = dotfile.read(path, BASE | NATIVE | COMPONENTS | set(COMPOSE))
        extras = self.values.keys() & (COMPONENTS | set(COMPOSE) if native else NATIVE)
        require(not extras, "当前模式不使用这些字段：" + "、".join(sorted(extras)))
        self.files = {}

    def need(self, key):
        require(key in self.values, "缺少 " + key)
        return self.values[key]

    def linked(self, key):
        try:
            source = dotfile.local(self.need(key), self.parent)
            if source.is_relative_to(ROOT):
                relative = source.relative_to(ROOT)
                require(relative.is_relative_to(".local") or
                        any(p in ("private", "addons") for p in relative.parts[:-1]) or
                        relative.name in {"cirno.toml", "kovi.conf.toml", "kovi.plugin.toml",
                                          "maintenance.toml", "publish-deny.txt"},
                        "请将输入文件保存在私有目录")
            return dotfile.private_text(source)
        except (OSError, ValueError, RuntimeError):
            raise Invalid(f"请检查 {key} 的文件和权限，私有输入请放仓库外或 .local 下") from None

    def group(self, *keys):
        if not self.values.keys().isdisjoint(keys):
            for k in keys:
                self.need(k)
            return True
        return False

    def secret(self, key):
        text = self.linked(key).removesuffix("\n").removesuffix("\r")
        require(text and text.strip() == text and text.isprintable(), key)
        return text

    def read_json(self, key, kind=dict):
        try:
            data = json_value(self.linked(key))
            require(isinstance(data, kind), key)
            return data
        except (ValueError, RecursionError):
            raise Invalid(f"请检查 {key} 的 JSON 和文件权限") from None

    def read_toml(self, key, fallback):
        try:
            if key in self.values:
                return tomllib.loads(self.linked(key))
            return tomllib.loads(fallback.read_text("utf8")) if fallback else {}
        except ValueError:
            raise Invalid(f"请检查 {key} 的 TOML 和文件权限") from None

    def build(self):
        self.bot()
        if not self.native:
            self.stack()
            self.maintenance()
            self.web()
            self.plugins()
            self.publication()
        return self.files

    def qq(self, bot):
        v = self.values
        conn = self.read_toml("CIRNO_KOVI_FILE", ROOT/"kovi.conf.example.toml")
        cfg, server = conn["config"], conn["server"]
        owner = cfg["main_admin"]
        if "CIRNO_OWNER_QQ" in v:
            owner = number(v["CIRNO_OWNER_QQ"], "CIRNO_OWNER_QQ")
        require(type(owner) is int and 0 < owner < 2**63, "请填写 CIRNO_OWNER_QQ")
        require(type(cfg["main_admin"]) is int and cfg["main_admin"] in (0, owner)
                and bot.get("owner_qq", []) in ([], [owner])
                and all(type(n) is int for n in bot.get("owner_qq", [])), "管理员配置不一致")
        self.owner = cfg["main_admin"] = owner
        bot["owner_qq"] = [owner]
        if "CIRNO_ONEBOT_TOKEN_FILE" in v:
            server["access_token"] = self.secret("CIRNO_ONEBOT_TOKEN_FILE")
        token = server.get("access_token")
        require(isinstance(token, str) and token.strip() and token.isprintable()
                and token != tomllib.loads((ROOT/"kovi.conf.example.toml").read_text("utf8"))["server"]["access_token"],
                "请配置有效的 CIRNO_ONEBOT_TOKEN_FILE")
        if not self.native:
            require(server.get("host") == "127.0.0.1" and server.get("port") == 3001
                    and server.get("secure") is False and server.get("path") == "/"
                    and server.get("all_in_one") is True, "OneBot 必须匹配现有监听器")
            require(bot.get("model_backend") == "codex_app_server" and bot.get("channel_backend") == "qq_onebot"
                    and bot.get("telegram", {}).get("enabled", False) is False
                    and all(bot["codex"].get(k + "_sandbox") == "read-only" for k in ("owner", "guest")),
                    "请保留部署版 QQ 后端与只读沙箱")
        prefix = "" if self.native else "private/"
        self.files[prefix + "kovi.conf.toml"] = toml(conn)
        if self.native or "CIRNO_KOVI_PLUGIN_FILE" in v:
            acl = self.read_toml("CIRNO_KOVI_PLUGIN_FILE", ROOT/"kovi.plugin.example.toml")
            require(isinstance(acl.get("cirno"), dict), "CIRNO_KOVI_PLUGIN_FILE")
            self.files[prefix + "kovi.plugin.toml"] = toml(acl)

    def bot(self):
        v = self.values
        bot = self.read_toml("CIRNO_BOT_FILE", ROOT/"cirno.example.toml" if self.native
                             else DEPLOY/"cirno.template.toml")
        require(bot.get("owner_private_only") is True, "必须保留 owner_private_only")
        if "CIRNO_CHANNEL_BACKEND" in v:
            bot["channel_backend"] = v["CIRNO_CHANNEL_BACKEND"]
        channels = bot.get("channel_backend", "qq_onebot")
        require(channels in ("qq_onebot", "telegram", "both"), "CIRNO_CHANNEL_BACKEND")
        if self.native and channels == "telegram":
            require(v.keys().isdisjoint({"CIRNO_OWNER_QQ", "CIRNO_ONEBOT_TOKEN_FILE", "CIRNO_KOVI_FILE",
                                        "CIRNO_KOVI_PLUGIN_FILE", "CIRNO_ALLOW_OWNER_GROUP_MENTIONS"}),
                    "单独运行 Telegram 时请留空 QQ 渠道参数")
        else:
            self.qq(bot)
        for key in TUNING:
            name = "CIRNO_" + key.upper()
            if name in v:
                bot[key] = number(v[name], name, minimum=0 if key.startswith("debounce_") else 1)
        if "CIRNO_OWNER_NAME" in v:
            bot["owner_name"] = v["CIRNO_OWNER_NAME"]
        if "CIRNO_ALLOW_OWNER_GROUP_MENTIONS" in v:
            key = "CIRNO_ALLOW_OWNER_GROUP_MENTIONS"
            bot["allow_owner_group_mentions"] = flag(v[key], key)
        if "CODEX_MODEL" in v:
            bot.setdefault("codex", {})["model"] = v["CODEX_MODEL"]
        if self.native:
            if "CIRNO_MODEL_BACKEND" in v:
                bot["model_backend"] = v["CIRNO_MODEL_BACKEND"]
            if "CODEX_BIN" in v:
                bot.setdefault("codex", {})["bin"] = v["CODEX_BIN"]
            for prefix, section, field in [("OPENAI", "openai", "api_key"), ("ANTHROPIC", "claude", "api_key"),
                                           ("TELEGRAM", "telegram", "bot_token")]:
                name = prefix + "_" + field.upper() + "_FILE"
                if name in v:
                    bot.setdefault(section, {})[field] = self.secret(name)
                if prefix + "_API_BASE" in v:
                    url = v[prefix + "_API_BASE"]
                    endpoint(url, prefix + "_API_BASE")
                    bot.setdefault(section, {})["api_base"] = url
                if prefix + "_MODEL" in v:
                    bot.setdefault(section, {})["model"] = v[prefix + "_MODEL"]
            if "CIRNO_TELEGRAM_ENABLED" in v:
                key = "CIRNO_TELEGRAM_ENABLED"
                bot.setdefault("telegram", {})["enabled"] = flag(v[key], key)
            backend = bot.get("model_backend", "codex_app_server")
            require(backend in ("agy_acp", "codex_app_server", "claude_acp", "openai_api", "claude_api"),
                    "CIRNO_MODEL_BACKEND")
            if backend in ("openai_api", "claude_api"):
                secret = bot[backend.removesuffix("_api")].get("api_key")
                require(isinstance(secret, str) and secret.strip(), "所选 API 后端缺少密钥文件")
            if "CIRNO_TG_OWNER_IDS" in v:
                key = "CIRNO_TG_OWNER_IDS"
                ids = [number(s.strip(), key) for s in v[key].split(",")]
                current = bot.setdefault("telegram", {}).get("owner_ids", [])
                require(len(set(ids)) == len(ids) and (not current or set(current) == set(ids)),
                        "Telegram 管理员重复或与原配置不一致")
                bot["telegram"]["owner_ids"] = ids
            tg = bot.get("telegram", {})
            require(type(tg.get("enabled", False)) is bool, "CIRNO_TELEGRAM_ENABLED")
            if channels in ("telegram", "both") or tg.get("enabled"):
                ids = tg.get("owner_ids")
                require(isinstance(tg.get("bot_token"), str) and tg["bot_token"].strip()
                        and isinstance(ids, list) and ids and tg.get("allow_all", False) is False
                        and all(type(n) is int and 0 < n < 2**63 for n in ids),
                        "请核对 Telegram 管理员、令牌和白名单")
        else:
            for stem in ("SOUL", "SOUL_LIGHT"):
                key = "CIRNO_" + stem + "_FILE"
                body = self.linked(key) if key in v else (ROOT/"examples"/(stem + ".example.md")).read_text("utf8")
                require(body.strip(), key)
                self.files["private/persona/" + stem + ".md"] = body
        prefix = "" if self.native else "private/"
        self.files[prefix + "cirno.toml"] = toml(bot)

    def stack(self):
        v = self.values
        for key in STACK:
            self.need(key)
        local_path(v["CIRNO_QQ_STATE"], "CIRNO_QQ_STATE")
        qq_web_proxy.local_prefix(ipaddress.IPv4Address(v["CIRNO_UI_ADDRESS"]))
        for k in STACK[3:]:
            require(re.fullmatch(r"[A-Za-z0-9][\w.-]*", v[k], re.ASCII), k)
        require(len({v[k] for k in STACK[4:7]}) == 3, "QQ 的三个外部网络不能重合")
        require(v["CIRNO_LOGIN_VOLUME"] != v["CIRNO_CONFIG_VOLUME"], "QQ 登录卷和配置卷不能重合")
        for key in ("CIRNO_QQ_IMAGE", "CIRNO_PLUGIN_IMAGE"):
            if key in v:
                require(re.fullmatch(r"[A-Za-z0-9][a-zA-Z0-9._:/-]*(?:@sha256:[0-9a-f]{64})?", v[key]), key)
        if self.group(*RELAY):
            relay = {k.removeprefix("CIRNO_"): v[k] for k in RELAY}
            qq_web_proxy.Config.read(dict(relay, QQ_WEB_TARGET=v["CIRNO_UI_ADDRESS"]))
        if "COMPOSE_PROFILES" in v:
            require(v["COMPOSE_PROFILES"] == "qq-web" and RELAY[0] in v, "COMPOSE_PROFILES")
        doc = (DEPLOY/"compose.yaml").read_text("utf8")

        def uncomment(line):
            require(doc.count("# " + line) == 1, "请核对 Compose 模板")
            return doc.replace("# " + line, line)

        if "CIRNO_KOVI_PLUGIN_FILE" in v:
            anchor = "      - ./private/kovi.conf.toml:/app/kovi.conf.toml:ro\n"
            require(doc.count(anchor) == 1, "请核对 Kovi 挂载")
            doc = doc.replace(anchor, anchor + "      - ./private/kovi.plugin.toml:/app/kovi.plugin.toml:ro\n")
        if self.group("CIRNO_PORTAL_DIR", "CIRNO_PORTAL_UID"):
            path = local_path(v["CIRNO_PORTAL_DIR"], "CIRNO_PORTAL_DIR")
            require(path.parts[-2:] == (".cirno-console", "ipc"), "管理台只能挂载专用 IPC 目录")
            require(v["CIRNO_PORTAL_UID"] in ("0", "1000"), "CIRNO_PORTAL_UID")
            self.files["access/private/portal.uid"] = v["CIRNO_PORTAL_UID"] + "\n"
            doc = uncomment("- $" + "{CIRNO_PORTAL_DIR:?set dedicated console IPC directory}:/portal")
        if "CIRNO_JOURNAL_DIR" in v:
            path = local_path(v["CIRNO_JOURNAL_DIR"], "CIRNO_JOURNAL_DIR")
            require(path.parts[-2:] == (".cirno-journal", "ipc") and
                    str(path) != v.get("CIRNO_PORTAL_DIR"), "须使用独立 IPC 目录")
            doc = uncomment("CIRNO_JOURNAL_SOCKET: /journal/journal.sock")
            doc = uncomment("- $" + "{CIRNO_JOURNAL_DIR:?set dedicated journal IPC directory}:/journal:ro")
        self.files["compose.yaml"] = doc
        # No secret references, identities or service credentials reach interpolation.
        self.files[".env"] = "".join(f"{k}='{v[k]}'\n" for k in COMPOSE if k in v)

    def maintenance(self):
        v = self.values
        policy = self.read_toml("CIRNO_MAINTENANCE_FILE", None)
        if "CIRNO_MAINT_GROUP_ID" in v:
            key = "CIRNO_MAINT_GROUP_ID"
            policy["group_id"] = number(v[key], key)
        if "CIRNO_MAINT_NATURAL" in v:
            key = "CIRNO_MAINT_NATURAL"
            policy["natural"] = flag(v[key], key)
        if "CIRNO_MAINT_ALIASES" in v:
            policy["text_aliases"] = json_value(v["CIRNO_MAINT_ALIASES"])
        if "group_id" in policy:
            group = policy["group_id"]
            require(type(group) is int and 0 < group < 2**63, "CIRNO_MAINT_GROUP_ID")
        names = policy.get("text_aliases", [])
        require(isinstance(policy.get("natural", False), bool) and isinstance(names, list)
                and all(isinstance(n, str) and 1 <= len(n) <= 40 and n.strip() == n
                        and n.isprintable() and not re.search(r"[@＠]", n) for n in names),
                "请核对维护入口与提及别名")
        self.files["private/maintenance.toml"] = toml(policy)
        if self.group("CIRNO_SERVICE_USER", "CIRNO_SERVICE_HOME"):
            user = v["CIRNO_SERVICE_USER"]
            home = str(local_path(v["CIRNO_SERVICE_HOME"], "CIRNO_SERVICE_HOME"))
            require(re.fullmatch(r"[a-z_][a-z0-9_-]*", user) and user != "root" and home != "/root",
                    "维护服务须使用非特权用户")
            unit = (ROOT/"maintenance/cirno-maint.service").read_text("utf8")
            self.files["maintenance/cirno-maint.service"] = unit.replace("@HOME@", home).replace("@USER@", user)

    def web(self):
        v = self.values
        keys = ("CIRNO_WEB_HOST", "CIRNO_WEB_PORT", "CIRNO_WEB_NETWORK")
        if not any(k.startswith("CIRNO_WEB_") for k in v):
            return
        if "CIRNO_WEB_LOGIN_FILE" in v:
            require("CIRNO_WEB_USER" not in v and "CIRNO_WEB_PASSWORD_FILE" not in v,
                    "已有登录文件不能同时传入新账号或密码")
            cfg = self.read_json("CIRNO_WEB_LOGIN_FILE")
        else:
            user = self.need("CIRNO_WEB_USER")
            password = self.secret("CIRNO_WEB_PASSWORD_FILE")
            require(1 <= len(password) <= 256, "CIRNO_WEB_PASSWORD_FILE")
            salt = os.urandom(16)
            digest = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64*1024*1024)
            cfg = dict(user=user, salt=salt.hex(), hash=digest.hex())
        for key in keys:
            if key in v:
                cfg[key[10:].lower()] = number(v[key], key, limit=65536) if key.endswith("_PORT") else v[key]
        require(set(cfg) == {"user","salt","hash","host","port","network"}
                and isinstance(cfg["user"], str) and cfg["user"].strip()
                and re.fullmatch("[a-fA-F0-9]{32}", cfg["salt"])
                and re.fullmatch("[a-f0-9]{128}", cfg["hash"]), "管理台登录配置不完整")
        ip = ipaddress.IPv4Address(cfg["host"])
        network = ipaddress.IPv4Network(cfg["network"])
        qq_web_proxy.local_prefix(ip)
        require(ip in network and network.prefixlen >= 16 and type(cfg["port"]) is int
                and 1 <= cfg["port"] < 65536, "请检查管理台局域网地址、网段和端口")
        self.files["access/private/login.json"] = encode(cfg)

    def plugins(self):
        v = self.values
        folder = "addons/settings/"
        parts = ("CIRNO_PLATFORM", "CIRNO_SKLAND_FILE", "CIRNO_NETEASE_FILE", "CIRNO_POWER_FILE")
        cfg = None
        if "CIRNO_PLUGINS_FILE" in v:
            require(v.keys().isdisjoint(parts), "合并配置和独立插件配置只能选一种")
            cfg = self.read_json("CIRNO_PLUGINS_FILE")
        elif self.group(*parts):
            cfg = dict(owner=str(self.owner), platform=v["CIRNO_PLATFORM"],
                       sk=self.read_json(parts[1]), nc=self.read_json(parts[2]), cq=self.read_json(parts[3]))
        if cfg is not None:
            require(cfg["owner"] == str(self.owner) and isinstance(cfg["platform"], str)
                    and re.fullmatch(r"[\w.-]+", cfg["platform"])
                    and all(isinstance(cfg[k], dict) for k in ("sk", "nc", "cq")), "插件管理员或平台不匹配")
            sk, nc, cq = cfg["sk"], cfg["nc"], cfg["cq"]
            require(isinstance(sk["auto_sign_enabled"], bool)
                    and re.fullmatch(r"(?:[01]?[0-9]|2[0-3])", str(sk["auto_sign_hour"]))
                    and type(sk["auto_sign_delay"]) in (int, float) and sk["auto_sign_delay"] >= 0,
                    "森空岛定时配置无效")
            require(nc["admin_qqs"] == [str(self.owner)]
                    and cq.get("enable_private") is True and cq.get("allowed_groups") == []
                    and not cq.get("token_file"), "请核对插件收件人或先完成原有迁移")
            self.files[folder + "config.json"] = encode(cfg)
        if "CIRNO_SKLAND_SCAN_FILE" in v:
            app = self.read_json("CIRNO_SKLAND_SCAN_FILE")
            require(app["origin"] in ("https://as.hypergryph.com", "https://as.hypergryph.com/")
                    and re.fullmatch(r"[a-z0-9]{16}", app["appCode"]), "森空岛扫码配置无效")
            self.files[folder + "skland-scan-app"] = json.dumps(app, ensure_ascii=True)
        if "CIRNO_BLOG_HOST" in v or "CIRNO_PUBLIC_BLOG_FILE" in v:
            blog = self.read_json("CIRNO_PUBLIC_BLOG_FILE") if "CIRNO_PUBLIC_BLOG_FILE" in v else {}
            if "CIRNO_BLOG_HOST" in v:
                blog["host"] = v["CIRNO_BLOG_HOST"]
            host = blog["host"]
            require(set(blog) in ({"host"}, {"host","author","tag","label"})
                    and all(isinstance(s, str) and s and s.isprintable() and s == s.strip() for s in blog.values())
                    and len(host) <= 253 and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
                    and not host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
                    and ("author" not in blog or (re.fullmatch(r"[\w-]{1,64}", blog["author"], re.ASCII)
                        and max(len(blog["tag"]), len(blog["label"])) <= 80)), "公开博客配置无效")
            self.files[folder + "public-blog.json"] = encode(blog)
        if self.group("CIRNO_EMOJI_ENDPOINT", "CIRNO_EMOJI_BASE", "CIRNO_EMOJI_AUTH_FILE"):
            auth = self.read_json("CIRNO_EMOJI_AUTH_FILE", list)
            require(len(auth) == 2 and all(isinstance(s, str) and s.isprintable() and s.strip() for s in auth),
                    "表情网关授权文件无效")
            for field in ("endpoint", "base"):
                key = "CIRNO_EMOJI_" + field.upper()
                endpoint(v[key], key, internal=field == "endpoint")
                require(v[key].endswith("/"), key)
                self.files["private/emoji/" + field] = v[key] + "\n"
            self.files["private/emoji/auth.json"] = encode(auth)

    def publication(self):
        v = self.values
        folder = "maintenance/publish/"
        if "CIRNO_PUBLISH_DENY_FILE" in v:
            self.files["private/publish-deny.txt"] = self.linked("CIRNO_PUBLISH_DENY_FILE")
        if "CIRNO_WORKSHOP_DIR" in v:
            key = "CIRNO_WORKSHOP_DIR"
            require(local_path(v[key], key).name == "workshop-cirno", key)
            self.files[folder + "workshop.dir"] = v[key] + "\n"
        if self.group("CIRNO_GITHUB_OWNER", "CIRNO_GITHUB_PROJECT"):
            owner = v["CIRNO_GITHUB_OWNER"]
            require(re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", owner) and len(owner) <= 39,
                    "CIRNO_GITHUB_OWNER")
            project = v["CIRNO_GITHUB_PROJECT"]
            require(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,99}", project)
                    and not project.lower().endswith(".git"), "CIRNO_GITHUB_PROJECT")
            self.files[folder + "remote"] = f"ssh://git@ssh.github.com:443/{owner}/{project}.git\n"
        if self.group("CIRNO_COAUTHOR_ID", "CIRNO_COAUTHOR_LOGIN"):
            name = v["CIRNO_COAUTHOR_LOGIN"]
            key = "CIRNO_COAUTHOR_ID"
            require(re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", name) and len(name) <= 39
                    and name.casefold() != self.need("CIRNO_GITHUB_OWNER").casefold(), "CIRNO_COAUTHOR_LOGIN")
            self.files[folder + "cirno-github.json"] = encode(dict(id=number(v[key], key), login=name))
        if "CIRNO_PRIVATE_PROJECT" in v:
            name = v["CIRNO_PRIVATE_PROJECT"]
            require(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,99}", name)
                    and name.lower() != self.need("CIRNO_GITHUB_PROJECT").lower()
                    and not name.lower().endswith(".git"), "CIRNO_PRIVATE_PROJECT")
            self.files["maintenance/github-user/private-project.json"] = encode(name)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("init", "check", "render"))
    cli.add_argument("--env-file", type=Path, default=ROOT/".env")
    cli.add_argument("--standalone", action="store_true", help="使用独立运行的模板，不生成 Compose 配置")
    cli.add_argument("--out", type=Path, help="全新的私有目录，绝不覆盖原配置")
    args = cli.parse_args(argv)
    if (args.action == "render") != bool(args.out):
        cli.error("仅 render 需要 --out")
    try:
        if args.action == "init":
            dotfile.init(args.env_file, EXAMPLE)
            print("已创建空白配置，填写后请先运行 check。")
            return 0
        files = Settings(args.env_file, args.standalone).build()
        if args.out:
            dotfile.save(args.out, files, ROOT)
        print("已生成" if args.out else "已核验", len(files), "个配置文件，未启动任何服务。")
        if not args.standalone:
            missing = [name for path, name in (("access/private/login.json", "管理台登录"),
                       ("addons/settings/config.json", "插件"), ("private/emoji/auth.json", "表情网关"))
                       if path not in files]
            if missing:
                print("未生成，须另行保留或配置：" + "、".join(missing))
        return 0
    except Invalid as exc:
        print(exc, file=sys.stderr)
    except (OSError, KeyError, ValueError, TypeError, RuntimeError, OverflowError, AttributeError):
        print("配置无效、文件权限不足或目标已存在，请核对私有输入。", file=sys.stderr)
    return 2


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
