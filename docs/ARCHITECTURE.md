# Madoka Architecture

Madoka is structured into **three decoupled layers** so you can swap or add IM channels and agent/LLM runtimes independently while keeping orchestration, session state, persona injection, and guest sandboxing reusable.

```mermaid
flowchart TB
    subgraph L1["1. Consumer / Channel Layer (src/channel/ + scripts/channels/)"]
        QQ["QQ OneBot v11<br/>src/channel/qq/"]
        TG["Future Channels<br/>Telegram / Discord / Slack"]
        TraitC["ChannelAdapter trait<br/>ChannelKind / IncomingMessage / OutgoingMessage"]
        QQ -. implements .-> TraitC
        TG -. implements .-> TraitC
    end

    subgraph L2["2. Core Orchestration Layer (src/core/ + scripts/core/)"]
        Cfg["config.rs<br/>Portable paths & ~/.madoka discovery"]
        Persona["persona.rs<br/>SOUL / SOUL_LIGHT / people memory / stickers"]
        State["state.rs<br/>Session registry & conversation lifecycle"]
        Cmd["commands.rs<br/>/a command parser & dispatch"]
        Guard["loop_guard.rs & group_join.rs<br/>Anti-loop & group moderation"]
        Sandbox["Guest Read-Only Sandbox<br/>guest-pretool-guard.py + reposcope/webscope/biliscope + Docker doc-sandbox"]
    end

    subgraph L3["3. Model / Agent Runtime Layer (src/runtime/ + scripts/runtime/)"]
        TraitR["AgentRuntime trait<br/>RuntimeBackend / AgentRequest / RunResult"]
        Agy["AgyRunner (agy_acp)<br/>src/runtime/agy.rs"]
        Router["Concurrent Intent Router<br/>src/runtime/router.rs"]
        OtherR["Future Runtimes<br/>Claude Code ACP / OpenAI ACP / Direct HTTP API"]
        Agy -. implements .-> TraitR
        OtherR -. implements .-> TraitR
    end

    subgraph Private["Local Private Data (NEVER committed to git)"]
        Home["~/.madoka/<br/>SOUL.md · SOUL_LIGHT.md · memory/ · stickers/ · life/"]
        Skills["~/.agents/skills/<br/>Personal agent skills & custom tools"]
    end

    L1 <--> L2
    L2 <--> L3
    Persona -. reads .-> Home
    Agy -. loads .-> Skills
```

## 1. Consumer / Channel Layer (`src/channel/`, `scripts/channels/`)

Responsible for talking to external messaging platforms and translating platform-specific payloads into Madoka's internal workflow:

- `src/channel/mod.rs`: Defines `ChannelKind`, `ChatScope`, `SenderRole`, `IncomingMessage`, `OutgoingMessage`, and the `ChannelAdapter` trait (`kind()`, `run()`).
- `src/channel/qq/mod.rs`: `QqOneBotChannel` powered by `kovi` / `kovi-onebot`. Handles:
  - Private & group message ingestion, `@mention` and reply-quote detection
  - Typing-aware message debouncing & multi-message coalescing
  - Incoming media download, animated GIF / video storyboard frame extraction, and read-only document sandbox extraction
  - Outgoing bubble splitting (`[[split]]`), `[sticker:ID]` resolution, `[at:UID]` mentions, and `[[noreply]]` suppression
  - Friend / group join request handling & scheduled moderation
- `src/channel/qq/forward.rs`: Recursive merged-forward message parser & media collector.
- `scripts/channels/qq/`:
  - `qq.py` (`qqcli`): Local OneBot API helper & SQLite message cache
  - `qqscope`: Strict read-only chat history query wrapper for guest sandboxes
  - `stickers.py`: Sticker catalog resolver reading `~/.madoka/stickers/`

### Adding a New Channel (e.g., Telegram)

1. Add a variant to `ChannelKind` in `src/channel/mod.rs` (e.g., `Telegram`) and wire its config string in `ChannelKind::from_str_lossy`.
2. Create `src/channel/telegram/mod.rs` implementing `ChannelAdapter`.
3. Register the backend dispatch in `src/main.rs`.
4. Place any channel-specific helper scripts under `scripts/channels/telegram/`.

## 2. Core Orchestration Layer (`src/core/`, `scripts/core/`)

Platform-agnostic and model-agnostic state, security, and persona primitives:

- `src/core/config.rs`: Portable configuration loader (`./madoka.toml` with fallback to `~/.madoka/madoka.toml`), `~/` path expansion, environment variable overrides (`MADOKA_ROOT`, `MADOKA_HOME`, `MADOKA_STATE_DIR`, `MADOKA_SCRIPTS_DIR`), and dynamic resolution of all tool binary paths.
- `src/core/persona.rs`:
  - Full `SOUL.md` vs. compact `SOUL_LIGHT.md` prompt assembly with periodic refresh (`soul_refresh_turns`)
  - Dynamic per-user profile lookup from `~/.madoka/memory/people.md` (strictly scoped so guests never see unrelated profiles)
  - Optional sticker manifest loading from `~/.madoka/stickers/`
  - Optional FTS long-term memory recall hook for owner sessions
