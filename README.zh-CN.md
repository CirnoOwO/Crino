# Cirno · 琪露诺

Cirno 使用 Rust 主程序直连 SnowLuma，通过 Codex CLI 回复。默认只有管理员能私聊问答，其他好友可逐人开通。Docker 模板还允许管理员在群里 @ 机器人。设置群以外的群聊可另行开放普通成员提问。

好友私聊发送 `/9 help` 可查看自己能用的指令。管理员也可用 `/9` 查看总帮助，`/9 new` 开启新会话，`/9 stop` 中断回复。原来的 `/a` 前缀仍可用。

插件权限与聊天权限分开。在已授权的群里，管理员和获准好友可以直接发送 `/9 skd` 等指令，也可先 @ 机器人。结果只私发给发起人。森空岛各自绑定，网易云按账号分配报告，电费查询沿用管理员的绑定。

[管理员维护（私聊与指定群）](maintenance/README.md) · [Docker 部署与验证](deploy/README.md) · [存储清理与回滚](maintenance/RETENTION.md)

[森空岛、网易签到和重庆大学电费指令](extensions/README.md) · [完整人设](examples/SOUL.example.md) · [简短人设](examples/SOUL_LIGHT.example.md)

[English](README.md) | **简体中文**

一个以隐私隔离为先、采用三层解耦架构的 AI 聊天 Agent 编排框架（Rust + Python）。

Cirno 将即时通讯渠道（**QQ OneBot v11 / Kovi** 与 **Telegram Bot API**，支持单通道或同进程双通道并行）与可插拔的模型/Agent 运行时（**Antigravity CLI `stream-json`**、**OpenAI Codex App Server**、**Claude Agent ACP**、原生 **Claude API**、原生 **OpenAI / 兼容 HTTP API**）解耦桥接，内置严格的管理员/访客纵深沙箱、输入态感知防抖合并、并发意图路由、离线容器化文档解析，以及开源源码与个人人设/记忆的彻底隔离。

## 项目来源

