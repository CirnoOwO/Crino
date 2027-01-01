"""Synthetic reference requests on both authenticated transports."""
import secrets
import unittest
from unittest.mock import Mock, patch

import portal
import web


WINDOW=secrets.token_hex(24)


def action(op,**fields):
    if op.startswith("source") or op=="debugList":
        fields.setdefault("windowId",WINDOW)
    return dict(op=op,room="private",revision="virtual",**fields)


class SourceRequest(unittest.TestCase):
    def setUp(self):
        self.send=self.enterContext(patch.object(web,"bridge",return_value=dict(accepted=True)))
        self.enterContext(patch.object(web,"ATTEMPTS",{}))
        self.enterContext(patch.object(web,"SESSIONS",{}))
        self.key=secrets.token_urlsafe(16)
        self.guard=Mock(return_value=(False,70))
        self.config={"user":"demo"}
        self.verify=self.enterContext(patch.object(web,"verify_password"))

    def submit(self,packet):
        return web.submit(packet,"local",self.config,self.guard,self.key)

    def test_password_and_session_remain_local(self):
        confirm=secrets.token_urlsafe(18)
        self.submit(action("sourceList",password=confirm))
        self.verify.assert_called_once_with("local","demo",confirm,self.config,403)
        first=self.send.call_args.args[0]
        self.assertEqual(set(first),{"op","room","revision","principal"})
        self.assertNotIn(confirm,str(first))
        self.assertNotIn(self.key,str(first))
        self.submit(action("sourcePreview",ticket="test",module="module",page="1"))
        self.assertEqual(first["principal"],self.send.call_args.args[0]["principal"])
        self.key=secrets.token_urlsafe(16)
        self.submit(action("sourceClose",ticket="test"))
        self.assertNotEqual(first["principal"],self.send.call_args.args[0]["principal"])
        self.submit(action("start"))
        self.assertNotIn("principal",self.send.call_args.args[0])
        self.verify.assert_called_once()

    def test_halo_uses_own_guard_and_never_inherits_lan_preview(self):
        request=action("sourceList",password=secrets.token_urlsafe(18))
        self.submit(request)
        lan=self.send.call_args.args[0]["principal"]
        self.guard.reset_mock()
        portal.dispatch(web,self.config,"workbench",request,self.guard)
        record=self.send.call_args.args[0]
        self.assertNotEqual(record["principal"],lan)
        self.assertNotIn("password",record)
        self.assertGreaterEqual(self.guard.call_count,3)
        self.assertEqual(self.verify.call_args.args[0],"halo")
        self.assertFalse(web.SESSIONS)
        portal.dispatch(web,self.config,"workbench",
                        action("sourceStart",ticket="test",permit="read",duration="hour"),self.guard)
        self.assertEqual(record["principal"],self.send.call_args.args[0]["principal"])

    def test_halo_previews_are_bound_to_a_single_window(self):
        def submit(window):
            data=action("sourcePreview",ticket="mock",module="example",page="1",windowId=window)
            portal.dispatch(web,self.config,"workbench",data,self.guard)
            request=self.send.call_args.args[0]
            self.assertNotIn("windowId",request)
            self.assertNotIn(window,str(request))
            return request["principal"]
        self.assertEqual(submit(WINDOW),submit(WINDOW))
        self.assertNotEqual(submit(WINDOW),submit(secrets.token_hex(24)))
        self.send.reset_mock()
        for value in ("", "x", WINDOW+" ", WINDOW[:-1]):
            with self.assertRaises(web.Problem):
                submit(value)
        self.send.assert_not_called()

    def test_debug_requires_confirmation_on_both_transports(self):
        request=action("debugList",password=secrets.token_urlsafe(14))
        self.submit(request)
        portal.dispatch(web,self.config,"workbench",request,self.guard)
        self.assertEqual(self.verify.call_count,2)
        a,b=[item.args[0] for item in self.send.call_args_list]
        self.assertNotEqual(a["principal"],b["principal"])
        for item in (a,b):
            self.assertEqual(set(item),{"principal","revision","room","op"})
        for item in (action("debugList"),action("debugList",password="",summary="any"),
                     action("debugList",password="",windowId="")):
            with self.assertRaises(web.Problem):
                self.submit(item)
        self.assertEqual(self.send.call_count,2)

    def test_failed_password_stops_before_bridge(self):
        self.verify.side_effect=web.Problem(403,"未通过")
        with self.assertRaises(web.Problem) as err:
            self.submit(action("sourceList",password=""))
        self.assertEqual(err.exception.status,403)
        self.send.assert_not_called()

    def test_expired_or_changed_login_discards_preview(self):
        self.send.return_value={"preview":"fictional body"}
        self.guard.side_effect=[(False,50),(False,70)]
        with self.assertRaises(web.Problem) as err:
            self.submit(action("sourcePreview",ticket="test",module="name",page="1"))
        self.assertEqual(err.exception.status,401)
        self.assertNotIn("fictional",str(err.exception))
        self.guard.side_effect=web.Problem(401,"重新登录")
        self.send.reset_mock()
        with self.assertRaises(web.Problem):
            self.submit(action("sourceStart",ticket="test",permit="ok"))
        self.send.assert_not_called()

    def test_no_untrusted_fields_or_passwordless_approval(self):
        for request in [action("sourceList"),action("start",permit="yes"),
                        action("sourceStart",permit="yes"),action("sourceStart",ticket="request"),
                        action("sourcePreview",ticket="test",module="path",page=1),
                        action("sourcePreview",ticket="test",module="path",page="1",duration="hour"),
                        action("sourceStart",ticket="test",permit="x",principal="spoof"),
                        action("sourceStart",ticket="test",permit="x",body="private change"),
                        action("sourceList",password="",source="text")]:
            with self.subTest(op=request["op"]),self.assertRaises(web.Problem):
                self.submit(request)
        with self.assertRaises(web.Problem):
            web.submit(action("sourceClose",ticket="ticket"),"local",self.config,self.guard)
        self.send.assert_not_called()
        self.verify.assert_not_called()
