"""Exercise real OneBot envelopes and both isolated control sockets without external I/O."""
import asyncio
import concurrent.futures
import json
import socket
import time
from unittest.mock import Mock, patch

import classroom
import controller as c
import daemon
import dialogue
import listener
import suggestions as s
import test_classroom as tc
import workbench


def quoted(room=3, mid=8, owner=11, text="同意", reply=6):
    event = tc.incoming(text, owner, room, mid)
    if not room:
        event.update(message_type="private", sub_type="friend")
        event.pop("group_id")
    event["message"]=[dict(type="reply",data=dict(id=str(reply))),dict(type="text",data=dict(text=text))]
    return event


def lookup(room,text):
    row = dict(message_id=6, user_id=22, sender=dict(user_id=22),
               time=int(time.time()), message=[dict(type="text",data=dict(text=text))])
    return dict(row,message_type="group",group_id=room) if room else dict(row,message_type="private",target_id=11)


def receipt(room=3):
    return dict(approve_todo=9,group_id=room,owner=11,bot=22,mode="reply",id=8,when=int(time.time()))


class Confirm(tc.School):
    def test_speech_requires_current_global_and_scoped_permission(self):
        with patch.object(c,"ask") as model:
            self.assertFalse(dialogue.intent_permitted(None))
            self.features(overrides={"3":{"intentTextConsent":True}})
            self.assertFalse(dialogue.intent_permitted(3))
            self.assertIsNone(dialogue.time_verdict("请开工吧","待办卡",3))
            self.assertEqual(dialogue.note_kind("不着急",3),"hold")
            self.assertIsNone(dialogue.screened_request(dict(id=1,group_id=3,text="改进天气提醒",natural=True)))
            self.features(intentTextConsent=True, overrides={"3":{"pluginIntent":False}})
            self.assertFalse(dialogue.intent_permitted(3))
            self.assertTrue(dialogue.intent_permitted(4))
            self.assertFalse(dialogue.intent_permitted(9))
            self.assertTrue(dialogue.intent_permitted(None))
            with patch.object(classroom,"context",side_effect=OSError):
                self.assertFalse(dialogue.intent_permitted(None))
            model.assert_not_called()

    def test_card_origin_scope_and_expiry(self):
        cards=listener.Cards(None,11,22)
        now=time.time()
        text="⚙ 寺子屋待办"
        self.assertIsNone(cards.answer(quoted(),now,listener.PUBLIC_NAMES))
        cards.sent[(3,6)]=(time.monotonic()+3600,9,text)
        for event in [quoted(4),quoted(owner=33),quoted(text="/维护 状态"),quoted(text="@其他 同意"),
                      quoted(reply=7),quoted(room=None),dict(quoted(),anonymous={}),dict(quoted(),self_id=23)]:
            self.assertIsNone(cards.answer(event,now,listener.PUBLIC_NAMES))
        req=cards.answer(quoted(text="@cirno 同意"),now,listener.PUBLIC_NAMES)
        self.assertIsNone(cards.answer(quoted(),now,listener.PUBLIC_NAMES))
        self.assertEqual(req["mode"],"typed")
        for original in (None,lookup(4,text),lookup(3,"其他内容"),dict(lookup(3,text),time=0),
                         dict(lookup(3,text),message_id=8),dict(lookup(3,text),user_id=33)):
            self.assertIsNone(listener.resolve_reply(req,original,22))
        self.assertEqual(listener.resolve_reply(req,lookup(3,text),22),
                         dict(receipt(),mode="typed",when=req["when"]))
        cards.sent[(3,6)]=(time.monotonic()-1,9,text)
        self.assertIsNone(cards.answer(quoted(),now,listener.PUBLIC_NAMES))

    def test_card_requires_owner_and_room(self):
        self.assertFalse(self.desk.approve(receipt()))
        self.desk.issued(9,3,11,22)
        for item in (dict(receipt(),owner=33),dict(receipt(),bot=23),receipt(4),
                     receipt(55),dict(receipt(),text="/维护 状态"),dict(receipt(),when=0)):
            self.assertFalse(self.desk.approve(item))
        self.assertTrue(self.desk.approve(receipt()))
        self.assertFalse(self.desk.approve(receipt()))
        self.assertEqual(self.desk.answer(b"A 3 8 11 22".split()),b"1")
        self.desk.issued(9,None,11,22)
        self.assertFalse(self.desk.approve(dict(receipt(),id=9)))
        self.features(overrides={"3":dict(reply=False)})
        self.desk.issued(9,3,11,22)
        self.assertFalse(self.desk.approve(dict(receipt(),id=10)))

    def test_card_honors_manual_review(self):
        for index, (promised, current) in enumerate(((False,True),(True,False),(True,True))):
            self.desk.issued(9,3,11,22,auto=promised)
            self.features(index+2,selfReview=current)
            event=dict(receipt(),id=index+1)
            self.assertTrue(self.desk.approve(event))
            self.assertIs(event["allow_review"],promised and current)

    def test_restart_invalidates_card(self):
        self.desk.issued(9,3,11,22)
        self.assertFalse(classroom.Desk(55).approve(receipt()))
        with patch("classroom.time.monotonic",return_value=time.monotonic()+3601):
            self.assertFalse(self.desk.approve(receipt()))

    def test_active_room_native_quote(self):
        asyncio.run(asyncio.wait_for(self.exercise(True, "native"),9))

    def test_active_room_implicit_quote(self):
        asyncio.run(asyncio.wait_for(self.exercise(True, "reply"),9))

    def test_private_approval_only(self):
        asyncio.run(asyncio.wait_for(self.exercise(False, "reply"),9))

    def test_lookup_failure_uses_dm(self):
        asyncio.run(asyncio.wait_for(self.exercise(None, "reply"),9))

    def test_card_open_time(self):
        asyncio.run(asyncio.wait_for(self.exercise(True,"reply","同意，不限时"),9))
        self.assertEqual(self.ask.call_count,2)  # Filing and privacy checks only.

    def test_card_spoken_time(self):
        read=dict(action="start",order="去学学吧",duration="unlimited",limit="不急着回来")
        self.ask.side_effect=[tc.decision(),tc.AGREE,read]
        asyncio.run(asyncio.wait_for(self.exercise(True,"native","去学学吧，不急着回来"),9))
        self.assertEqual(self.ask.call_count,3)
        self.assertNotIn(tc.IDEA,self.ask.call_args.args[0])
        self.assertNotIn(s.select(9),self.ask.call_args.args[0])

    def test_card_without_action_keywords(self):
        words="这份交给你啦，多花点时间也没关系"
        answer=dict(action="start",order="这份交给你啦",duration="unlimited",limit="多花点时间也没关系")
        self.ask.side_effect=[tc.decision(),tc.AGREE,answer]
        asyncio.run(asyncio.wait_for(self.exercise(True,"reply",words),9))
        self.assertEqual(self.ask.call_count,3)
        self.assertNotIn(s.select(9),self.ask.call_args.args[0])

    def test_card_change_does_not_directly_approve(self):
        cards=listener.Cards(None,11,22)
        cards.sent[(3,6)]=(time.monotonic()+3600,9,"⚙ 待办")
        words="同意，改成别的"
        req=cards.answer(quoted(text=words),time.time(),listener.PUBLIC_NAMES)
        self.assertEqual(req["phrase"],words)
        self.assertNotIn("duration",req)
        self.assertIn((3,6),cards.sent)
        with patch.object(c,"ask",return_value=dict(action="discuss",duration="unclear",limit="",order="")):
            self.assertIsNone(dialogue.time_verdict(words,"待办卡"))
        with patch.object(self.desk.cv,"wait_for",side_effect=AssertionError("unrelated room")):
            self.assertEqual(self.desk.answer(b"A 3 8 11 22".split()),b"0")

    def test_recheck_card(self):
        self.desk.issued(9,3,11,22,auto=True)
        ticket = self.desk.approve(receipt(),deferred=True)
        self.assertTrue(ticket)
        self.assertFalse(self.desk.approve(receipt(),deferred=True))
        self.desk.issued(9,3,11,22,auto=True)
        self.assertFalse(self.desk.approve(receipt(),ticket=ticket))
        self.assertTrue(self.desk.approve(dict(receipt(),id=5)))

    def test_keep_uncertain_card(self):
        cards=listener.Cards(None,11,22)
        cards.sent[(3,6)]=(time.monotonic()+3600,9,"⚙ 待办")
        req=cards.answer(quoted(text="去学学吧，不急"),time.time(),listener.PUBLIC_NAMES)
        self.assertNotIn("duration",req)
        self.assertTrue(cards.answer(quoted(mid=7),time.time(),listener.PUBLIC_NAMES))
        self.desk.issued(9,3,11,22,auto=True)
        self.assertTrue(self.desk.approve(receipt(),deferred=True))
        self.assertTrue(self.desk.approve(dict(receipt(),id=7)))

    async def exercise(self, present, mode, words="同意"):
        self.features(intentTextConsent=True)
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        observed=[]
        class Fake:
            async def send(self, packet):
                await outgoing.put(json.loads(packet))
            async def recv(self):
                return json.dumps(dict(echo="maint-login",retcode=0,data=dict(user_id=22)))
            async def close(self):
                pass
            async def __aiter__(self):
                while (data:=await incoming.get()) is not None:
                    yield json.dumps(data)
        async def receive(action):
            data=await outgoing.get()
            self.assertEqual(data["action"],action)
            return data
        def ack(req,data,status="ok"):
            incoming.put_nowait(dict(echo=req["echo"],data=data,status=status,retcode=0 if status=="ok" else 1))
        a,b=socket.socketpair()
        reader,writer=await asyncio.open_connection(sock=b)
        def emit(event):
            observed.append(event)
            writer.write((json.dumps(event)+"\n").encode())
        decisions=dialogue.Decisions(55)
        def wording(body, teacher, budget):
            self.assertGreater(budget, 0)
            if "寺子屋上课" in body:
                return "咱去寺子屋看看啦！"
            return "请看老师刚带来的消息。" if teacher else "咱捎来一张待办！"
        with a, concurrent.futures.ThreadPoolExecutor(1) as pool, patch.object(daemon,"execute") as start, \
                patch.object(daemon,"fresh_line",side_effect=wording), \
                patch.object(daemon,"teacher_for",side_effect=lambda room:bool(room)):
            running=[pool.submit(lambda:None)]
            running[0].result()
            decisions.desk.submit=pool.submit
            service=asyncio.create_task(asyncio.to_thread(daemon.dispatch,a,pool,running,decisions))
            bridge=asyncio.create_task(listener.serve(Fake(),11,reader,55,emit=emit,natural=True))
            try:
                await receive("get_login_info")
                await incoming.put(tc.incoming())
                outcome=await asyncio.to_thread(decisions.desk.take,(3,7,33,22))
                self.assertIsNone(outcome)
                self.assertEqual(len(self.writes),1)
                original=await receive("get_group_member_list")
                self.assertEqual(original["params"],{"group_id":3})
                ack(original,[dict(user_id=11 if present else 33)],"failed" if present is None else "ok")
                sent=await receive("send_group_msg")
                parts=sent["params"]["message"]
                self.assertEqual(sent["params"]["group_id"],3)
                self.assertEqual(parts[0],dict(type="reply",data=dict(id="7")))
                self.assertTrue(parts[-1]["data"]["text"].startswith("⚙ 请看老师刚带来的消息。\n"))
                self.assertEqual(sum(p["type"]=="at" for p in parts),int(bool(present)))
                if present:
                    self.assertEqual(parts[1]["data"]["qq"],"11")
                    room=3
                else:
                    self.assertNotIn("回复「同意」",parts[-1]["data"]["text"])
                    sent=await receive("send_private_msg")
                    self.assertEqual(sent["params"]["user_id"],11)
                    room=None
                card=sent["params"]["message"][-1]["data"]["text"]
                self.assertIn("寺子屋待办",card)
                self.assertIn("预估难度中",card)
                self.assertIn("同意，不限时",card)
                self.assertIn("同意",card)
                self.assertEqual(card.count("⚙"),1)
                self.assertNotIn(tc.IDEA,card)
                start.assert_not_called()
                ack(sent,dict(message_id=6))
                await incoming.put(quoted(owner=33))
                await incoming.put(quoted(room=4))
                reply=quoted(room=room,text=words)
                if mode=="native":
                    reply["message"].insert(1,dict(type="at",data=dict(qq="22")))
                await incoming.put(reply)
                verify=await receive("get_msg")
                self.assertEqual(verify["params"],dict(message_id=6))
                start.assert_not_called()
                ack(verify,lookup(room,card))
                proof=f"A {room or 0} 8 11 22".encode().split()
                self.assertEqual(await asyncio.to_thread(decisions.desk.answer,proof),b"1")
                for _ in range(100):
                    if start.called:
                        break
                    await asyncio.sleep(.01)
                start.assert_called_once()
                job,answer=start.call_args.args
                self.assertNotIn("group_id",job)
                self.assertEqual(job["from_todo"],9)
                self.assertEqual(job.get("duration"),"unlimited" if words!="同意" else None)
                self.assertNotIn("phrase",job)
                self.assertEqual(job["text"],"/维护 修改 "+s.select(9))
                self.assertNotIn(tc.IDEA,job["text"])
                answer("寺子屋上课")
                progress=await receive("send_private_msg")
                self.assertEqual(progress["params"]["user_id"],11)
                self.assertIn("⚙ 咱去寺子屋看看啦！",progress["params"]["message"][0]["data"]["text"])
                if "学" not in words:
                    await incoming.put(reply)
                await incoming.put(None)
                await bridge
                self.assertEqual(sum("approve_todo" in x for x in observed),1)
                start.assert_called_once()
            finally:
                if not bridge.done():
                    await incoming.put(None)
                writer.close()
                await writer.wait_closed()
                await asyncio.gather(service,bridge,return_exceptions=True)
                s.faults.notify=None

    def test_selection_creates_plan_only(self):
        s.propose(tc.ticket())
        self.enterContext(patch.object(workbench.feed, "sink", Mock()))
        with concurrent.futures.ThreadPoolExecutor(1) as pool, patch.object(workbench,"record"):
            running=[pool.submit(lambda:None)]
            running[0].result()
            hub=workbench.Hub(pool,running,daemon.execute,Mock(),55)
            hub.attach(Mock())
            view=hub.handle(dict(op="view"))
            self.assertTrue(view["selfReview"])
            self.assertEqual(view["todos"],[dict(number=9,title=s.render(*tc.TOPIC)[0],parked=False)])
            req=dict(op="say",revision=view["revision"],room="private",text="选择 Issue #9",duration="unlimited")
            self.assertTrue(hub.handle(req)["accepted"])
            running[0].result()
            state=c.read(c.STATE)
            self.assertEqual(state["draft"]["issue"],9)
            self.assertEqual(state["draft"]["difficulty"],"regular")
            self.assertTrue(state["draft"]["unlimited"])
            self.assertNotIn("pending",state)
            self.assertEqual(hub.handle(dict(op="view"))["mode"],"draft")
            self.assertIn("error",hub.handle(req))
