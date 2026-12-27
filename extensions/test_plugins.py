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

    async def test_ncmm_monitor(self):
        app=Plugins()
        app.nc.state={"subscribers":{OWNER:ORIGIN},"seen":{},"initialized":True}
        record=dict(id="fake",command="sign",status="success",finishedAt=datetime.now().isoformat())
        app.nc.get_client=AsyncMock(return_value=SimpleNamespace(runs=AsyncMock(return_value=[record])))
        app.nc.save=lambda: None
        app.nc.send_private=AsyncMock()
        async def once():
            with patch("nc.main.asyncio.sleep",side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await app.nc.monitor()
        await once()
        await once()
        app.nc.send_private.assert_awaited_once()
        self.assertEqual(app.nc.send_private.await_args.args[0],ORIGIN)
        await app.sk.api.close()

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


if __name__=="__main__":
    unittest.main()
