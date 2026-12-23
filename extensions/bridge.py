"""Small host interface for the two imported command handlers. No AstrBot runtime."""
import asyncio
import base64
import json
import logging
from pathlib import Path
from types import SimpleNamespace

logger = logging.getLogger("cirno.plugins")
CONFIG = json.loads(Path("/settings/config.json").read_text())
OWNER = CONFIG["owner"]
PLATFORM = CONFIG["platform"]
ORIGIN = f"{PLATFORM}:FriendMessage:{OWNER}"
OUTBOX = asyncio.Queue(maxsize=16)
AstrBotConfig = dict
MessageChain = list


def get_astrbot_data_path():
    return "/state"


def get_astrbot_plugin_data_path():
    return "/state/plugin_data"


def Plain(text):
    return {"text": str(text)}


def At(qq):
    raise PermissionError("group mentions disabled")


class Image:
    @staticmethod
    def fromBase64(data):
        return {"image": data}

    @staticmethod
    def fromFileSystem(path):
        path = Path(path).resolve()
        root = Path("/state/plugin_data/astrbot_plugin_cqu_electricity/dashboard")
        if not path.is_relative_to(root) or not 0 < path.stat().st_size < 8_000_000:
            raise ValueError("Invalid dashboard path")
        return Image.fromBase64(base64.b64encode(path.read_bytes()).decode("ascii"))


class Context:
    def get_config(self, **kwargs):
        return {"admins_id": [OWNER]}

    def get_platform_inst(self, platform):
        if platform == PLATFORM:
            return SimpleNamespace(meta=lambda: SimpleNamespace(name="aiocqhttp"))

    async def send_message(self, origin, parts):
        if origin != ORIGIN:
            raise PermissionError("private recipient mismatch")
        done = asyncio.get_running_loop().create_future()
        await asyncio.wait_for(OUTBOX.put((parts, done)), 10)
        return await asyncio.wait_for(done, 50)


class Star:
    def __init__(self, context):
        self.context = context


class AstrMessageEvent:
    role = "admin"
    unified_msg_origin = ORIGIN

    def __init__(self, command, mid):
        self.message_str = command
        self.message_obj = SimpleNamespace(message_id=mid, group_id=None)
        self.replies = []

    def is_private_chat(self): return True
    def is_admin(self): return True
    def get_sender_id(self): return OWNER
    def get_platform_id(self): return PLATFORM
    def get_platform_name(self): return "aiocqhttp"
    def get_group_id(self): return ""
    def stop_event(self): pass
    def plain_result(self, text): return [Plain(text)]
    def chain_result(self, parts): return parts

    async def send(self, parts):
        self.replies.extend(parts)
