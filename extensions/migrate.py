"""Offline, one-time extraction. /old is a read-only AstrBot data volume."""
import ast
import json
import os
import shutil
import sqlite3
from pathlib import Path

os.umask(0o077)
old, out = Path('/old'), Path('/export')
src, settings, data = out/'code', out/'settings', out/'data'
if any(out.iterdir()):
    raise SystemExit("Refusing to overwrite plugin files")
for path in (src, settings, data, out/'ipc'):
    path.mkdir()
def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def store(path, obj):
    path.write_text(json.dumps(obj,ensure_ascii=False))

def database(path):
    return sqlite3.connect(f'file:{path}?mode=ro',uri=True)

def adapt(package, text):
    # Retain the installed business logic. Remove framework imports, hook
    # decorators, whitelist patching and LLM tools from the two command modules.
    tree = ast.parse(text)
    tree.body = [node for node in tree.body if not (
        isinstance(node,ast.ImportFrom) and (node.module or "").startswith('astrbot'))]
    start = int(isinstance(tree.body[0],ast.ImportFrom) and tree.body[0].module=='__future__')
    tree.body.insert(start,ast.parse('from bridge import (Star, Context, AstrBotConfig, AstrMessageEvent, logger, Plain, At, Image, MessageChain, get_astrbot_data_path, get_astrbot_plugin_data_path)').body[0])
    for cls in (n for n in tree.body if isinstance(n,ast.ClassDef)):
        cls.decorator_list=[]
        for fn in list(cls.body):
            if not isinstance(fn,(ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if fn.name == "_operation_tool" or any('llm_tool' in ast.unparse(x) for x in fn.decorator_list):
                cls.body.remove(fn)
                continue
            fn.decorator_list=[d for d in fn.decorator_list if not ast.unparse(d).startswith("filter.")]
            if fn.name in ("_install_private_commands","_remove_private_commands"):
                fn.body = [ast.Pass()]
    result = ast.unparse(tree).replace('首次配置：在 AstrBot 插件设置填写 ncmm 管理密码。','仅限管理员私聊使用。')
    assert 'from astrbot.' not in result and 'import astrbot.' not in result
    compile(result,package,'exec')
    return result+'\n'

names = ['astrbot_plugin_skland','astrbot_plugin_ncmm','astrbot_plugin_cqu_electricity']
cfg = load(old/'cmd_config.json')
owner, = [str(v) for v in cfg['admins_id']]
assert owner.isdecimal()
platform, = [a['id'] for a in cfg['platform'] if a['type']=='aiocqhttp' and a['enable']]
origin=f"{platform}:FriendMessage:{owner}"
configs=[load(old/'config'/(m+'_config.json')) for m in names]
sk,nc,cq=configs
assert owner in map(str,nc['admin_qqs']) and cq['enable_private']
nc['admin_qqs']=[owner]
nc['notifications_enabled']=True
cq['allowed_groups']=[]
assert not cq.get('token_file')
store(settings/'config.json',dict(owner=owner,platform=platform,sk=sk,nc=nc,cq=cq))
conn=database(old/'data_v4.db')
users=json.loads(conn.execute("SELECT value FROM preferences WHERE scope='plugin' AND scope_id=? AND key='users'",("azincc/astrbot_plugin_skland",)).fetchone()[0])['val']
assert users[owner].get('token')
store(data/'skland.json',{k:users[owner][k] for k in ('token','last_sign','nickname') if k in users[owner]})
conn.close()
for name in names[1:]:
    (data/'plugin_data'/name).mkdir(parents=True)
ns=load(old/'plugin_data'/names[1]/'state.json')
ns['subscribers']={owner:origin}
store(data/'plugin_data'/names[1]/'state.json',ns)
path=Path("plugin_data")/names[2]/'electricity.db'
db=database(old/path)
copy=sqlite3.connect(data/path)
db.backup(copy)
assert copy.execute('pragma integrity_check').fetchone()==('ok',)
assert copy.execute('select count(*) from subscriptions where enabled=1').fetchone()==(0,)
assert copy.execute('select count(*) from user_bindings where platform_id=? and user_id=?',(platform,owner)).fetchone()==(1,)
assert copy.execute('select count(*) from user_bindings').fetchone()==(1,)
print("CQU rows copied:",copy.execute('select count(*) from query_runs').fetchone()[0])
copy.close()
db.close()
for name,alias,modules in zip(names,('sk','nc','cq'),(
    'skland_api.py','client.py main.py',
    'actions.py calendar_model.py client.py dashboard.py dashboard_model.py history.py messages.py models.py reminders.py repository.py scheduler.py service.py settlement.py summary.py main.py template.html calendar_template.html LICENSE')):
    dest=src/alias
    dest.mkdir()
    (dest/'__init__.py').touch()
    for f in modules.split():
        original=old/'plugins'/name/f
        if f=='main.py':
            (dest/f).write_text(adapt(alias,original.read_text(encoding="utf-8-sig")))
        else:
            shutil.copyfile(original,dest/f)
    shutil.copyfile(old/'plugins'/name/'metadata.yaml',dest/'metadata.yaml')
for f in [*out.rglob('*'), out]:
    os.chown(f,1000,1000)
print("Migrated owner-only plugin data and code; no writes to source.")