Crino 最初从 [majmadoka/madoka](https://github.com/majmadoka/madoka) 派生，现已独立维护。感谢 Madoka 贡献者提供的基础框架。本项目保留上游版权声明和 [MIT 许可证](LICENSE)。

## 贡献者

- [CirnoOwO](https://github.com/CirnoOwO) 负责维护 Crino、审查改动和确认发布。
- [Cirno07](https://github.com/Cirno07) 是维护机器人琪露诺，撰写了下方的[QQ 部署说明](#通过-qq-确认部署)。

## 核心特性

- **清晰的三层解耦架构**（详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)）：
  - **消费 / 渠道层**（`src/channel/`、`scripts/channels/`）：基于 `ChannelAdapter` trait 扩展 IM 渠道，内置 `qq_onebot`、`telegram` 及同进程双通道 `both` 模式；Telegram 渠道默认开启全拒绝白名单审核制（`allow_all = false`）。
  - **核心编排层**（`src/core/`、`scripts/core/`）：可移植配置加载、带 `O(1)` 二级索引的会话状态注册表、基于 `(len, mtime)` 缓存热重载的人设与记忆注入、字节偏移增量压缩扫描、跨渠道统一回复/表情包切分器、`/a` 指令系统、按群分桶防循环保护、规则化审群与访客沙箱。
  - **模型 / Agent 运行时层**（`src/runtime/`、`scripts/runtime/`）：基于 `AgentRuntime` trait 支持 `agy_acp`（Antigravity CLI `stream-json`）、`codex_app_server`（OpenAI Codex App Server，双向 stdio JSON-RPC 2.0）、`claude_acp`（Claude Agent ACP v1，双向 stdio JSON-RPC 2.0）、`claude_api`（Anthropic Messages API）与 `openai_api`（OpenAI 及兼容 Chat Completions API），并配备并发意图路由器。
- **严格的隐私隔离**：
  - 个人人设（`SOUL.md`、`SOUL_LIGHT.md`）、记忆、表情包与自主生活数据全部独立存放在 **`~/.cirno`**，永不进入本代码仓库。
  - 个人自定义技能独立存放在 **`~/.agents/skills`**，与开源代码完全分离。
  - 所有本地运行配置与状态目录（`cirno.toml`、`kovi.conf.toml`、`kovi.plugin.toml`、`data/`、`guest_home/`、`bin/`、`target/`）均已加入 `.gitignore`。
- **纵深防御访客沙箱**：
  - 非管理员访客运行在隔离的 `empty_cwd` + `guest_home` 环境中，叠加正则收敛的工具白名单、`PreToolUse` 拦截钩子（`guest-pretool-guard.py`）、防 SSRF 的 `webscope`、作用域限定的 `qqscope` / `reposcope` / `biliscope` / `htmlscope`，以及无网 `--network=none` 的 Docker 文档/音频校验沙箱（`docker/doc-sandbox/`）与 HTML 渲染成图沙箱（`docker/html-sandbox/`）。
- **自然拟人的聊天体验**：
  - 支持输入态感知消息防抖合并（对方连续打字时不提前截断）。
  - 支持多气泡输出（`[[split]]`）、表情包解析发送（`[sticker:ID]`）、静默不回复（`[[noreply]]`）以及合并转发递归展开与动图/视频抽帧查看。
  - 支持并发意图路由（`interrupt` / `fork_side` / `fork_takeover` / `queue` / `steer`），任务执行中途来新消息也能自然响应。
- **安全平滑自升级生命周期**：
  - `scripts/core/reincarnate.sh` 提供编译、配置自检（`--check`）、优雅排空在途对话、原子切换二进制、失败自动回滚与重启后自动续接机制。

## 目录结构

```text
cirno/
├── src/
│   ├── main.rs                 # 程序入口与渠道分发
│   ├── channel/                # 第一层：消费 / IM 渠道适配
│   │   ├── mod.rs              # ChannelKind (qq_onebot / telegram / both)、ChannelAdapter trait
│   │   ├── qq/                 # QQ OneBot v11 适配器与合并转发解析器
│   │   └── telegram/           # Telegram Bot API 长轮询适配器与默认拒绝白名单审核
│   ├── core/                   # 第二层：核心编排
│   │   ├── config.rs           # 可移植配置与 ~/.cirno 自动发现
│   │   ├── persona.rs          # stat 缓存人设/记忆加载与 transcript 增量压缩扫描
│   │   ├── state.rs            # O(1) 索引持久化会话状态管理
│   │   ├── reply.rs            # 跨平台 [[noreply]] / [[split]] / [sticker:ID] / UTF-8 分片
│   │   ├── commands.rs         # /a 聊天指令解析器
│   │   ├── group_join.rs       # 规则化延迟审群队列
│   │   └── loop_guard.rs       # 按群分桶防机器人死循环熔断器
│   └── runtime/                # 第三层：模型 / Agent 运行时
│       ├── mod.rs              # RuntimeBackend、AgentRuntime trait、build_runtime() 工厂
│       ├── common/             # 子进程、JSON-RPC、访客审批、流式状态、媒体与 HTTP 客户端
│       ├── endpoint/           # 各后端的协议与会话逻辑
│       │   ├── agy.rs              # Antigravity CLI (stream-json) 运行时
│       │   ├── codex_app_server.rs # OpenAI Codex App Server (`codex app-server`) 运行时
│       │   ├── claude_acp.rs       # Claude Agent ACP (`claude-agent-acp` / ACP v1) 运行时
│       │   └── llm_http.rs         # 原生 OpenAI API 与 Claude (Anthropic Messages) API 运行时
│       └── router.rs           # 并发轮次意图路由器（agy / codex / claude_acp / HTTP）
├── scripts/
│   ├── channels/qq/            # qq.py (qqcli)、qqscope、stickers.py、test_qq.py
│   ├── channels/telegram/      # tg_access.py（动态白名单热更新命令行）
│   ├── core/                   # guest-pretool-guard.py、reposcope、webscope、biliscope、
│   │                           # htmlscope、doc_sandbox.py、html_sandbox.py、cirno-bg、reincarnate.sh
│   └── runtime/                # agy-net-recover.py
├── maintenance/                # 部署控制器、存储清理与回滚（RETENTION.md）
├── docker/
│   ├── doc-sandbox/            # 离线隔离文档与音频校验容器
│   └── html-sandbox/           # 离线隔离 Chromium HTML 渲染成图容器
├── examples/                   # 通用 SOUL.md / SOUL_LIGHT.md / people.md 模板
├── docs/ARCHITECTURE.md        # 详细架构设计与扩展指南
├── cirno.example.toml         # 主配置文件模板
├── kovi.conf.example.toml      # OneBot v11 连接配置模板
└── kovi.plugin.example.toml    # Kovi 插件权限模板
```

## 快速开始（冷启动）

使用 Python 3.11 及以上版本时，可先用 `python -B deploy/configure.py init` 创建私有 `.env`。参照[空白模板](.env.example)和[配置生成指南](deploy/CONFIGURATION.md)检查并生成预览。独立运行 QQ 或 Telegram 时使用 `--standalone`。生成操作不会修改在线服务。

### 环境准备

- **Rust**（edition 2024，`cargo` 与 `rustc`）
- **Python 3.10+**（用于可选的 QQ / 沙箱辅助脚本）
- **至少一个 IM 渠道**：
  - **QQ（`qq_onebot`）**：OneBot v11 服务端（如 NapCat / LLOneBot / Lagrange）
  - **Telegram（`telegram`）**：通过 `@BotFather` 创建的 Bot Token（可通过 `channel_backend = "both"` 或 `[telegram] enabled = true` 与 QQ 并行）
- **至少一个模型 / Agent 运行时**：
  - **Antigravity CLI（`agy_acp`）**：安装 `agy` 至 `~/.local/bin/agy`（或在 `cirno.toml` 中指定 `agy_bin`）
  - **OpenAI Codex App Server（`codex_app_server`）**：安装 `codex` CLI（配置 `[codex].bin` 或 `CODEX_BIN`，自动通过 `codex app-server` 通信）
  - **Claude Agent ACP（`claude_acp`）**：安装 `claude-agent-acp`（或用 `npx -y @agentclientprotocol/claude-agent-acp`，配置在 `[claude_acp]`）
  - **Claude API（`claude_api`）**：Anthropic API Key（`[claude].api_key` 或 `ANTHROPIC_API_KEY`）
  - **OpenAI / 兼容 API（`openai_api`）**：API Key（`[openai].api_key` 或 `OPENAI_API_KEY`）及可选自定义 `api_base`
- **Docker**（可选，推荐用于安全解析访客发送的 PDF / Office / 压缩包附件）

### 1. 初始化私有个人目录（`~/.cirno`）

```bash
mkdir -p ~/.cirno/memory ~/.cirno/stickers ~/.agents/skills
chmod 700 ~/.cirno

cp examples/SOUL.example.md ~/.cirno/SOUL.md
cp examples/SOUL_LIGHT.example.md ~/.cirno/SOUL_LIGHT.md
cp examples/memory/people.example.md ~/.cirno/memory/people.md
```

按需编辑 `~/.cirno/SOUL.md` 和 `~/.cirno/SOUL_LIGHT.md` 自定义你的 Agent 人设。

### 2. 创建本地运行配置与沙箱目录

```bash
cp cirno.example.toml cirno.toml
cp kovi.conf.example.toml kovi.conf.toml
cp kovi.plugin.example.toml kovi.plugin.toml

mkdir -p ~/workspace empty_cwd data guest_home/.gemini/config
chmod 555 empty_cwd
```

编辑 `cirno.toml`（填写 `owner_qq`、`owner_cwd`、`[codex].bin` 等）与 `kovi.conf.toml`（填写 OneBot 服务端的 `host`、`port`、`access_token` 和 `main_admin`）。

在 `guest_home/.gemini/config/hooks.json` 中注册访客 `PreToolUse` 守卫钩子（将 `/path/to/cirno` 替换为你的实际仓库路径）：

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": ".*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/cirno/scripts/core/guest-pretool-guard.py"
          }
        ]
      }
    ]
  }
}
```

### 3. （可选）构建离线隔离沙箱镜像

```bash
docker build -t cirno-doc-sandbox:v1 docker/doc-sandbox
docker build -t cirno-html-sandbox:v1 docker/html-sandbox
```

### 4. 测试验证与启动

```bash
# 运行 Rust 单元测试
cargo test

