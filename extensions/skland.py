"""Personal Skland sign-in. Legacy state belongs exclusively to the configured owner."""
import asyncio
import base64
import io
import json
import os
import random
import re
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import qrcode

from bridge import CONFIG, ORIGIN, OUTBOX, OWNER, Plain
from sk.skland_api import SklandAPI

GAMES = {"arknights": "明日方舟", "endfield": "终末地"}
FILE = Path("/state/skland.json")
PEERS = FILE.with_name("skland-friends")
APP_FILE = Path("/settings/skland-scan-app")
LOCAL = ZoneInfo("Asia/Shanghai")
# Only the app's own confirmation page is rendered. Never fetch a URL from a message.
CREATE = "/general/v1/gen_scan/login"
STATUS = "/general/v1/scan_status"
COMPLETE = "/user/auth/v1/token_by_scan_code"
CODE_TTL = 120
HELP = ("森空岛个人签到指令\n"
        "/9 skd 绑定 08:30  私聊扫码，时间可省略\n"
        "/9 skd 时间 08:30  修改每天的签到时间（北京时间）\n"
        "/9 skd  手动签到\n/9 skd status  查看自己的记录\n"
        "/9 skd 取消  取消扫码或解绑\n/9 skd 解绑  解除自己的绑定\n"
        "只扫自己在本私聊申请的码，不要发送密码、验证码或登录凭据。")
UNBOUND = "还没有绑定你的森空岛。请在好友私聊发送「/9 skd 绑定 08:30」，用森空岛 App 扫码。时间可以省略。"
UNAVAILABLE = "森空岛扫码暂时不可用，请稍后重试。原绑定不变，请勿发送登录凭据。"
INVALID = "森空岛接口暂时不可用或登录已失效。请先查状态，需要换号时私聊发送「/9 skd 换绑」。"
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d", re.ASCII)


def valid_id(value):
    return (isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value)
            and int(value) < 1 << 63)


def clock_now():
    return datetime.now(LOCAL)


