"""Run offline inside the plugin image, with a read-only state directory."""
import asyncio
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from pathlib import Path
from plugins import Plugins, normalize, today_signs
from bridge import Context, OWNER, ORIGIN, OUTBOX, Plain
from skland import Skland


class Electricity(unittest.TestCase):
    def test_low_balance_reminders(self):
        # This self-test owns its event loop and a temporary database.
        from cq.scheduler import test_low_balance
        self.assertTrue(__debug__, "Low balance checks require Python assertions")
        test_low_balance()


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
