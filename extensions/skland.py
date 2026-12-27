"""Private owner binding. The status command never calls the sign-in endpoint."""
import asyncio
import json
import os
import random
from datetime import datetime, timedelta
from pathlib import Path

from bridge import CONFIG, ORIGIN, Plain
from sk.skland_api import SklandAPI

GAMES = {"arknights": "明日方舟", "endfield": "终末地"}
FILE = Path("/state/skland.json")


def save(data):
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.chmod(0o600)
    tmp.replace(FILE)


class Skland:
    def __init__(self, context):
        self.ctx = context
        self.config = CONFIG["sk"]
        self.send_report = True
        self.api = SklandAPI()
        self.lock = asyncio.Lock()
        self.user = json.loads(FILE.read_text())

    def status(self):
        if not self.user.get("token"):
            return "还没绑定森空岛。发送 /skdlogin 查看用法。"
        lines = ["森空岛签到记录"]
        for code, label in GAMES.items():
            day = self.user.get("last_sign", {}).get(code)
            lines.append(f"{label}  {day or '暂无记录'}")
        if self.config["auto_sign_enabled"]:
            lines.append(f"每日 {int(self.config['auto_sign_hour']):02}:00 自动签到（北京时间）")
        return "\n".join(lines)

    async def bindings(self, token):
        auth = await self.api.get_authorization(token)
        cred = await self.api.get_credential(auth)
        games = await self.api.get_binding_list(cred)
        return cred, [b for b in games if b.app_code in GAMES]

    async def sign(self, token=None):
        today = datetime.now().date().isoformat()
        user = {"token":token, "last_sign":{}} if token else self.user
        if not user.get("token"):
            return self.status()
        signed = user.setdefault("last_sign", {})
        if all(signed.get(k) == today for k in GAMES):
            return "今天已签过，不重复提交。\n" + self.status()
        cred, bindings = await self.bindings(user["token"])
        if not bindings:
            return "未发现绑定游戏，未更改原账号。"
        user["nickname"] = bindings[0].nickname
        self.user = user
        save(user)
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
                results=[]
                for b in selected:
                    if code == "arknights":
                        results.append(await self.api.sign_arknights(cred,b))
                    else:
                        results.extend(await self.api.sign_endfield(cred,b))
                if results and all(self.api._is_signed_today(r) for r in results):
                    signed[code] = today
                    save(user)
                    rewards = [str(a) for r in results for a in (r.awards or [])]
                    lines.append(label+" 已签到 "+ "、".join(rewards))
                else:
                    lines.append(label+" 未能确认签到，请检查登录或稍后重试。")
            except Exception:
                lines.append(label+" 请求未完成，请稍后检查。")
        return "\n".join(lines)

    async def command(self, cmd):
        async with self.lock:
            name, _, arg = cmd.partition(" ")
            if name == "skdhelp":
                return "/skd 签到\n森空岛状态 查本地记录\n/skdlogin 绑定\n/skdlogout 解绑"
            if name in ("skdstatus","skdusers"):
                return self.status()
            if name == "skdlogout":
                self.user = {}
                save({})
                return "已解除本机器人上的森空岛绑定。"
            if name == "skdlogin" and not arg:
                return "在鹰角通行证获取登录凭据后，仅在管理员私聊使用 /skdlogin <content>。不要向群聊或其他人发送凭据。"
            if name not in ("skd","skdlogin"):
                return "发送 /skdhelp 查看森空岛指令。"
            try:
                return await self.sign(arg if name == "skdlogin" else None)
            except Exception:
                return "森空岛接口暂时不可用或登录已失效，请稍后重试或重新绑定。"

    async def daily(self):
        while True:
            now = datetime.now()
            target = now.replace(hour=int(self.config["auto_sign_hour"]),minute=0,second=0,microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep((target-now).total_seconds()+random.uniform(0,self.config["auto_sign_delay"]))
            if not self.config["auto_sign_enabled"] or not self.user.get("token"):
                continue
            result = await self.command("skd")
            if not self.send_report:
                continue
            try:
                await self.ctx.send_message(ORIGIN,[Plain(result)])
            except Exception:
                print("Skland notification unavailable",flush=True)
