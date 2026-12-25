# Cirno 单项目运维

项目名固定为 `cirno`。由 DPanel 管理时，面板项目目录下的 `compose.yaml` 和 `.env` 是唯一生效的配置。部署目录中的同名文件都是指向它们的符号链接。未使用面板的机器仍可直接在部署目录放置这两个文件。登录卷和宿主机目录也需要保留。

```sh
cd "$(dirname "$(readlink -f "$HOME/cirno/compose.yaml")")"
sudo docker compose config -q
sudo docker compose ps -a
sudo docker compose logs --tail 50 maint-listener
sudo docker compose up -d --wait --wait-timeout 180
```

| 服务 | 用途 |
| --- | --- |
| snowluma | QQ 登录、OneBot，使用原来的三个外部网络和两个外部卷 |
| qq-web | 原有 QQ 管理页局域网转发，保留绑定地址和来源限制 |
| cirno | Rust 主程序、聊天、记忆、额度和内置插件 |
| plugins | Python 插件进程、签到、报告及电费查询 |
| emoji | 表情目录读写接口 |
| directory | 好友、群和身份列表 |
| web | 局域网 HTTPS 管理台 |
| maint-listener | 管理员维护入口，验证 QQ 身份后通过私有套接字交给宿主机 |

## 使用 DPanel 维护

- 在面板的 cirno 本地任务里编辑清单和环境变量。选择“仅保存”写入文件，已运行的容器保持原状。面板更新环境变量后，在面板中继续维护这些值。请勿在自动部署或回滚期间同时编辑清单。
- 部署账户须能读取两个文件，并能在面板的 cirno 项目目录中原子替换清单。目录权限为 700，文件权限为 600。无需授予对面板数据库或其他项目的访问权限。
- 接入现有项目时先确认没有待部署候选、正在执行的维护或未完成的回滚。将面板里指向部署目录的挂载改为原机绝对路径，核对两边解析出的服务、卷和网络完全一致，再将部署目录中的两个入口替换为链接。重载宿主机维护服务后检查监听器重连。重新连接或恢复链接时也要重载维护服务，控制器在启动时解析清单实际位置。
- 控制器只更新主程序镜像和受管插件的两个只读挂载。插件发布目录仍位于部署账户的 `~/cirno/maintenance/releases` 下。更新失败时，回滚也写回面板文件。若发现链接被替换为普通文件，先比较两边的改动再恢复链接，不要用模板覆盖生产配置。

## 新增或更新插件

1. 本地或 QQ 维护新增 Rust 逻辑时，编入 cirno。Python 功能注册到现有 plugins 进程，复用鉴权、调度、数据和 IPC。两者都不需要手工再启动服务。QQ 维护只编辑授权的现有源码，测试并确认后只重建变化的服务，回滚时恢复同一份清单。
2. 需要独立进程、网络或私有挂载的插件必须通过受信的本地变更加入同一个 services 节点。添加固定镜像、最小挂载、重启策略、健康检查和移除步骤。运行数据置于部署目录，主机专属值通过私有环境文件引用。不要向插件挂载容器引擎、维护控制目录或发布目录。
3. 合并模板变更时，以当前部署文件为基础保留实际版本和插件挂载，先备份清单并核对无活动维护。执行 `sudo docker compose config -q` 和 `sudo docker compose config --services`。单独更新用 `sudo docker compose up -d --no-deps --force-recreate --wait 服务名`。检查容器所属项目、业务探针和权限。失败时先移除本次新增的容器，恢复备份清单，再按相同方式重建受影响服务。不要使用会删除数据卷的命令。

## 主机准备和恢复

- 在部署机器上保存模板和本机环境文件，后者权限 600。根据现有容器检查结果设置 CIRNO_QQ_IMAGE、CIRNO_PLUGIN_IMAGE、CIRNO_QQ_STATE、CIRNO_LOGIN_VOLUME、CIRNO_CONFIG_VOLUME、CIRNO_QQ_NETWORK、CIRNO_EGRESS_NETWORK、CIRNO_UI_NETWORK、CIRNO_UI_ADDRESS 和 CIRNO_EMOJI_NETWORK。登录卷对应 QQ 配置目录，第二个卷对应 napcat 配置目录。缺少必需项会停止解析。不要把渲染后的配置上传。
- 准备已验证的主程序镜像和基础镜像。沿用原有 private、data、addons、access、maintenance、health.py、probe.py。QQ 转发脚本放到 private 下的 qq-web 目录，表情服务使用 private 下的 emoji 目录。准备现有登录、证书、配置和插件文件，确保部署账户可读写所需目录。创建权限 700 的 maintenance/control，只有监听器只读挂载这个目录。
- 用同一运行用户创建权限 700 的 access/emoji 目录，把 maintenance/emoji_gateway.py 部署为 private/emoji/gateway.py。仅 emoji 和 web 挂载这个目录，管理台只读挂载，使用 manage.sock 管理清单。机器人继续走独立的 catalog.sock，无标签编辑、停用或恢复接口。标签文件和套接字均不进版本库。
- 宿主机上的 cirno-maint.service 负责确认、构建、回滚和受保护的 Git 同步。它不会单独拉起 QQ 监听器。维护期间不要同时更换清单。构建、模型和离线测试的临时容器完成即清理。
- 主程序冷启动会等待 OneBot 监听端口就绪。若 QQ 未登录，先检查网关，等待期间主程序不会循环重启。整体维护可用 `sudo docker compose stop` 和 `sudo docker compose up -d`。替换网关时使用完整项目执行 up，并核对 cirno、directory、maint-listener 都加入新网关网络。检查 `sudo docker compose exec -T cirno python3 /app/probe.py`、插件健康、管理台刷新和监听器健康。不要同时启动旧网关或旧转发服务。
- 原 AstrBot 已停用。旧版初始化和迁移脚本不用于日常启动。跨主机迁移还要单独安全转移私有数据、镜像、外部网络和卷，不能通过 Git 同步这些内容。
