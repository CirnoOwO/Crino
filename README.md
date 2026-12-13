# Madoka

A privacy-first, three-layer AI chat agent orchestration framework written in Rust and Python.

Madoka bridges IM channels (starting with QQ via OneBot v11 / Kovi) with agentic runtimes (starting with Antigravity CLI / ACP), featuring strict owner-vs-guest sandboxing, typing-aware message debouncing, concurrent turn routing, containerized document extraction, and clean separation between open-source code and personal persona/memory data.

## Highlights

- **Clean Three-Layer Architecture** ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):
  - **Consumer / Channel Layer** (`src/channel/`, `scripts/channels/`): Pluggable IM adapters via `ChannelAdapter` (`qq_onebot` included; structured to add Telegram, Discord, etc.).
  - **Core Orchestration Layer** (`src/core/`, `scripts/core/`): Portable config loading, session registry, persona/memory injection, `/a` command system, loop guard, group-join moderation, and guest sandboxing.
  - **Model / Agent Runtime Layer** (`src/runtime/`, `scripts/runtime/`): Pluggable agent runtimes via `AgentRuntime` (`agy_acp` included; structured to add Claude Code ACP, OpenAI ACP, or direct HTTP APIs) plus a concurrent intent router.
- **Strict Privacy Separation**:
  - Personal persona (`SOUL.md`, `SOUL_LIGHT.md`), memories, stickers, and autonomous life data live in **`~/.madoka`** — never inside this git repository.
  - Personal skills live in **`~/.agents/skills`** — never inside this git repository.
  - All local configs and runtime state (`madoka.toml`, `kovi.conf.toml`, `kovi.plugin.toml`, `data/`, `guest_home/`, `bin/`, `target/`) are gitignored.
- **Defense-in-Depth Guest Sandbox**:
  - Guests run inside an isolated `empty_cwd` + `guest_home` with regex-restricted tool allowlists, a `PreToolUse` guard hook (`guest-pretool-guard.py`), SSRF-hardened `webscope`, scoped `qqscope` / `reposcope` / `biliscope`, and an offline `--network=none` Docker document sandbox (`docker/doc-sandbox/`).
- **Natural Chat UX**:
  - Typing-aware message coalescing (waits while the user is still typing instead of splitting multi-bubble messages).
  - Multi-bubble output (`[[split]]`), sticker resolution (`[sticker:ID]`), silent ignore (`[[noreply]]`), and recursive merged-forward / GIF / video storyboard inspection.
  - Concurrent intent router (`interrupt` / `fork_side` / `fork_takeover` / `queue` / `steer`) so new messages arriving mid-task are handled intelligently.
- **Safe Self-Upgrade Lifecycle**:
  - `scripts/core/reincarnate.sh` builds, validates (`--check`), drains active turns, atomically swaps binaries, rolls back on failure, and supports post-restart resume prompts.

## Directory Layout

```text
madoka/
├── src/
│   ├── main.rs                 # Entry point & channel dispatch
│   ├── channel/                # Layer 1: Consumer / IM adapters
│   │   ├── mod.rs              # ChannelKind, ChannelAdapter trait
│   │   └── qq/                 # QQ OneBot v11 adapter & forward parser
│   ├── core/                   # Layer 2: Core orchestration
│   │   ├── config.rs           # Portable config & ~/.madoka discovery
│   │   ├── persona.rs          # SOUL / SOUL_LIGHT / people memory / stickers
│   │   ├── state.rs            # Persistent session state
│   │   ├── commands.rs         # /a command parser
│   │   ├── group_join.rs       # Delayed rule-based group moderation
│   │   └── loop_guard.rs       # Anti-loop protection
│   └── runtime/                # Layer 3: Model / agent runtimes
│       ├── mod.rs              # RuntimeBackend, AgentRuntime trait
│       ├── agy.rs              # Antigravity CLI (ACP) runtime runner
│       └── router.rs           # Concurrent turn intent router
├── scripts/
│   ├── channels/qq/            # qq.py (qqcli), qqscope, stickers.py, test_qq.py
│   ├── core/                   # guest-pretool-guard.py, reposcope, webscope,
│   │                           # biliscope, doc_sandbox.py, madoka-bg, reincarnate.sh
│   └── runtime/                # agy-net-recover.py
├── docker/doc-sandbox/         # Isolated offline document extraction container
├── examples/                   # Generic SOUL.md / SOUL_LIGHT.md / people.md starters
├── docs/ARCHITECTURE.md        # Detailed architecture & extension guide
├── madoka.example.toml         # Main configuration template
├── kovi.conf.example.toml      # OneBot v11 connection template
└── kovi.plugin.example.toml    # Kovi plugin access-control template
```

