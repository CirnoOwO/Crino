# Cirno 私聊插件

## 指令速查

仅管理员好友私聊可用。可以直接发中文指令，也可以加 `/` 或 `/9` 前缀。发 `插件` 查看简表。私聊指令先进入 Rust 分发，匹配后直接调用本机插件，不进入模型会话。

| 功能 | 用法 |
|---|---|
| 森空岛 | `森空岛状态` 读取本地最后签到日期，`森空岛签到` 或 `/skd` 签到，`/skdhelp` 查看绑定说明 |
| 网易云 | `网易状态`、`网易签到`、`网易记录`、`网易登录`、`网易通知 开`、`网易通知 关`，也识别“网易云”前缀 |
| 重庆大学电费 | `电费` 看板，`电费 刷新` 实时查询，`电费 详情`、`电费 历史 7`、`电费 月报 上月`、`电费 本轮` |
| 电费绑定与提醒 | `电费 帮助` 查看绑定格式，`电费 提醒` 查看设置，`电费 提醒 10元` 或 `电费 提醒 2天` 开启，`电费 提醒 关闭` 停止 |

迁移已绑定的账号后可先查状态，确认是否需要重新登录。重新绑定森空岛时要注意 QQ 会保留聊天记录，勿在群聊、模型会话或工单里粘贴凭据。网易登录会创建新的扫码会话，只有原主账号需要重新登录时才使用。

## 运行方式

网易签到由 ncmm 的原定时任务执行，插件按 `poll_seconds` 轮询记录并发送订阅报告。森空岛按北京时间 `auto_sign_hour` 及 `auto_sign_delay` 随机延迟运行，按游戏检查当日记录。重庆大学电费沿用 `capture_times` 和错峰策略，迁移前需关闭已有电费提醒。停机错过的森空岛任务不会自动补跑，发送 `森空岛状态` 检查后可手动补签。

主程序与插件容器仅通过私有 Unix 套接字交换命令和通知，目标 QQ 由 Rust 端固定为唯一管理员。插件没有 OneBot 令牌、Codex 登录目录、宿主机 Docker 套接字或对外发布端口。插件容器的入口是独立的 `server.py`，需要提供包含 Python 3.12、aiohttp、httpx、pycryptodome、Playwright、对应 Chromium 和中文字体的运行镜像。迁移后让旧 AstrBot 容器保持停止并关闭自动重启。不要同时启动两套签到服务。

服务器部署目录是 `~/cirno`。独立配置、签到绑定、电费数据库分别保存在 `addons/settings` 和 `addons/data`，不要放入源码包。首次离线迁移脚本 `migrate.py` 从原服务器已安装的森空岛 v1.4.0、网易助手 v0.1.0、电费 v0.1.18 提取 API 和业务模块，生成 `addons/code`，移除对 AstrBot 核心、白名单补丁和模型工具的依赖。源码包不含第三方插件副本或登录信息。原 AstrBot 数据作为迁移时点备份，不与新实例双向同步。

## 验证与恢复

以下命令在部署用户下执行。

```sh
cd ~/cirno
sudo docker compose ps
sudo docker exec cirno python3 /app/health.py
sudo docker exec cirno python3 /app/probe.py
sudo docker exec cirno-plugins python3 /runtime/health.py
```

插件自检只请求帮助，不提交签到。源码中的 `test_plugins.py` 使用模拟结果。集成测试 `check.py --refresh` 会执行一次真实电费查询，仅在明确需要时运行。不要在正在收取通知的生产套接字上同时运行另一份模拟机器人。

- 只回退插件和主程序版本可执行 `sh ~/cirno/plugins.sh rollback`，这会停止插件并恢复原来的独立 Cirno。重新启用执行 `sh ~/cirno/plugins.sh activate`。
- 切回旧 AstrBot 可执行 `sh ~/cirno/switch.sh rollback`。它先停用 Cirno 与插件，再恢复 AstrBot。旧数据库不会包含迁移后新产生的记录。

## 从现有服务器重建

插件版使用 `deploy/compose.plugins.yaml`。将已验证的本机插件运行镜像标记为 `local/cirno-plugins:runtime`，或在部署目录 `~/cirno/.env` 中设置 `CIRNO_PLUGIN_IMAGE`。保留旧版镜像和独立数据副本。更新 Rust 时按 [基础构建说明](../deploy/README.md) 运行测试和编译，在源码目录执行以下步骤，构建上下文只放 Rust 二进制。

```sh
mkdir -p ../plugin-image
cp target/debug/cirno ../plugin-image/
sudo docker build -t local/cirno:0.3-mentions -f deploy/Extensions.Dockerfile ../plugin-image
install -m 600 deploy/compose.plugins.yaml ~/cirno/compose.plugins.yaml
install -m 600 extensions/activate.sh ~/cirno/plugins.sh
install -m 600 deploy/switch.sh ~/cirno/switch.sh
install -m 600 extensions/*.py ~/cirno/addons/runtime/
sudo docker compose -f ~/cirno/compose.plugins.yaml up -d --force-recreate plugins
sh ~/cirno/plugins.sh activate
```

首次迁移才需要从旧数据生成 `addons`。执行前将 `ASTRBOT_DATA` 设置为旧 AstrBot 数据目录的绝对路径、`CIRNO_PLUGIN_IMAGE` 设置为插件运行镜像名。目标目录必须为空，旧容器必须停止。现有实例不需要重做。

```sh
umask 077
mkdir -p ~/cirno/addons
sudo docker run --rm --network none --read-only --security-opt no-new-privileges --entrypoint python3 -v "$PWD/extensions/migrate.py:/migrate.py:ro" -v "${ASTRBOT_DATA:?}:/old:ro" -v "$HOME/cirno/addons:/export" "${CIRNO_PLUGIN_IMAGE:?}" -B /migrate.py
mkdir -p ~/cirno/addons/runtime
```
