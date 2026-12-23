# Cirno 管理员维护

默认只接受唯一管理员的 QQ 好友私聊纯文本。可选开通一个维护群。临时会话、转发、引用、过期事件和机器人自己的消息不进入维护流程。不要把账号、令牌或密码写入需求。普通私聊仍是只读会话。

| 发送内容 | 效果 |
|---|---|
| `/维护` | 查看指令 |
| `/维护 修改 把插件帮助里的网易签到改成网易云签到` | 在独立副本生成修改并运行测试 |
| `/维护 状态` | 查询状态，待确认时可重新查看摘要和确认码 |
| `/维护 差异 1` | 查看第一页代码差异，后续页修改页码 |
| `/维护 确认 <确认码>` | 在 30 分钟内单独发送，部署通过测试的指定版本 |
| `/维护 取消` | 放弃待确认的版本 |

每次处理一个任务。生成或测试期间无法取消，待确认时可以取消。确认前请查看所有差异，特别注意数据写入、权限和网络行为。测试失败或过期需要重新提需求。不会自动推送 GitHub。

## 指定维护群

在服务器的 `~/cirno/private/maintenance.toml` 里填写 `group_id = <群号>`（把尖括号及其内容替换为整数），将权限设为 600。空闲时重启 `cirno-maint.service` 生效。移除配置并重启维护服务可以关闭群维护。

只有同一个机器人管理员在指定群每次用 QQ 的 @ 功能选中琪露诺并发送上述指令才能操作。群主、群管理员和其他成员不会自动获得权限。群内发起的维护会在原群回复，差异和一次性确认码对全群可见。私聊发起的候选不能在群里查看、取消或部署。不要在源码或维护请求中包含敏感信息。

## 范围与隔离

- 日常消息交给 Cirno。Rust 主程序预留 `/维护`，独立监听器从 SnowLuma 验证登录和消息身份，按请求来源向管理员私聊或指定维护群发送文本。它使用回环 OneBot 连接，不开放新端口。
- Codex CLI 使用单独的临时只读环境，禁用 Shell、应用和网页搜索。用户本次需求、源码索引及模型选中的源码片段会交给 Codex。输出为结构化文本替换，控制器校验路径、匹配和大小。仅支持修改现有 Rust 源码、插件运行模块与移植插件的 Python 和 HTML。新增依赖、维护服务本身、部署配置和个人数据不开放给 QQ。
- 控制器以原部署账户运行，使用现有 Docker 权限。聊天、监听、模型和测试容器不挂载 Docker 套接字。测试使用离线网络和模拟账号。每次运行插件测试与模拟 QQ 检查，变更 Rust 时另做离线编译和 Rust 测试。
- 确认码对应候选源码摘要、镜像和部署配置。确认仅消费一次。健康检查覆盖主程序、OneBot、管理员好友关系、Codex 登录、插件和重启次数。部署期间发生错误或中断时，恢复原 Compose 文件和原镜像、插件代码路径并重建受影响的服务。控制器重启后优先处理未完成的回滚。
- 回滚仅覆盖部署和启动检查阶段，不撤销数据库写入、外部签到、已发消息或稍后才出现的业务问题。涉及数据迁移时需另做备份和人工部署。

## 服务器维护

在部署账户的 `~/cirno/maintenance` 下，`trusted` 存放控制器、监听器及固定测试脚本，`releases` 保存各次源码，`state.json` 记录当前版本和待确认差异。该目录包含私有数据，不能提交到 Git。定期检查磁盘余量和旧候选镜像。在线版的后续维护以当前 release 为准，本地源码不会自动同步。

Linux 环境需要 Python 3.11、systemd、Docker Compose、既有 Codex 登录、离线 Rust 缓存与插件运行镜像。服务模板中的 `@USER@`、`@HOME@` 应替换成实际部署账户及主目录。首次启用应先准备与线上版本一致的源码和插件目录，复制可信脚本及 `deploy/smoke.py`、`deploy/Extensions.Dockerfile`、`extensions/test_plugins.py` 到 trusted，调用 controller.initialize() 一次。禁止在有未完成部署时重新初始化。

```sh
cd ~/cirno/maintenance/trusted
python3 -B test_maintenance.py -v
systemctl status cirno-maint.service
sudo docker exec cirno python3 /app/probe.py
sudo docker exec cirno-plugins python3 /runtime/health.py
```

空闲时可用 `sudo systemctl disable --now cirno-maint.service` 关闭维护通道。主程序仍保留指令拦截。恢复使用 `sudo systemctl enable --now cirno-maint.service`。维护期间不要同时手动更换主程序或插件版本。
