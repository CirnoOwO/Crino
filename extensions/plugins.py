import asyncio
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from datetime import datetime
from bridge import CONFIG, OWNER, ORIGIN, Context, Plain, Image, AstrMessageEvent, logger
from skland import Skland
from nc.main import NCMMPlugin, COMMANDS
from nc.client import reward_items, TERMINAL
from cq.main import CquElectricityPlugin
from cq.scheduler import BEIJING, LowBalanceAlert

HELP = ("琪露诺的私聊指令\n"
        "森空岛签到 · 森空岛状态 · /9 skd help\n"
        "网易签到 · 网易状态 · 网易记录 · 网易登录 · 网易通知 开/关\n"
        "电费 · 电费 刷新 · 电费 详情 · 电费 历史 · 电费 月报 · 电费 本轮 · 电费 提醒\n"
        "直接发指令，或在前面加 /9。")


def today_signs(runs):
    for r in runs:
        if r.get("command") != "sign":
            continue
        if r.get("status") in {"queued","running"}:
            return True
        when = r.get("finishedAt") or r.get("startedAt") or r.get("triggeredAt")
        if r.get("status") == "success" and when:
            if datetime.fromisoformat(when).astimezone().date() == datetime.now().date():
                return True
    return False


def normalize(raw):
    cmd = " ".join(raw.split()).lstrip("/").strip()
    if cmd.startswith("网易云"):
        cmd = "网易" + cmd[3:]
    if cmd.startswith("森空岛"):
        cmd = {"森空岛":"skdstatus","森空岛签到":"skd","森空岛状态":"skdstatus",
               "森空岛记录":"skdstatus","森空岛帮助":"skdhelp","森空岛解绑":"skdlogout"}.get(cmd,"skdhelp")
    if cmd.startswith("电费") and len(cmd)>2:
        cmd = "电费 " + cmd[2:].strip()
    return cmd


# Only the nominated daily sign-in can be switched. No job IDs, command,
# arguments, account or URL are accepted from the browser.
JOBS_PATH = Path("/state/periodic.json")
PLAN_PIN = Path("/state/daily-sign.sha256")
SCHEDULES = "/api/v1/schedules"


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_payload(row):
    return {k: row[k] for k in ("name", "cron", "command", "args", "overlapPolicy", "randomDelay")
            if k in row}


def plan_identity(row):
    return identity([row["id"], plan_payload(row)])


async def daily_plan(client):
    rows = await client.request("GET", SCHEDULES)
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        return None, "unavailable"
    matches = [x for x in rows if x.get("command") == "sign"]
    if len(matches) != 1:
        return None, "ambiguous"
    row = matches[0]
    if (row.get("args") not in ([], None) or type(row.get("enabled")) is not bool
            or not re.fullmatch(r"\d{1,2} \d{1,2} \* \* \*", str(row.get("cron", "")))):
        return None, "changed"
    if row.get("readOnly") is not False or row.get("source") != "file":
        return row, "readonly"
    if (not re.fullmatch(r"job-[a-f0-9]{16}", str(row.get("id", ""))) or not PLAN_PIN.is_file()
            or PLAN_PIN.read_text().strip() != plan_identity(row)):
        return row, "changed"
    if row.get("running") is not False or row.get("queued") != 0:
        return row, "busy"
    return row, ""


