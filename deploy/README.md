# Cirno 运行与恢复

日常运维、迁移和新增插件请先看 [统一 Compose](STACK.md) 和 [插件运行手册](../extensions/README.md)。以下的 AstrBot 切换脚本仅用于旧系统首次迁移，不用于日常升级。

## 日常使用

保持 `owner_private_only = true`。管理员可在好友私聊里直接提问，用 `/9` 查看指令，`/9 new` 开新会话，`/9 ls` 查看最近会话，`/9 stop` 停止当前回答。也可以用 `/a`。普通好友的私聊问答默认关闭，在管理台的[聊天人格](../access/README.md#聊天人格)中逐人开启。临时会话不能提问。

在 `private/cirno.toml` 顶层设置 `allow_owner_group_mentions = true`，允许管理员在群里 @ 机器人提问。部署模板已开启，旧配置缺省关闭。启用[维护服务](../maintenance/README.md)后，可为设置群之外的普通群开放成员提问。支持 QQ 提及和手打 `@琪露诺`。开启「直接回复免 @」后，直接回复机器人可以追问，引用群友仍需 @ 机器人。群聊按群和发言人隔离对话与[人物画像](../access/README.md#群成员画像)，私聊另存。

单管理员部署中，好友可以私聊发送 [`/9 help`](../extensions/README.md#qq-指令帮助)。签到和电费的[插件白名单](../access/README.md#使用)独立于问答权限。群里用指令要先授权该群，普通成员还须是该插件的获准好友。可以直接发送 `/9 skd` 等指令，也可先 @ 机器人。结果仅私发给发起人。好友申请通知、签到任务和报告各有[功能设置](CONTROLS.md)。

如需停用管理员群聊问答，把 `allow_owner_group_mentions` 改为 `false`，在部署目录执行 `sudo docker compose up -d --no-deps --force-recreate cirno`。如需同时停用群内插件指令，另行移除相应群授权。SnowLuma 的 `#sl` 独立响应，需在其管理页关闭状态指令。

本部署使用 Rust、Kovi 和 Codex CLI 的 stdio app-server，沿用 SnowLuma 的 QQ 登录。默认只接入 QQ。聊天使用只读沙箱，关闭 shell、统一命令执行和应用。不要把登录目录或私有配置提交到 Git。

### 博客公开内容直读

在插件已有的只读设置目录放置私有文件 `public-blog.json`，容器内路径为 `/settings/public-blog.json`。只按链接读取时仅填 `host`。如需支持无链接查询最近公开的日记，还需同时填 `author`（作者标识）、`tag`（日记标签）和 `label`（作者显示名）。下面仅演示格式。无需登录信息，不要提交配置文件。

```json
{"host":"blog.example.org","author":"sprite","tag":"演示日记","label":"小雪"}
```

保留模板的实时联网模式，在「聊天互动 → 联网检索」开启聊天联网检索和博客直读。用户可发送或直接引用本站公开文章 `/archives/…`、瞬间详情或 `/moments` 筛选页，也可问「你最近写了什么？」。提问有链接时优先读取指定页面。无链接提问从作者和标签筛选页选择署名、标签、日记标识符合的最新公开日记。只有域名时会提示提供链接。没有站点配置时，普通链接沿用原检索。

读取器只请求本站 HTTPS 访客页面，不跟随重定向，不读取日记本、评论或管理页。解析依赖主题的正文标记，主题变化后要复测。为保护插件内存、响应时间和模型上下文，单页限制 2 MiB，读取总时限 10 秒，每轮资料约 1.2 万字符。截取时提示模型说明范围。公开正文随当轮聊天计入用量。

### 普通网页检索

聊天模板启用 Codex 托管的实时网页搜索。发公开链接时可让琪露诺阅读原文，需要近期资料时它可以主动搜索并给出出处。普通群成员仍需 @，无需另发搜索指令。搜索关键词和网址可能发送给外部服务，勿粘贴含凭据的链接或个人资料。需要登录、禁止抓取或依赖动态渲染的页面可能无法读取。

已有部署要将模板中 `[codex]` 的 `args` 同步到私有配置并重建 Cirno 容器。要关闭聊天联网，将其中的 `web_search='live'` 改成 `web_search='disabled'` 并移除联网提示参数。维护检索和[确认后同步人设](../maintenance/README.md)由独立服务处理。

## 完整部署中的合照与音视频

使用 Compose 的 Cirno 和插件服务时，普通群成员须 @ 机器人，直接回复机器人也能提问。引用群友发的内容仍要 @ 机器人。私聊沿用好友问答权限。语音和画面只供聊天参考，不能代替文字授权维护、部署或调用其他插件。

- **合照**　例如「@琪露诺 给 @群友甲 和 @群友乙 画张雪地合照，甲在左边」。点名时用 QQ 的 @ 逐个选人，重复点名只算一人。要加入发起人或当前人格可加「把我和你也画进去」。系统在本群核对成员，只从群名片和本群画像提炼匿名创意，给绘图模型的是编号和创意。整张图共用一单，沿用原绘图额度和队列。
- **听语音、看视频**　可直接发来，也可引用同一会话的消息问「听听这段讲了什么」「画面和声音对得上吗」。支持 QQ 语音、常见音视频文件、公开音视频直链和 B 站视频链接（含分 P、短链及常见分享卡片）。普通网页沿用原来的搜索方式。只发送有权分享的内容，勿发带凭据或私人数据的链接。
- **读取范围**　每轮先读本轮内容，再读引用，重复链接合并。默认最多两段、合计 20 分钟、每段视频最多抽 24 帧。三项均可在管理台「媒体与绘图」下调整。按顺序分配剩余时长，有声视频保留音轨，画面带近似时间标记。音视频附件交给当前聊天模型并计入用量，长视频可能用完本轮剩余额度。
- **读取失败**　琪露诺和慧音会分别用自己的语气说明超时、文件太大、格式无法解码等原因。部分素材读取失败时，仍会回答读到的内容，并标明哪一段没能读取。超过时长或段数也会说明截取范围。
- **运行条件**　沿用私有插件套接字，需要支持本地音频的 Codex、支持 fd 协议的 FFmpeg 和 ffprobe、Pillow 与 pysilk。下载只访问公网的标准 HTTP 和 HTTPS 端口，逐跳校验，免登录读取。单文件上限 32 MiB，B 站分离音轨上限 16 MiB。较长音频会按需降低编码码率，每段的模型音频附件仍不超过 8 MiB。优先选用较小的公开视频流，支持按索引读取所需片段。若仍超过上限，可截取需要的片段再发。

隔离验证可在插件测试容器中挂载候选插件目录到 `/runtime`，执行 `python3 deploy/test_media_worker.py`。用同一脚本加 `--fixtures /test-media` 生成无声样本，再按 `test_quote_media.py` 的说明运行 `decoder` 和 `chat --av`。默认测试只使用模拟 QQ 和模拟模型。不要把真实聊天、账号或媒体样本放进仓库。

## 检查与调整

在 Docker 主机的部署用户下操作。运行目录是 `~/cirno`，源码与构建缓存位于 `~/cirno-build`。真实配置在 `~/cirno/private`，其中 `codex` 是独立的登录目录。人设文件在 `private/persona`，修改后新开一个会话可立即检查。机器人会把触发的对话内容交给登录的 Codex 处理。

```sh
cd ~/cirno
sudo docker compose ps
sudo docker exec cirno python3 /app/health.py
sudo docker exec cirno python3 /app/probe.py
sudo docker exec cirno codex login status
```

健康检查确认 Kovi 的 API 与事件连接都存在。probe 另查 QQ 登录、收发健康和管理员是否为好友，不发消息。需要端到端检查时，由管理员在 QQ 私聊发送 `/9` 和一个普通问题。重新登录可以执行 `sudo docker exec -it cirno codex login --device-auth`，只在官方页面输入设备码。

容器共享 SnowLuma 的网络命名空间，使用回环地址上的 3001 端口，没有开放新端口。如果重建了 SnowLuma，确认 QQ 在线后，在运行目录执行 `sudo docker compose up -d --no-deps --force-recreate cirno directory maint-listener`，再核对上述两项检查。修改挂载的 TOML 文件后也可用此命令重新加载。放开访问前先配置明确的允许列表，关闭私聊限制会恢复原框架的权限规则，空列表允许全部，管理员可绕过列表。

## 回退

```sh
cd ~/cirno
sh switch.sh rollback
sudo docker inspect astrbot cirno --format '{{.Name}} {{.State.Status}} {{.HostConfig.RestartPolicy.Name}}'
```

脚本先停下 Cirno 并关闭其自动重启，再恢复 AstrBot 原有的 always 策略并启动。SnowLuma 保留原来的反向 WebSocket 目标，AstrBot 重启后由它自动重连。用原管理员的 AstrBot 指令确认插件恢复。重新切换用 `sh switch.sh activate`，要求 AstrBot 正在运行、重启策略为 always、SnowLuma 在线且 Codex 已登录。切换时若连接检查失败，脚本会恢复 AstrBot。

## 重建与隔离测试

以下命令针对现有 Linux x86_64 主机、UID 1000、已安装 Docker Compose 的环境。从源码目录执行，镜像构建目录只放公用模板和二进制。首次部署才需要执行 provision，现有实例不要重复初始化。

```sh
cd ~/cirno-build/src
mkdir -p ../image ../cache
sudo docker build -t local/cirno-test:1 -f deploy/Tools.Dockerfile deploy
sudo docker build -t local/cirno-cli:0.180.0 -f deploy/Codex.Dockerfile deploy
sudo docker run --rm --cpus 2 --memory 4g --user 1000:1000 -e CARGO_HOME=/cache -e CARGO_PROFILE_DEV_DEBUG=0 -e CARGO_PROFILE_TEST_DEBUG=0 -e CARGO_INCREMENTAL=0 -v "$HOME/cirno-build/cache:/cache" -v "$PWD:/work" -w /work local/cirno-test:1 sh -c 'cargo test --locked -j 2 && cargo build --locked -j 2'
cp target/debug/cirno examples/SOUL*.md kovi.plugin.example.toml deploy/cirno.template.toml deploy/Dockerfile ../image/
sudo docker build -t local/cirno:0.1-codex ../image
sudo docker run --rm --network none -v "$PWD/deploy/smoke.py:/smoke.py:ro" --entrypoint python3 local/cirno:0.1-codex /smoke.py
```

首次初始化时执行 `python3 deploy/provision.py <SnowLuma的config目录>`。它在服务器内读取唯一的 AstrBot 管理员及本地 OneBot 凭据。先运行 `cd ~/cirno && sudo docker compose run --rm --no-deps --entrypoint codex cirno login --device-auth` 登录。已登录时可从源码目录执行下面的测试，模拟 QQ，实际调用两轮 Codex。通过后执行 `sh ~/cirno/switch.sh activate`。

```sh
sudo docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=128m,mode=1777 -e RUST_LOG=warn -v "$HOME/cirno/private/codex:/home/node/.codex" -v "$PWD/deploy/smoke.py:/smoke.py:ro" --entrypoint python3 local/cirno:0.1-codex /smoke.py --live-model
```
