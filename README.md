# Cirno

Cirno connects to SnowLuma through OneBot v11 and uses the Codex CLI app server for replies. By default, only the owner can chat privately. The owner can enable private chat for individual QQ friends. The Docker template also lets the owner mention the bot in groups. Member chat can be enabled outside the maintenance group.

In a private chat, send `/9 help` to see the commands available to you. The owner can also use `/9` for help, `/9 new` for a fresh thread and `/9 stop` to interrupt a turn. The `/a` prefix still works.

[Plugin permissions (Chinese)](extensions/README.md) are separate from chat access. In an approved group, the owner and authorized friends can send a command such as `/9 skd` with or without a bot mention. The bot sends the result privately to the requester. Skland uses individual bindings. NetEase reports go to the recipient assigned to each account. Electricity queries use the owner's binding.

[Owner-only maintenance (Chinese)](maintenance/README.md) · [Docker deployment (Chinese)](deploy/README.md) · [Storage cleanup and rollback (Chinese)](maintenance/RETENTION.md) · [Cirno persona](examples/SOUL.example.md)

**English** | [简体中文](README.zh-CN.md)

A privacy-first, three-layer AI chat agent orchestration framework written in Rust and Python.

Cirno bridges IM channels (**QQ via OneBot v11 / Kovi** and **Telegram Bot API**, standalone or concurrently in one process) with pluggable agent/LLM runtimes (**Antigravity CLI `stream-json`**, **OpenAI Codex App Server**, **Claude Agent ACP**, native **Claude API**, and native **OpenAI / OpenAI-compatible HTTP API**), featuring strict owner-vs-guest sandboxing, typing-aware message debouncing, concurrent turn routing, containerized document extraction, and clean separation between open-source code and personal persona/memory data.

## Project origins

