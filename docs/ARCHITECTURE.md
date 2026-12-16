# Madoka Architecture

Madoka is structured into **three decoupled layers** so you can swap or add IM channels and agent/LLM runtimes independently while keeping orchestration, session state, persona injection, and guest sandboxing reusable.

```mermaid
flowchart TB
    subgraph L1["1. Consumer / Channel Layer (src/channel/ + scripts/channels/)"]
        QQ["QQ OneBot v11<br/>src/channel/qq/"]
        TG["Telegram Bot API<br/>src/channel/telegram/"]
        TraitC["ChannelAdapter trait<br/>ChannelKind (qq_onebot / telegram / both)"]
        QQ -. implements .-> TraitC
        TG -. implements .-> TraitC
    end

    subgraph L2["2. Core Orchestration Layer (src/core/ + scripts/core/)"]
        Cfg["config.rs<br/>Portable paths & ~/.madoka discovery"]
        Persona["persona.rs<br/>Stat-cached SOUL / memory / incremental compaction scan"]
        State["state.rs & reply.rs<br/>O(1)-indexed sessions & shared bubble/sticker formatter"]
        Cmd["commands.rs<br/>/a command parser & dispatch"]
        Guard["loop_guard.rs & group_join.rs<br/>Group-partitioned anti-loop & group moderation"]
        Sandbox["Guest Sandbox<br/>guest-pretool-guard.py + reposcope/webscope/biliscope/htmlscope + Docker doc/html sandboxes"]
    end

    subgraph L3["3. Model / Agent Runtime Layer (src/runtime/ + scripts/runtime/)"]
        TraitR["AgentRuntime trait<br/>RuntimeBackend / AgentRequest / AgentReply"]
        Agy["AgyRunner (agy_acp)<br/>src/runtime/endpoint/agy.rs"]
        Codex["CodexAppServerRunner (codex_app_server)<br/>src/runtime/endpoint/codex_app_server.rs"]
        ClaudeAcp["ClaudeAcpRunner (claude_acp)<br/>src/runtime/endpoint/claude_acp.rs"]
        OpenAI["HttpRunner (openai_api)<br/>src/runtime/endpoint/llm_http.rs"]
        Claude["HttpRunner (claude_api)<br/>src/runtime/endpoint/llm_http.rs"]
        Router["Concurrent Intent Router<br/>src/runtime/router.rs"]
        Agy -. implements .-> TraitR
        Codex -. implements .-> TraitR
        ClaudeAcp -. implements .-> TraitR
        OpenAI -. implements .-> TraitR
        Claude -. implements .-> TraitR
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
- `src/channel/telegram/mod.rs` & `src/channel/telegram/access.rs`: `TelegramChannel` powered by pooled `reqwest` over the Telegram Bot API (`getMe`, long-polling `getUpdates`, `sendChatAction`, `sendMessage`, `sendPhoto`, `getFile`). Handles:
  - Standalone mode (`channel_backend = "telegram"`) or concurrent dual-channel mode (`channel_backend = "both"` or `[telegram] enabled = true`)
  - **Default-deny whitelist & owner approval gate** (`allow_all = false` by default): unapproved users/groups never reach `AgentRuntime`; pending requests are persisted in `<state_dir>/telegram_access.json` with hot-reload, forwarded to Telegram `owner_ids` and optionally `owner_qq`, and managed via `/pending`, `/whitelist`, `/allow <id>`, `/deny <id>`, `/revoke <id>`, or `scripts/channels/telegram/tg_access.py`
  - Private & group chats, `@bot_username` mention stripping, reply-quote context, `/start`, `/help`, `/jobs`, and top-level slash shortcuts (`/new`, `/ls`, `/status`, `/model`, `/stop`)
  - **End-to-end streaming replies** (`streaming = true`, throttled `editMessageText` every `stream_edit_interval_ms`) across all three Layer 3 runtimes (`agy_acp`, `openai_api`, `claude_api`), with live `[[split]]` multi-bubble splitting, incomplete tag masking, `[[noreply]]` suppression, and tool-turn reset handling
  - Burst message coalescing (`debounce_ms`), ephemeral RAII photo download for multimodal runtimes, `[sticker:ID]` photo delivery, `[[split]]` bubbles, `[[noreply]]`, 5-minute heartbeat + incremental `madoka-progress`, and owner/guest session isolation (`tg:owner:...` / `tg:guest:...`)
- `scripts/channels/qq/`:
  - `qq.py` (`qqcli`): Local OneBot API helper & SQLite message cache
  - `qqscope`: Strict read-only chat history query wrapper for guest sandboxes
  - `stickers.py`: Sticker catalog resolver reading `~/.madoka/stickers/`

### Adding Another Channel (e.g., Discord / Slack)

1. Add a variant to `ChannelKind` in `src/channel/mod.rs` and wire its config string in `ChannelKind::parse`.
2. Create `src/channel/<platform>/mod.rs` implementing `ChannelAdapter`.
3. Register the backend dispatch in `src/main.rs`.
4. Place any channel-specific helper scripts under `scripts/channels/<platform>/`.

## 2. Core Orchestration Layer (`src/core/`, `scripts/core/`)

Platform-agnostic and model-agnostic state, security, and persona primitives (optimized for hot-path zero-redundancy I/O):

- `src/core/config.rs`: Portable configuration loader (`./madoka.toml` with fallback to `~/.madoka/madoka.toml`), `~/` path expansion, environment variable overrides (`MADOKA_ROOT`, `MADOKA_HOME`, `MADOKA_STATE_DIR`, `MADOKA_SCRIPTS_DIR`, `OPENAI_*`, `ANTHROPIC_*`, `TELEGRAM_*`), allocation-free rule matchers, and dynamic resolution of tool binary paths.
- `src/core/persona.rs`:
  - `(len, mtime)` stat-validated caching for `SOUL.md`, `SOUL_LIGHT.md`, and `~/.madoka/memory/*.md` blocks (instant hot-reload on file edit, zero redundant disk reads on unchanged turns)
  - Streaming FNV-1a hashing for persona/memory change detection without temporary concatenation buffers
  - Incremental byte-offset tail scanner for `transcript.jsonl` compaction detection (`O(delta_bytes)` instead of rescanning multi-MB transcripts every turn)
  - Dynamic per-user profile lookup from `~/.madoka/memory/people.md` (strictly scoped so guests never see unrelated profiles) and optional sticker manifest loading from `~/.madoka/stickers/`
- `src/core/state.rs`: Persistent JSON session registry with `O(1)` secondary indices (`by_chat_uuid`, `by_short_id`), single-pass UTF-8 preview truncation, write-skipping when values are unchanged, and collision-free atomic temp file renames.
- `src/core/reply.rs`: Platform-neutral `[[noreply]]` detection, capped `[[split]]` bubble splitting, UTF-8-safe chunking, and `[sticker:ID]` token parsing shared by QQ and Telegram channels.
- `src/core/commands.rs`: Parser for `/a` chat commands (`help`, `ls`, `new`, `status`, `jobs`, `stop`, `fork`, `takeover`, `queue`, `model`, session switching).
- `src/core/group_join.rs`: Rule-based delayed group-join approval/rejection/hold scheduler persisted to `state_dir` with `O(1)` flag deduplication.
- `src/core/loop_guard.rs`: Group-partitioned circuit breaker (`O(1)` bystander observation on inactive groups) that prevents automated bot-to-bot reply storms.
- `scripts/core/`:
  - `guest-pretool-guard.py`: ACP `PreToolUse` hook enforcing strict read-only boundaries for guests
  - `reposcope`: Scoped, read-only local git repository browser (`status`, `tree`, `ls`, `search`, `read`, `log`, `diff`)
  - `webscope`: SSRF-hardened read-only web fetch/search wrapper (blocks loopback/private/link-local/metadata IPs)
  - `biliscope`: Read-only Bilibili metadata, subtitle, and videoshot storyboard inspector
  - `doc_sandbox.py` + `docker/doc-sandbox/`: Isolated container (`--network=none`, `--read-only`, `--cap-drop=ALL`, memory/CPU/PID limits) for safely extracting text & validating audio from untrusted PDF/DOCX/XLSX/PPTX/ZIP/EPUB/audio attachments
  - `html_sandbox.py` + `htmlscope` + `docker/html-sandbox/`: Isolated offline Chromium container (`--network=none`, `--read-only`, `--cap-drop=ALL`, zero host mounts) for rendering self-contained HTML/CSS/SVG cards into 2x PNGs strictly scoped to the current turn's `work/` and `out/` dirs
  - `madoka-bg`, `madoka-lock`, `madoka-progress`: Cross-platform detached background job runner (`launchd` / `systemd-run` / detached process), POSIX+Windows file lock helper, and long-task progress announcer
  - `extract_media_frames.py`: Cross-platform animated image & video contact-sheet extractor (Pillow / `ffmpeg`+`ffprobe`, paired with optional macOS Swift fast paths)
  - `reincarnate.sh`, `reincarnate-worker.sh`, `secret-guard.py`: Cross-platform (`launchd` / `systemd` / `pidfile`) safe build, leak-check, drain, atomic upgrade, rollback, post-success git commit+push, and auto-resume lifecycle manager

## 3. Model / Agent Runtime Layer (`src/runtime/`, `scripts/runtime/`)

Decouples the chat orchestrator from any specific AI CLI or LLM protocol:

- `src/runtime/mod.rs`: Defines `RuntimeBackend` (`agy_acp`, `codex_app_server`, `claude_acp`, `openai_api`, `claude_api`), `RuntimeToolPaths`, `AgentRequest`, `AgentReply`, the `AgentRuntime` trait (`backend_kind()`, `ask()`, `list_models()`), and the `build_runtime()` factory.
- `src/runtime/common/http_client.rs`: Shared connection-pooled `reqwest` client (using `rustls-tls-webpki-roots`, zero OpenSSL dependency) supporting `proxy_url`, keep-alive, and HTTP/2 multiplexing.
- `src/runtime/common/`: `process.rs` handles child environments and cancellation; `media.rs` collects bounded image attachments. `rpc_stdio.rs` multiplexes responses and reverse requests, `rpc_turn.rs` tracks per-turn deadlines and text, and `guest_policy.rs` evaluates approvals. Protocol-specific events stay in the endpoints.
- `src/runtime/endpoint/agy.rs`: `AgyRunner` (`agy_acp`), executing Antigravity CLI over `-p --output-format stream-json` (the `agy_acp` configuration name is historical; this is not ACP v1):
  - Supports streaming output, idle-stream detection, automatic network recovery (`scripts/runtime/agy-net-recover.py`), session resumption, and session forking
  - Distinguishes **Owner / Full-Access** sessions (full workspace tools) from **Guest** sessions (isolated `guest_home` + `empty_cwd` + scoped read-only tool allowlist passed via `--settings`)
- `src/runtime/endpoint/codex_app_server.rs`: `CodexAppServerRunner` (`codex_app_server`, aliases `codex` / `codex_agent_server`), driving OpenAI `codex app-server` over bidirectional stdio JSON-RPC 2.0 (`initialize`/`initialized`, `thread/start`/`thread/resume`, `turn/start`, `item/agentMessage/delta` streaming, `turn/interrupt`, `model/list`, `localImage` attachments, and protocol-level `requestApproval` gating for guests).
- `src/runtime/endpoint/claude_acp.rs`: `ClaudeAcpRunner` (`claude_acp`, aliases `claude-agent-acp` / `claude-code-acp`), driving `@agentclientprotocol/claude-agent-acp` (or any ACP v1 stdio agent) over bidirectional JSON-RPC 2.0 (`initialize`, `session/new`/`session/load` with replay suppression, `session/set_mode`/`session/set_model`/`session/set_config_option`, `session/prompt`, `session/update` streaming, `session/cancel`, and protocol-level `session/request_permission` gating for guests).
- `src/runtime/endpoint/llm_http.rs`: Native HTTP API runtimes implementing `AgentRuntime`:
  - `HttpRunner` (`openai_api`): Calls `/v1/chat/completions` & `/v1/models` on OpenAI or any OpenAI-compatible gateway (DeepSeek, OpenRouter, Ollama, vLLM, etc.).
  - `HttpRunner` (`claude_api`): Calls Anthropic `/v1/messages` & `/v1/models` with `x-api-key`, `anthropic-version`, native `system` parameter, strict alternating `user`/`assistant` history normalization, and thinking-block filtering. Opt in with `[claude].prompt_cache = true` for an ephemeral cache breakpoint on the stable system block only. Cache eligibility, write cost, and reuse depend on the provider and model.
  - Both share persistent JSON session history under `<state_dir>/http_sessions/` with sliding window trimming, owner-vs-guest persona/memory isolation, Base64 multimodal image attachments from `media_dir`, instant `cancel_rx` cancellation via `tokio::select!`, and exponential backoff retries on transient `429`/`5xx`/`529` responses.
- `src/runtime/router.rs`: Lightweight concurrent turn router supporting `agy`, `codex_app_server`, `claude_acp`, `openai_api`, and `claude_api`. When a user sends a new message while an existing turn is still running, the router classifies whether to `interrupt`, `fork_side` (answer in parallel without disrupting the main task), `fork_takeover`, or `queue`.

### Adding Another Model Runtime

1. Add a variant to `RuntimeBackend` in `src/runtime/mod.rs`.
2. Create `src/runtime/endpoint/<backend>.rs` implementing `AgentRuntime` and register it in `src/runtime/endpoint/mod.rs`.
3. Wire it into `build_runtime()` in `src/runtime/mod.rs` and startup validation in `src/main.rs`.

## 4. Defense-in-Depth Guest Security Model

When a non-owner user interacts with the bot (in a group or direct message), five independent layers protect the host:

1. **Isolated Working Directory & Home**: Guest turns run with `cwd = empty_cwd` (read-only empty directory) and `HOME = guest_home` (separate from the owner's real `$HOME`).
2. **Runtime Tool Allowlist (`--settings`)**: Only `read_file` (current turn media dir), `search_web`, scoped `write_file`/`edit_file` (current turn `work/` dir for `.html`/`.htm` only), and explicitly scoped shell wrappers (`qqscope`, `reposcope`, `webscope`, `biliscope`, `htmlscope`) matching tight regexes are permitted.
3. **PreToolUse Hook (`guest-pretool-guard.py`)**: Inspects every tool invocation before execution—blocking shell metacharacters, path traversal, unauthorized paths, non-HTML writes, non-`image-generator` subagents, and sensitive file patterns.
4. **Scoped Helper Scripts**: Each wrapper enforces its own allowlist (e.g., `qqscope` only accesses the current chat's cached messages; `reposcope` only exposes repositories explicitly bound to that group; `webscope` blocks private/internal IPs; `htmlscope` caps renders per turn and restricts inputs/outputs to `<media_dir>/work/` and `<media_dir>/out/`).
5. **Containerized Sandboxes (`docker/doc-sandbox` & `docker/html-sandbox`)**: Untrusted attachments (PDF, Office docs, archives, audio) and HTML-to-PNG rendering execute inside ephemeral `--network=none --read-only --cap-drop=ALL` Docker containers with strict CPU/RAM/PID caps and zero host mounts; reply `[image:...]` resolution for guests is strictly limited to the current turn's `out/` dir or freshly generated `image-generator` outputs (max 2 images/reply, `<=10 MiB`, magic-header checked).

## 5. Privacy Separation Principle

To make the repository safe to open-source and share without ever risking personal leaks:

| Category | Location | Tracked in Git? |
|---|---|---|
| Source code, helper scripts, Dockerfiles, docs, `*.example.*` templates | This repository | Yes |
| Local deployment configs (`madoka.toml`, `kovi.conf.toml`, `kovi.plugin.toml`) | Repository root (or `~/.madoka/madoka.toml`) | **No** (`.gitignore`d) |
| Personal persona (`SOUL.md`, `SOUL_LIGHT.md`), memories, stickers, autonomous life | `~/.madoka/` | **No** (outside repo) |
| Personal agent skills | `~/.agents/skills/` | **No** (outside repo) |
| Session DBs, logs, `guest_home/`, `data/`, `bin/`, `target/` | Local disk / `~/.local/state/madoka` | **No** (`.gitignore`d) |
