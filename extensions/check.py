"""Integration checks. No QQ socket. --refresh is a deliberate one-time live query."""
import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path
from bridge import OWNER, PLATFORM, ORIGIN, OUTBOX
from plugins import Plugins, today_signs


async def main():
    plugins = Plugins()
    await plugins.start(background=False)
    try:
        assert plugins.nc.recipients()==[(OWNER,ORIGIN)]
        db=plugins.cq.service.repo.db
        count=lambda: db.execute('select count(*) from query_runs').fetchone()[0]
        print('initial rows',count(), 'private binding',bool(plugins.cq.service.repo.binding((PLATFORM,"",OWNER))))
        client=await plugins.nc.get_client()
        runs=await client.runs()
        print("NCMM signed or active",today_signs(runs))
        for cmd in ("网易状态","网易记录","森空岛状态"):
            result=await plugins.command(cmd,cmd)
            text=result[0]['text']
            print(cmd, 'reply length',len(text),'valid',any(s in text for s in ('连接正常','签到：','签到记录')))
        if "--refresh" in sys.argv:
            before=count()
            await plugins.command("电费 刷新","live")
            print("refresh delta",count()-before,"result",tuple(db.execute('select status,error_code from query_runs order by id desc limit 1').fetchone()))
            await asyncio.sleep(2.1)
        for i,cmd in enumerate(("电费","电费 月报","电费 本轮","电费 历史","电费 提醒")):
            if i: await asyncio.sleep(2.1)
            result = await plugins.command(cmd,str(i+1))
            print(cmd,'images',[len(x["image"]) for x in result if "image" in x],
                  'text',[len(x["text"]) for x in result if "text" in x])
        print("subscribed reminders",db.execute('select count(*) from subscriptions where enabled=1').fetchone()[0])
        assert OUTBOX.empty()
    finally:
        await plugins.close()

asyncio.run(main())