def write_private(path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("private state path")
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as stream:
        tmp = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def save(data):
    write_private(FILE, data)


def friend_path(bot, actor):
    if (not all(valid_id(x) for x in (bot, actor, OWNER))
            or len({bot, actor, OWNER}) != 3):
        raise ValueError("invalid friend binding")
    return PEERS / f"{bot}-{OWNER}-{actor}.json"


def friend_data(bot, actor):
    path = friend_path(bot, actor)
    if PEERS.is_symlink() or path.is_symlink():
        raise ValueError("invalid binding path")
    if not path.is_file():
        return {}
    entry = json.loads(path.read_text(encoding="utf8"))
    if (entry.get("scope") != [bot, OWNER, actor] or not isinstance(entry.get("binding"), dict)):
        raise ValueError("invalid binding scope")
    return entry["binding"]


def render_qr(data):
    sid = data["scanId"]
    if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{32}", sid):
        raise ValueError("unexpected scan id")
    if data.get("scanUrl") != "hypergryph://scan_login?scanId=" + sid:
        raise ValueError("unexpected QR format")
    image = io.BytesIO()
    qrcode.make(data["scanUrl"]).save(image, format="PNG")
    return sid, {"image": base64.b64encode(image.getvalue()).decode("ascii")}


async def scan_api(route, value):
    origin, app = scanner_setup()
    async with httpx.AsyncClient(base_url=origin, timeout=12, trust_env=False,
                                follow_redirects=False) as client:
        if route == STATUS:
            resp = await client.get(STATUS, params={"scanId": value})
        elif route == CREATE:
            resp = await client.post(CREATE, json={"appCode": app})
        elif route == COMPLETE:
            resp = await client.post(COMPLETE, json={"scanCode": value})
        else:
            raise ValueError("unknown scan action")
        if resp.status_code != 200:
            raise ValueError("provider unavailable")
        result = resp.json()
        if not isinstance(result, dict) or type(result.get("status")) is not int:
            raise ValueError("invalid provider response")
        return result


def scanner_setup():
    """Use the login origin and public client identifier installed from the existing SDK."""
    if not APP_FILE.is_file() or APP_FILE.is_symlink():
        raise ValueError("missing provider setup")
    data = json.loads(APP_FILE.read_text(encoding="ascii"))
    origin = httpx.URL(data["origin"])
    app = data["appCode"]
    if (origin.scheme != "https" or origin.host != "as.hypergryph.com"
            or origin.port is not None or origin.userinfo or origin.raw_path != b"/"
            or origin.fragment or not re.fullmatch(r"[a-z0-9]{16}", app)):
        raise ValueError("invalid provider setup")
    return origin, app


def packet(key, kind, *parts):
    bot, actor = key
    return [{"skd_v2": kind, "bot": bot, "member": actor}, *parts]


async def relay(key, kind, message=None):
    """Only Rust can authorize the current friend or send to their verified private session."""
    done = asyncio.get_running_loop().create_future()
    parts = packet(key, kind, *([Plain(message)] if message else []))
    try:
        await asyncio.wait_for(OUTBOX.put((parts, done)), 8)
        return await asyncio.wait_for(done, 40) is True
    except (TimeoutError, OSError):
        done.cancel()
        return False


class PlayerBinding:
    def __init__(self, key=None):
        self.key = key
        self.config = CONFIG["sk"]
        self.user = json.loads(FILE.read_text()) if key is None else friend_data(*key)
        self.api = SklandAPI()

    def commit(self, data):
        if self.key is None:
            save(data)
        elif data:
            bot, actor = self.key
            write_private(friend_path(bot, actor), {"scope": [bot, OWNER, actor], "binding": data})
        else:
            friend_path(*self.key).unlink(missing_ok=True)
        self.user = data

    def when(self):
        return self.user.get("at") or f"{int(self.config['auto_sign_hour']):02}:00"

    def status(self, auto=True):
        if not self.user.get("token"):
            return UNBOUND
        lines = ["森空岛签到记录"]
        for code, label in GAMES.items():
            day = self.user.get("last_sign", {}).get(code)
            lines.append(f"{label}  {day or '暂无记录'}")
        if auto and self.config["auto_sign_enabled"]:
            lines.append(f"每天 {self.when()} 自动签到（北京时间）")
        else:
            lines.append("自动签到已暂停")
        if self.key is not None:
            lines.append("私聊「/9 skd 时间 08:30」可改时间。")
        return "\n".join(lines)

    async def bindings(self, token):
        auth = await self.api.get_authorization(token)
        cred = await self.api.get_credential(auth)
        games = await self.api.get_binding_list(cred)
        return cred, [b for b in games if b.app_code in GAMES]

    async def sign(self, prepared=None, auto=True):
        today = clock_now().date().isoformat()
        user = self.user
        if not user.get("token"):
            return UNBOUND
        signed = user.setdefault("last_sign", {})
        games = user.get("games") or GAMES
        if all(signed.get(k) == today for k in games):
            return "今天已签过，不重复提交。\n" + self.status(auto)
        cred, bindings = prepared or await self.bindings(user["token"])
        if not bindings:
            return "未发现绑定游戏，未更改原账号。"
        user["games"] = sorted({b.app_code for b in bindings})
        user["nickname"] = bindings[0].nickname
        self.commit(user)
        lines = ["森空岛签到结果"]
        if self.config.get("show_player_name") and user["nickname"]:
            lines.append(user["nickname"])
        for code, label in GAMES.items():
            selected = [b for b in bindings if b.app_code == code]
            if not selected:
                continue
            if signed.get(code) == today:
                lines.append(label+" 今天已签过")
                continue
            try:
                results = []
                for b in selected:
                    if code == "arknights":
                        results.append(await self.api.sign_arknights(cred, b))
                    else:
                        results.extend(await self.api.sign_endfield(cred, b))
                if results and all(self.api._is_signed_today(r) for r in results):
                    signed[code] = today
                    self.commit(user)
                    rewards = [str(a) for r in results for a in (r.awards or [])]
                    lines.append(label+" 已签到 "+ "、".join(rewards))
                else:
                    lines.append(label+" 未能确认签到，请检查登录或稍后重试。")
            except Exception:
                lines.append(label+" 请求未完成，请稍后检查。")
        return "\n".join(lines)

    async def checked_sign(self, prepared=None, auto=True):
        try:
            return await asyncio.wait_for(self.sign(prepared, auto), 105)
        except Exception:
            return INVALID


class Skland(PlayerBinding):
    def __init__(self, context):
        super().__init__()
        self.ctx = context
        self.send_report = True
        self.lock = asyncio.Lock()
        self.locks = {}
        self.scans = {}
        self.issuing = {}
        self.removals = {}
        self.pending = {}
        self.slots = asyncio.Semaphore(4)

    @asynccontextmanager
    async def account(self, key):
        if key[1] == OWNER:
            async with self.lock:
                yield self
        else:
            async with self.locks.setdefault(key, asyncio.Lock()):
                peer = PlayerBinding(key)
                peer.config = self.config
                try:
                    yield peer
                finally:
                    await peer.api.close()

    async def command(self, cmd):
        # The legacy CLI is local and owner-only. No binding material over a text command.
        async with self.lock:
            if cmd == "skd":
                return await self.checked_sign()
            if cmd in ("skdstatus", "skdusers"):
                return self.status()
            return HELP

    @staticmethod
    def parse(req):
        keys = {"op", "owner", "bot", "member", "id", "private", "action", "time", "auto"}
        if (set(req) != keys or req["op"] != "skd_v2" or req["owner"] != OWNER
                or type(req["id"]) is not int or type(req["private"]) is not bool
                or type(req["auto"]) is not bool):
            raise ValueError("bad sign-in request")
        bot, uid, action, at = req["bot"], req["member"], req["action"], req["time"]
        if not valid_id(bot) or not valid_id(uid) or bot in (uid, OWNER):
            raise ValueError("invalid personal scope")
        if action not in ("sign","status","help","private","bad","denied","bind","replace",
                          "when","cancel","remove","confirm"):
            raise ValueError("invalid action")
        if not req["private"] and action not in ("sign","status","help","private","bad"):
            raise ValueError("private action")
        if (not isinstance(at, str) or at and (action not in ("when","bind","replace")
                or not CLOCK.fullmatch(at)) or action == "when" and not at):
            raise ValueError("invalid time")
        return (bot, uid), action, at

    async def answer(self, req, respond):
        """Issue login challenges only after an authenticated private user has requested one."""
        key, action, at = self.parse(req)
        async def say(text):
            return await respond(packet(key, "reply", Plain(text)))
        if action == "help":
            return await say(HELP)
        if action == "private":
            return await say("森空岛绑定、改时间和解绑只在本人好友私聊办理。请私聊发「/9 skd help」。")
        if action == "denied":
            return await say("森空岛扫码绑定已暂停。请勿发送密码、验证码或登录凭据。")
        if action == "bad":
            return await say("森空岛指令未执行。请发「/9 skd help」查看用法。时间用北京时间的时和分，请勿发送任何登录凭据。")
        now = time.monotonic()
        self.removals = {k:v for k,v in self.removals.items() if v>now}
        if action in ("remove","confirm","cancel"):
            self.issuing.pop(key, None)
            pending = self.scans.pop(key, None)
            if pending:
                pending.cancel()
            if action == "cancel":
                self.removals.pop(key, None)
                return await say("森空岛待确认的扫码和解绑已取消。已生效的绑定不变。")
            if action == "remove":
                self.removals[key] = now + 90
                return await say("只会删除你自己的森空岛登录和本地签到记录。请在九十秒内私聊发「/9 skd 确认解绑」，或发「/9 skd 取消」。")
            if self.removals.pop(key, 0) <= now:
                return await say("没有待确认的森空岛解绑。请先私聊发「/9 skd 解绑」。")
            async with self.account(key) as acc:
                acc.commit({})
            return await say("已清除你在本机器人的森空岛绑定和定时签到记录。")
        if action in ("bind","replace"):
            self.removals.pop(key, None)
            if key in self.issuing or key in self.scans:
                return await say("森空岛已在等你扫码。需要换码请先发「/9 skd 取消」。")
            # Issuance and the QQ delivery receipt can both race a cancel or a new request.
            marker = self.issuing[key] = object()
            try:
                async with self.account(key) as acc:
                    if self.issuing.get(key) is not marker:
                        return
                    if action == "bind" and acc.user.get("token"):
                        return await say("已经绑定了你的森空岛。换号请私聊发「/9 skd 换绑」，原账号在新绑定成功前保留。")
                    at = at or acc.when()
                try:
                    start = time.monotonic()
                    response = await scan_api(CREATE, None)
                    if response["status"] != 0:
                        raise ValueError("unavailable")
                    sid, image = render_qr(response["data"])
                except Exception:
                    if self.issuing.get(key) is marker:
                        return await say(UNAVAILABLE)
                    return
                if self.issuing.get(key) is not marker:
                    return
                text = (f"森空岛个人绑定 · 每天 {at}（北京时间）\n"
                        "请用森空岛 App 扫本条二维码并确认登录，约两分钟内有效。只扫你本人申请的码，不要转发。\n"
                        "授权后机器人将在私有服务器保存登录凭据，用于签到和私聊通知。"
                        "自动签到开启时会立即尝试一次。私聊「/9 skd 解绑」可删除绑定。")
                delivered = await respond(packet(key, "reply", Plain(text), image))
                if delivered and self.issuing.get(key) is marker:
                    self.scans[key] = asyncio.create_task(self.watch(key, sid, start+CODE_TTL, at))
            finally:
                if self.issuing.get(key) is marker:
                    self.issuing.pop(key, None)
            return
        async with self.account(key) as acc:
            if not acc.user.get("token"):
                text = UNBOUND
            elif action == "when":
                if key in self.issuing or key in self.scans:
                    text = "请先完成或取消森空岛扫码，再改时间。"
                else:
                    acc.commit(dict(acc.user, at=at))
                    text = f"你的森空岛签到时间已设为每天 {at}（北京时间）。今天已经签到就不会重复提交。"
                    if not self.config["auto_sign_enabled"] or not req["auto"]:
                        text += "\n自动签到已暂停，恢复后按此时间运行。"
            elif action == "status":
                text = acc.status(req["auto"])
            else:
                text = await acc.checked_sign(auto=req["auto"])
        return await say(text)

    async def complete_binding(self, key, code, at):
        if not await relay(key, "mayBind"):
            return
        response = await scan_api(COMPLETE, code)
        if response["status"] != 0:
            raise ValueError("not authorized")
        grant = response["data"]["token"]
        if not isinstance(grant, str) or not grant:
            raise ValueError("empty login")
        async with self.account(key) as acc:
            prepared = await asyncio.wait_for(acc.bindings(grant), 45)
            if not prepared[1]:
                return await relay(key, "binding", "森空岛未发现支持的游戏角色，原绑定不变。")
            if not await relay(key, "mayBind") or self.scans.get(key) is not asyncio.current_task():
                return
            data = {"last_sign": {}, "at": at}
            data["token"] = grant
            acc.commit(data)
            note = (f"森空岛已绑定到你本人。每天 {at}（北京时间），"
                    "可私聊发送「/9 skd 时间 08:30」调整。")
            if not self.config["auto_sign_enabled"] or not await relay(key, "maySign"):
                return await relay(key, "binding", note + "\n自动签到暂未执行，私聊「/9 skd status」查看记录。")
            acc.commit(dict(acc.user, auto_day=clock_now().date().isoformat()))
            result = await acc.checked_sign(prepared)
            if self.send_report and await relay(key, "mayReport"):
                return await relay(key, "joined", note + "\n" + result)
            return await relay(key, "binding", note + "\n已尝试签到，私聊「/9 skd status」查看记录。")

    async def watch(self, key, sid, expiry, at):
        try:
            while time.monotonic() < expiry:
                await asyncio.sleep(4)
                if time.monotonic() >= expiry:
                    break
                status = await scan_api(STATUS, sid)
                if status["status"] in (100,101):
                    continue
                if status["status"] == 0 and time.monotonic() < expiry:
                    result = status["data"]["scanCode"]
                    if not isinstance(result, str) or not result:
                        raise ValueError("empty approval")
                    await self.complete_binding(key, result, at)
                    return
                if status["status"] != 102:
                    raise ValueError("approval declined")
                break
            await relay(key, "binding", "森空岛二维码已过期。需要时请重新申请，不要发送登录凭据。")
        except Exception:
            await relay(key, "binding", "这次森空岛绑定未能确认。请先私聊发「/9 skd status」核对，切勿发送登录凭据。")
        finally:
            if self.scans.get(key) is asyncio.current_task():
                self.scans.pop(key, None)

    async def daily(self):
        # The original owner schedule retains its jitter until the owner picks a time.
        while True:
            now = clock_now()
            target = now.replace(hour=int(self.config["auto_sign_hour"]),minute=0,second=0,microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep((target-now).total_seconds()+random.uniform(0,self.config["auto_sign_delay"]))
            if not self.config["auto_sign_enabled"] or not self.user.get("token"):
                continue
            if isinstance(self.user, dict) and self.user.get("at"):
                continue
            result = await self.command("skd")
            if not self.send_report:
                continue
            try:
                await self.ctx.send_message(ORIGIN,[Plain(result)])
            except Exception:
                print("Skland notification unavailable",flush=True)

    @staticmethod
    def due(user, now):
        return (bool(user.get("token")) and user.get("at") == now.strftime("%H:%M")
                and user.get("auto_day") != now.date().isoformat())

    async def trigger(self, key, now):
        try:
            async with self.slots:
                async with self.account(key) as acc:
                    if not self.config["auto_sign_enabled"] or not self.due(acc.user, now):
                        return
                    if key[1] != OWNER and not await relay(key, "maySign"):
                        return
                    if not self.config["auto_sign_enabled"] or clock_now().date()!=now.date():
                        return
                    day = now.date().isoformat()
                    acc.commit(dict(acc.user, auto_day=day))
                    known = acc.user.get("games") or GAMES
                    if all(acc.user.get("last_sign", {}).get(k)==day for k in known):
                        return
                    result = await acc.checked_sign()
                    if not self.send_report:
                        return
                    if key[1] == OWNER:
                        await self.ctx.send_message(ORIGIN, [Plain(result)])
                    else:
                        await relay(key, "report", result)
        except Exception:
            print("Personal sign-in or private delivery unavailable",flush=True)

    def tick(self, now):
        if not self.config["auto_sign_enabled"]:
            return
        def start(key):
            if key not in self.pending:
                task = asyncio.create_task(self.trigger(key, now))
                self.pending[key] = task
                task.add_done_callback(lambda done: self.pending.pop(key, None))
        if self.due(self.user, now):
            start((None, OWNER))
        if not PEERS.is_dir() or PEERS.is_symlink():
            return
        for path in PEERS.glob("*.json"):
            try:
                bot, admin, actor = path.stem.split("-")
                if admin == OWNER and path == friend_path(bot, actor) and self.due(friend_data(bot, actor), now):
                    start((bot, actor))
            except (ValueError, OSError, KeyError, TypeError, AttributeError):
                print("Skipped unreadable personal sign-in binding",flush=True)

    async def run(self):
        default = asyncio.create_task(self.daily())
        try:
            while True:
                now = clock_now()
                try:
                    self.tick(now)
                except (OSError, ValueError):
                    print("Unable to read personal schedules",flush=True)
                done, _ = await asyncio.wait([default],timeout=60-now.second)
                if done:
                    await default
                    return
        finally:
            default.cancel()
            await asyncio.gather(default,return_exceptions=True)

    async def close(self):
        self.issuing.clear()
        tasks = [*self.scans.values(), *self.pending.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.api.close()