## Quick Start (Cold Start)

### Prerequisites

- **Rust** (edition 2024, `cargo` & `rustc`)
- **Python 3.10+**
- **OneBot v11 Server** (e.g. NapCat / LLOneBot / Lagrange) for the `qq_onebot` channel
- **Antigravity CLI** (`agy`) installed at `~/.local/bin/agy` (or configured via `agy_bin`)
- **Docker** (optional, recommended for safe extraction of untrusted PDF/Office/archive attachments)

### 1. Initialize Private Persona Directory (`~/.madoka`)

```bash
mkdir -p ~/.madoka/memory ~/.madoka/stickers ~/.agents/skills
chmod 700 ~/.madoka

cp examples/SOUL.example.md ~/.madoka/SOUL.md
cp examples/SOUL_LIGHT.example.md ~/.madoka/SOUL_LIGHT.md
cp examples/memory/people.example.md ~/.madoka/memory/people.md
```

Edit `~/.madoka/SOUL.md` and `~/.madoka/SOUL_LIGHT.md` to define your agent's personality.

### 2. Create Local Runtime Configs & Sandbox Dirs

```bash
cp madoka.example.toml madoka.toml
cp kovi.conf.example.toml kovi.conf.toml
cp kovi.plugin.example.toml kovi.plugin.toml

mkdir -p empty_cwd data guest_home/.gemini/config
chmod 555 empty_cwd
```

Edit `madoka.toml` (set your `owner_qq`, `owner_cwd`, `agy_bin`, etc.) and `kovi.conf.toml` (set your OneBot server `host`, `port`, `access_token`, and `main_admin`).

Register the guest `PreToolUse` hook inside `guest_home/.gemini/config/hooks.json` (replace `/path/to/madoka` with your actual clone path):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": ".*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/madoka/scripts/core/guest-pretool-guard.py"
          }
        ]
      }
    ]
  }
}
```

### 3. (Optional) Build the Offline Document Sandbox Image

```bash
docker build -t madoka-doc-sandbox:latest docker/doc-sandbox
```

### 4. Verify & Run

```bash
# Run Rust unit tests
cargo test

# Run helper script self-tests
python3 scripts/channels/qq/test_qq.py
python3 scripts/channels/qq/qqscope --self-test
python3 scripts/core/webscope --self-test
python3 scripts/core/biliscope --self-test
python3 scripts/core/doc_sandbox.py --self-test

# Build release binary and validate configuration
cargo build --release
./target/release/madoka --check

# Start Madoka
./target/release/madoka
```

## Chat Commands (`/a`)

In private chats, send commands directly; in group chats, `@mention` the bot along with the command:

| Command | Description |
|---|---|
| `/a` or `/a help` | Show available commands |
| `/a ls` | List recent sessions for the current chat |
| `/a new [prompt]` | Start a fresh session (optionally with an initial prompt) |
| `/a <id>` | Switch to an existing session by index or session ID |
| `/a status` | Inspect active turn and session status |
| `/a jobs` / `/a bg` | List detached background worker jobs (`madoka-bg`) |
| `/a stop [prompt]` | Cancel the current running turn (optionally start a new prompt) |
| `/a fork <prompt>` | Answer in a parallel side-branch without interrupting the active turn |
| `/a takeover <prompt>` | Fork and promote the new branch to the active session |
| `/a queue <prompt>` | Queue a follow-up prompt after the active turn finishes |
| `/a model` / `/a model switch <name>` | Inspect or switch the model for the current chat |

## Environment Overrides

| Variable | Purpose | Default |
|---|---|---|
| `MADOKA_HOME` | Private persona/memory/sticker directory | `~/.madoka` |
| `MADOKA_ROOT` | Repository root used to resolve `scripts/` | Auto-detected from CWD / binary |
| `MADOKA_SCRIPTS_DIR` | Override scripts directory | `<MADOKA_ROOT>/scripts` |
| `MADOKA_STATE_DIR` | Runtime state & scheduled tasks directory | `~/.local/state/madoka` |
| `MADOKA_CONFIG` | Explicit path to `madoka.toml` | `./madoka.toml` then `~/.madoka/madoka.toml` |

## License

MIT — see [LICENSE](LICENSE).
