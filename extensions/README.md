# Cirno 插件

## QQ 指令帮助

好友私聊发送 `/9 help`，普通好友只看到自己可用的指令，管理员也可发 `/9` 查看总帮助。菜单根据当前好友关系、白名单、账号分配和功能开关生成。查看帮助不会提交签到、调用聊天模型或开放额外权限。

管理员在[插件管理台](../access/README.md#使用)逐个插件授权。群内要先勾选该群，普通成员还须是获准好友，设置群仅限管理员。可以直接发 `/9 skd` 等指令，也可以先 @ 机器人。结果只私发给发起人，私发失败不会转发到群。群里不展示个人菜单。

## 森空岛个人签到

管理员在「签到与生活 → 森空岛」授权好友。每人只操作自己的绑定，未绑定时不会使用管理员的账号。绑定、换绑、改时间和解绑都在好友私聊进行。

1. **绑定**　私聊发 `/9 skd 绑定 08:30`，用自己的森空岛 App 扫码。时间可省略，默认沿用原签到小时。只扫自己申请的码，不转发二维码，不在聊天中粘贴登录凭据。两分钟内未完成授权请重新申请。
2. **定时**　自动签到开启时，绑定成功后立即尝试一次。发 `/9 skd 时间 21:05` 可修改签到时间，按北京时间精确到分钟。按游戏核对记录，当天已签的不重复提交。关闭自动签到仍可手动签到。
3. **查记录**　`/9 skd status` 读取本地记录，`/9 skd` 手动签到，`/9 skd help` 查看说明。兼容 `/skdstatus`、`/skd` 和 `/skdhelp`。
4. **换绑或解绑**　发 `/9 skd 换绑`，新账号验证通过前保留原绑定。发 `/9 skd 解绑` 后，在 90 秒内发 `/9 skd 确认解绑` 删除本人的本地绑定。`/9 skd 取消` 可取消扫码或待确认的解绑。设备授权请在服务方管理。

移出白名单后暂停签到和报告，保留绑定。再次授权后按原计划恢复，不补签。本人仍是 QQ 好友时，可以在移出名单后私聊解绑。报告仅私发本人。自动签到和报告的总开关、好友开关见[定时任务](../deploy/CONTROLS.md#定时任务)。

## 网易云账号分配

在「签到与生活 → 网易云 → 账号分配」为每个账号选择管理员本人或一位 QQ 好友。NCMM 仍按原计划签到，插件按 `poll_seconds` 轮询结果。分配只改变报告去向和好友可查询的账号范围，不修改登录、定时计划或指令白名单。

- **收报告**　只私发分配后开始的签到结果。未分配、无法核实归属或收件人已不是好友时不发。总开关和收件人的「接收分配的报告」都要开启。管理员接收分给自己的报告还需开启 `网易通知 开`。重新分配或重新开启报告都不会补发旧报告。
- **查记录**　收报告不需要指令白名单。好友主动查询需要同时获得白名单授权和账号分配。`网易状态` 显示所分配账号各自最近一次结果，`网易记录` 每个账号最多显示最近三次，`网易帮助` 查看个人用法。查询范围可包含分配前的历史记录。
- **管理账号**　仅管理员可以发起整批手动签到、扫码登录或管理订阅。只在需要重新登录时使用 `网易登录`。通知开关不改变其他收件人的设置。

## 指令速查

好友私聊支持直接发送中文指令，也可加 `/` 或 `/9` 前缀。群内请按上方权限说明使用。已匹配的插件指令由本地插件处理，不进入模型会话。

| 功能 | 用法 |
| --- | --- |
| 森空岛 | `森空岛状态` 查本地记录，`森空岛签到` 手动签到，`/9 skd help` 查绑定说明 |
| 网易云查询 | `网易状态`、`网易记录`、`网易帮助`，也识别「网易云」前缀 |
| 网易云管理 | 仅管理员可用 `网易签到`、`网易登录`、`网易通知 开`、`网易通知 关`。登录和通知设置请在私聊操作 |
| 重庆大学电费 | `电费` 看板，`电费 刷新` 实时查询，`电费 详情`、`电费 历史`、`电费 月报 上月`、`电费 本轮` |
| 电费管理 | 管理员私聊发 `电费 帮助` 查看绑定格式，`电费 提醒` 查看设置，`电费 提醒 10元` 或 `电费 提醒 2天` 开启，`电费 提醒 关闭` 停止 |

电费查询沿用管理员的绑定。低余额提醒开启时还会私发给符合条件的电费白名单好友，请先确认分享范围。

## 运行方式

森空岛扫码需要在插件只读设置目录提供 `skland-scan-app` 文件。使用原森空岛 SDK 授权请求中的服务来源和公开应用标识，分别填入 JSON 字段 `origin` 和 `appCode`。只接受经过校验的鹰角 HTTPS 登录来源。缺少配置时停用扫码，原绑定仍可签到。管理员沿用原绑定文件，好友绑定独立保存在插件私有数据目录的 `skland-friends` 子目录。请勿提交绑定、扫码内容或登录数据。

管理员未单独设置森空岛签到时间时，沿用北京时间 `auto_sign_hour` 及 `auto_sign_delay` 随机延迟。个人计划按指定时分运行，按游戏核对当天的签到记录。错过执行时间不会补跑，可用 `森空岛状态` 检查后再手动补签。重庆大学电费沿用 `capture_times` 和错峰策略，迁移前需关闭已有电费提醒。

主程序与插件容器通过私有 Unix 套接字交换命令和通知。Rust 主程序核对权限并选择收件人。插件没有 OneBot 令牌、Codex 登录目录、宿主机 Docker 套接字或对外发布端口。插件入口为 `server.py`。运行镜像需要 Python 3.12、aiohttp、httpx、pycryptodome、qrcode、Pillow、Playwright、对应版本的 Chromium 和中文字体。迁移后让旧 AstrBot 容器保持停止并关闭自动重启，避免重复执行签到。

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

- 临时停用插件可执行 `sh ~/cirno/plugins.sh stop`。重新启用执行 `sh ~/cirno/plugins.sh activate`。
- 切回旧 AstrBot 可执行 `sh ~/cirno/switch.sh rollback`。它先停用 Cirno 与插件，再恢复 AstrBot。旧数据库不会包含迁移后新产生的记录。

## 从现有服务器重建

插件使用 [统一 Compose](../deploy/STACK.md) 的 plugins 服务。将已验证的本机插件运行镜像标记为 `local/cirno-plugins:runtime`，或在部署目录 `~/cirno/.env` 中设置 `CIRNO_PLUGIN_IMAGE`。保留旧版镜像和独立数据副本。更新 Rust 时按 [基础构建说明](../deploy/README.md) 运行测试和编译，在源码目录执行以下步骤，构建上下文只放 Rust 二进制。

```sh
mkdir -p ../plugin-image
cp target/debug/cirno ../plugin-image/
sudo docker build -t local/cirno:0.3-mentions -f deploy/Extensions.Dockerfile ../plugin-image
install -m 600 extensions/activate.sh ~/cirno/plugins.sh
install -m 600 deploy/switch.sh ~/cirno/switch.sh
install -m 600 extensions/*.py ~/cirno/addons/runtime/
sh ~/cirno/plugins.sh activate
```

首次迁移才需要从旧数据生成 `addons`。执行前将 `ASTRBOT_DATA` 设置为旧 AstrBot 数据目录的绝对路径、`CIRNO_PLUGIN_IMAGE` 设置为插件运行镜像名。目标目录必须为空，旧容器必须停止。现有实例不需要重做。

```sh
umask 077
mkdir -p ~/cirno/addons
sudo docker run --rm --network none --read-only --security-opt no-new-privileges --entrypoint python3 -v "$PWD/extensions/migrate.py:/migrate.py:ro" -v "${ASTRBOT_DATA:?}:/old:ro" -v "$HOME/cirno/addons:/export" "${CIRNO_PLUGIN_IMAGE:?}" -B /migrate.py
mkdir -p ~/cirno/addons/runtime
```
