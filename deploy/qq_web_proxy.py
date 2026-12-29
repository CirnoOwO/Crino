"""Optional TCP relay for the QQ console. Supply all endpoints at deployment."""

import asyncio
import ipaddress
import os
from dataclasses import dataclass

# Resource protection for a management page, including long-lived WebSockets.
TCP_PORTS = 1 << 16
MAX_CLIENTS = 32
CONNECT_TIMEOUT = 8
IDLE_TIMEOUT = 300


def local_prefix(address):
    """Minimum safe prefix for this RFC 1918 or loopback IPv4 address."""
    first, second, *_ = address.packed
    if first in (10, 127):
        return 8
    if first == 172 and 16 <= second <= 31:
        return 12
    if first == 192 and second == 168:
        return 16
    raise ValueError("expected a private or loopback IPv4 address")


def endpoint(env, address_key, port_key):
    address = ipaddress.IPv4Address(env[address_key])
    local_prefix(address)
    value = env[port_key]
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) < TCP_PORTS:
        raise ValueError("invalid TCP port")
    return str(address), int(value)


@dataclass(frozen=True)
class Config:
    listen: tuple
    target: tuple
    sources: tuple

    @classmethod
    def read(cls, env):
        listen = endpoint(env, "QQ_WEB_LISTEN", "QQ_WEB_PORT")
        target = endpoint(env, "QQ_WEB_TARGET", "QQ_WEB_TARGET_PORT")
        if listen == target:
            raise ValueError("the relay cannot target itself")
        allowed = tuple(ipaddress.IPv4Network(entry.strip())
                        for entry in env["QQ_WEB_ALLOWED"].split(","))
        for network in allowed:
            if network.prefixlen < local_prefix(network.network_address):
                raise ValueError("source range too broad")
        return cls(listen, target, allowed)

    def accepts(self, peer):
        try:
            address = ipaddress.IPv4Address(peer[0])
        except (ValueError, TypeError, IndexError):
            return False
        return any(address in network for network in self.sources)


async def pump(reader, writer):
    while True:
        block = await asyncio.wait_for(reader.read(16 * 1024), IDLE_TIMEOUT)
        if not block:
            if writer.can_write_eof():
                writer.write_eof()
            return
        writer.write(block)
        await asyncio.wait_for(writer.drain(), IDLE_TIMEOUT)


class Relay:
    def __init__(self, config):
        self.config = config
        self.active = 0

    async def handle(self, client, reply):
        outgoing = None
        tasks = []
        accepted = False
        try:
            peer = reply.get_extra_info("peername")
            if self.active >= MAX_CLIENTS or not self.config.accepts(peer):
                return
            self.active += 1
            accepted = True
            server, outgoing = await asyncio.wait_for(
                asyncio.open_connection(*self.config.target), CONNECT_TIMEOUT)
            tasks = [asyncio.create_task(pump(client, outgoing)),
                     asyncio.create_task(pump(server, reply))]
            await asyncio.gather(*tasks)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            reply.close()
            if outgoing is not None:
                outgoing.close()
            for task in tasks:
                task.cancel()
            if accepted:
                self.active -= 1
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)


async def run(config):
    relay = Relay(config)
    async with await asyncio.start_server(relay.handle, *config.listen) as server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(run(Config.read(os.environ)))
    except (ValueError, KeyError, OSError):
        raise SystemExit("QQ console relay unavailable. Check the private settings and listener.")
