# Cirno 单项目运维

需要从私有 `.env` 准备独立预览时，先看[配置生成指南](CONFIGURATION.md)。只将生成目录里的精简版 `.env` 用于 Compose 校验，源文件留在私有目录。已登记的维护服务会[自动应用普通参数](CONFIGURATION.md#已启用的服务自动重载)，无需另开容器或定时器。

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
| qq-web | 可选的 QQ 管理页局域网转发，默认不启动 |
| cirno | Rust 主程序、聊天、记忆、额度和内置插件 |
| plugins | Python 插件进程、离线语音、签到、报告及电费查询 |
| quiz-browser | 在隔离环境渲染公开网页和趣味测验，专用套接字只供 plugins 连接 |
| rsshub | 通过专用网络接入 plugins，按需提供限定的公开订阅路由，无宿主端口映射 |
| emoji | 表情目录读写接口 |
| directory | 好友、群和身份列表 |
| web | 局域网 HTTPS 管理台 |
| maint-listener | 管理员维护入口，验证 QQ 身份后通过私有套接字交给宿主机 |

## 本机 RSSHub

以模板中固定摘要的镜像启动 rsshub，只将 plugins 接到 feeds 网络。保留 plugins 原有网络。RSSHub 仅使用内存缓存，不挂载机器人数据或登录信息。不要发布端口、填写站点 Cookie 或开启用户指定域名的能力。插件只向预先核对的路由发起只读请求。普通 HTTPS 源走插件自己的公开地址校验。

预先在部署项目内创建 addons/feed-ipc，权限设为 0700，属主为容器运行用户。该目录只供 plugins 创建试读套接字和 web 只读挂载。管理台不需要访问通用插件接口。订阅清单在现有私有规则目录的 subscriptions.json 中原子保存，与功能设置分开。备份时一并保护，不要提交。详见[按名称查询订阅](CONTROLS.md#按名称查询订阅)。

订阅有两个独立的本机接口。管理台的试读经过管理员认证。机器人使用原私有挂载中的 public-feed.sock，两者仅供同一服务用户连接。插件只能接收公开来源、清理后返回文字，不挂载订阅清单。QQ 端的 named_feed 使用原消息的机器人、管理员、群或好友身份调用 available 和 permitted_feeds。读取前和回送前都检查会话权限与订阅配置，结果仅发到原会话。

更新时先核对编排差异，确认 RSSHub 健康后，试读公开来源并检查普通成员无默认查询权限。回退时仅移除新增服务及其专用挂载和网络，恢复原版本，保留私有规则目录。

## 独立浏览器

公开网页、订阅源与趣味测验共用 quiz-browser 和 plugins 的访客读取器。浏览器以普通用户运行，保留 Chromium 沙盒和无网容器。它只挂载专用套接字目录，不挂载插件配置、机器人数据、登录目录、Docker 套接字或其他服务的 IPC。插件只读挂载该目录。无需开放端口。插件逐个校验公开 HTTPS 地址、解析结果与重定向，直接连接已检查的地址。仅按需取回同站资源，跨站阅读须经选中的公开链接。请求不转发浏览器的凭据。

在干净的源码目录构建镜像，按 browser/.dockerignore 仅发送浏览器运行文件。另从 Playwright 发布版 v1.66.0 获取 utils/docker/seccomp_profile.json，在本地独立核实文件和摘要。设置 PROFILE 为该文件位置，EXPECTED 为核验后的 SHA-256，DEPLOY 为实际 Compose 项目目录。保留旧镜像和配置以便回退。

```sh
sudo docker build -t local/cirno-quiz:1 browser/
install -d -m 700 "$DEPLOY/browser" "$DEPLOY/browser/ipc"
python3 browser/profile_setup.py "$PROFILE" "$EXPECTED" > "$DEPLOY/browser/sandbox.new" &&
  mv "$DEPLOY/browser/sandbox.new" "$DEPLOY/browser/sandbox.json"
```

套接字目录须归容器里的普通用户所有。专用 seccomp 配置允许浏览器在自己的用户命名空间里切换根目录，容器所有初始能力仍全部丢弃。先在隔离环境验证 Chromium 沙盒可用，若主机不支持则保持功能关闭，不关闭沙盒。用模板比对原项目，保留原有路径和设置，在实际项目目录检查 Compose 解析结果，确认 quiz-browser 保持禁网、仅 plugins 增加浏览器专用只读挂载，所有新增服务均无端口映射。回退时先关闭公开浏览和网页答题，再用原清单、原镜像恢复相应服务，保留其他容器和所有原始数据。

每轮最多 96 个资源，单个 2 MiB、合计 14 MiB，整轮约 4 分钟超时。只支持可验证的公开 HTTPS 页面、UTF-8 文本和受限查询参数。脚本、图片和站内数据按需读取，禁用额外窗口、下载、嵌入框架、后台连接和服务工作线程。浏览器最多保留三个匿名页面，空闲时冻结并断开读取通道，过期或关闭时销毁上下文。答题用新的临时上下文，结束即销毁。

一般网页只读。模型只能选择当前可见的编号控件，不能提供访问地址或脚本。搜索只使用发起人明确指定的词。RSS、Atom 与 JSON Feed 转为惰性文本和可选公开链接。源码模式提取公开标签结构与控件说明，不提供脚本正文、隐藏字段或页面状态。

网页由 QQ 进程按机器人、群或私聊、发起人和人格绑定。浏览器和插件仅接收随机生成的一对短时标识，不接收任何 QQ 账号。切换会话、权限变化或标识不匹配时不能接续原页面。公开页面的可见文字和控件交给临时模型，页面标为私密时停止。截图在浏览器内检查，再由 QQ 复核原会话后返回。群内可见范围与普通回复相同。

趣味测验需要明确指令。网页答题与署名交卷默认都关闭，旧配置的答题授权仅允许试做。仅在允许署名时，插件才会在核对题面、实际选项、同站目标、字段白名单和机器人逐次授权后发送测验请求。无尽模式先确定题数，再开始、逐题判分、达到指定题数后结算。固定署名 Cirno，未知协议、额外字段、跳转和未确认请求都不会自动重试。截图只取当前可见的 1280 × 720 视窗，插件验证不超过 2 MiB 的 PNG。浏览器、插件和机器人需配套更新。运行 browser/test_worker.py 和 browser/test_visitor.py 时仅使用虚构页面，不向真实网站交卷。

## 使用 DPanel 维护

- 在面板的 cirno 本地任务里编辑清单和环境变量。选择“仅保存”写入文件，已运行的容器保持原状。面板更新环境变量后，在面板中继续维护这些值。请勿在自动部署或回滚期间同时编辑清单。
- 部署账户须能读取两个文件，并能在面板的 cirno 项目目录中原子替换清单。目录权限为 700，文件权限为 600。无需授予对面板数据库或其他项目的访问权限。
- 接入现有项目时先确认没有待部署候选、正在执行的维护或未完成的回滚。将面板里指向部署目录的挂载改为原机绝对路径，核对两边解析出的服务、卷和网络完全一致，再将部署目录中的两个入口替换为链接。重载宿主机维护服务后检查监听器重连。重新连接或恢复链接时也要重载维护服务，控制器在启动时解析清单实际位置。
- 控制器只更新主程序镜像和受管插件的两个只读挂载。插件发布目录仍位于部署账户的 `~/cirno/maintenance/releases` 下。更新失败时，回滚也写回面板文件。若发现链接被替换为普通文件，先比较两边的改动再恢复链接，不要用模板覆盖生产配置。

## 可选的 QQ 管理页转发

只在确需从可信局域网访问 QQ 管理页时启用。原有部署可继续使用自己的脚本和限制，不必替换。使用新版模板时，若需延续转发，在本机为 Compose 启用 `qq-web` 配置档。此服务与机器人管理台相互独立。

1. 在部署目录创建 `private/qq-web`，将此处的 [qq_web_proxy.py](qq_web_proxy.py) 复制为 `private/qq-web/proxy.py`。脚本只需对容器运行用户可读。先在源码的 `deploy` 目录用 `python3 -B -m unittest test_qq_web_proxy` 做本机回环测试。
2. 在部署机私有环境文件中填入下表各项。不要把环境文件或实际地址提交到仓库。
3. 用 `docker compose --profile qq-web config --quiet` 检查模板。确认管理页本身已开启认证，宿主机防火墙只允许可信来源。用 `docker compose --profile qq-web up -d qq-web` 启动。若需要随整栈启动，在本机 `COMPOSE_PROFILES` 中加入 `qq-web`。停用时先执行 `docker compose --profile qq-web stop qq-web`，再移除该配置档。
4. 从允许和未允许的设备分别验证。脚本只按 TCP 对端地址判断来源，不解析请求内容，不提供认证或加密。禁止接入公网端口映射、隧道或反向代理。不要允许会隐藏真实来源的转发设备。

| 本机变量 | 填写内容 |
| --- | --- |
| `CIRNO_QQ_WEB_LISTEN` | 宿主机指定的局域网或回环 IPv4 地址，禁止通配监听 |
| `CIRNO_QQ_WEB_PORT` | 宿主机未占用且容器用户有权绑定的 TCP 端口 |
| `CIRNO_QQ_WEB_ALLOWED` | 允许访问的单个 IPv4 地址或规范 CIDR，多个用英文逗号分隔，优先只填所需设备 |
| `CIRNO_UI_ADDRESS` | 沿用 SnowLuma 在管理网络的固定私有 IPv4 地址 |
| `CIRNO_QQ_WEB_TARGET_PORT` | QQ 管理页实际监听的 TCP 端口 |

以下是私有环境文件的留空模板。保留原有的 `CIRNO_UI_ADDRESS`，只填写需要新增的四项。

```dotenv
CIRNO_QQ_WEB_LISTEN=
CIRNO_QQ_WEB_PORT=
CIRNO_QQ_WEB_ALLOWED=
CIRNO_QQ_WEB_TARGET_PORT=
```

所有地址仅限 RFC 1918 私网或本机回环。任一设置缺失或校验失败时不监听。转发目标固定，拒绝未授权来源后不会连接管理页。为保护管理服务，限制并发连接和等待时间。

## 离线语音镜像

语音依赖安装在原有 plugins 服务的派生镜像。基础镜像使用 Python 3.12、NumPy 和提供 pysilk 的 silk-python 0.2.8。构建前在同架构的临时容器里准备 wheels，pyworld 需要本机构建工具。用干净的构建目录，仅放入 `deploy/Speech.Dockerfile`、`extensions/cirno_speech.py` 和 `wheels/`，避免发送配置文件或运行数据。

```sh
python3 -m pip wheel --no-deps -w wheels pyopenjtalk-plus==0.4.1.post11 pypinyin==0.56.0 sudachipy==0.7.0 sudachidict_core==20261015 pyworld==0.3.5 setuptools==80.9.0 alkana==0.0.3 py3langid==0.4.0
sudo docker build --network none -f Speech.Dockerfile --build-arg PLUGIN_BASE="${CIRNO_PLUGIN_IMAGE:?}" -t local/cirno-plugins:speech-v4 .
```

从已有 V3 镜像升级时，只需准备两个新增依赖 alkana、py3langid 的 wheel，并核实基础环境已有 NumPy 2 或更高版本。构建目录不含运行数据。保留 emoji 的原始镜像。首次接入语音时一起更新管理台静态文件及 web.py。V4 需要配套更新主程序、plugins 镜像和插件只读源码挂载。语音协议沿用 speech_v1，长度零专指主动跳过，断开连接仍为失败。升级前备份生效清单并记录原镜像及挂载，回滚时成套恢复。不要将线上套接字挂到测试容器。

用 `deploy/test_speech.py --articulation` 验证连读、相邻元音、叠字和 SILK 解码。中文对易粘连的元音使用 5 毫秒交叉淡化。用 `deploy/test_speech.py --languages` 验证日语、英语词典、混读、其他语种整条跳过及四段 SILK 试听。测试容器使用与生产相同的合成代码，勿用本地模块遮盖镜像中的语音包。

性能测试在隔离容器里运行 `deploy/test_speech.py`，将空白可写目录挂载为 `/ipc`，输出首句和连续合成耗时、解码时长、占用及试听文件。联调时将插件的运行源码只读挂载为 `/runtime`，运行同一脚本并加 `--serve`。另一个主程序测试容器共享这个临时目录，分别挂载为 `/ipc` 和 `/test-media`。将模拟模型脚本 `deploy/test_quote_media.py` 只读挂载到 `/check.py`，设置 `CIRNO_PLUGIN_SOCKET=/ipc/test.sock`，运行 `deploy/smoke.py --mentions --dialogue --speech`。两个测试容器均禁用外部网络，完成后在临时目录创建 `stop` 文件结束测试服务。

## 新增或更新插件

1. 本地或 QQ 维护新增 Rust 逻辑时，编入 cirno。Python 功能注册到现有 plugins 进程，复用鉴权、调度、数据和 IPC。两者都不需要手工再启动服务。QQ 维护只编辑授权的现有源码，测试并确认后只重建变化的服务，回滚时恢复同一份清单。
2. 需要独立进程、网络或私有挂载的插件必须通过受信的本地变更加入同一个 services 节点。添加固定镜像、最小挂载、重启策略、健康检查和移除步骤。运行数据置于部署目录，主机专属值通过私有环境文件引用。不要向插件挂载容器引擎、维护控制目录或发布目录。
3. 合并模板变更时，以当前部署文件为基础保留实际版本和插件挂载，先备份清单并核对无活动维护。执行 `sudo docker compose config -q` 和 `sudo docker compose config --services`。单独更新用 `sudo docker compose up -d --no-deps --force-recreate --wait 服务名`。检查容器所属项目、业务探针和权限。失败时先移除本次新增的容器，恢复备份清单，再按相同方式重建受影响服务。不要使用会删除数据卷的命令。

## 主机准备和恢复

- 在部署机器上保存模板和本机环境文件，后者权限 600。根据现有容器检查结果设置 CIRNO_QQ_IMAGE、CIRNO_PLUGIN_IMAGE、CIRNO_QQ_STATE、CIRNO_LOGIN_VOLUME、CIRNO_CONFIG_VOLUME、CIRNO_QQ_NETWORK、CIRNO_EGRESS_NETWORK、CIRNO_UI_NETWORK、CIRNO_UI_ADDRESS 和 CIRNO_EMOJI_NETWORK。登录卷对应 QQ 配置目录，第二个卷对应 napcat 配置目录。缺少必需项会停止解析。不要把渲染后的配置上传。
- 准备已验证的主程序镜像和基础镜像。沿用原有 private、data、addons、access、maintenance、health.py、probe.py。需要 QQ 管理页转发时按下文准备脚本，表情服务使用 private 下的 emoji 目录。准备现有登录、证书、配置和插件文件，确保部署账户可读写所需目录。创建权限 700 的 maintenance/control，只有监听器只读挂载这个目录。
- 用同一运行用户创建权限 700 的 access/emoji 目录，把 maintenance/emoji_gateway.py 部署为 private/emoji/gateway.py。仅 emoji 和 web 挂载这个目录，管理台只读挂载，使用 manage.sock 管理清单。机器人继续走独立的 catalog.sock，无标签编辑、停用或恢复接口。标签文件和套接字均不进版本库。
- 宿主机上的 cirno-maint.service 负责确认、构建、回滚和受保护的 Git 同步。它不会单独拉起 QQ 监听器。维护期间不要同时更换清单。构建、模型和离线测试的临时容器完成即清理。
- 主程序冷启动会等待 OneBot 监听端口就绪。若 QQ 未登录，先检查网关，等待期间主程序不会循环重启。整体维护可用 `sudo docker compose stop` 和 `sudo docker compose up -d`。替换网关时使用完整项目执行 up，并核对 cirno、directory、maint-listener 都加入新网关网络。检查 `sudo docker compose exec -T cirno python3 /app/probe.py`、插件健康、管理台刷新和监听器健康。不要同时启动旧网关或旧转发服务。
- 原 AstrBot 已停用。旧版初始化和迁移脚本不用于日常启动。跨主机迁移还要单独安全转移私有数据、镜像、外部网络和卷，不能通过 Git 同步这些内容。