# NCMM runs one batch. Keep the raw account names, paths, UIDs and logs
# inside the plugin. Only the trusted router may select a QQ recipient.
def nc_key(uid):
    if not isinstance(uid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", uid):
        return None
    return identity(["ncmm", "uid", uid])[:24]


def nc_label(item):
    name = item.get("nickname")
    if (not isinstance(name, str) or not name.strip() or not name.isprintable()
            or re.search(r"(?i)cookie|token|passw|csrf|music_u|auth|://|\[cq:|[\\/]|\d{5,}|⚙", name)):
        return "网易云账号"
    return name.strip()[:48]


async def nc_roster(client):
    # The ordered config lists only active slots. The status cache can also
    # contain removed ones. Slot names alone cannot prove account identity.
    status = (await client.request("GET", "/api/v1/status"))["accountStatuses"]
    cfg = (await client.request("GET", "/api/v1/config"))["data"]["accounts"]
    if not isinstance(status, dict) or not isinstance(cfg, dict) or not isinstance(cfg.get("secondary", []), list):
        raise ValueError("invalid roster")
    names = ([cfg["main"]] if cfg.get("main") else []) + cfg.get("secondary", [])
    if any(not isinstance(slot, str) or not slot.strip() for slot in names):
        raise ValueError("invalid slot")
    out = []
    for slot in names:
        row = status.get(slot)
        if not isinstance(row, dict) or row.get("key") != slot:
            row = {}
        tag = nc_key(row.get("uid"))
        out.append((slot, dict(key=tag, name=nc_label(row), main=slot == cfg.get("main"))))
    counts = Counter(item["key"] for _, item in out)
    for _, item in out:
        if counts[item["key"]] != 1:
            item["key"] = None
    return out


def nc_when(stamp):
    if not isinstance(stamp, str):
        return None
    try:
        value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return value.astimezone(BEIJING) if value.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


def nc_rows(run, roster):
    """Reconcile on both slot and stable UID. Never use array index, nickname or batch success."""
    if run.get("command") != "sign" or run.get("status") not in TERMINAL:
        return []
    started = nc_when(run.get("triggeredAt") or run.get("startedAt"))
    ended = nc_when(run.get("finishedAt")) or started
    if not started or not ended:
        return []
    rows = reward_items(run)
    keys = Counter(nc_key(r.get("uid")) for r in rows)
    slots = Counter(r.get("account") for r in rows if isinstance(r.get("account"), str))
    current = dict(roster)
    output = []
    for item in rows:
        tag = nc_key(item.get("uid"))
        slot = item.get("account")
        if (not tag or keys[tag] != 1 or not isinstance(slot, str) or slots[slot] != 1
                or current.get(slot, {}).get("key") != tag):
            continue
        # A sibling account failing must never change this member's result.
        result = "unknown"
        if item.get("cookieKnown") is True and item.get("cookieValid") is False:
            result = "expired"
        elif item.get("signKnown") is True and type(item.get("signed")) is bool:
            result = "signed" if item["signed"] else "missed"
        def number(flag, field):
            n = item.get(field)
            return n if item.get(flag) is True and type(n) is int and 0 <= n < 2**63 else None
        output.append(dict(key=tag, name=current[slot]["name"], result=result,
                           start=int(started.timestamp()*1000), when=ended.strftime("%Y/%m/%d %H:%M"),
                           yunbei=number("yunbeiKnown", "yunbei"), growth=number("growthKnown", "growthToday")))
    return output


class AccountNCMM(NCMMPlugin):
    """One monitor for the existing plan, no extra schedule or account login."""
    def baseline(self, runs):
        if not self.state.get("initialized") or "routed" not in self.state:
            self.state["routed"] = {str(r["id"]): True for r in reversed(runs) if r.get("id")
                                    and r.get("command") == "sign" and r.get("status") in TERMINAL}
            self.state["initialized"] = True
            self.save()

    async def browse(self, keys, history):
        client = await self.get_client()
        roster = await nc_roster(client)
        want = {a["key"] for _, a in roster if a["key"] and a["key"] in keys}
        if not want:
            return []
        records, counts = [], Counter()
        for run in await client.runs():
            for row in nc_rows(run, roster):
                if row["key"] in want and counts[row["key"]] < (3 if history else 1):
                    records.append(row)
                    counts[row["key"]] += 1
        return records

    async def scan_reports(self):
        if not self.config.get("notifications_enabled", True):
            return
        client = await self.get_client()
        runs = await client.runs()
        if not self.config.get("notifications_enabled", True):
            return
        self.baseline(runs)
        ledger = self.state["routed"]
        roster = None
        for run in reversed(runs):
            rid = str(run.get("id") or "")
            if (not rid or run.get("command") != "sign" or run.get("status") not in TERMINAL
                    or ledger.get(rid) is True):
                continue
            if roster is None:
                roster = await nc_roster(client)
            if not self.config.get("notifications_enabled", True) or ledger is not self.state["routed"]:
                return
            marked = ledger.setdefault(rid, [])
            for row in nc_rows(run, roster):
                if row["key"] in marked:
                    continue
                if not self.config.get("notifications_enabled", True) or ledger is not self.state["routed"]:
                    return
                # Durable per-account barrier before handing a message to QQ.
                # An ambiguous send must not replay on restart or reassignment.
                marked.append(row["key"])
                self.save()
                try:
                    await self.context.send_message(ORIGIN, [
                        {"nc_report_v1": row, "ownerNotify": OWNER in self.state["subscribers"]}])
                except Exception:
                    logger.warning("NCMM private report delivery unconfirmed")
            if ledger is not self.state["routed"]:
                return
            # A completed batch may acquire a second result on a later poll.
            # Never resend a marked account while waiting for the other row.
            ended = nc_when(run.get("finishedAt") or run.get("startedAt") or run.get("triggeredAt"))
            if (ended and 0 <= (datetime.now(BEIJING) - ended).total_seconds() < 900
                    and (not roster or any(item["key"] not in marked for _, item in roster))):
                continue
            ledger[rid] = True
            self.save()
        # An empty or truncated page must not erase the deduplication history.
        if ledger is self.state["routed"] and len(ledger) > 512:
            recent = set(list(ledger)[-512:])
            recent.update(str(r["id"]) for r in runs if r.get("id"))
            if set(ledger) - recent:
                self.state["routed"] = {k: v for k, v in ledger.items() if k in recent}
                self.save()

    async def monitor(self):
        while True:
            try:
                await self.scan_reports()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("NCMM reporting unavailable; check the local service")
            await asyncio.sleep(max(30, min(600, int(self.config.get("poll_seconds", 60)))))


class Periodic:
    """Keep local switch overrides separate from plugin secrets and external schedules."""
    def __init__(self):
        self.lock = asyncio.Lock()
        self.version = 0
        self.flags = {
            "skland": dict(auto=bool(CONFIG["sk"]["auto_sign_enabled"]), report=True),
            "power": dict(auto=bool(CONFIG["cq"].get("auto_capture_enabled", True)),
                          report=bool(CONFIG["cq"].get("reminder_enabled", True))),
            "netease": dict(report=bool(CONFIG["nc"].get("notifications_enabled", True))),
        }
        if JOBS_PATH.exists():
            data = json.loads(JOBS_PATH.read_bytes())
            if (data.get("schema") != 1 or type(data.get("revision")) is not int
                    or set(data["switches"]) != set(self.flags)):
                raise ValueError("invalid periodic settings")
            for name, row in data["switches"].items():
                if set(row) != set(self.flags[name]) or any(type(v) is not bool for v in row.values()):
                    raise ValueError("invalid switch")
            self.flags = data["switches"]
            self.version = data["revision"]

    def local(self, plugin, field, value):
        updated = {k: dict(v) for k, v in self.flags.items()}
        updated[plugin][field] = value
        with tempfile.NamedTemporaryFile("w", dir=JOBS_PATH.parent, delete=False) as stream:
            path = Path(stream.name)
            try:
                json.dump(dict(schema=1, revision=self.version+1, switches=updated), stream)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(path, JOBS_PATH)
            finally:
                path.unlink(missing_ok=True)
        self.version += 1
        self.flags = updated

    async def status(self, app, plugin):
        row, why = None, ""
        result = dict(self.flags[plugin])
        if plugin == "netease":
            try:
                row, why = await asyncio.wait_for(daily_plan(await app.nc.get_client()), 2)
            except Exception:
                why = "unavailable"
            result["auto"] = row["enabled"] if row else None
        rev = identity([self.version, plugin, result, why, plan_identity(row) if row else None])[:24]
        return dict(result, ok=True, revision=rev, readOnly=bool(why), reason=why), row

    async def apply(self, app, request):
        op, name = request["op"], request["plugin"]
        base = {"plugin", "op", "owner", "bot"}
        if (name not in self.flags or request.get("owner") != OWNER
                or op not in ("getPeriodic", "setPeriodic")):
            return {"error":"任务请求无效"}
        if (name == "netease" and op == "getPeriodic" and request.get("accounts") is True
                and set(request) == base | {"accounts"}):
            roster = await nc_roster(await app.nc.get_client())
            return dict(ok=True, accounts=[row for _, row in roster],
                        reports=self.flags["netease"]["report"], ownerNotify=OWNER in app.nc.state["subscribers"])
        async with self.lock:
            state, row = await self.status(app, name)
            if op == "getPeriodic" and set(request) == base:
                return state
            field, enabled = request.get("field"), request.get("enabled")
            if (op != "setPeriodic" or set(request) != base | {"field", "enabled", "revision"}
                    or field not in ("auto", "report") or type(enabled) is not bool
                    or request.get("revision") != state["revision"]):
                return {"error":"任务状态已变化，请刷新后修改"}
            if field == "auto" and state["readOnly"]:
                return {"error":"计划当前不可编辑，请核对服务和任务来源"}
            if enabled == state[field]:
                return state
            if name == "netease" and field == "auto":
                client = await app.nc.get_client()
                await client.request("PUT", SCHEDULES + "/" + row["id"], dict(plan_payload(row), enabled=enabled))
            else:
                if name == "netease" and enabled:
                    # Suppress old reports accumulated during the opt-out.
                    runs = await (await app.nc.get_client()).runs()
                    app.nc.state["initialized"] = False
                    app.nc.baseline(runs)
                self.local(name, field, enabled)
                app.apply_flags()
            fresh, current = await self.status(app, name)
            if (fresh[field] != enabled or (name == "netease" and field == "auto" and
                    (not current or plan_identity(current) != plan_identity(row)))):
                return {"error":"任务回读不一致，请刷新核对"}
            return fresh


class Plugins:
    def __init__(self):
        self.ctx = Context()
        self.sk = Skland(self.ctx)
        self.nc = AccountNCMM(self.ctx, CONFIG['nc'])
        self.cq = CquElectricityPlugin(self.ctx, CONFIG['cq'])
        self.cq._allowed = lambda platform,group,origin: (platform==CONFIG["platform"] and not group and origin==ORIGIN)
        self.sk_task = None
        self.power_task = None
        self.power_alert = None
        self.power_wake = asyncio.Event()
        self.nc_lock = asyncio.Lock()
        self.periods = Periodic()
        self.sk.config = dict(CONFIG["sk"])
        self.nc.config = dict(CONFIG["nc"])
        self.apply_flags()

    def apply_flags(self):
        flags = self.periods.flags
        self.sk.config["auto_sign_enabled"] = flags["skland"]["auto"]
        self.sk.send_report = flags["skland"]["report"]
        self.nc.config["notifications_enabled"] = flags["netease"]["report"]
        if self.cq.scheduler:
            auto = flags["power"]["auto"]
            report = flags["power"]["report"]
            changed = self.cq.config.get("auto_capture_enabled") != auto or self.cq.scheduler.reminder_enabled != report
            self.cq.scheduler.reminder_enabled = report
            self.cq.scheduler.panel_alert = self.power_alert if report else None
            self.cq.config["auto_capture_enabled"] = auto
            # The original status command uses the task reference to show whether
            # collection is enabled. Report delivery has its own lifecycle.
            self.cq.task = self.power_task if auto else None
            if changed:
                self.power_wake.set()

    async def periodic(self, request):
        return await self.periods.apply(self, request)

    async def _power_step(self):
        scheduler = self.cq.scheduler
        if self.periods.flags["power"]["auto"]:
            await scheduler.tick()
            return scheduler.next_delay
        # A report may still use an existing sample or an explicit refresh.
        # Never start an automatic capture while that switch is off.
        if scheduler.reminder_enabled:
            now = datetime.now(BEIJING)
            day = now.date().isoformat()
            for room in scheduler.repo.monitored_rooms():
                scheduler.queue_low_balance(room, day, now=now)
            await scheduler.deliver(now=now)
            if scheduler.reminder_enabled and scheduler.panel_alert is not None:
                await scheduler.panel_alert.check(scheduler.allowed, now=now,
                                                   window_minutes=scheduler.capture_window_minutes)
        return 60

    async def _power_loop(self):
        while True:
            self.power_wake.clear()
            try:
                delay = await self._power_step()
            except Exception:
                delay = 60
                print("Periodic electricity check deferred", flush=True)
            try:
                await asyncio.wait_for(self.power_wake.wait(), max(1, delay))
            except asyncio.TimeoutError:
                pass

    async def _power_panel(self, data):
        path = await self.cq.dashboard.render(data)
        return Image.fromFileSystem(path)

    async def start(self, background=True):
        self.cq.config = dict(CONFIG["cq"])
        # Own a single loop even if capture starts off. Never start a second
        # scheduler when the administrator enables a task while online.
        self.cq.config['auto_capture_enabled']=False
        if not background:
            self.nc.ensure_monitor = lambda: None
        await self.cq.initialize()
        self.apply_flags()
        if background and self.cq.config.get('enable_private', True):
            self.power_alert = LowBalanceAlert(
                self.cq.service, CONFIG['platform'], OWNER, self._power_panel, self.ctx.send_message)
        if background:
            # Do not replay old reports on the initial data transfer.
            if not self.nc.state.get("cirno_migrated"):
                self.nc.state['initialized']=False
                self.nc.baseline(await (await self.nc.get_client()).runs())
                self.nc.state['cirno_migrated']=True
                self.nc.save()
            await self.nc.loaded()
            self.sk_task=asyncio.create_task(self.sk.run())
            self.power_task = asyncio.create_task(self._power_loop(), name="electricity-control")
            self.apply_flags()

    async def close(self):
        if self.power_task:
            self.power_task.cancel()
            await asyncio.gather(self.power_task, return_exceptions=True)
            self.cq.task = self.power_task = None
        if self.sk_task:
            self.sk_task.cancel()
            await asyncio.gather(self.sk_task,return_exceptions=True)
        await self.sk.close()
        await self.nc.terminate()
        await self.cq.terminate()

    async def command(self, raw, mid):
        cmd = normalize(raw)
        event = AstrMessageEvent(cmd,mid)
        if cmd.startswith("skd"):
            return [Plain(await self.sk.command(cmd))]
        if cmd in COMMANDS:
            async with self.nc_lock:
                if cmd == "网易签到":
                    client = await self.nc.get_client()
                    if today_signs(await client.runs()):
                        return [Plain("今日已完成或正在签到，不重复提交。发送 网易记录 查看详情。")]
                await self.nc.on_private(event)
                if cmd in ("网易状态", "网易通知 开") and not self.periods.flags["netease"]["report"]:
                    event.replies.append(Plain("管理台已关闭签到报告。订阅保留，暂不推送。"))
        elif cmd.startswith("电费") or cmd.split(" ",1)[0]=="electricity":
            await self.cq.electricity(event)
            if cmd.startswith(("电费 提醒", "electricity reminder")) and not self.periods.flags["power"]["report"]:
                event.replies.append(Plain("管理台已关闭低余额提醒，暂不推送。"))
        else:
            return [Plain(HELP)]
        return event.replies