Crino began as a fork of [majmadoka/madoka](https://github.com/majmadoka/madoka) and is now maintained independently. We thank the Madoka contributors for the original framework and retain their copyright notice and the [MIT license](LICENSE).

## Contributors

- [CirnoOwO](https://github.com/CirnoOwO) maintains Crino, reviews changes and approves releases.
- [Cirno07](https://github.com/Cirno07) is the Cirno maintenance bot. She wrote the [QQ deployment guide](#deploying-a-change-from-qq) below.

## Highlights

- **Clean Three-Layer Architecture** ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):
  - **Consumer / Channel Layer** (`src/channel/`, `scripts/channels/`): Pluggable IM adapters via `ChannelAdapter` — supports `qq_onebot`, `telegram`, or `both` concurrently in a single process.
  - **Core Orchestration Layer** (`src/core/`, `scripts/core/`): Portable config loading, O(1)-indexed session registry, stat-cached persona/memory injection, incremental transcript compaction scanner, shared reply/sticker formatter, `/a` command system, group-partitioned loop guard, group-join moderation, and guest sandboxing.
  - **Model / Agent Runtime Layer** (`src/runtime/`, `scripts/runtime/`): Pluggable runtimes via `AgentRuntime` — supports `agy_acp` (Antigravity CLI `stream-json`), `codex_app_server` (OpenAI Codex App Server over stdio JSON-RPC 2.0), `claude_acp` (Claude Agent ACP v1 over stdio JSON-RPC 2.0), `claude_api` (Anthropic Messages API), and `openai_api` (OpenAI / OpenAI-compatible Chat Completions API), plus a concurrent intent router.
- **Strict Privacy Separation**:
  - Personal persona (`SOUL.md`, `SOUL_LIGHT.md`), memories, stickers, and autonomous life data live in **`~/.cirno`** — never inside this git repository.
  - Personal skills live in **`~/.agents/skills`** — never inside this git repository.
  - All local configs and runtime state (`cirno.toml`, `kovi.conf.toml`, `kovi.plugin.toml`, `data/`, `guest_home/`, `bin/`, `target/`) are gitignored.
- **Defense-in-Depth Guest Sandbox**:
  - Guests run inside an isolated `empty_cwd` + `guest_home` with regex-restricted tool allowlists, a `PreToolUse` guard hook (`guest-pretool-guard.py`), SSRF-hardened `webscope`, scoped `qqscope` / `reposcope` / `biliscope` / `htmlscope`, and offline `--network=none` Docker sandboxes for document/audio verification (`docker/doc-sandbox/`) and HTML-to-PNG rendering (`docker/html-sandbox/`).
- **Natural Chat UX**:
  - Typing-aware message coalescing (waits while the user is still typing instead of splitting multi-bubble messages).
  - Multi-bubble output (`[[split]]`), sticker resolution (`[sticker:ID]`), silent ignore (`[[noreply]]`), and recursive merged-forward / GIF / video storyboard inspection.
  - Concurrent intent router (`interrupt` / `fork_side` / `fork_takeover` / `queue` / `steer`) so new messages arriving mid-task are handled intelligently.
- **Safe Self-Upgrade Lifecycle**:
  - `scripts/core/reincarnate.sh` builds, validates (`--check`), drains active turns, atomically swaps binaries, rolls back on failure, and supports post-restart resume prompts.

## Directory Layout

```text
cirno/
├── src/
│   ├── main.rs                 # Entry point & channel dispatch
│   ├── channel/                # Layer 1: Consumer / IM adapters
│   │   ├── mod.rs              # ChannelKind (qq_onebot / telegram / both), ChannelAdapter trait
│   │   ├── qq/                 # QQ OneBot v11 adapter & forward parser
│   │   └── telegram/           # Telegram Bot API long-polling adapter (text, photos, stickers, debounce)
│   ├── core/                   # Layer 2: Core orchestration
│   │   ├── config.rs           # Portable config & ~/.cirno discovery
│   │   ├── persona.rs          # Stat-cached SOUL / SOUL_LIGHT / people memory / incremental compaction scan
│   │   ├── state.rs            # O(1)-indexed persistent session state
│   │   ├── reply.rs            # Platform-neutral [[noreply]] / [[split]] / [sticker:ID] / UTF-8 chunker
│   │   ├── commands.rs         # /a command parser
│   │   ├── group_join.rs       # Delayed rule-based group moderation
│   │   └── loop_guard.rs       # Group-partitioned anti-loop protection
│   └── runtime/                # Layer 3: Model / agent runtimes
│       ├── mod.rs              # RuntimeBackend, AgentRuntime trait, build_runtime() factory
│       ├── common/             # Processes, JSON-RPC, guest policy, streaming, media & HTTP clients
│       ├── endpoint/           # Backend-specific protocols and session handling
│       │   ├── agy.rs              # Antigravity CLI (stream-json) runtime runner
│       │   ├── codex_app_server.rs # OpenAI Codex App Server (`codex app-server`) runtime
│       │   ├── claude_acp.rs       # Claude Agent ACP (`claude-agent-acp` / ACP v1) runtime
│       │   └── llm_http.rs         # Native OpenAI API & Claude (Anthropic Messages) API runtimes
│       └── router.rs           # Concurrent turn intent router (agy / codex / claude_acp / HTTP)
├── scripts/
│   ├── channels/qq/            # qq.py (qqcli), qqscope, stickers.py, test_qq.py
│   ├── channels/telegram/      # tg_access.py (dynamic whitelist CLI)
│   ├── core/                   # guest-pretool-guard.py, reposcope, webscope, biliscope,
│   │                           # htmlscope, doc_sandbox.py, html_sandbox.py, cirno-bg, reincarnate.sh
│   └── runtime/                # agy-net-recover.py
├── maintenance/                # Deployment controller, storage cleanup and rollback (RETENTION.md)
├── docker/
│   ├── doc-sandbox/            # Isolated offline document/audio validation container
│   └── html-sandbox/           # Isolated offline Chromium HTML-to-PNG rendering container
├── examples/                   # Generic SOUL.md / SOUL_LIGHT.md / people.md starters
├── docs/ARCHITECTURE.md        # Detailed architecture & extension guide
├── cirno.example.toml         # Main configuration template
├── kovi.conf.example.toml      # OneBot v11 connection template
└── kovi.plugin.example.toml    # Kovi plugin access-control template
```

## Quick Start (Cold Start)

To prepare settings offline with Python 3.11+, run `python -B deploy/configure.py init` once and fill the private `.env`. See the [configuration guide](deploy/CONFIGURATION.md) and [blank template](.env.example). Use `--standalone` for native QQ or Telegram. The generator writes a separate preview and leaves the running service unchanged.

### Prerequisites

- **Rust** (edition 2024, `cargo` & `rustc`)
- **Python 3.10+** (for optional QQ / sandbox helper scripts)
- **At least one IM channel**:
  - **QQ (`qq_onebot`)**: OneBot v11 server (e.g. NapCat / LLOneBot / Lagrange)
  - **Telegram (`telegram`)**: A Bot token created via `@BotFather` (can also run alongside QQ via `channel_backend = "both"` or `[telegram] enabled = true`)
- **At least one Model / Agent Runtime**:
  - **Antigravity CLI (`agy_acp`)**: `agy` installed at `~/.local/bin/agy` (or configured via `agy_bin`)
  - **OpenAI Codex App Server (`codex_app_server`)**: `codex` CLI installed (`[codex].bin` or `CODEX_BIN`, runs `codex app-server`)
  - **Claude Agent ACP (`claude_acp`)**: `claude-agent-acp` (or `npx -y @agentclientprotocol/claude-agent-acp`, configured via `[claude_acp]`)
  - **Claude API (`claude_api`)**: Anthropic API key (`[claude].api_key` or `ANTHROPIC_API_KEY`)
  - **OpenAI / Compatible API (`openai_api`)**: API key (`[openai].api_key` or `OPENAI_API_KEY`) and optional custom `api_base`
- **Docker** (optional, recommended for safe extraction of untrusted PDF/Office/archive attachments)

### 1. Initialize Private Persona Directory (`~/.cirno`)

```bash
mkdir -p ~/.cirno/memory ~/.cirno/stickers ~/.agents/skills
chmod 700 ~/.cirno

cp examples/SOUL.example.md ~/.cirno/SOUL.md
cp examples/SOUL_LIGHT.example.md ~/.cirno/SOUL_LIGHT.md
cp examples/memory/people.example.md ~/.cirno/memory/people.md
```

Edit `~/.cirno/SOUL.md` and `~/.cirno/SOUL_LIGHT.md` to define your agent's personality.

### 2. Create Local Runtime Configs & Sandbox Dirs

```bash
cp cirno.example.toml cirno.toml
cp kovi.conf.example.toml kovi.conf.toml
cp kovi.plugin.example.toml kovi.plugin.toml

mkdir -p ~/workspace empty_cwd data guest_home/.gemini/config
chmod 555 empty_cwd
```

Edit `cirno.toml` (set your `owner_qq`, `owner_cwd`, `agy_bin`, etc.) and `kovi.conf.toml` (set your OneBot server `host`, `port`, `access_token`, and `main_admin`).

Register the guest `PreToolUse` hook inside `guest_home/.gemini/config/hooks.json` (replace `/path/to/cirno` with your actual clone path):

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

### 3. (Optional) Build the Offline Sandbox Images

```bash
docker build -t cirno-doc-sandbox:v1 docker/doc-sandbox
docker build -t cirno-html-sandbox:v1 docker/html-sandbox
```

### 4. Verify & Run

```bash
# Run Rust unit tests
cargo test

# Run helper script self-tests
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

# Build release binary and validate configuration
cargo build --release
./target/release/cirno --check

# Start Cirno
./target/release/cirno
```

### 5. Optional: Connect Telegram Bot and/or Direct Claude / OpenAI APIs

To connect a **Telegram Bot** (standalone or concurrently alongside QQ):

1. Message `@BotFather` on Telegram, run `/newbot`, and copy the bot token (`<digits>:<secret>`).
2. Find your numeric Telegram user ID (e.g. via `@userinfobot`).
3. Configure `[telegram]` in `cirno.toml` (or via environment variables):

```toml
# Standalone Telegram: channel_backend = "telegram"
# Concurrent QQ + Telegram: channel_backend = "both" (or keep qq_onebot and set enabled = true)
[telegram]
enabled = true
allow_all = false              # Default-deny: unapproved users/groups require owner whitelist approval
bot_token = ""        # Export TELEGRAM_BOT_TOKEN or set it in your private copy
owner_ids = []        # Add your Telegram numeric user ID in the private copy
notify_owner_on_qq = true      # Forward pending requests to owner_qq when running alongside QQ
debounce_ms = 1500
streaming = true               # Live-edit replies as tokens stream in (works with agy / OpenAI / Claude)
stream_edit_interval_ms = 700
```

In Telegram, owners can approve or deny requests on the fly with `/pending`, `/whitelist`, `/allow <id>`, `/deny <id>`, and `/revoke <id>` (or from CLI via `scripts/channels/telegram/tg_access.py`, which hot-reloads without restart).

### Cross-Platform Support (Linux / macOS / Windows)

All helper scripts and service orchestration work across platforms without macOS-only tools:

- **Safe upgrade & rollback (`scripts/core/reincarnate.sh`)**: Automatically detects `launchd` (macOS), `systemd` user/system units (Linux, `CIRNO_SYSTEMD_UNIT=cirno.service`), or falls back to a portable `pidfile` manager (`cirno.pid`, works on minimal Linux/BSD/WSL/containers). Zero `jq` or BSD `stat`/`lsof` hard dependencies.
- **Detached background jobs (`scripts/core/cirno-bg`)**: Automatically selects `launchd` (macOS), `systemd-run --user` (Linux), or detached subprocesses (generic POSIX / Windows).
- **Media & stickers (`scripts/core/extract_media_frames.py`, `scripts/channels/qq/stickers.py`)**: Uses native macOS Swift/`sips` when present, and automatically falls back to cross-platform Pillow / `ffmpeg`+`ffprobe` / ImageMagick on Linux and Windows.
- **File locking & Docker sandbox (`scripts/core/cirno-lock`, `scripts/core/doc_sandbox.py`)**: Supports both POSIX `fcntl.flock` and Windows `msvcrt.locking`, and auto-detects Docker CLI & sockets across Colima, OrbStack, Rancher Desktop, Docker Desktop, Linux rootless/root `/var/run/docker.sock`, and Windows named pipes.

To switch Layer 3 to **Codex App Server**, **Claude ACP**, **Claude API**, or **OpenAI / Compatible API**:

```toml
model_backend = "codex_app_server" # or "claude_acp" / "claude_api" / "openai_api" / "agy_acp"

[codex]
bin = "codex"
args = ["app-server"]
# model = "gpt-5-codex"

[claude_acp]
bin = "claude-agent-acp"           # or bin = "npx", args = ["-y", "@agentclientprotocol/claude-agent-acp"]
args = []
# model = "sonnet"

[claude]
api_key = ""                   # Or export ANTHROPIC_API_KEY
model = "claude-sonnet-4-20250514"

[openai]
api_base = "https://api.openai.com/v1" # Or any OpenAI-compatible gateway
api_key = ""                           # Or export OPENAI_API_KEY
model = "gpt-4o-mini"
```

Verify any combination before launching with `./target/release/cirno --check`.

## Deploying a change from QQ

When an admin replies `同意` in the QQ maintenance chat, the bot starts making and testing changes. Nothing goes live yet. Send `查看差异 1` to review the first part of the changes. To deploy, an admin must send `确认部署` followed by the one-time confirmation code for the current release candidate in the same message.

## Chat Commands (`/a`)

In private chats, send commands directly; in group chats, `@mention` the bot along with the command:

| Command | Description |
|---|---|
| `/a` or `/a help` | Show available commands |
| `/a ls` | List recent sessions for the current chat |
| `/a new [prompt]` | Start a fresh session (optionally with an initial prompt) |
| `/a <id>` | Switch to an existing session by index or session ID |
| `/a status` | Inspect active turn and session status |
| `/a jobs` / `/a bg` | List detached background worker jobs (`cirno-bg`) |
| `/a stop [prompt]` | Cancel the current running turn (optionally start a new prompt) |
| `/a fork <prompt>` | Answer in a parallel side-branch without interrupting the active turn |
| `/a takeover <prompt>` | Fork and promote the new branch to the active session |
| `/a queue <prompt>` | Queue a follow-up prompt after the active turn finishes |
| `/a model` / `/a model switch <name>` | Inspect or switch the model for the current chat |

## Environment Overrides

| Variable | Purpose | Default |
|---|---|---|
| `CIRNO_HOME` | Private persona/memory/sticker directory | `~/.cirno` |
| `CIRNO_ROOT` | Repository root used to resolve `scripts/` | Auto-detected from CWD / binary |
| `CIRNO_SCRIPTS_DIR` | Override scripts directory | `<CIRNO_ROOT>/scripts` |
| `CIRNO_STATE_DIR` | Runtime state & scheduled tasks directory | `~/.local/state/cirno` |
| `CIRNO_CONFIG` | Explicit path to `cirno.toml` | `./cirno.toml` then `~/.cirno/cirno.toml` |
| `CIRNO_CHANNEL_BACKEND` | Override `channel_backend` (`qq_onebot` / `telegram` / `both`) | From `cirno.toml` |
| `CIRNO_MODEL_BACKEND` | Override `model_backend` (`agy_acp` / `codex_app_server` / `claude_acp` / `openai_api` / `claude_api`) | From `cirno.toml` |
| `CODEX_BIN` / `CODEX_MODEL` | Codex CLI path & default model for `codex_app_server` | `[codex]` |
| `CLAUDE_ACP_BIN` / `CLAUDE_ACP_MODEL` | Claude ACP binary path & default model for `claude_acp` | `[claude_acp]` |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot token from `@BotFather` | `[telegram].bot_token` |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` | OpenAI / compatible runtime credentials & endpoint | `[openai]` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_API_BASE` | Claude Messages API credentials & endpoint | `[claude]` |

## License

MIT — see [LICENSE](LICENSE).
