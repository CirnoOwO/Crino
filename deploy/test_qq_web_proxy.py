"""Run from deploy with python -m unittest test_qq_web_proxy. No external traffic."""
import asyncio
import ipaddress
import socket
import unittest
from unittest.mock import Mock, patch

import qq_web_proxy as proxy

LOOPBACK = ipaddress.IPv4Address(socket.INADDR_LOOPBACK)
LOCAL = str(LOOPBACK)
OTHER = str(LOOPBACK + 1)
ANY = str(ipaddress.IPv4Address(socket.INADDR_ANY))
BROADCAST = str(ipaddress.IPv4Network((socket.INADDR_ANY, 0)).broadcast_address)


def settings(**extra):
    return dict({"QQ_WEB_LISTEN": LOCAL, "QQ_WEB_PORT": "8000",
                 "QQ_WEB_TARGET": LOCAL, "QQ_WEB_TARGET_PORT": "8001",
                 "QQ_WEB_ALLOWED": LOCAL + "/32"}, **extra)


class Settings(unittest.TestCase):
    def test_incomplete(self):
        for key in settings():
            env = settings()
            del env[key]
            with self.assertRaises(KeyError):
                proxy.Config.read(env)

    def test_fail_closed(self):
        for key in ("QQ_WEB_LISTEN", "QQ_WEB_TARGET"):
            for address in ("", ANY, "::", "host.invalid", BROADCAST):
                with self.assertRaises(ValueError):
                    proxy.Config.read(settings(**{key: address}))
        for network in ("", ANY + "/0", BROADCAST, LOCAL + "/8", LOCAL + ","):
            with self.assertRaises(ValueError):
                proxy.Config.read(settings(QQ_WEB_ALLOWED=network))
        for port in ("", "-1", "0", str(1 << 16), "1.5", "8001"):
            with self.assertRaises(ValueError):
                proxy.Config.read(settings(QQ_WEB_PORT=port))

    def test_allowed_peers(self):
        config = proxy.Config.read(settings(QQ_WEB_ALLOWED=LOCAL + "/32, " + str(LOOPBACK + 2)))
        self.assertTrue(config.accepts((LOCAL, 1)))
        self.assertTrue(config.accepts((str(LOOPBACK + 2), 1)))
        for peer in ((), None, ("::1", 1), (OTHER, 1)):
            self.assertFalse(config.accepts(peer))


class Relay(unittest.IsolatedAsyncioTestCase):
    async def test_denied_before_dial(self):
        relay = proxy.Relay(proxy.Config.read(settings()))
        with patch.object(asyncio, "open_connection") as dial:
            for peer, active in [(OTHER, 0), (LOCAL, proxy.MAX_CLIENTS)]:
                reply = Mock()
                reply.get_extra_info.return_value = (peer, 1)
                relay.active = active
                await relay.handle(None, reply)
                reply.close.assert_called_once()
                self.assertEqual(relay.active, active)
            dial.assert_not_called()

    async def test_dial_failure(self):
        relay = proxy.Relay(proxy.Config.read(settings()))
        reply = Mock()
        reply.get_extra_info.return_value = (LOCAL, 1)
        with patch.object(asyncio, "open_connection", side_effect=OSError):
            await relay.handle(None, reply)
        reply.close.assert_called_once()
        self.assertEqual(relay.active, 0)

    async def test_local_transfer(self):
        async def respond(reader, writer):
            try:
                writer.write(b"ready")
                await writer.drain()
                data = await reader.read()
                writer.write(data[::-1])
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(respond, LOCAL, 0) as upstream:
            port = upstream.sockets[0].getsockname()[1]
            env = settings(QQ_WEB_PORT="1", QQ_WEB_TARGET_PORT=str(port))
            relay = proxy.Relay(proxy.Config.read(env))
            async with await asyncio.start_server(relay.handle, LOCAL, 0) as server:
                reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
                try:
                    self.assertEqual(await asyncio.wait_for(reader.readexactly(5), 3), b"ready")
                    payload = bytes(range(256)) * 120
                    writer.write(payload)
                    await writer.drain()
                    writer.write_eof()
                    self.assertEqual(await asyncio.wait_for(reader.read(), 3), payload[::-1])
                finally:
                    writer.close()
                    await writer.wait_closed()


if __name__ == "__main__":
    unittest.main()
