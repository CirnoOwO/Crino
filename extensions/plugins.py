import asyncio
from datetime import datetime
from bridge import CONFIG, OWNER, ORIGIN, Context, Plain, Image, AstrMessageEvent
from skland import Skland
from nc.main import NCMMPlugin, COMMANDS
from cq.main import CquElectricityPlugin
from cq.scheduler import LowBalanceAlert

HELP = ("琪露诺的私聊指令\n"
        "森空岛签到 · 森空岛状态 · /skdhelp\n"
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


class Plugins:
    def __init__(self):
        self.ctx = Context()
        self.sk = Skland(self.ctx)
        self.nc = NCMMPlugin(self.ctx, CONFIG['nc'])
        self.cq = CquElectricityPlugin(self.ctx, CONFIG['cq'])
        self.cq._allowed = lambda platform,group,origin: (platform==CONFIG["platform"] and not group and origin==ORIGIN)
        self.sk_task = None
        self.nc_lock = asyncio.Lock()

    async def _power_panel(self, data):
        path = await self.cq.dashboard.render(data)
        return Image.fromFileSystem(path)

    async def start(self, background=True):
        self.cq.config = dict(CONFIG["cq"])
        if not background:
            self.cq.config['auto_capture_enabled']=False
            self.nc.ensure_monitor = lambda: None
        await self.cq.initialize()
        if (background and self.cq.task is not None and self.cq.scheduler.reminder_enabled
                and self.cq.config.get('enable_private', True)):
            self.cq.scheduler.panel_alert = LowBalanceAlert(
                self.cq.service, CONFIG['platform'], OWNER, self._power_panel, self.ctx.send_message)
        if background:
            # Do not replay old reports on the initial data transfer.
            if not self.nc.state.get("cirno_migrated"):
                self.nc.state['initialized']=False
                self.nc.baseline(await (await self.nc.get_client()).runs())
                self.nc.state['cirno_migrated']=True
                self.nc.save()
            await self.nc.loaded()
            if self.sk.config["auto_sign_enabled"]:
                self.sk_task=asyncio.create_task(self.sk.daily())

    async def close(self):
        if self.sk_task:
            self.sk_task.cancel()
            await asyncio.gather(self.sk_task,return_exceptions=True)
        await self.sk.api.close()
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
        elif cmd.startswith("电费") or cmd.split(" ",1)[0]=="electricity":
            await self.cq.electricity(event)
        else:
            return [Plain(HELP)]
        return event.replies