- `src/core/state.rs`: Persistent JSON session registry tracking active session IDs, turn counters, model overrides, and per-chat metadata.
- `src/core/commands.rs`: Parser for `/a` chat commands (`help`, `ls`, `new`, `status`, `jobs`, `stop`, `fork`, `takeover`, `queue`, `model`, session switching).
- `src/core/group_join.rs`: Rule-based delayed group-join approval/rejection/hold scheduler persisted to `state_dir`.
- `src/core/loop_guard.rs`: Circuit breaker that prevents automated bot-to-bot reply storms.
- `scripts/core/`:
  - `guest-pretool-guard.py`: ACP `PreToolUse` hook enforcing strict read-only boundaries for guests
  - `reposcope`: Scoped, read-only local git repository browser (`status`, `tree`, `ls`, `search`, `read`, `log`, `diff`)
  - `webscope`: SSRF-hardened read-only web fetch/search wrapper (blocks loopback/private/link-local/metadata IPs)
  - `biliscope`: Read-only Bilibili metadata, subtitle, and videoshot storyboard inspector
  - `doc_sandbox.py` + `docker/doc-sandbox/`: Isolated container (`--network=none`, `--read-only`, `--cap-drop=ALL`, memory/CPU/PID limits) for safely extracting text & page images from untrusted PDF/DOCX/XLSX/PPTX/ZIP/EPUB attachments
  - `madoka-bg`, `madoka-lock`, `madoka-progress`: Detached background job runner, file lock helper, and long-task progress announcer
  - `reincarnate.sh` & `reincarnate-worker.sh`: Safe build, check, drain, atomic upgrade, rollback, and auto-resume lifecycle manager

## 3. Model / Agent Runtime Layer (`src/runtime/`, `scripts/runtime/`)

Decouples the chat orchestrator from any specific AI CLI or LLM protocol:

- `src/runtime/mod.rs`: Defines `RuntimeBackend`, `RuntimeToolPaths`, `AgentRequest`, `RunResult`, and the `AgentRuntime` trait (`backend()`, `run()`).
- `src/runtime/agy.rs`: `AgyRunner` (`agy_acp`), executing Antigravity CLI over stdio JSON-RPC / ACP:
  - Supports streaming output, idle-stream detection, automatic network recovery (`scripts/runtime/agy-net-recover.py`), session resumption, and session forking
  - Distinguishes **Owner / Full-Access** sessions (full workspace tools) from **Guest** sessions (isolated `guest_home` + `empty_cwd` + scoped read-only tool allowlist passed via `--settings`)
- `src/runtime/router.rs`: Lightweight concurrent turn router. When a user sends a new message while an existing turn is still running, the router classifies whether to `interrupt`, `fork_side` (answer in parallel without disrupting the main task), `fork_takeover`, `queue`, or `steer`.

### Adding a New Model Runtime (e.g., Claude Code ACP or Direct HTTP API)

1. Add a variant to `RuntimeBackend` in `src/runtime/mod.rs` (e.g., `ClaudeAcp`, `OpenAiAcp`, `HttpApi`).
2. Create `src/runtime/<backend>.rs` implementing `AgentRuntime`.
3. Select the runtime implementation from `AppConfig::model_backend` when constructing the runtime runner.

## 4. Defense-in-Depth Guest Security Model

When a non-owner user interacts with the bot (in a group or direct message), five independent layers protect the host:

1. **Isolated Working Directory & Home**: Guest turns run with `cwd = empty_cwd` (read-only empty directory) and `HOME = guest_home` (separate from the owner's real `$HOME`).
2. **Runtime Tool Allowlist (`--settings`)**: Only `read_file`, `search_web`, and explicitly scoped shell wrappers (`qqscope`, `reposcope`, `webscope`, `biliscope`) matching tight regexes are permitted.
3. **PreToolUse Hook (`guest-pretool-guard.py`)**: Inspects every tool invocation before execution—blocking shell metacharacters, path traversal, unauthorized paths, and sensitive file patterns.
4. **Scoped Helper Scripts**: Each wrapper enforces its own allowlist (e.g., `qqscope` only accesses the current chat's cached messages; `reposcope` only exposes repositories explicitly bound to that group; `webscope` blocks private/internal IPs).
5. **Containerized Document Extraction (`docker/doc-sandbox`)**: Untrusted attachments (PDF, Office docs, archives) are parsed inside an ephemeral `--network=none --read-only --cap-drop=ALL` Docker container with strict CPU/RAM/PID caps before any extracted text/images reach the model.

## 5. Privacy Separation Principle

To make the repository safe to open-source and share without ever risking personal leaks:

| Category | Location | Tracked in Git? |
|---|---|---|
| Source code, helper scripts, Dockerfiles, docs, `*.example.*` templates | This repository | Yes |
| Local deployment configs (`madoka.toml`, `kovi.conf.toml`, `kovi.plugin.toml`) | Repository root (or `~/.madoka/madoka.toml`) | **No** (`.gitignore`d) |
| Personal persona (`SOUL.md`, `SOUL_LIGHT.md`), memories, stickers, autonomous life | `~/.madoka/` | **No** (outside repo) |
| Personal agent skills | `~/.agents/skills/` | **No** (outside repo) |
| Session DBs, logs, `guest_home/`, `data/`, `bin/`, `target/` | Local disk / `~/.local/state/madoka` | **No** (`.gitignore`d) |