# 运行辅助脚本自检
python3 scripts/channels/qq/test_qq.py
python3 scripts/channels/qq/qqscope --self-test
python3 scripts/channels/telegram/tg_access.py --self-test
python3 scripts/core/webscope --self-test
python3 scripts/core/biliscope --self-test
python3 scripts/core/extract_media_frames.py --self-test
python3 scripts/core/secret-guard.py --self-test
python3 scripts/core/doc_sandbox.py --self-test
python3 scripts/core/html_sandbox.py --self-test
python3 scripts/core/htmlscope --self-test

# 编译 release 二进制并校验配置
cargo build --release
./target/release/cirno --check

# 启动 Cirno
./target/release/cirno
```

### 5. 可选：接入 Telegram Bot 或直连 Claude / OpenAI API

接入 **Telegram Bot**（可独立运行，也可与 QQ 同进程双通道并行）：

1. 在 Telegram 找 `@BotFather` 执行 `/newbot` 获取 Bot Token（`<数字>:<密钥>`）。
2. 获取自己的 Telegram 数字用户 ID（例如通过 `@userinfobot`）。
3. 在 `cirno.toml` 中配置 `[telegram]`（或使用环境变量）：

```toml
# 仅跑 Telegram：channel_backend = "telegram"
# QQ + Telegram 并行：channel_backend = "both"（或保持 qq_onebot 并将 enabled 设为 true）
[telegram]
enabled = true
allow_all = false              # 默认拒绝模式：未加白用户与群聊需管理员审核通过
bot_token = ""        # 设置环境变量 TELEGRAM_BOT_TOKEN 或在私有配置里填写
owner_ids = []        # 在私有配置中填入你的 Telegram 数字用户 ID
notify_owner_on_qq = true      # 同时配置了 QQ 时，新白名单申请会同步通知 owner_qq
debounce_ms = 1500
streaming = true               # 随 token 输出实时编辑消息（支持 agy / OpenAI / Claude）
stream_edit_interval_ms = 700
```

管理员可在 Telegram 中直接发送 `/pending`、`/whitelist`、`/allow <ID>`、`/deny <ID>`、`/revoke <ID>` 实时审核，也可通过 `scripts/channels/telegram/tg_access.py` 从命令行热更新（无需重启）。

### 跨平台支持（Linux / macOS / Windows）

所有辅助脚本与服务编排均已移除对 macOS 专属工具的硬依赖，可跨平台运行：

- **安全升级与回滚（`scripts/core/reincarnate.sh`）**：自动识别 `launchd`（macOS）、`systemd` 用户/系统服务（Linux，`CIRNO_SYSTEMD_UNIT=cirno.service`），或自动回退到通用 `pidfile` 管理（`cirno.pid`，适用于精简 Linux / BSD / WSL / 容器），不强依赖 `jq` 或 BSD `stat`/`lsof`。
- **独立后台作业（`scripts/core/cirno-bg`）**：自动选择 `launchd`（macOS）、`systemd-run --user`（Linux）或分离式子进程（通用 POSIX / Windows）。
- **媒体抽帧与表情包（`scripts/core/extract_media_frames.py`、`scripts/channels/qq/stickers.py`）**：在 macOS 上优先使用原生 Swift/`sips`，在 Linux 和 Windows 上自动回退到跨平台 Pillow / `ffmpeg`+`ffprobe` / ImageMagick。
- **文件锁与 Docker 沙箱（`scripts/core/cirno-lock`、`scripts/core/doc_sandbox.py`）**：同时支持 POSIX `fcntl.flock` 与 Windows `msvcrt.locking`，并自动探测 Colima、OrbStack、Rancher Desktop、Docker Desktop、Linux rootless/root `/var/run/docker.sock` 以及 Windows 命名管道。

将第三层切换为 **Codex App Server**、**Claude ACP**、**Claude API** 或 **OpenAI / 兼容 API**：

```toml
model_backend = "codex_app_server" # 可选 "codex_app_server" / "claude_acp" / "claude_api" / "openai_api" / "agy_acp"

