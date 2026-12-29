"""Run offline inside the plugin image, with a read-only state directory."""
import asyncio
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from pathlib import Path
import plugins
from plugins import Plugins, normalize, today_signs
from bridge import Context, OWNER, ORIGIN, OUTBOX, Plain
from skland import Skland


class Electricity(unittest.TestCase):
    def test_low_balance_reminders(self):
        # This self-test owns its event loop and a temporary database.
        from cq.scheduler import test_low_balance
        self.assertTrue(__debug__, "Low balance checks require Python assertions")
        test_low_balance()


class NCReports(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = Plugins()
        self.nc = self.app.nc
        self.nc.state = {"initialized": True, "seen": {}, "subscribers": {OWNER: ORIGIN}}
        self.nc.config["notifications_enabled"] = True
        self.nc.save = lambda: None
        self.nc.context.send_message = AsyncMock(return_value=True)
        self.addAsyncCleanup(self.app.sk.api.close)
        self.status = {slot:dict(key=slot, nickname=name, uid=uid) for slot,name,uid in
                       (("left","白雪","5"),("right","晚风","6"))}
        self.runs = []
        async def fetch(method, path):
            self.assertEqual(method, "GET")
            if path == "/api/v1/status":
                return dict(accountStatuses=self.status)
            self.assertEqual(path, "/api/v1/config")
            return dict(data=dict(accounts=dict(main="left",secondary=["right"])))
        self.client = SimpleNamespace(request=fetch, runs=AsyncMock(return_value=self.runs))
        self.nc.get_client = AsyncMock(return_value=self.client)

    def batch(self, label="sample"):
        def entry(k, success):
            row = dict(self.status[k],signed=success,signKnown=True,yunbeiKnown=True,
                       nickname="ignored",yunbei=7,secretDetail="not for QQ")
            row["account"] = row.pop("key")
            return row
        from datetime import timezone
        stamp = datetime(2026, 1, 1, 1, 2, 3, tzinfo=timezone.utc)
        return dict(id=label,command="sign",status="failed",triggeredAt=stamp.isoformat(),
                    rewards=[entry("right",False),entry("left",True)])

    async def test_roster_has_only_safe_labels(self):
        self.status["old"] = dict(uid="9",nickname="expired")
        req=dict(op="getPeriodic",plugin="netease",owner=OWNER,bot="1",accounts=True)
        reply=await self.app.periodic(req)
        self.assertTrue(reply["ok"] and reply["ownerNotify"])
        rows=reply["accounts"]
        self.assertEqual([r["name"] for r in rows],["白雪","晚风"])
        self.assertEqual([r["main"] for r in rows],[True,False])
        self.assertTrue(all(set(row)=={"key","name","main"} and len(row["key"])==24 for row in rows))
        self.status["right"]["uid"]="5"
        self.assertFalse(any(r["key"] for r in (await self.app.periodic(req))["accounts"]))

    async def test_split_record_and_signals(self):
        run=self.batch()
        roster=await plugins.nc_roster(self.client)
        rows=plugins.nc_rows(run,roster)
        self.assertEqual([(r["name"],r["result"]) for r in rows],[("晚风","missed"),("白雪","signed")])
        self.assertNotIn("not for QQ",str(rows))
        self.assertNotIn("right",str(rows))
        self.assertEqual(rows[0]["when"],"2026/01/01 09:02")
        run["rewards"][0].update(cookieKnown=True,cookieValid=False)
        run["rewards"][1]["signKnown"]=False
        self.assertEqual([r["result"] for r in plugins.nc_rows(run,roster)],["expired","unknown"])
        run["status"]="running"
        self.assertFalse(plugins.nc_rows(run,roster))

    async def test_replace_rename_and_duplicates(self):
        record=self.batch()
        self.status["left"].update(nickname="新名字")
        self.status["right"]["uid"]="8"
        roster=await plugins.nc_roster(self.client)
        rows=plugins.nc_rows(record,roster)
        self.assertEqual([r["name"] for r in rows],["新名字"])
        record["rewards"].append(dict(record["rewards"][-1]))
        self.assertFalse(plugins.nc_rows(record,roster))
        self.assertIsNone(plugins.nc_key(None))
        self.assertIsNone(plugins.nc_key(" "))
        self.assertEqual(plugins.nc_label({"nickname":"[CQ:at]"}),"网易云账号")

    async def test_account_history(self):
        self.runs.extend(self.batch(n) for n in "abcd")
        key=plugins.nc_key("6")
        result=await self.nc.browse([key],True)
        self.assertEqual(len(result),3)
        self.assertEqual(len(await self.nc.browse([key],False)),1)
        self.assertEqual({r["key"] for r in result},{key})
        self.assertNotIn("白雪",str(result))
        self.assertFalse(await self.nc.browse([plugins.nc_key("7")],True))

    async def test_ncmm_monitor(self):
        self.runs.append(self.batch("before"))
        await self.nc.scan_reports()
        self.nc.context.send_message.assert_not_awaited()
        item=self.batch()
        item["rewards"]={"accounts":item["rewards"]}
        self.runs.insert(0,item)
        for _ in range(2):
            with patch("nc.main.asyncio.sleep",side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await self.nc.monitor()
        calls=self.nc.context.send_message.await_args_list
        self.assertEqual(len(calls),2)
        self.assertEqual({x.args[1][0]["nc_report_v1"]["key"] for x in calls},
                         {plugins.nc_key("5"),plugins.nc_key("6")})
        self.assertTrue(all(x.args[0]==ORIGIN and len(x.args[1])==1 and len(x.args[1][0])==2 for x in calls))
        self.assertTrue(self.nc.state["routed"]["sample"])

    async def test_owner_mute_and_partial_retry(self):
        record=self.batch()
        self.nc.baseline([])
        self.nc.state["subscribers"].clear()
        self.runs.append(record)
        self.nc.state["routed"]["sample"]=[plugins.nc_key("6")]
        await self.nc.scan_reports()
        self.nc.context.send_message.assert_awaited_once()
        msg=self.nc.context.send_message.await_args.args[1][0]
        self.assertFalse(msg["ownerNotify"])
        self.assertEqual(msg["nc_report_v1"]["key"],plugins.nc_key("5"))

    async def test_disabled_and_ambiguous_ack(self):
        self.nc.baseline([])
        self.nc.config["notifications_enabled"]=False
        self.runs.append(self.batch("disabled"))
        await self.nc.scan_reports()
        self.nc.context.send_message.assert_not_awaited()
        self.nc.state["initialized"]=False
        self.nc.baseline(self.runs)
        self.nc.config["notifications_enabled"]=True
        await self.nc.scan_reports()
        self.nc.context.send_message.assert_not_awaited()
        self.nc.context.send_message.side_effect=[TimeoutError(),True]
        self.runs.insert(0,self.batch("new"))
        for _ in range(2):
            await self.nc.scan_reports()
        self.assertEqual(self.nc.context.send_message.await_count,2)
        self.assertTrue(self.nc.state["routed"]["new"])


    async def test_late_row_and_short_page(self):
        self.nc.baseline([])
        current = self.batch()
        current["finishedAt"] = datetime.now(plugins.BEIJING).isoformat()
        late = current["rewards"].pop()
        self.runs.append(current)
        await self.nc.scan_reports()
        sender = self.nc.context.send_message
        self.assertEqual(sender.await_count, 1)
        self.runs.clear()
        await self.nc.scan_reports()
        current["rewards"].append(late)
        self.runs.append(current)
        await self.nc.scan_reports()
        self.assertEqual(sender.await_count, 2)
        self.assertNotEqual(sender.await_args_list[0], sender.await_args_list[1])
        self.runs.clear()
        await self.nc.scan_reports()
        self.runs.append(current)
        await self.nc.scan_reports()
        self.assertEqual(sender.await_count, 2)


class Schedules(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path=Path(tmp.name)
        fixture=patch.multiple(plugins,JOBS_PATH=path/"periodic.json",PLAN_PIN=path/"daily")
        fixture.start()
        self.addCleanup(fixture.stop)
        self.app=Plugins()
        self.addAsyncCleanup(self.app.sk.api.close)
        self.plan=dict(id="job-"+"d"*16,cron="41 7 * * *",command="sign",enabled=True,
                       source="file",readOnly=False,queued=0,running=False,name="demo",
                       args=None,overlapPolicy="skip")
        plugins.PLAN_PIN.write_text(plugins.plan_identity(self.plan))
        self.jobs=[self.plan,dict(id="other",command="stats",enabled=False)]
        self.writes=[]
        async def request(method,path,body=None):
            if method=="GET":
                self.assertEqual(path,plugins.SCHEDULES)
                return [dict(row) for row in self.jobs]
            self.assertEqual((method,path),("PUT",plugins.SCHEDULES+"/"+self.plan["id"]))
            self.assertEqual(body,dict(plugins.plan_payload(self.plan),enabled=body["enabled"]))
            self.writes.append(body)
            self.plan.update(body)
        self.client=SimpleNamespace(request=request,runs=AsyncMock(return_value=[]))
        self.app.nc.get_client=AsyncMock(return_value=self.client)
        self.app.nc.save=lambda:None

    async def status(self,plugin):
        return await self.app.periodic(dict(bot="1",owner=OWNER,plugin=plugin,op="getPeriodic"))

    async def change(self,name,field,enabled,revision=None,**extra):
        if not revision:
            revision=(await self.status(name))["revision"]
        return await self.app.periodic(dict(bot="1",owner=OWNER,plugin=name,op="setPeriodic",
                                        field=field,enabled=enabled,revision=revision,**extra))

    async def test_ncmm_only_bound_daily(self):
        rev=(await self.status("netease"))["revision"]
        result=await self.change("netease","auto",False,rev)
        self.assertFalse(result["auto"])
        self.assertEqual(len(self.writes),1)
        self.assertIn("error",await self.change("netease","auto",True,rev))
        self.assertIn("error",await self.change("netease","auto",True,command="other"))
        self.assertFalse(self.jobs[1]["enabled"])
        self.assertEqual(len(self.writes),1)
        self.assertTrue((await self.change("netease","auto",True))["auto"])
        self.assertEqual(len(self.writes),2)
        self.client.runs.assert_not_awaited()

    async def test_ncmm_mismatch_no_write(self):
        baseline=dict(self.plan)
        for patching in (dict(source="environment",readOnly=True),dict(queued=1),dict(running=True),
                         dict(command="other"),dict(id="other"),dict(args=["unexpected"]),
                         dict(cron="0 4 * * *"),dict(overlapPolicy="queue")):
            self.plan.update(baseline)
            self.plan.update(patching)
            self.assertTrue((await self.status("netease"))["readOnly"])
            self.assertIn("error",await self.change("netease","auto",False))
        self.plan.update(baseline)
        self.jobs.append(dict(self.plan))
        self.assertTrue((await self.status("netease"))["readOnly"])
        self.assertEqual(self.writes,[])

    async def test_local_switches_restart(self):
        for name in ["skland","power","netease"]:
            for field in (["report"] if name=="netease" else ["auto","report"]):
                old=await self.status(name)
                next_value=not old[field]
                updated=await self.change(name,field,next_value)
                self.assertIs(updated[field],next_value)
                self.assertIs(updated["report" if field=="auto" else "auto"],
                              old["report" if field=="auto" else "auto"])
                self.assertIs(plugins.Periodic().flags[name][field],next_value)
        self.assertFalse(self.app.nc.config["notifications_enabled"])
        await self.change("netease","report",True)
        self.client.runs.assert_awaited_once()
        self.assertFalse(self.writes)
        self.assertIn("error",await self.change("power","auto",1))

    async def test_electricity_independent(self):
        scheduler=SimpleNamespace(tick=AsyncMock(),next_delay=5,allowed=False,
            deliver=AsyncMock(),repo=SimpleNamespace(monitored_rooms=list),
            reminder_enabled=False,panel_alert=None,capture_window_minutes=15)
        self.app.power_alert=SimpleNamespace(check=AsyncMock())
        self.app.power_task=object()
        self.app.cq.scheduler=scheduler
        self.app.cq.config={}
        await self.change("power","auto",False)
        await self.change("power","report",True)
        self.assertIsNone(self.app.cq.task)
        self.assertIs(scheduler.panel_alert, self.app.power_alert)
        self.assertTrue(self.app.power_wake.is_set())
        self.app.power_wake.clear()
        await self.app._power_step()
        scheduler.tick.assert_not_awaited()
        scheduler.panel_alert.check.assert_awaited_once()
        scheduler.deliver.assert_awaited_once()
        await self.change("power","report",False)
        await self.app._power_step()
        scheduler.tick.assert_not_awaited()
        scheduler.deliver.assert_awaited_once()
        await self.change("power","auto",True)
        self.assertTrue(self.app.power_wake.is_set())
        self.assertIs(self.app.cq.task,self.app.power_task)
        self.assertIsNone(scheduler.panel_alert)
        await self.app._power_step()
        scheduler.tick.assert_awaited_once()
        self.assertFalse(scheduler.reminder_enabled)

    async def test_disabled_reports_explained(self):
        self.app.nc.on_private=AsyncMock()
        self.app.cq.electricity=AsyncMock()
        await self.change("netease","report",False)
        await self.change("power","report",False)
        for command in ("网易状态","网易通知 开","电费 提醒"):
            reply=await self.app.command(command, 1)
            self.assertIn("暂不推送",reply[-1]["text"])
        await self.change("power","report",True)
        self.assertFalse(await self.app.command("电费 提醒",1))
        self.assertFalse(self.writes)

    async def test_skland_switches(self):
        sk=self.app.sk
        sk.user=SimpleNamespace(get=lambda key: True)
        sk.command=AsyncMock(return_value="test")
        sk.ctx.send_message=AsyncMock()
        async def once():
            with patch("skland.asyncio.sleep",side_effect=[None,asyncio.CancelledError()]):
                with self.assertRaises(asyncio.CancelledError):
                    await sk.daily()
        await self.change("skland","auto",False)
        await once()
        sk.command.assert_not_awaited()
        await self.change("skland","auto",True)
        await self.change("skland","report",False)
        await once()
        sk.command.assert_awaited_once()
        sk.ctx.send_message.assert_not_awaited()
        await self.change("skland","report",True)
        await once()
        sk.ctx.send_message.assert_awaited_once()


class Commands(unittest.IsolatedAsyncioTestCase):
    def test_routes(self):
        self.assertEqual(normalize("网易云签到"), "网易签到")
        self.assertEqual(normalize("电费月报 上月"), "电费 月报 上月")
        self.assertEqual(normalize("森空岛状态"), "skdstatus")
        now=datetime.now().astimezone().isoformat()
        self.assertTrue(today_signs([dict(command="sign",status="success",finishedAt=now)]))
        self.assertTrue(today_signs([dict(command="sign",status="queued")]))
        self.assertFalse(today_signs([dict(command="other",status="success",finishedAt=now)]))
        self.assertFalse(today_signs([dict(command="sign",status="failed",finishedAt=now)]))

    async def test_partial_then_deduplicate(self):
        sk=Skland(Context())
        today=datetime.now().date().isoformat()
        sk.user=dict(token="fixture",last_sign={"arknights":today})
        result=SimpleNamespace(success=True,awards=["test"])
        sk.bindings=AsyncMock(return_value=(None,[SimpleNamespace(app_code=code,nickname="tester")
                                                   for code in ("arknights","endfield")]))
        sk.api.sign_arknights=AsyncMock()
        sk.api.sign_endfield=AsyncMock(return_value=[result])
        with patch("skland.save"):
            await asyncio.gather(sk.command("skd"),sk.command("skd"))
        sk.api.sign_arknights.assert_not_called()
        sk.api.sign_endfield.assert_awaited_once()
        self.assertEqual(sk.user["last_sign"]["endfield"],today)
        await sk.api.close()

    async def test_notification_recipient_and_ack(self):
        ctx=Context()
        with self.assertRaises(PermissionError):
            await ctx.send_message("default:GroupMessage:1",[Plain("reject")])
        task=asyncio.create_task(ctx.send_message(ORIGIN,[Plain("fixture")]))
        parts,ack=await asyncio.wait_for(OUTBOX.get(),2)
        self.assertEqual(parts,[{"text":"fixture"}])
        ack.set_result(True)
        self.assertTrue(await task)

    async def test_fake_qr(self):
        app=Plugins()
        client=SimpleNamespace(request=AsyncMock(side_effect=[
            {"status":"waiting","imageReady":True},b"fake-image",{"status":"succeeded"}]))
        app.ctx.send_message=AsyncMock(return_value=True)
        with patch("nc.main.asyncio.sleep",new=AsyncMock()):
            await app.nc.watch_qr(client,{"id":"fixture"},ORIGIN)
        self.assertEqual(app.ctx.send_message.await_count,2)
        self.assertIn("image",app.ctx.send_message.await_args_list[0].args[1][1])
        await app.sk.api.close()


class PersonalSkland(unittest.IsolatedAsyncioTestCase):
    """No account or provider access. Exercise the exact production state and code paths."""
    def setUp(self):
        import skland as sk
        import secrets
        self.m = sk
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.bot = "81"
        self.a, self.b = (self.bot, "2"), (self.bot, "3")
        self.grant = secrets.token_hex(18)
        self.first = {"last_sign": {"arknights": "owner-only"}}
        self.first["token"] = secrets.token_hex(16)
        self.now = datetime(2025, 2, 1, 8, 1, tzinfo=sk.LOCAL)
        self.sent, self.signed, self.block, self.routes = [], [], set(), []
        self.game = "arknights"
        self.codes = iter([100, 101] + [0] * 12)
        self.delivery = True
        self.api_call = sk.scan_api

        async def gate(key, kind, message=None):
            if (key, kind) in self.block:
                return False
            if message is not None:
                self.sent.append((key,kind,message))
            return True

        async def provider(route, value):
            sk.scanner_setup()
            self.routes.append(route)
            if route == sk.CREATE:
                ident = secrets.token_hex(16)
                return dict(status=0, data=dict(scanId=ident,scanUrl="hypergryph://scan_login?scanId="+ident))
            if route == sk.STATUS:
                return dict(status=next(self.codes),data=dict(scanCode="approved"))
            self.assertEqual((route,value),(sk.COMPLETE,"approved"))
            reply = {}
            reply["token"] = self.grant
            return dict(status=0, data=reply)

        async def fake(account, grant):
            if self.game is None:
                return object(), []
            return object(), [SimpleNamespace(app_code=self.game, nickname="mock", key=account.key)]

        async def sign(api, cred, binding):
            self.signed.append(binding.key)
            return SimpleNamespace(success=True, awards=["gift"])

        for fixture in [
                patch.multiple(sk,FILE=root/"old.json",PEERS=root/"members",APP_FILE=root/"app",
                               clock_now=lambda:self.now,relay=gate,scan_api=provider),
                patch.object(sk.PlayerBinding, "bindings", fake),
                patch.object(sk.SklandAPI,"sign_arknights",sign),
                patch.object(sk.asyncio, "sleep", new=AsyncMock())]:
            fixture.start()
            self.addCleanup(fixture.stop)
        sk.save(self.first)
        self.setup_data = dict(origin=str(sk.httpx.URL(scheme="https",host="as.hypergryph.com")),
                               appCode=secrets.token_hex(8))
        sk.write_private(sk.APP_FILE, self.setup_data)
        self.start()

    def start(self):
        self.sk = self.m.Skland(Context())
        self.sk.config = dict(self.sk.config, auto_sign_enabled=True,auto_sign_hour=9)
        self.addAsyncCleanup(self.sk.close)

    def req(self, key, action, at="", **params):
        data = dict(op="skd_v2",owner=OWNER,bot=key[0],member=key[1],id=2,private=True,
                    action=action,time=at,auto=True)
        data.update(params)
        return data

    async def call(self, key, action, at="", **params):
        replies = []
        async def reply(parts):
            self.assertEqual(parts[0], self.m.packet(key,"reply")[0])
            replies.append(parts[1:])
            return self.delivery
        await self.sk.answer(self.req(key,action,at,**params),reply)
        self.assertEqual(len(replies),1)
        return replies[0]

    async def bind(self, key, at="", action="bind"):
        answer = await self.call(key, action, at)
        self.assertEqual(len(answer),2)
        self.assertTrue(answer[1]["image"].startswith("iVBORw0KGgo"))
        self.assertNotIn("scanId",str(answer))
        task = self.sk.scans.get(key)
        if task:
            await task
        self.assertNotIn(key,self.sk.scans)

    async def tick(self):
        self.sk.tick(self.now)
        self.sk.tick(self.now)
        await asyncio.gather(*self.sk.pending.values())

    async def test_independent_bind_and_restart(self):
        import stat
        sk = self.m
        self.assertIn(sk.UNBOUND, str(await self.call(self.a,"sign")))
        self.assertIn(sk.UNBOUND, str(await self.call(self.b,"status")))
        self.assertIn("owner-only", str(await self.call((self.bot,OWNER),"status")))
        await self.bind(self.a,"08:30")
        a = sk.friend_data(*self.a)
        self.assertEqual(a["at"],"08:30")
        self.assertEqual(a["last_sign"],{"arknights":self.now.date().isoformat()})
        self.assertEqual(stat.S_IMODE(sk.PEERS.stat().st_mode),0o700)
        self.assertEqual(stat.S_IMODE(sk.friend_path(*self.a).stat().st_mode),0o600)
        self.assertEqual(sk.friend_data(*self.b),{})
        self.assertIn("已签到", self.sent[0][2])
        self.assertNotIn(self.grant, str(self.sent))
        self.assertEqual(self.sent[0][:2],(self.a,"joined"))
        self.assertIn("不重复",str(await self.call(self.a,"sign")))
        self.assertIn("换绑",str(await self.call(self.a,"bind")))
        self.assertEqual(self.signed,[self.a])
        await self.sk.close()
        self.start()
        self.assertIn("08:30",str(await self.call(self.a,"status")))
        self.assertIn("已暂停",str(await self.call(self.a,"status",auto=False)))
        self.assertNotIn("owner-only",str(await self.call(self.b,"status")))
        await self.bind(self.b)
        self.assertEqual(sk.friend_data(*self.b)["at"],"09:00")
        self.assertEqual(sk.friend_data(*self.a),a)
        self.assertEqual(self.signed,[self.a,self.b])
        self.assertEqual(self.sk.user,self.first)
        self.assertEqual(self.routes.count(sk.COMPLETE),2)

    async def test_schedule_pause_resume(self):
        await self.bind(self.a)
        await self.bind(self.b,"07:05")
        await self.call(self.a,"when","07:06")
        self.sent.clear()
        self.signed.clear()
        self.now = self.now.replace(day=2,hour=7,minute=5)
        self.block.add((self.b,"maySign"))
        await self.tick()
        self.assertEqual((self.signed,self.sent),([],[]))
        self.assertTrue(self.m.friend_data(*self.b))
        self.now = self.now.replace(minute=6)
        await self.tick()
        self.assertEqual(self.signed,[self.a])
        self.assertEqual(self.sent[0][:2],(self.a,"report"))
        await self.sk.close()
        self.start()
        await self.tick()
        self.assertEqual(self.signed,[self.a])
        self.block.clear()
        self.now = self.now.replace(day=3,minute=5)
        await self.tick()
        self.assertEqual(self.signed,[self.a,self.b])
        self.assertEqual(self.sent[-1][:2],(self.b,"report"))
        self.sk.config["auto_sign_enabled"]=False
        self.now = self.now.replace(minute=6)
        await self.tick()
        self.assertEqual(self.signed,[self.a,self.b])

    async def test_disabled_schedule_or_report(self):
        self.sk.config["auto_sign_enabled"] = False
        await self.bind(self.a)
        self.assertIn("暂停",str(await self.call(self.a,"status")))
        self.assertIn("暂停",str(await self.call(self.a,"when","00:00")))
        self.assertEqual(self.signed,[])
        self.assertTrue(self.m.friend_data(*self.a))
        self.sk.config["auto_sign_enabled"] = True
        self.block.add((self.b,"maySign"))
        await self.bind(self.b)
        self.assertEqual(self.signed,[])
        self.assertIn("已签到",str(await self.call(self.b,"sign")))
        self.block.clear()
        self.sk.send_report = False
        self.now = self.now.replace(day=2,hour=0,minute=0)
        await self.tick()
        self.assertEqual(self.signed,[self.b,self.a])
        self.assertTrue(all(kind=="binding" and "gift" not in msg for _,kind,msg in self.sent))
        self.block.add((self.b,"mayReport"))
        self.sk.send_report = True
        await self.bind(self.b, action="replace")
        self.assertNotIn("gift",self.sent[-1][-1])
        self.assertEqual(self.sent[-1][1],"binding")

    async def test_scope_guard(self):
        for item in [dict(private=False), dict(target="3"), dict(owner="4"), dict(member=self.bot),
                     dict(member="0"),dict(member="2/3"),dict(time="24:00"),dict(time="12:60"),
                     dict(time="7:00"),dict(id=True),dict(time="07:00\n"),dict(auto=None)]:
            with self.assertRaises(ValueError):
                self.sk.parse(self.req(self.a,"bind",**item))
        for kind in ("confirm","cancel","remove","replace","when"):
            with self.assertRaises(ValueError):
                self.sk.parse(self.req(self.a,kind,private=False))
        await self.bind(self.a)
        self.m.friend_path(*self.b).write_bytes(self.m.friend_path(*self.a).read_bytes())
        with self.assertRaises(ValueError):
            self.m.friend_data(*self.b)
        self.assertEqual(self.sk.user,self.first)
        self.assertEqual(self.m.friend_data("82","2"),{})

    async def test_failed_rebind(self):
        await self.bind(self.a,"11:45")
        original = self.m.friend_data(*self.a)
        self.block.add((self.a,"mayBind"))
        await self.bind(self.a,"10:03","replace")
        self.assertEqual(self.routes.count(self.m.COMPLETE),1)
        self.block.clear()
        self.game = None
        await self.bind(self.a,"10:03","replace")
        self.assertIn("原绑定不变",self.sent[-1][2])
        self.codes = iter([102])
        await self.bind(self.a,action="replace")
        self.assertIn("已过期",self.sent[-1][2])
        self.codes = iter([103])
        await self.bind(self.a,action="replace")
        self.assertIn("未能确认",self.sent[-1][2])
        self.assertEqual(self.m.friend_data(*self.a),original)
        self.assertEqual(self.signed,[self.a])

    async def test_invalid_qr(self):
        import secrets
        sample = dict(scanUrl="not-allowed",scanId=secrets.token_hex(16))
        with self.assertRaises(ValueError):
            self.m.render_qr(sample)
        self.delivery = False
        await self.bind(self.a)
        self.assertEqual(self.routes,[self.m.CREATE])
        self.assertFalse(self.sk.scans)
        self.m.APP_FILE.unlink()
        self.assertIn(self.m.UNAVAILABLE,str(await self.call(self.b,"bind")))
        self.assertFalse(self.sk.scans)
        self.assertEqual(self.signed,[])
        self.assertEqual(self.sent,[])

    async def test_personal_erase(self):
        await self.bind(self.a)
        await self.bind(self.b)
        saved = self.m.friend_data(*self.b)
        await self.call(self.a,"remove")
        self.assertIn("没有待确认",str(await self.call(self.b,"confirm")))
        await self.call(self.a,"cancel")
        self.assertIn("没有待确认",str(await self.call(self.a,"confirm")))
        await self.call(self.a,"remove")
        self.sk.removals[self.a]=0
        self.assertIn("没有待确认",str(await self.call(self.a,"confirm")))
        self.assertTrue(self.m.friend_data(*self.a))
        await self.call(self.a,"remove")
        await self.call(self.a,"confirm")
        self.assertFalse(self.m.friend_path(*self.a).exists())
        self.assertEqual(self.sk.user,self.first)
        self.assertEqual(self.m.friend_data(*self.b),saved)
        self.assertIn(self.m.UNBOUND,str(await self.call(self.a,"status")))

    async def test_cancel_before_qr_delivery(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def delayed(parts):
            started.set()
            await release.wait()
            return True
        pending = asyncio.create_task(self.sk.answer(self.req(self.a,"bind"),delayed))
        await asyncio.wait_for(started.wait(),1)
        await asyncio.wait_for(self.call(self.a,"cancel"),1)
        release.set()
        await pending
        if self.sk.scans:
            await asyncio.gather(*self.sk.scans.values())
        self.assertEqual(self.signed,[])
        self.assertFalse(bool(self.m.friend_data(*self.a)))

    async def test_manual_before_timer(self):
        self.sk.config["auto_sign_enabled"] = False
        await self.bind(self.a,"08:02")
        self.sk.config["auto_sign_enabled"] = True
        await asyncio.gather(self.call(self.a,"sign"),self.call(self.a,"sign"))
        self.now = self.now.replace(minute=2)
        await self.tick()
        self.assertEqual(self.signed,[self.a])
        self.assertTrue(all(k != "report" for _,k,_ in self.sent))

    async def test_mock_http_contract(self):
        http = self.m.httpx
        client = http.AsyncClient
        calls = []
        def handler(request):
            self.assertEqual(request.url.host,"as.hypergryph.com")
            self.assertEqual(request.url.scheme,"https")
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("authorization", request.headers)
            calls.append((request.method, request.url.path))
            if request.url.path == self.m.CREATE:
                self.assertEqual(self.m.json.loads(request.content),dict(appCode=self.setup_data["appCode"]))
            elif request.url.path == self.m.STATUS:
                self.assertEqual(dict(request.url.params),dict(scanId="waiting"))
            else:
                self.assertEqual(self.m.json.loads(request.content),dict(scanCode="approved"))
            return http.Response(200,json=dict(status=100))
        def fake(**kwargs):
            self.assertFalse(kwargs["trust_env"] or kwargs["follow_redirects"])
            return client(**kwargs,transport=http.MockTransport(handler))
        with patch.object(http,"AsyncClient",fake):
            for action,value in ((self.m.CREATE,None),(self.m.STATUS,"waiting"),(self.m.COMPLETE,"approved")):
                self.assertEqual((await self.api_call(action,value))["status"],100)
            for override in ("example.invalid", "example.invalid/login", "as.hypergryph.com/wrong"):
                invalid = http.URL(scheme="https",host=override.split("/")[0],path="/wrong")
                self.m.write_private(self.m.APP_FILE,dict(self.setup_data,origin=str(invalid)))
                with self.assertRaises(ValueError):
                    await self.api_call(self.m.CREATE,None)
        self.assertEqual(calls,[("POST",self.m.CREATE),("GET",self.m.STATUS),("POST",self.m.COMPLETE)])


if __name__=="__main__":
    unittest.main()