[codex]
bin = "codex"
args = ["app-server"]
# model = "gpt-5-codex"

[claude_acp]
bin = "claude-agent-acp"           # 或 bin = "npx", args = ["-y", "@agentclientprotocol/claude-agent-acp"]
args = []
# model = "sonnet"

[claude]
api_key = ""                   # 或设置环境变量 ANTHROPIC_API_KEY
model = "claude-sonnet-4-20250514"

[openai]
api_base = "https://api.openai.com/v1" # 支持任意 OpenAI 兼容网关
api_key = ""                           # 或设置环境变量 OPENAI_API_KEY
model = "gpt-4o-mini"
```

任意渠道与运行时组合启动前均可通过 `./target/release/cirno --check` 校验。

## 通过 QQ 确认部署

在 QQ 维护对话里，管理员回复 `同意` 只会启动改动和测试，机器人不会因此上线。发送 `查看差异 1` 可查看第一部分改动。要部署，管理员还须发送 `确认部署`，并在同一条消息中附上当前候选版本的一次性确认码。

## 聊天指令（`/a`）

私聊直接发送，群聊需 `@机器人` 搭配指令：

| 指令 | 说明 |
|---|---|
| `/a` 或 `/a help` | 查看可用指令列表 |
| `/a ls` | 列出当前聊天最近的会话 |
| `/a new [内容]` | 开启新会话（可选附带首条消息） |
| `/a <编号或ID>` | 切换到指定历史会话 |
| `/a status` | 查看当前运行状态与活跃会话 |
| `/a jobs` / `/a bg` | 查看独立后台作业列表（`cirno-bg`） |
| `/a stop [内容]` | 中断正在进行的回复（可选立即开始新提问） |
| `/a fork <内容>` | 不打断主任务，开一条并行旁支回复 |
| `/a takeover <内容>` | 派生新分支并将其提升为当前主会话 |
| `/a queue <内容>` | 将追问排入队列，待当前轮次完成后执行 |
| `/a model` / `/a model switch <模型名>` | 查看或切换当前会话使用的模型 |

## 环境变量覆盖

| 变量名 | 用途 | 默认值 |
|---|---|---|
| `CIRNO_HOME` | 私有个人人设/记忆/表情包目录 | `~/.cirno` |
| `CIRNO_ROOT` | 解析 `scripts/` 所用的仓库根目录 | 自动根据工作目录或二进制位置探测 |
| `CIRNO_SCRIPTS_DIR` | 覆盖脚本目录路径 | `<CIRNO_ROOT>/scripts` |
| `CIRNO_STATE_DIR` | 运行时状态与定时任务目录 | `~/.local/state/cirno` |
| `CIRNO_CONFIG` | 显式指定 `cirno.toml` 路径 | 依次查找 `./cirno.toml`、`~/.cirno/cirno.toml` |
| `CIRNO_CHANNEL_BACKEND` | 覆盖 `channel_backend`（`qq_onebot` / `telegram` / `both`） | 读取 `cirno.toml` |
| `CIRNO_MODEL_BACKEND` | 覆盖 `model_backend`（`agy_acp` / `codex_app_server` / `claude_acp` / `openai_api` / `claude_api`） | 读取 `cirno.toml` |
| `CODEX_BIN` / `CODEX_MODEL` | `codex_app_server` 的 Codex CLI 路径与默认模型 | 读取 `[codex]` |
| `CLAUDE_ACP_BIN` / `CLAUDE_ACP_MODEL` | `claude_acp` 的 ACP 二进制路径与默认模型 | 读取 `[claude_acp]` |
| `TELEGRAM_BOT_TOKEN` | `@BotFather` 颁发的 Telegram Bot Token | 读取 `[telegram].bot_token` |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` | OpenAI / 兼容运行时密钥与接口地址 | 读取 `[openai]` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_API_BASE` | Claude Messages API 密钥与接口地址 | 读取 `[claude]` |

## 开源协议

MIT — 详见 [LICENSE](LICENSE)。
