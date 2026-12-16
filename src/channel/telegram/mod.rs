//! Telegram Bot API Channel Adapter (`channel_backend = "telegram"` or `"both"`).
//!
//! Uses Telegram Bot API long-polling (`getUpdates`) over a pooled `reqwest::Client`,
//! sharing `src/core/` (config, persona, state, commands, reply splitting) and
//! `src/runtime/` (`agy_acp`, `openai_api`, `claude_api`) seamlessly with the QQ channel.

pub mod access;

use crate::channel::telegram::access::{AccessVerdict, PendingAccessRequest, RecordOutcome, TelegramAccessStore};
use crate::channel::{ChannelAdapter, ChannelKind};
use crate::core::commands::{Command, parse_incoming};
use crate::core::config::AppConfig;
use crate::core::reply::{
    TextOrSticker, is_noreply_response, parse_sticker_parts, split_bubbles_capped, split_utf8_chunks,
};
use crate::core::state::{StateStore, is_shared_group_key, prefixed_chat_scope_key};
use crate::runtime::build_http_client;
use crate::runtime::{AgentError, AgentRequest, AgentRuntime, GuestScope, StreamChunk, build_runtime};
use reqwest::{Client, multipart};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::HashMap;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::{Mutex, mpsc, watch};

const TG_MAX_MESSAGE_CHARS: usize = 4000;
const TG_MAX_REPLY_BUBBLES: usize = 6;
static TG_MEDIA_SEQ: AtomicU64 = AtomicU64::new(1);
static TG_PROGRESS_SEQ: AtomicU64 = AtomicU64::new(1);

pub struct TelegramChannel;

impl ChannelAdapter for TelegramChannel {
    fn kind(&self) -> ChannelKind {
        ChannelKind::Telegram
    }

    fn check_config(&self, cfg: &AppConfig) -> Result<(), String> {
        validate_telegram_token(&cfg.telegram.bot_token)?;
        let base = cfg.telegram.api_base.trim();
        if !(base.starts_with("http://") || base.starts_with("https://")) {
            return Err(format!(
                "invalid [telegram].api_base {base:?}: must start with http:// or https://"
            ));
        }
        Ok(())
    }

    fn run<'a>(&'a self, cfg: AppConfig) -> Pin<Box<dyn Future<Output = ()> + 'a>> {
        Box::pin(async move {
            if let Err(e) = run_telegram_bot(cfg).await {
                eprintln!("[telegram] fatal error: {e}");
            }
        })
    }
}

pub fn validate_telegram_token(token: &str) -> Result<(), String> {
    let trimmed = token.trim();
    if trimmed.is_empty() {
        return Err(
            "missing Telegram bot token: set [telegram].bot_token in madoka.toml or TELEGRAM_BOT_TOKEN"
                .to_string(),
        );
    }
    let Some((bot_id, secret)) = trimmed.split_once(':') else {
        return Err(
            "invalid Telegram bot token format: expected <bot_id>:<secret> from @BotFather"
                .to_string(),
        );
    };
    if bot_id.is_empty()
        || !bot_id.bytes().all(|b| b.is_ascii_digit())
        || secret.trim().len() < 10
    {
        return Err(
            "invalid Telegram bot token format: expected <numeric_id>:<secret> from @BotFather"
                .to_string(),
        );
    }
    Ok(())
}

// ===========================================================================
// Telegram Bot API Types
// ===========================================================================

#[derive(Debug, Deserialize)]
struct TgApiResp<T> {
    ok: bool,
    result: Option<T>,
    description: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
struct TgUser {
    id: i64,
    #[serde(default)]
    is_bot: bool,
    #[serde(default)]
    first_name: String,
    #[serde(default)]
    last_name: Option<String>,
    #[serde(default)]
    username: Option<String>,
}

impl TgUser {
    fn display_name(&self) -> String {
        let mut full = self.first_name.trim().to_string();
        if let Some(last) = self.last_name.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            if !full.is_empty() {
                full.push(' ');
            }
            full.push_str(last);
        }
        if !full.is_empty() {
            return full;
        }
        if let Some(un) = self.username.as_deref().filter(|s| !s.is_empty()) {
            return format!("@{un}");
        }
        format!("TG {}", self.id)
    }
}

#[derive(Debug, Clone, Deserialize)]
struct TgChat {
    id: i64,
    #[serde(rename = "type")]
    chat_type: String,
    #[serde(default)]
    title: Option<String>,
}

impl TgChat {
    fn is_group(&self) -> bool {
        matches!(self.chat_type.as_str(), "group" | "supergroup")
    }
}

#[derive(Debug, Clone, Deserialize)]
struct TgPhotoSize {
    file_id: String,
    #[serde(default)]
    file_size: Option<u64>,
}

#[derive(Debug, Clone, Deserialize)]
struct TgMessage {
    message_id: i64,
    #[serde(default)]
    from: Option<TgUser>,
    chat: TgChat,
    #[serde(default)]
    text: Option<String>,
    #[serde(default)]
    caption: Option<String>,
    #[serde(default)]
    photo: Option<Vec<TgPhotoSize>>,
    #[serde(default)]
    reply_to_message: Option<Box<TgMessage>>,
}

#[derive(Debug, Clone, Deserialize)]
struct TgUpdate {
    update_id: i64,
    #[serde(default)]
    message: Option<TgMessage>,
}

#[derive(Debug, Clone, Deserialize)]
struct TgFileInfo {
    file_path: Option<String>,
}

// ===========================================================================
// Ephemeral Media Guard (RAII cleanup)
// ===========================================================================

struct TgMediaDir {
    path: PathBuf,
}

impl TgMediaDir {
    fn new() -> Option<Self> {
        let seq = TG_MEDIA_SEQ.fetch_add(1, Ordering::Relaxed);
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let path = PathBuf::from(format!(
            "/tmp/madoka-media/tg-{}-{}-{}",
            std::process::id(),
            seq,
            nanos
        ));
        std::fs::create_dir_all(&path).ok()?;
        Some(Self { path })
    }

    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TgMediaDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

struct TgProgressFile {
    path: PathBuf,
}

impl TgProgressFile {
    fn new() -> std::io::Result<Self> {
        let dir = PathBuf::from("/tmp/madoka-progress");
        std::fs::create_dir_all(&dir)?;
        let seq = TG_PROGRESS_SEQ.fetch_add(1, Ordering::Relaxed);
        let path = dir.join(format!("tg-{}-{seq}.jsonl", std::process::id()));
        std::fs::File::create(&path)?;
        Ok(Self { path })
    }

    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TgProgressFile {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

fn read_tg_progress_messages(path: &Path, offset: &mut usize) -> Vec<String> {
    let Ok(bytes) = std::fs::read(path) else {
        return Vec::new();
    };
    if *offset >= bytes.len() {
        return Vec::new();
    }
    let slice = &bytes[*offset..];
    let Some(last_nl) = slice.iter().rposition(|&b| b == b'\n') else {
        return Vec::new();
    };
    let complete = &slice[..=last_nl];
    *offset += complete.len();

    let text = String::from_utf8_lossy(complete);
    let mut out = Vec::new();
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let msg = serde_json::from_str::<Value>(trimmed)
            .ok()
            .and_then(|v| v.get("text").and_then(|t| t.as_str()).map(str::to_string))
            .unwrap_or_else(|| trimmed.to_string());
        let cleaned = msg.trim();
        if !cleaned.is_empty() {
            out.push(cleaned.to_string());
        }
    }
    out
}

// ===========================================================================
// Telegram Bot API HTTP Client
// ===========================================================================

#[derive(Clone)]
struct TgClient {
    http: Client,
    poll_http: Client,
    api_base: String,
    token: String,
}

impl TgClient {
    fn new(cfg: &AppConfig) -> Result<Self, String> {
        let http = build_http_client(&cfg.proxy_url, 30)?;
        let poll_http =
            build_http_client(&cfg.proxy_url, cfg.telegram.poll_timeout_secs.saturating_add(15))?;
        Ok(Self {
            http,
            poll_http,
            api_base: cfg.telegram.api_base.trim().trim_end_matches('/').to_string(),
            token: cfg.telegram.bot_token.trim().to_string(),
        })
    }

    fn method_url(&self, method: &str) -> String {
        format!("{}/bot{}/{}", self.api_base, self.token, method)
    }

    fn file_url(&self, file_path: &str) -> String {
        format!(
            "{}/file/bot{}/{}",
            self.api_base,
            self.token,
            file_path.trim_start_matches('/')
        )
    }

    async fn get_me(&self) -> Result<TgUser, String> {
        let resp = self
            .http
            .get(self.method_url("getMe"))
            .send()
            .await
            .map_err(|e| format!("getMe request failed: {e}"))?;
        let parsed: TgApiResp<TgUser> = resp
            .json()
            .await
            .map_err(|e| format!("getMe JSON parse failed: {e}"))?;
        if parsed.ok {
            parsed
                .result
                .ok_or_else(|| "getMe returned empty result".to_string())
        } else {
            Err(parsed
                .description
                .unwrap_or_else(|| "getMe returned ok=false".to_string()))
        }
    }

    async fn set_my_commands(
        &self,
        commands: &[(&str, &str)],
        scope: Option<Value>,
    ) -> Result<(), String> {
        let cmds: Vec<Value> = commands
            .iter()
            .map(|(cmd, desc)| json!({ "command": cmd, "description": desc }))
            .collect();
        let mut payload = json!({ "commands": cmds });
        if let Some(sc) = scope {
            payload["scope"] = sc;
        }
        let resp = self
            .http
            .post(self.method_url("setMyCommands"))
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("setMyCommands request failed: {e}"))?;
        let parsed: TgApiResp<bool> = resp
            .json()
            .await
            .map_err(|e| format!("setMyCommands JSON parse failed: {e}"))?;
        if parsed.ok {
            Ok(())
        } else {
            Err(parsed
                .description
                .unwrap_or_else(|| "setMyCommands returned ok=false".to_string()))
        }
    }

    async fn get_updates(&self, offset: i64, timeout_secs: u64) -> Result<Vec<TgUpdate>, String> {
        let payload = json!({
            "offset": offset,
            "timeout": timeout_secs,
            "allowed_updates": ["message"]
        });
        let resp = self
            .poll_http
            .post(self.method_url("getUpdates"))
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("getUpdates request failed: {e}"))?;
        let parsed: TgApiResp<Vec<TgUpdate>> = resp
            .json()
            .await
            .map_err(|e| format!("getUpdates JSON parse failed: {e}"))?;
        if parsed.ok {
            Ok(parsed.result.unwrap_or_default())
        } else {
            Err(parsed
                .description
                .unwrap_or_else(|| "getUpdates returned ok=false".to_string()))
        }
    }

    async fn send_chat_action(&self, chat_id: i64, action: &str) {
        let payload = json!({ "chat_id": chat_id, "action": action });
        let _ = self
            .http
            .post(self.method_url("sendChatAction"))
            .json(&payload)
            .send()
            .await;
    }

    async fn send_text_returning_id(
        &self,
        chat_id: i64,
        text: &str,
        reply_to: Option<i64>,
    ) -> Result<i64, String> {
        let mut payload = json!({
            "chat_id": chat_id,
            "text": text,
        });
        if let Some(mid) = reply_to {
            payload["reply_to_message_id"] = json!(mid);
            payload["allow_sending_without_reply"] = json!(true);
        }
        let resp = self
            .http
            .post(self.method_url("sendMessage"))
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("sendMessage failed: {e}"))?;
        let parsed: TgApiResp<Value> = resp
            .json()
            .await
            .map_err(|e| format!("sendMessage JSON parse failed: {e}"))?;
        if !parsed.ok {
            return Err(parsed
                .description
                .unwrap_or_else(|| "sendMessage returned ok=false".to_string()));
        }
        parsed
            .result
            .and_then(|v| v.get("message_id").and_then(Value::as_i64))
            .ok_or_else(|| "sendMessage did not return message_id".to_string())
    }

    async fn edit_message_text(
        &self,
        chat_id: i64,
        message_id: i64,
        text: &str,
    ) -> Result<(), String> {
        let payload = json!({
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        });
        let resp = self
            .http
            .post(self.method_url("editMessageText"))
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("editMessageText failed: {e}"))?;
        let parsed: TgApiResp<Value> = resp
            .json()
            .await
            .map_err(|e| format!("editMessageText JSON parse failed: {e}"))?;
        if parsed.ok {
            return Ok(());
        }
        let desc = parsed
            .description
            .unwrap_or_else(|| "editMessageText returned ok=false".to_string());
        if desc.to_ascii_lowercase().contains("message is not modified") {
            return Ok(());
        }
        Err(desc)
    }

    async fn delete_message(&self, chat_id: i64, message_id: i64) {
        let payload = json!({
            "chat_id": chat_id,
            "message_id": message_id,
        });
        let _ = self
            .http
            .post(self.method_url("deleteMessage"))
            .json(&payload)
            .send()
            .await;
    }

    async fn send_text(&self, chat_id: i64, text: &str, reply_to: Option<i64>) -> Result<(), String> {
        for (idx, chunk) in split_utf8_chunks(text, TG_MAX_MESSAGE_CHARS)
            .into_iter()
            .enumerate()
        {
            let mut payload = json!({
                "chat_id": chat_id,
                "text": chunk,
            });
            if idx == 0 {
                if let Some(mid) = reply_to {
                    payload["reply_to_message_id"] = json!(mid);
                    payload["allow_sending_without_reply"] = json!(true);
                }
            }
            let resp = self
                .http
                .post(self.method_url("sendMessage"))
                .json(&payload)
                .send()
                .await
                .map_err(|e| format!("sendMessage failed: {e}"))?;
            let parsed: TgApiResp<Value> = resp
                .json()
                .await
                .map_err(|e| format!("sendMessage JSON parse failed: {e}"))?;
            if !parsed.ok {
                return Err(parsed
                    .description
                    .unwrap_or_else(|| "sendMessage returned ok=false".to_string()));
            }
        }
        Ok(())
    }

    async fn send_photo_file(
        &self,
        chat_id: i64,
        file_path: &Path,
        reply_to: Option<i64>,
    ) -> Result<(), String> {
        let bytes = tokio::fs::read(file_path)
            .await
            .map_err(|e| format!("read sticker file failed: {e}"))?;
        let filename = file_path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("sticker.png")
            .to_string();
        let part = multipart::Part::bytes(bytes).file_name(filename);
        let mut form = multipart::Form::new()
            .text("chat_id", chat_id.to_string())
            .part("photo", part);
        if let Some(mid) = reply_to {
            form = form
                .text("reply_to_message_id", mid.to_string())
                .text("allow_sending_without_reply", "true");
        }
        let resp = self
            .http
            .post(self.method_url("sendPhoto"))
            .multipart(form)
            .send()
            .await
            .map_err(|e| format!("sendPhoto failed: {e}"))?;
        let parsed: TgApiResp<Value> = resp
            .json()
            .await
            .map_err(|e| format!("sendPhoto JSON parse failed: {e}"))?;
        if !parsed.ok {
            return Err(parsed
                .description
                .unwrap_or_else(|| "sendPhoto returned ok=false".to_string()));
        }
        Ok(())
    }

    async fn download_photo(&self, file_id: &str, dest_dir: &Path) -> Option<PathBuf> {
        let resp = self
            .http
            .post(self.method_url("getFile"))
            .json(&json!({ "file_id": file_id }))
            .send()
            .await
            .ok()?;
        let parsed: TgApiResp<TgFileInfo> = resp.json().await.ok()?;
        let file_path = parsed.result?.file_path?;
        let bytes = self
            .http
            .get(self.file_url(&file_path))
            .send()
            .await
            .ok()?
            .bytes()
            .await
            .ok()?;
        if bytes.is_empty() || bytes.len() > 12 * 1024 * 1024 {
            return None;
        }
        let ext = Path::new(&file_path)
            .extension()
            .and_then(|s| s.to_str())
            .filter(|e| matches!(e.to_ascii_lowercase().as_str(), "jpg" | "jpeg" | "png" | "webp" | "gif"))
            .unwrap_or("jpg");
        let out = dest_dir.join(format!("tg_photo.{ext}"));
        tokio::fs::write(&out, &bytes).await.ok()?;
        Some(out)
    }
}

// ===========================================================================
// Text Normalization & Mention Parsing
// ===========================================================================

/// Normalize Telegram command prefixes like `/a@MyBot ls` -> `/a ls` and strip `@bot_username`
/// mentions from group messages. Returns `(normalized_text, was_explicitly_mentioned)`.
pub fn normalize_telegram_incoming_text(raw: &str, bot_username: Option<&str>) -> (String, bool) {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return (String::new(), false);
    }
    let Some(username) = bot_username.map(str::trim).filter(|s| !s.is_empty()) else {
        return (trimmed.to_string(), false);
    };

    let mention_tag = format!("@{username}");
    let lower_text = trimmed.to_ascii_lowercase();
    let lower_tag = mention_tag.to_ascii_lowercase();
    let mentioned = lower_text.contains(&lower_tag);

    if !mentioned {
        return (trimmed.to_string(), false);
    }

    // Strip all case-insensitive occurrences of `@bot_username` cleanly.
    let mut cleaned = String::with_capacity(trimmed.len());
    let mut cursor = 0usize;
    while let Some(pos) = lower_text[cursor..].find(&lower_tag) {
        let abs = cursor + pos;
        cleaned.push_str(&trimmed[cursor..abs]);
        cursor = abs + mention_tag.len();
    }
    cleaned.push_str(&trimmed[cursor..]);
    (cleaned.trim().to_string(), true)
}

fn default_bot_commands() -> &'static [(&'static str, &'static str)] {
    &[
        ("help", "查看帮助"),
        ("new", "开启新会话"),
        ("ls", "历史会话"),
        ("switch", "切换会话"),
        ("status", "运行状态"),
        ("model", "查看或切换模型"),
        ("stop", "中断当前回复"),
        ("jobs", "后台任务"),
    ]
}

fn owner_bot_commands() -> Vec<(&'static str, &'static str)> {
    let mut cmds = default_bot_commands().to_vec();
    cmds.extend_from_slice(&[
        ("pending", "待审核申请"),
        ("whitelist", "查看白名单"),
        ("allow", "批准白名单"),
        ("deny", "拒绝并屏蔽"),
        ("revoke", "撤销白名单"),
    ]);
    cmds
}

async fn register_bot_commands(tg: &TgClient, owner_ids: &std::collections::HashSet<i64>) {
    let default_cmds = default_bot_commands();
    match tg.set_my_commands(default_cmds, None).await {
        Ok(()) => eprintln!(
            "[telegram] registered {} default slash commands",
            default_cmds.len()
        ),
        Err(e) => eprintln!("[telegram] warning: failed to register default commands: {e}"),
    }

    if !owner_ids.is_empty() {
        let owner_cmds = owner_bot_commands();
        for &owner_id in owner_ids {
            let scope = json!({ "type": "chat", "chat_id": owner_id });
            match tg.set_my_commands(&owner_cmds, Some(scope)).await {
                Ok(()) => eprintln!(
                    "[telegram] registered {} owner slash commands for chat {}",
                    owner_cmds.len(),
                    owner_id
                ),
                Err(e) => eprintln!(
                    "[telegram] warning: failed to register owner commands for chat {owner_id}: {e}"
                ),
            }
        }
    }
}

/// Rewrite Telegram top-level slash shortcuts (e.g. `/ls`, `/new hi`, `/switch 2`) into
/// unified `/a ...` commands so Telegram's `/` command menu works natively while keeping
/// full compatibility with `/a ...` syntax.
pub fn rewrite_telegram_slash_shortcut(cleaned_text: &str) -> (String, bool) {
    let trimmed = cleaned_text.trim();
    if !trimmed.starts_with('/') {
        return (trimmed.to_string(), false);
    }
    let split_idx = trimmed
        .find(char::is_whitespace)
        .unwrap_or(trimmed.len());
    let cmd = &trimmed[..split_idx];
    let rest = trimmed[split_idx..].trim();
    let lower = cmd.to_ascii_lowercase();

    let rewritten = match lower.as_str() {
        "/ls" if rest.is_empty() => Some("/a ls".to_string()),
        "/status" if rest.is_empty() => Some("/a status".to_string()),
        "/jobs" | "/bg" if rest.is_empty() => Some("/a jobs".to_string()),
        "/new" => Some(if rest.is_empty() {
            "/a new".to_string()
        } else {
            format!("/a new {rest}")
        }),
        "/stop" | "/cancel" => Some(if rest.is_empty() {
            "/a stop".to_string()
        } else {
            format!("/a stop {rest}")
        }),
        "/model" => Some(if rest.is_empty() {
            "/a model".to_string()
        } else {
            format!("/a model {rest}")
        }),
        "/switch" if !rest.is_empty() => Some(format!("/a {rest}")),
        _ => None,
    };

    match rewritten {
        Some(mapped) => (mapped, true),
        None => (trimmed.to_string(), false),
    }
}

fn help_text(cfg: &AppConfig, is_owner: bool) -> String {
    let mut text = format!(
        "Madoka Telegram 指令（后端：{}，同样兼容 /a 前缀）：\n\
        /help - 查看帮助\n\
        /ls - 查看当前会话列表\n\
        /new [内容] - 开启新会话\n\
        /switch <编号> - 切换到历史会话\n\
        /status - 查看当前会话与运行状态\n\
        /stop - 中断正在进行的回复\n\
        /model - 查看可用模型\n\
        /model switch <模型名> - 切换当前会话模型\n\
        /jobs - 查看后台任务状态",
        cfg.model_backend.as_str()
    );
    if is_owner {
        text.push_str(
            "\n\n管理员白名单审核指令：\n\
            /pending - 查看待审核申请\n\
            /whitelist - 查看已加白/已拒绝名单\n\
            /allow <用户或群ID> - 批准并通知对方\n\
            /deny <用户或群ID> - 拒绝并静默屏蔽\n\
            /revoke <用户或群ID> - 撤销加白/拒绝记录",
        );
    }
    text
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum TgAdminCmd {
    Pending,
    List,
    Allow(i64),
    Deny(i64),
    Revoke(i64),
    Usage(&'static str),
}

fn parse_tg_admin_command(cleaned_text: &str) -> Option<TgAdminCmd> {
    let trimmed = cleaned_text.trim();
    let mut parts = trimmed.split_whitespace();
    let first = parts.next()?.to_ascii_lowercase();
    let (action, arg) = match first.as_str() {
        "/pending" => ("pending", parts.next()),
        "/whitelist" => ("list", parts.next()),
        "/allow" => ("allow", parts.next()),
        "/deny" => ("deny", parts.next()),
        "/revoke" => ("revoke", parts.next()),
        "/tg" => {
            let sub = parts.next()?.to_ascii_lowercase();
            let a = parts.next();
            return match sub.as_str() {
                "pending" => Some(TgAdminCmd::Pending),
                "list" | "ls" | "whitelist" => Some(TgAdminCmd::List),
                "allow" | "approve" => Some(
                    a.and_then(|s| s.parse::<i64>().ok())
                        .map(TgAdminCmd::Allow)
                        .unwrap_or(TgAdminCmd::Usage("用法：/allow <Telegram数字ID>")),
                ),
                "deny" | "reject" => Some(
                    a.and_then(|s| s.parse::<i64>().ok())
                        .map(TgAdminCmd::Deny)
                        .unwrap_or(TgAdminCmd::Usage("用法：/deny <Telegram数字ID>")),
                ),
                "revoke" | "rm" | "del" => Some(
                    a.and_then(|s| s.parse::<i64>().ok())
                        .map(TgAdminCmd::Revoke)
                        .unwrap_or(TgAdminCmd::Usage("用法：/revoke <Telegram数字ID>")),
                ),
                _ => None,
            };
        }
        _ => return None,
    };

    match action {
        "pending" => Some(TgAdminCmd::Pending),
        "list" => Some(TgAdminCmd::List),
        "allow" => Some(
            arg.and_then(|s| s.parse::<i64>().ok())
                .map(TgAdminCmd::Allow)
                .unwrap_or(TgAdminCmd::Usage("用法：/allow <Telegram数字ID>")),
        ),
        "deny" => Some(
            arg.and_then(|s| s.parse::<i64>().ok())
                .map(TgAdminCmd::Deny)
                .unwrap_or(TgAdminCmd::Usage("用法：/deny <Telegram数字ID>")),
        ),
        "revoke" => Some(
            arg.and_then(|s| s.parse::<i64>().ok())
                .map(TgAdminCmd::Revoke)
                .unwrap_or(TgAdminCmd::Usage("用法：/revoke <Telegram数字ID>")),
        ),
        _ => None,
    }
}

fn format_pending_request_line(req: &PendingAccessRequest) -> String {
    let kind = if req.is_group { "群聊" } else { "私聊" };
    let uname = req
        .sender_username
        .as_deref()
        .map(|u| format!(" (@{u})"))
        .unwrap_or_default();
    let title = req
        .chat_title
        .as_deref()
        .map(|t| format!("「{t}」"))
        .unwrap_or_default();
    format!(
        "- [{kind}] ID: {}{} | 发起人: {}{} (uid={}) | 消息: {}",
        req.target_id, title, req.sender_name, uname, req.sender_id, req.first_message
    )
}

async fn notify_owners_on_qq(cfg: &AppConfig, text: &str) {
    if !cfg.telegram.notify_owner_on_qq || cfg.owner_qq.is_empty() {
        return;
    }
    let qqcli = cfg.qqcli_bin();
    if !qqcli.is_file() {
        return;
    }
    let is_py = qqcli.extension().and_then(|e| e.to_str()) == Some("py");
    for owner_qq in &cfg.owner_qq {
        let mut cmd = if is_py {
            let mut c = tokio::process::Command::new("python3");
            c.arg(&qqcli);
            c
        } else {
            tokio::process::Command::new(&qqcli)
        };
        cmd.arg("send-private")
            .arg(owner_qq.to_string())
            .arg(text)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        let _ = tokio::time::timeout(Duration::from_secs(12), cmd.status()).await;
    }
}

// ===========================================================================
// Shared State & Event Loop
// ===========================================================================

struct PendingTgBurst {
    seq: u64,
    first_msg: TgMessage,
    sender: TgUser,
    full_access: bool,
    prompts: Vec<String>,
    extra_photo_ids: Vec<String>,
}

struct TgCtx {
    cfg: AppConfig,
    tg: TgClient,
    runner: Arc<dyn AgentRuntime>,
    state: Mutex<StateStore>,
    access: Mutex<TelegramAccessStore>,
    active_cancels: Mutex<HashMap<String, watch::Sender<bool>>>,
    pending_bursts: Mutex<HashMap<(String, i64), PendingTgBurst>>,
    bot_id: i64,
    bot_username: Option<String>,
}

pub async fn run_telegram_bot(cfg: AppConfig) -> Result<(), String> {
    validate_telegram_token(&cfg.telegram.bot_token)?;
    let tg = TgClient::new(&cfg)?;
    let me = tg.get_me().await?;
    let runner = build_runtime(cfg.clone())?;
    let state = StateStore::load(cfg.state_path.clone());
    let access = TelegramAccessStore::load(cfg.telegram_access_path());

    eprintln!(
        "[telegram] connected as @{} (id={}, runtime={}, allow_all={})",
        me.username.as_deref().unwrap_or("unknown"),
        me.id,
        cfg.model_backend.as_str(),
        cfg.telegram.allow_all
    );

    register_bot_commands(&tg, &cfg.telegram.owner_ids).await;

    let ctx = Arc::new(TgCtx {
        cfg,
        tg,
        runner,
        state: Mutex::new(state),
        access: Mutex::new(access),
        active_cancels: Mutex::new(HashMap::new()),
        pending_bursts: Mutex::new(HashMap::new()),
        bot_id: me.id,
        bot_username: me.username,
    });

    tokio::spawn(tg_wakeup_inbox_loop(Arc::clone(&ctx)));

    let mut offset: i64 = 0;
    let mut backoff_secs: u64 = 2;

    loop {
        match ctx
            .tg
            .get_updates(offset, ctx.cfg.telegram.poll_timeout_secs)
            .await
        {
            Ok(updates) => {
                backoff_secs = 2;
                for upd in updates {
                    if upd.update_id >= offset {
                        offset = upd.update_id + 1;
                    }
                    if let Some(msg) = upd.message {
                        let ctx_clone = Arc::clone(&ctx);
                        tokio::spawn(async move {
                            handle_telegram_message(ctx_clone, msg).await;
                        });
                    }
                }
            }
            Err(e) => {
                eprintln!("[telegram] getUpdates error: {e}; retrying in {backoff_secs}s");
                tokio::time::sleep(Duration::from_secs(backoff_secs)).await;
                backoff_secs = (backoff_secs * 2).min(30);
            }
        }
    }
}

async fn handle_tg_admin_command(ctx: &Arc<TgCtx>, msg: &TgMessage, cmd: TgAdminCmd) {
    let reply_to = msg.chat.is_group().then_some(msg.message_id);
    match cmd {
        TgAdminCmd::Usage(hint) => {
            let _ = ctx.tg.send_text(msg.chat.id, hint, reply_to).await;
        }
        TgAdminCmd::Pending => {
            let list = ctx.access.lock().await.list_pending();
            if list.is_empty() {
                let _ = ctx
                    .tg
                    .send_text(msg.chat.id, "当前没有待审核的 Telegram 白名单申请", reply_to)
                    .await;
                return;
            }
            let lines: Vec<String> = list.iter().map(format_pending_request_line).collect();
            let text = format!(
                "待审核白名单申请（回复 /allow <ID> 通过，/deny <ID> 拒绝）：\n{}",
                lines.join("\n")
            );
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        TgAdminCmd::List => {
            let snap = ctx.access.lock().await.snapshot();
            let mut owners: Vec<i64> = ctx.cfg.telegram.owner_ids.iter().copied().collect();
            owners.sort_unstable();
            let mut static_users: Vec<i64> = ctx.cfg.telegram.allowed_users.iter().copied().collect();
            static_users.sort_unstable();
            let mut dyn_users: Vec<i64> = snap.approved_users.iter().copied().collect();
            dyn_users.sort_unstable();
            let mut static_chats: Vec<i64> = ctx.cfg.telegram.allowed_chats.iter().copied().collect();
            static_chats.sort_unstable();
            let mut dyn_chats: Vec<i64> = snap.approved_chats.iter().copied().collect();
            dyn_chats.sort_unstable();
            let mut denied: Vec<i64> = snap
                .denied_users
                .iter()
                .chain(snap.denied_chats.iter())
                .copied()
                .collect();
            denied.sort_unstable();
            let text = format!(
                "Telegram 访问白名单（默认拒绝模式={}）：\n\
                - Owner: {:?}\n\
                - 静态允许用户: {:?}\n\
                - 动态已批准用户: {:?}\n\
                - 静态允许群: {:?}\n\
                - 动态已批准群: {:?}\n\
                - 已拒绝名单: {:?}\n\
                - 待审核数量: {}",
                !ctx.cfg.telegram.allow_all,
                owners,
                static_users,
                dyn_users,
                static_chats,
                dyn_chats,
                denied,
                snap.pending.len()
            );
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        TgAdminCmd::Allow(target_id) => {
            let res = ctx.access.lock().await.approve(target_id);
            match res {
                Ok((is_group, prev)) => {
                    let kind = if is_group { "群聊" } else { "用户" };
                    let notify_chat = prev.as_ref().map(|p| p.chat_id).unwrap_or(target_id);
                    let _ = ctx
                        .tg
                        .send_text(
                            notify_chat,
                            "管理员已经通过你的白名单申请啦，现在可以直接聊天了",
                            None,
                        )
                        .await;
                    let _ = ctx
                        .tg
                        .send_text(
                            msg.chat.id,
                            &format!("已将 Telegram {kind} {target_id} 加入白名单并通知对方"),
                            reply_to,
                        )
                        .await;
                }
                Err(e) => {
                    let _ = ctx
                        .tg
                        .send_text(msg.chat.id, &format!("保存白名单失败：{e}"), reply_to)
                        .await;
                }
            }
        }
        TgAdminCmd::Deny(target_id) => {
            let res = ctx.access.lock().await.deny(target_id);
            match res {
                Ok((is_group, _)) => {
                    let kind = if is_group { "群聊" } else { "用户" };
                    let _ = ctx
                        .tg
                        .send_text(
                            msg.chat.id,
                            &format!("已拒绝 Telegram {kind} {target_id}（后续消息将静默忽略）"),
                            reply_to,
                        )
                        .await;
                }
                Err(e) => {
                    let _ = ctx
                        .tg
                        .send_text(msg.chat.id, &format!("保存拒绝名单失败：{e}"), reply_to)
                        .await;
                }
            }
        }
        TgAdminCmd::Revoke(target_id) => {
            let res = ctx.access.lock().await.revoke(target_id);
            match res {
                Ok(true) => {
                    let _ = ctx
                        .tg
                        .send_text(
                            msg.chat.id,
                            &format!("已撤销 Telegram ID {target_id} 的动态白名单/拒绝记录"),
                            reply_to,
                        )
                        .await;
                }
                Ok(false) => {
                    let _ = ctx
                        .tg
                        .send_text(
                            msg.chat.id,
                            &format!("动态名单里没有找到 {target_id}（静态配置请直接改 madoka.toml）"),
                            reply_to,
                        )
                        .await;
                }
                Err(e) => {
                    let _ = ctx
                        .tg
                        .send_text(msg.chat.id, &format!("撤销失败：{e}"), reply_to)
                        .await;
                }
            }
        }
    }
}

async fn handle_telegram_message(ctx: Arc<TgCtx>, msg: TgMessage) {
    let Some(sender) = msg.from.as_ref() else {
        return;
    };
    if sender.is_bot || sender.id == ctx.bot_id {
        return;
    }
    if ctx.cfg.is_tg_ignored_user(sender.id) {
        return;
    }

    let is_group = msg.chat.is_group();
    let raw_text = msg
        .text
        .as_deref()
        .or(msg.caption.as_deref())
        .unwrap_or("")
        .trim();
    let has_photo = msg.photo.as_ref().is_some_and(|p| !p.is_empty());
    if raw_text.is_empty() && !has_photo {
        return;
    }

    let (cleaned_text, mentioned_bot) =
        normalize_telegram_incoming_text(raw_text, ctx.bot_username.as_deref());
    let is_reply_to_bot = msg
        .reply_to_message
        .as_ref()
        .and_then(|r| r.from.as_ref())
        .is_some_and(|u| u.id == ctx.bot_id);
    let is_owner = ctx.cfg.is_tg_owner(sender.id);

    // Owner-only whitelist management commands.
    if is_owner {
        if let Some(admin_cmd) = parse_tg_admin_command(&cleaned_text) {
            handle_tg_admin_command(&ctx, &msg, admin_cmd).await;
            return;
        }
    }

    // Default-deny whitelist gate: strangers & unapproved groups NEVER reach AgentRuntime.
    let verdict = ctx
        .access
        .lock()
        .await
        .check_access(&ctx.cfg, is_group, msg.chat.id, sender.id);
    match verdict {
        AccessVerdict::Allowed => {}
        AccessVerdict::Denied => return,
        AccessVerdict::NeedsApproval => {
            let explicitly_summoned = !is_group
                || mentioned_bot
                || is_reply_to_bot
                || cleaned_text.eq_ignore_ascii_case("/start")
                || cleaned_text.eq_ignore_ascii_case("/help")
                || cleaned_text.starts_with("/a")
                || cleaned_text.starts_with("/A");
            if !explicitly_summoned {
                return;
            }
            let preview = if cleaned_text.is_empty() && has_photo {
                "[图片]"
            } else {
                &cleaned_text
            };
            let outcome = ctx.access.lock().await.record_pending(
                is_group,
                msg.chat.id,
                msg.chat.title.clone(),
                sender.id,
                sender.display_name(),
                sender.username.clone(),
                preview,
            );
            if let RecordOutcome::NewlyPending(req) = outcome {
                let reply_to = is_group.then_some(msg.message_id);
                let polite = format!(
                    "你好呀，这里目前开启了白名单审核，你的使用申请已经递给管理员啦（ID：{}），通过之后就能聊天了",
                    req.target_id
                );
                let _ = ctx.tg.send_text(msg.chat.id, &polite, reply_to).await;

                let bot_tag = ctx
                    .bot_username
                    .as_deref()
                    .map(|u| format!("@{u}"))
                    .unwrap_or_else(|| "Telegram Bot".to_string());
                let kind_label = if req.is_group { "群聊" } else { "私聊" };
                let uname = req
                    .sender_username
                    .as_deref()
                    .map(|u| format!(" (@{u})"))
                    .unwrap_or_default();
                let title_part = req
                    .chat_title
                    .as_deref()
                    .map(|t| format!("「{t}」"))
                    .unwrap_or_default();
                let alert = format!(
                    "[Telegram 白名单申请 | {bot_tag}]\n\
                    类型：{kind_label}{title_part}\n\
                    目标 ID：{}\n\
                    发起人：{}{} (uid={})\n\
                    消息：{}\n\
                    在 Telegram 回复 /allow {} 通过（或 /deny {} 拒绝），也可以直接在 QQ 里跟我说「通过 {}」",
                    req.target_id,
                    req.sender_name,
                    uname,
                    req.sender_id,
                    req.first_message,
                    req.target_id,
                    req.target_id,
                    req.target_id
                );
                for owner_id in &ctx.cfg.telegram.owner_ids {
                    let _ = ctx.tg.send_text(*owner_id, &alert, None).await;
                }
                notify_owners_on_qq(&ctx.cfg, &alert).await;
            }
            return;
        }
    }

    // Handle native Telegram `/start`, `/help`, and bare `/switch` convenience commands.
    if cleaned_text.eq_ignore_ascii_case("/start") || cleaned_text.eq_ignore_ascii_case("/help") {
        let reply_to = is_group.then_some(msg.message_id);
        let _ = ctx
            .tg
            .send_text(msg.chat.id, &help_text(&ctx.cfg, is_owner), reply_to)
            .await;
        return;
    }
    if cleaned_text.eq_ignore_ascii_case("/switch") {
        let reply_to = is_group.then_some(msg.message_id);
        let _ = ctx
            .tg
            .send_text(
                msg.chat.id,
                "用法：/switch <会话编号>（先发 /ls 查看可用编号）",
                reply_to,
            )
            .await;
        return;
    }

    let (rewritten_text, is_slash_shortcut) = rewrite_telegram_slash_shortcut(&cleaned_text);
    let is_at_bot = mentioned_bot
        || (!is_group)
        || is_slash_shortcut
        || rewritten_text.starts_with("/a")
        || rewritten_text.starts_with("/A");

    let effective_text = if rewritten_text.is_empty() && has_photo {
        "[图片]".to_string()
    } else {
        rewritten_text
    };

    let Some(cmd) = parse_incoming(is_group, is_at_bot, is_reply_to_bot, &effective_text) else {
        return;
    };

    let full_access = ctx.cfg.has_tg_full_access(sender.id);
    let chat_key = prefixed_chat_scope_key(
        "tg",
        full_access,
        is_group,
        is_group.then_some(msg.chat.id),
        sender.id,
    );
    let reply_to = is_group.then_some(msg.message_id);

    match cmd {
        Command::Help => {
            let _ = ctx
                .tg
                .send_text(msg.chat.id, &help_text(&ctx.cfg, is_owner), reply_to)
                .await;
        }
        Command::List => {
            let state = ctx.state.lock().await;
            let active = state.active_uuid(&chat_key);
            let items = state.list_for_chat(&chat_key, full_access, 10);
            drop(state);
            if items.is_empty() {
                let _ = ctx
                    .tg
                    .send_text(msg.chat.id, "当前还没有历史会话呢，直接发消息就会开启新会话", reply_to)
                    .await;
                return;
            }
            let lines: Vec<String> = items
                .into_iter()
                .map(|s| {
                    let mark = if active.as_deref() == Some(s.uuid.as_str()) {
                        "*"
                    } else {
                        " "
                    };
                    format!("{mark} #{} [{}] {}", s.short_id, s.model, s.preview)
                })
                .collect();
            let _ = ctx
                .tg
                .send_text(
                    msg.chat.id,
                    &format!("最近会话（发送 /a <编号> 切换）：\n{}", lines.join("\n")),
                    reply_to,
                )
                .await;
        }
        Command::Status => {
            let state = ctx.state.lock().await;
            let active = state.active_uuid(&chat_key);
            let model = state
                .model(&chat_key)
                .or_else(|| {
                    ctx.cfg
                        .runtime_model(ctx.cfg.model_backend)
                        .map(str::to_owned)
                })
                .unwrap_or_else(|| "default".to_string());
            drop(state);
            let running = ctx.active_cancels.lock().await.contains_key(&chat_key);
            let text = format!(
                "Telegram 渠道状态：\n- 后端：{}\n- 模型：{}\n- 活跃会话：{}\n- 运行中：{}\n- 权限：{}",
                ctx.cfg.model_backend.as_str(),
                model,
                active.as_deref().unwrap_or("无（下条消息新建）"),
                if running { "是" } else { "空闲" },
                if full_access { "Owner / FullAccess" } else { "Guest (只读)" }
            );
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        Command::Jobs => {
            let text = if full_access {
                format_tg_bg_jobs_summary(&ctx.cfg.state_dir.join("bg_jobs"))
            } else {
                "当前权限不支持查看宿主机后台任务队列".to_string()
            };
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        Command::Stop(maybe_prompt) => {
            ctx.pending_bursts
                .lock()
                .await
                .retain(|(k, _), _| k != &chat_key);
            let stopped = {
                let mut map = ctx.active_cancels.lock().await;
                if let Some(tx) = map.remove(&chat_key) {
                    let _ = tx.send(true);
                    true
                } else {
                    false
                }
            };
            if let Some(prompt) = maybe_prompt {
                run_agent_turn(ctx, &msg, sender, &chat_key, full_access, &prompt, &[], false).await;
            } else {
                let notice = if stopped {
                    "已经帮你停掉刚才那轮生成啦"
                } else {
                    "当前没有正在运行中的回复哦"
                };
                let _ = ctx.tg.send_text(msg.chat.id, notice, reply_to).await;
            }
        }
        Command::ModelInfo => {
            let (_tx, rx) = watch::channel(false);
            let res = ctx.runner.list_models(rx).await;
            let text = match res {
                Ok(list) => list,
                Err(AgentError::Cancelled) => "已取消查询模型列表".to_string(),
                Err(AgentError::Failed(e)) => format!("查询模型列表失败：{e}"),
            };
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        Command::ModelSwitch(target) => {
            let mut state = ctx.state.lock().await;
            let res = state.set_model(&chat_key, target.clone());
            drop(state);
            let text = match res {
                Ok(()) => format!("当前会话模型已切换为：{target}"),
                Err(e) => format!("切换模型失败：{e}"),
            };
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        Command::Switch(target) => {
            let mut state = ctx.state.lock().await;
            let res = state.switch_for_chat(&chat_key, full_access, &target);
            drop(state);
            let text = match res {
                Ok(Some(entry)) => format!("已切换到会话 #{}：{}", entry.short_id, entry.preview),
                Ok(None) => format!("没找到会话 {target:?}，可以用 /a ls 看一下列表"),
                Err(e) => format!("切换会话失败：{e}"),
            };
            let _ = ctx.tg.send_text(msg.chat.id, &text, reply_to).await;
        }
        Command::New(maybe_prompt) => {
            ctx.pending_bursts
                .lock()
                .await
                .retain(|(k, _), _| k != &chat_key);
            let mut state = ctx.state.lock().await;
            let _ = state.clear_active(&chat_key);
            drop(state);
            if let Some(prompt) = maybe_prompt {
                run_agent_turn(ctx, &msg, sender, &chat_key, full_access, &prompt, &[], true).await;
            } else {
                let _ = ctx
                    .tg
                    .send_text(msg.chat.id, "已经开好新会话啦，直接发消息就行", reply_to)
                    .await;
            }
        }
        Command::Ask(prompt) => {
            let debounce_ms = ctx.cfg.telegram.debounce_ms;
            if debounce_ms == 0 {
                run_agent_turn(ctx, &msg, sender, &chat_key, full_access, &prompt, &[], false).await;
                return;
            }
            let extra_photo = msg
                .photo
                .as_deref()
                .and_then(|ps| ps.iter().max_by_key(|p| p.file_size.unwrap_or(0)))
                .map(|p| p.file_id.clone());
            let burst_key = (chat_key.clone(), sender.id);
            let my_seq = {
                let mut pending = ctx.pending_bursts.lock().await;
                if let Some(entry) = pending.get_mut(&burst_key) {
                    entry.seq = entry.seq.saturating_add(1);
                    if !prompt.trim().is_empty() {
                        entry.prompts.push(prompt);
                    }
                    if let Some(fid) = extra_photo {
                        entry.extra_photo_ids.push(fid);
                    }
                    entry.seq
                } else {
                    pending.insert(
                        burst_key.clone(),
                        PendingTgBurst {
                            seq: 1,
                            first_msg: msg.clone(),
                            sender: sender.clone(),
                            full_access,
                            prompts: vec![prompt],
                            extra_photo_ids: Vec::new(),
                        },
                    );
                    1
                }
            };
            tokio::time::sleep(Duration::from_millis(debounce_ms)).await;
            let ready = {
                let mut pending = ctx.pending_bursts.lock().await;
                if pending.get(&burst_key).is_some_and(|e| e.seq == my_seq) {
                    pending.remove(&burst_key)
                } else {
                    None
                }
            };
            if let Some(burst) = ready {
                let merged_prompt = burst.prompts.join("\n");
                run_agent_turn(
                    ctx,
                    &burst.first_msg,
                    &burst.sender,
                    &chat_key,
                    burst.full_access,
                    &merged_prompt,
                    &burst.extra_photo_ids,
                    false,
                )
                .await;
            }
        }
        Command::ForkSide(prompt)
        | Command::ForkTakeover(prompt)
        | Command::QueueAsk(prompt) => {
            run_agent_turn(ctx, &msg, sender, &chat_key, full_access, &prompt, &[], false).await;
        }
    }
}

async fn run_agent_turn(
    ctx: Arc<TgCtx>,
    msg: &TgMessage,
    sender: &TgUser,
    chat_key: &str,
    full_access: bool,
    user_prompt: &str,
    extra_photo_ids: &[String],
    force_new: bool,
) {
    let is_group = msg.chat.is_group();
    let reply_to = is_group.then_some(msg.message_id);

    // Cancel any previous in-flight turn in the same chat so rapid messages stay tidy.
    let (cancel_tx, cancel_rx) = watch::channel(false);
    {
        let mut map = ctx.active_cancels.lock().await;
        if let Some(prev) = map.insert(chat_key.to_string(), cancel_tx) {
            let _ = prev.send(true);
        }
    }

    // Download photo attachment(s) if present into an ephemeral RAII directory.
    let mut media_guard: Option<TgMediaDir> = None;
    let mut media_note = String::new();
    let mut photo_ids: Vec<String> = Vec::new();
    if let Some(photos) = msg.photo.as_deref() {
        if let Some(best) = photos.iter().max_by_key(|p| p.file_size.unwrap_or(0)) {
            photo_ids.push(best.file_id.clone());
        }
    }
    for fid in extra_photo_ids {
        if !photo_ids.contains(fid) {
            photo_ids.push(fid.clone());
        }
    }
    if !photo_ids.is_empty() {
        if let Some(dir) = TgMediaDir::new() {
            let mut saved_paths = Vec::new();
            for fid in photo_ids.iter().take(4) {
                if let Some(saved) = ctx.tg.download_photo(fid, dir.path()).await {
                    saved_paths.push(saved);
                }
            }
            if !saved_paths.is_empty() {
                for p in &saved_paths {
                    media_note.push_str(&format!("[已附带用户发送的图片：{}]\n", p.display()));
                }
                media_guard = Some(dir);
            }
        }
    }

    let mut prompt_buf = String::new();
    if is_group {
        let group_title = msg
            .chat
            .title
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("Telegram 群聊");
        prompt_buf.push_str(&format!(
            "[Telegram 群聊「{group_title}」({chat_id}) | 发言人: {} ({uid})]\n",
            sender.display_name(),
            chat_id = msg.chat.id,
            uid = sender.id
        ));
    } else {
        prompt_buf.push_str(&format!(
            "[Telegram 私聊 | 发言人: {} ({})]\n",
            sender.display_name(),
            sender.id
        ));
    }
    if let Some(quoted) = msg.reply_to_message.as_deref() {
        let q_sender = quoted
            .from
            .as_ref()
            .map(TgUser::display_name)
            .unwrap_or_else(|| "未知用户".to_string());
        let q_text = quoted
            .text
            .as_deref()
            .or(quoted.caption.as_deref())
            .unwrap_or("[非文本消息]");
        prompt_buf.push_str(&format!("[引用消息 | {q_sender}]: {q_text}\n"));
    }
    let progress_guard = if full_access {
        TgProgressFile::new().ok()
    } else {
        None
    };
    let progress_path_for_hb = progress_guard.as_ref().map(|g| g.path().to_path_buf());

    if is_group && full_access {
        prompt_buf.push_str(
            "[本轮为管理员在群共享会话中唤起：已放开本轮完整工具权限；注意本会话上下文由全群共享，请勿在群内输出私密凭据或隐私内容]\n",
        );
    }
    if !media_note.is_empty() {
        prompt_buf.push_str(&media_note);
    }
    if full_access && progress_guard.is_some() {
        let progress_disp = ctx.cfg.progress_bin();
        prompt_buf.push_str(&format!(
            "[阶段进度汇报：若本轮任务步骤较多或耗时较长，做到某个清晰节点时可运行 {} \"<自然口语纯文本，禁止Markdown，末尾务必说明你仍在继续处理>\" 主动同步进展；发送后会自动重置 5 分钟报时。简单快速问题不需要调用]\n",
            progress_disp.display()
        ));
    }
    prompt_buf.push_str(user_prompt);

    let (active_uuid, model, last_soul_hash, turns_since_soul, last_compaction_step) = {
        let state = ctx.state.lock().await;
        let uuid = if force_new {
            None
        } else {
            state.active_uuid(chat_key)
        };
        let model = state.model(chat_key).or_else(|| {
            ctx.cfg
                .runtime_model(ctx.cfg.model_backend)
                .map(str::to_owned)
        });
        let (sh, turns, cp) = state.soul_state(chat_key, uuid.as_deref());
        (uuid, model, sh, turns, cp)
    };

    // Keep Telegram "typing..." alive, flush agent progress updates, and emit periodic
    // heartbeat updates (default every 5 minutes) on long-running tasks.
    let tg_hb = ctx.tg.clone();
    let hb_chat_id = msg.chat.id;
    let hb_reply_to = reply_to;
    let heartbeat_secs = ctx.cfg.heartbeat_secs;
    let mut hb_cancel = cancel_rx.clone();
    let started_at = Instant::now();
    let hb_task = tokio::spawn(async move {
        tg_hb.send_chat_action(hb_chat_id, "typing").await;
        let mut poll = tokio::time::interval(Duration::from_millis(300));
        poll.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut next_typing = tokio::time::Instant::now() + Duration::from_secs(4);
        let mut next_hb = (heartbeat_secs > 0)
            .then(|| tokio::time::Instant::now() + Duration::from_secs(heartbeat_secs));
        let mut read_offset: usize = 0;
        let mut tick_count: u64 = 0;

        loop {
            tokio::select! {
                biased;
                _ = hb_cancel.changed() => {
                    if *hb_cancel.borrow() {
                        break;
                    }
                }
                _ = poll.tick() => {
                    if *hb_cancel.borrow() {
                        break;
                    }
                    let now = tokio::time::Instant::now();
                    if now >= next_typing {
                        tg_hb.send_chat_action(hb_chat_id, "typing").await;
                        next_typing = now + Duration::from_secs(4);
                    }
                    if let Some(ref ppath) = progress_path_for_hb {
                        let updates = read_tg_progress_messages(ppath, &mut read_offset);
                        for update_msg in updates {
                            if *hb_cancel.borrow() {
                                break;
                            }
                            let _ = tg_hb.send_text(hb_chat_id, &update_msg, hb_reply_to).await;
                            if heartbeat_secs > 0 {
                                next_hb = Some(
                                    tokio::time::Instant::now() + Duration::from_secs(heartbeat_secs),
                                );
                            }
                        }
                    }
                    if let Some(deadline) = next_hb {
                        if tokio::time::Instant::now() >= deadline && !*hb_cancel.borrow() {
                            tick_count += 1;
                            let mins = (started_at.elapsed().as_secs() + 30) / 60;
                            let hb_msg = match tick_count {
                                1 => format!("我还在看刚才那件事呢，已经过去大概 {mins} 分钟了，再稍微等我一下呀"),
                                2 => format!("还没弄完，这边已经花掉快 {mins} 分钟了……不过还在好好推进中，别担心"),
                                3 => format!("稍微有点久呢，已经 {mins} 分钟了，我还在接着处理，一有结果就喊你"),
                                _ => format!("已经过去 {mins} 分钟了，我还在盯着这边呢，没丢下不管哦"),
                            };
                            let _ = tg_hb.send_text(hb_chat_id, &hb_msg, hb_reply_to).await;
                            next_hb = Some(
                                tokio::time::Instant::now() + Duration::from_secs(heartbeat_secs),
                            );
                        }
                    }
                }
            }
        }
    });

    let guest_scope = (!full_access).then(|| {
        if is_group {
            GuestScope::Group(msg.chat.id)
        } else {
            GuestScope::Private(sender.id)
        }
    });

    let stream_enabled = ctx.cfg.telegram.streaming;
    let (stream_tx, stream_handle) = if stream_enabled {
        let (tx, rx) = mpsc::unbounded_channel();
        let handle = tokio::spawn(run_telegram_stream_consumer(
            ctx.tg.clone(),
            msg.chat.id,
            reply_to,
            ctx.cfg.telegram.stream_edit_interval_ms,
            rx,
            cancel_rx.clone(),
        ));
        (Some(tx), Some(handle))
    } else {
        (None, None)
    };

    let ask_res = ctx
        .runner
        .ask(
            AgentRequest {
                is_owner: full_access,
                shared_group: is_group,
                prompt: &prompt_buf,
                conversation_id: active_uuid.as_deref(),
                model: model.as_deref(),
                last_soul_hash: last_soul_hash.as_deref(),
                turns_since_soul,
                last_compaction_step,
                media_dir: media_guard.as_ref().map(TgMediaDir::path),
                guest_scope,
                repo_ids: &[],
                progress_file: progress_guard.as_ref().map(TgProgressFile::path),
                stream_tx,
            },
            cancel_rx.clone(),
        )
        .await;

    hb_task.abort();
    drop(progress_guard);
    drop(media_guard);
    {
        let mut map = ctx.active_cancels.lock().await;
        map.remove(chat_key);
    }

    let streamed_messages = match stream_handle {
        Some(h) => h.await.unwrap_or_default(),
        None => Vec::new(),
    };

    match ask_res {
        Ok(reply) => {
            if *cancel_rx.borrow() {
                for (mid, _) in streamed_messages {
                    ctx.tg.delete_message(msg.chat.id, mid).await;
                }
                return;
            }
            let model_label = model.as_deref().unwrap_or(ctx.cfg.model_backend.as_str());
            if !reply.conversation_id.is_empty() {
                let mut state = ctx.state.lock().await;
                let _ = state.record_turn(
                    chat_key,
                    full_access,
                    &reply.conversation_id,
                    model_label,
                    user_prompt,
                    reply.injected_soul_hash.as_deref(),
                    reply.injected_compaction_step,
                );
            }

            if is_noreply_response(&reply.response) {
                for (mid, _) in streamed_messages {
                    ctx.tg.delete_message(msg.chat.id, mid).await;
                }
                return;
            }

            let bubbles = split_bubbles_capped(&reply.response, TG_MAX_REPLY_BUBBLES);
            finalize_telegram_bubbles(&ctx, msg.chat.id, &bubbles, reply_to, streamed_messages)
                .await;
        }
        Err(AgentError::Cancelled) => {
            for (mid, _) in streamed_messages {
                ctx.tg.delete_message(msg.chat.id, mid).await;
            }
        }
        Err(AgentError::Failed(err)) => {
            for (mid, _) in streamed_messages {
                ctx.tg.delete_message(msg.chat.id, mid).await;
            }
            eprintln!("[telegram] runtime error in {chat_key}: {err}");
            let _ = ctx
                .tg
                .send_text(msg.chat.id, &format!("刚才出了一点小状况：{err}"), reply_to)
                .await;
        }
    }
}

/// Strip completed `[sticker:...]` tokens and hide any trailing incomplete `[` tag
/// (such as `[[sp` or `[sticker:hi`) so live Telegram edits never flash raw markup.
fn sanitize_streaming_bubble_preview(raw: &str, is_tail_segment: bool) -> Option<String> {
    let trimmed_all = raw.trim();
    if trimmed_all.is_empty() {
        return None;
    }
    // Suppress while the whole text still looks like a prefix of `[[noreply]]`.
    let lower_all = trimmed_all.to_ascii_lowercase();
    if "[[noreply]]".starts_with(&lower_all) {
        return None;
    }

    let mut working = raw;
    if is_tail_segment {
        while let Some(last_open) = working.rfind('[') {
            if !working[last_open..].contains(']') {
                working = &working[..last_open];
            } else {
                break;
            }
        }
    }

    let parts = parse_sticker_parts(working);
    let mut acc = String::new();
    for p in parts {
        if let TextOrSticker::Text(t) = p {
            acc.push_str(t);
        }
    }
    let cleaned = acc.trim();
    if cleaned.is_empty() {
        return None;
    }
    if cleaned.chars().count() <= TG_MAX_MESSAGE_CHARS {
        Some(cleaned.to_string())
    } else {
        Some(cleaned.chars().take(TG_MAX_MESSAGE_CHARS).collect())
    }
}

/// Split a live streaming buffer on `[[split]]` markers (case-insensitive) and sanitize
/// each visible bubble preview for Telegram `sendMessage` / `editMessageText`.
fn split_streaming_bubbles(raw: &str, max_bubbles: usize) -> Vec<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Vec::new();
    }
    if "[[noreply]]".starts_with(&trimmed.to_ascii_lowercase()) {
        return Vec::new();
    }

    let marker = "[[split]]";
    let lower = raw.to_ascii_lowercase();
    let mut segments: Vec<&str> = Vec::new();
    let mut start = 0usize;
    while let Some(rel) = lower[start..].find(marker) {
        let abs = start + rel;
        segments.push(&raw[start..abs]);
        start = abs + marker.len();
    }
    segments.push(&raw[start..]);

    let cap = max_bubbles.max(1);
    let seg_count = segments.len();
    let mut out = Vec::new();
    for (idx, seg) in segments.into_iter().enumerate() {
        let is_tail = idx + 1 == seg_count;
        if let Some(preview) = sanitize_streaming_bubble_preview(seg, is_tail) {
            if out.len() < cap {
                out.push(preview);
            } else if let Some(last) = out.last_mut() {
                if !last.is_empty() {
                    last.push_str("\n\n");
                }
                last.push_str(&preview);
                if last.chars().count() > TG_MAX_MESSAGE_CHARS {
                    *last = last.chars().take(TG_MAX_MESSAGE_CHARS).collect();
                }
            }
        }
    }
    out
}

async fn flush_telegram_stream_draft(
    tg: &TgClient,
    chat_id: i64,
    reply_to: Option<i64>,
    pending_raw: &str,
    sent_messages: &mut Vec<(i64, String)>,
) {
    let desired = split_streaming_bubbles(pending_raw, TG_MAX_REPLY_BUBBLES);
    if desired.is_empty() {
        return;
    }
    // Wait until the very first bubble has at least a few characters so we avoid tiny 1-char flashes.
    if sent_messages.is_empty()
        && desired.len() == 1
        && desired[0].chars().count() < 6
    {
        return;
    }
    for (idx, target_text) in desired.iter().enumerate() {
        if idx < sent_messages.len() {
            if sent_messages[idx].1 != *target_text {
                let mid = sent_messages[idx].0;
                if tg.edit_message_text(chat_id, mid, target_text).await.is_ok() {
                    sent_messages[idx].1 = target_text.clone();
                }
            }
        } else {
            let quote = if idx == 0 { reply_to } else { None };
            match tg.send_text_returning_id(chat_id, target_text, quote).await {
                Ok(mid) => {
                    eprintln!("[telegram] [reply] chat={chat_id} stream_msg={mid}");
                    sent_messages.push((mid, target_text.clone()));
                }
                Err(e) => {
                    eprintln!("[telegram] stream sendMessage failed: {e}");
                    break;
                }
            }
        }
    }
}

async fn run_telegram_stream_consumer(
    tg: TgClient,
    chat_id: i64,
    reply_to: Option<i64>,
    edit_interval_ms: u64,
    mut stream_rx: mpsc::UnboundedReceiver<StreamChunk>,
    mut cancel_rx: watch::Receiver<bool>,
) -> Vec<(i64, String)> {
    let mut sent_messages: Vec<(i64, String)> = Vec::new();
    let mut pending_raw = String::new();
    let mut dirty = false;
    let interval = Duration::from_millis(edit_interval_ms.clamp(250, 5000));
    let mut ticker = tokio::time::interval(interval);
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut channel_open = true;

    while channel_open {
        tokio::select! {
            biased;
            _ = cancel_rx.changed() => {
                if *cancel_rx.borrow() {
                    break;
                }
            }
            maybe_ev = stream_rx.recv() => {
                match maybe_ev {
                    Some(StreamChunk::Delta(delta)) => {
                        pending_raw.push_str(&delta);
                        dirty = true;
                        // Emit the very first bubble quickly once we have a handful of chars.
                        if sent_messages.is_empty() && pending_raw.chars().count() >= 12 {
                            flush_telegram_stream_draft(
                                &tg,
                                chat_id,
                                reply_to,
                                &pending_raw,
                                &mut sent_messages,
                            ).await;
                            dirty = false;
                        }
                    }
                    Some(StreamChunk::Reset) => {
                        pending_raw.clear();
                        dirty = false;
                    }
                    None => {
                        channel_open = false;
                    }
                }
            }
            _ = ticker.tick() => {
                if dirty && !*cancel_rx.borrow() {
                    flush_telegram_stream_draft(
                        &tg,
                        chat_id,
                        reply_to,
                        &pending_raw,
                        &mut sent_messages,
                    ).await;
                    dirty = false;
                }
            }
        }
    }

    sent_messages
}

async fn finalize_telegram_bubbles(
    ctx: &TgCtx,
    chat_id: i64,
    bubbles: &[String],
    reply_to: Option<i64>,
    sent_messages: Vec<(i64, String)>,
) {
    let mut used_drafts = 0usize;

    for (idx, bubble) in bubbles.iter().enumerate() {
        let quote_id = if idx == 0 { reply_to } else { None };
        let parts = parse_sticker_parts(bubble);
        let mut text_acc = String::new();
        let mut sticker_ids = Vec::new();
        for part in parts {
            match part {
                TextOrSticker::Text(t) => text_acc.push_str(t),
                TextOrSticker::Sticker(id) => sticker_ids.push(id),
            }
        }
        let trimmed_text = text_acc.trim();

        if !trimmed_text.is_empty() {
            if used_drafts < sent_messages.len() {
                let (mid, ref last_sent) = sent_messages[used_drafts];
                used_drafts += 1;
                let chunks = split_utf8_chunks(trimmed_text, TG_MAX_MESSAGE_CHARS);
                if let Some(first_chunk) = chunks.first() {
                    if last_sent != first_chunk {
                        if let Err(e) = ctx.tg.edit_message_text(chat_id, mid, first_chunk).await {
                            eprintln!("[telegram] finalize editMessageText failed: {e}");
                        }
                    }
                }
                for extra_chunk in chunks.iter().skip(1) {
                    if let Err(e) = ctx.tg.send_text(chat_id, extra_chunk, None).await {
                        eprintln!("[telegram] finalize send_text overflow failed: {e}");
                    } else {
                        eprintln!("[telegram] [reply] chat={chat_id}");
                    }
                }
            } else {
                if idx > 0 {
                    tokio::time::sleep(Duration::from_millis(350)).await;
                }
                if let Err(e) = ctx.tg.send_text(chat_id, trimmed_text, quote_id).await {
                    eprintln!("[telegram] send_text failed: {e}");
                } else {
                    eprintln!("[telegram] [reply] chat={chat_id}");
                }
            }
        }

        for sid in sticker_ids {
            let candidate = ctx.cfg.stickers_dir.join(format!("{sid}.png"));
            if candidate.is_file() {
                match ctx.tg.send_photo_file(chat_id, &candidate, quote_id).await {
                    Ok(()) => eprintln!("[telegram] [reply] chat={chat_id} sticker={sid}"),
                    Err(e) => eprintln!("[telegram] send_photo_file failed for {sid}: {e}"),
                }
            }
        }
    }

    // Delete any leftover draft messages that are no longer needed (e.g., after a Reset).
    for (mid, _) in sent_messages.into_iter().skip(used_drafts) {
        ctx.tg.delete_message(chat_id, mid).await;
    }
}

async fn send_telegram_bubble(ctx: &TgCtx, chat_id: i64, bubble: &str, reply_to: Option<i64>) {
    let parts = parse_sticker_parts(bubble);
    let mut text_acc = String::new();
    let mut sticker_ids = Vec::new();
    for part in parts {
        match part {
            TextOrSticker::Text(t) => text_acc.push_str(t),
            TextOrSticker::Sticker(id) => sticker_ids.push(id),
        }
    }
    let trimmed_text = text_acc.trim();
    if !trimmed_text.is_empty() {
        match ctx.tg.send_text(chat_id, trimmed_text, reply_to).await {
            Ok(()) => eprintln!("[telegram] [reply] chat={chat_id}"),
            Err(e) => eprintln!("[telegram] send_text failed: {e}"),
        }
    }
    for sid in sticker_ids {
        let candidate = ctx.cfg.stickers_dir.join(format!("{sid}.png"));
        if candidate.is_file() {
            match ctx.tg.send_photo_file(chat_id, &candidate, reply_to).await {
                Ok(()) => eprintln!("[telegram] [reply] chat={chat_id} sticker={sid}"),
                Err(e) => eprintln!("[telegram] send_photo_file failed for {sid}: {e}"),
            }
        }
    }
}

#[derive(Debug, Deserialize)]
struct TgBgTaskSummary {
    #[serde(default)]
    name: String,
    #[serde(default)]
    status: String,
}

#[derive(Debug, Deserialize)]
struct TgBgJobSummary {
    #[serde(default)]
    id: String,
    #[serde(default)]
    title: String,
    #[serde(default)]
    status: String,
    #[serde(default)]
    created_at: String,
    #[serde(default)]
    tasks: Vec<TgBgTaskSummary>,
}

fn format_tg_bg_jobs_summary(dir: &Path) -> String {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return "目前还没有独立后台任务组记录".to_string();
    };
    let mut jobs = Vec::new();
    for entry in entries.filter_map(Result::ok) {
        let p = entry.path().join("job.json");
        if let Ok(raw) = std::fs::read_to_string(&p) {
            if let Ok(job) = serde_json::from_str::<TgBgJobSummary>(&raw) {
                jobs.push(job);
            }
        }
    }
    if jobs.is_empty() {
        return "目前还没有独立后台任务组记录".to_string();
    }
    jobs.sort_by(|a, b| b.created_at.cmp(&a.created_at).then_with(|| b.id.cmp(&a.id)));
    let running: Vec<&TgBgJobSummary> = jobs
        .iter()
        .filter(|j| j.status == "running" || j.status == "queued")
        .collect();
    let finished: Vec<&TgBgJobSummary> = jobs
        .iter()
        .filter(|j| j.status != "running" && j.status != "queued")
        .take(3)
        .collect();
    let mut lines = Vec::new();
    if !running.is_empty() {
        lines.push(format!("正在运行的后台任务组（{}）：", running.len()));
        for j in running {
            let total = j.tasks.len();
            let done = j
                .tasks
                .iter()
                .filter(|t| matches!(t.status.as_str(), "done" | "failed" | "cancelled"))
                .count();
            let active = j.tasks.iter().filter(|t| t.status == "running").count();
            lines.push(format!(
                "{} | {} | 完成 {}/{}（进行中 {}）",
                j.id, j.title, done, total, active
            ));
            for t in &j.tasks {
                lines.push(format!("  - {} [{}]", t.name, t.status));
            }
        }
    } else {
        lines.push("当前没有正在运行的独立后台任务组".to_string());
    }
    if !finished.is_empty() {
        lines.push("最近结束的任务组：".to_string());
        for j in finished {
            let total = j.tasks.len();
            let ok = j.tasks.iter().filter(|t| t.status == "done").count();
            lines.push(format!(
                "{} | {} | 状态 {}（成功 {}/{}）",
                j.id, j.title, j.status, ok, total
            ));
        }
    }
    lines.join("\n")
}

#[derive(Debug, Deserialize)]
struct TgWakeupEvent {
    id: String,
    chat_key: String,
    chat_id: i64,
    #[serde(default)]
    source: String,
    #[serde(default)]
    title: String,
    prompt: String,
}

async fn handle_tg_wakeup_event(
    ctx: Arc<TgCtx>,
    ev: TgWakeupEvent,
    proc_path: PathBuf,
    wakeups_dir: PathBuf,
) {
    let (cancel_tx, cancel_rx) = watch::channel(false);
    {
        let mut map = ctx.active_cancels.lock().await;
        if let Some(prev) = map.insert(ev.chat_key.clone(), cancel_tx) {
            let _ = prev.send(true);
        }
    }

    let (active_uuid, model, last_soul_hash, turns_since_soul, last_compaction_step) = {
        let state = ctx.state.lock().await;
        let uuid = state.active_uuid(&ev.chat_key);
        let model = state.model(&ev.chat_key).or_else(|| {
            ctx.cfg
                .runtime_model(ctx.cfg.model_backend)
                .map(str::to_owned)
        });
        let (sh, turns, cp) = state.soul_state(&ev.chat_key, uuid.as_deref());
        (uuid, model, sh, turns, cp)
    };

    let ask_res = ctx
        .runner
        .ask(
            AgentRequest {
                is_owner: true,
                shared_group: ev.chat_id < 0 || is_shared_group_key(&ev.chat_key),
                prompt: &ev.prompt,
                conversation_id: active_uuid.as_deref(),
                model: model.as_deref(),
                last_soul_hash: last_soul_hash.as_deref(),
                turns_since_soul,
                last_compaction_step,
                media_dir: None,
                guest_scope: None,
                repo_ids: &[],
                progress_file: None,
                stream_tx: None,
            },
            cancel_rx.clone(),
        )
        .await;

    {
        let mut map = ctx.active_cancels.lock().await;
        map.remove(&ev.chat_key);
    }

    let done_dir = wakeups_dir.join("done");
    let _ = std::fs::create_dir_all(&done_dir);

    match ask_res {
        Ok(reply) => {
            let model_label = model.as_deref().unwrap_or(ctx.cfg.model_backend.as_str());
            if !reply.conversation_id.is_empty() {
                let mut state = ctx.state.lock().await;
                let preview = if ev.title.trim().is_empty() {
                    ev.source.as_str()
                } else {
                    ev.title.as_str()
                };
                let _ = state.record_turn(
                    &ev.chat_key,
                    true,
                    &reply.conversation_id,
                    model_label,
                    preview,
                    reply.injected_soul_hash.as_deref(),
                    reply.injected_compaction_step,
                );
            }
            if !is_noreply_response(&reply.response) {
                let bubbles = split_bubbles_capped(&reply.response, TG_MAX_REPLY_BUBBLES);
                for (idx, bubble) in bubbles.iter().enumerate() {
                    send_telegram_bubble(&ctx, ev.chat_id, bubble, None).await;
                    if idx + 1 < bubbles.len() {
                        tokio::time::sleep(Duration::from_millis(350)).await;
                    }
                }
            }
            let archived = done_dir.join(format!("{}.done.json", ev.id));
            let _ = std::fs::rename(&proc_path, archived);
        }
        Err(AgentError::Cancelled) => {
            let archived = done_dir.join(format!("{}.cancelled.json", ev.id));
            let _ = std::fs::rename(&proc_path, archived);
        }
        Err(AgentError::Failed(err)) => {
            eprintln!("[telegram] wakeup {} failed: {err}", ev.id);
            let fallback = format!(
                "后台唤醒「{}」执行时出了点小状况：{err}",
                if ev.title.is_empty() { &ev.id } else { &ev.title }
            );
            let _ = ctx.tg.send_text(ev.chat_id, &fallback, None).await;
            let failed = done_dir.join(format!("{}.failed.json", ev.id));
            let _ = std::fs::rename(&proc_path, failed);
        }
    }
}

async fn tg_wakeup_inbox_loop(ctx: Arc<TgCtx>) {
    let wakeups_dir = ctx.cfg.wakeups_dir().join("telegram");
    let _ = std::fs::create_dir_all(&wakeups_dir);
    let mut ticker = tokio::time::interval(Duration::from_secs(3));
    loop {
        ticker.tick().await;
        let Ok(entries) = std::fs::read_dir(&wakeups_dir) else {
            continue;
        };
        let mut files: Vec<PathBuf> = entries
            .filter_map(Result::ok)
            .map(|e| e.path())
            .filter(|p| {
                p.is_file()
                    && p.extension()
                        .and_then(|e| e.to_str())
                        .is_some_and(|e| e.eq_ignore_ascii_case("json"))
            })
            .collect();
        files.sort();
        for path in files {
            let proc_path = path.with_extension("processing");
            if std::fs::rename(&path, &proc_path).is_err() {
                continue;
            }
            let raw = match std::fs::read_to_string(&proc_path) {
                Ok(s) => s,
                Err(e) => {
                    eprintln!("[telegram] wakeup read failed {}: {e}", proc_path.display());
                    continue;
                }
            };
            match serde_json::from_str::<TgWakeupEvent>(&raw) {
                Ok(ev) => {
                    eprintln!(
                        "[telegram] dispatching wakeup {} ({}) to chat {}",
                        ev.id, ev.source, ev.chat_id
                    );
                    tokio::spawn(handle_tg_wakeup_event(
                        Arc::clone(&ctx),
                        ev,
                        proc_path,
                        wakeups_dir.clone(),
                    ));
                }
                Err(e) => {
                    eprintln!("[telegram] invalid wakeup JSON {}: {e}", proc_path.display());
                    let bad_dir = wakeups_dir.join("done");
                    let _ = std::fs::create_dir_all(&bad_dir);
                    if let Some(name) = proc_path.file_name() {
                        let _ = std::fs::rename(&proc_path, bad_dir.join(name));
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_telegram_bot_token_format() {
        assert!(validate_telegram_token("123456789:AAH_abcdefghijklmnopqrstuvwxyz123").is_ok());
        assert!(validate_telegram_token("").is_err());
        assert!(validate_telegram_token("not-a-token").is_err());
        assert!(validate_telegram_token("abc:AAH_abcdefghijklmnopqrstuvwxyz").is_err());
        assert!(validate_telegram_token("123456:short").is_err());
    }

    #[test]
    fn normalizes_bot_mentions_and_slash_commands() {
        let (t1, m1) = normalize_telegram_incoming_text("@MadokaBot 你好呀", Some("madokabot"));
        assert_eq!(t1, "你好呀");
        assert!(m1);

        let (t2, m2) = normalize_telegram_incoming_text("/a@MadokaBot ls", Some("MadokaBot"));
        assert_eq!(t2, "/a ls");
        assert!(m2);

        let (t3, m3) = normalize_telegram_incoming_text("普通群消息", Some("MadokaBot"));
        assert_eq!(t3, "普通群消息");
        assert!(!m3);
    }

    #[test]
    fn parses_tg_owner_whitelist_commands() {
        assert_eq!(parse_tg_admin_command("/pending"), Some(TgAdminCmd::Pending));
        assert_eq!(parse_tg_admin_command("/whitelist"), Some(TgAdminCmd::List));
        assert_eq!(parse_tg_admin_command("/allow 123456"), Some(TgAdminCmd::Allow(123456)));
        assert_eq!(parse_tg_admin_command("/deny -100987654"), Some(TgAdminCmd::Deny(-100987654)));
        assert_eq!(parse_tg_admin_command("/revoke 123456"), Some(TgAdminCmd::Revoke(123456)));
        assert_eq!(parse_tg_admin_command("/tg allow 42"), Some(TgAdminCmd::Allow(42)));
        assert_eq!(parse_tg_admin_command("/tg pending"), Some(TgAdminCmd::Pending));
        assert!(matches!(parse_tg_admin_command("/allow"), Some(TgAdminCmd::Usage(_))));
        assert_eq!(parse_tg_admin_command("hello"), None);
    }

    #[test]
    fn rewrites_telegram_top_level_slash_shortcuts() {
        assert_eq!(rewrite_telegram_slash_shortcut("/ls"), ("/a ls".into(), true));
        assert_eq!(rewrite_telegram_slash_shortcut("/status"), ("/a status".into(), true));
        assert_eq!(rewrite_telegram_slash_shortcut("/jobs"), ("/a jobs".into(), true));
        assert_eq!(rewrite_telegram_slash_shortcut("/new"), ("/a new".into(), true));
        assert_eq!(
            rewrite_telegram_slash_shortcut("/new 你好世界"),
            ("/a new 你好世界".into(), true)
        );
        assert_eq!(
            rewrite_telegram_slash_shortcut("/switch 3"),
            ("/a 3".into(), true)
        );
        assert_eq!(
            rewrite_telegram_slash_shortcut("/model switch flash"),
            ("/a model switch flash".into(), true)
        );
        assert_eq!(rewrite_telegram_slash_shortcut("/stop"), ("/a stop".into(), true));
        assert_eq!(
            rewrite_telegram_slash_shortcut("/unknown arg"),
            ("/unknown arg".into(), false)
        );
        assert_eq!(
            rewrite_telegram_slash_shortcut("普通消息"),
            ("普通消息".into(), false)
        );
    }

    #[test]
    fn bot_command_menus_conform_to_telegram_spec() {
        let default_cmds = default_bot_commands();
        let owner_cmds = owner_bot_commands();
        assert!(owner_cmds.len() > default_cmds.len());
        for (cmd, desc) in owner_cmds {
            assert!(!cmd.is_empty() && cmd.len() <= 32);
            assert!(cmd
                .chars()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_'));
            assert!(!desc.is_empty() && desc.chars().count() <= 10);
        }
    }

    #[test]
    fn reads_incremental_tg_progress_jsonl() {
        let guard = TgProgressFile::new().expect("create progress file");
        let mut offset = 0usize;
        assert!(read_tg_progress_messages(guard.path(), &mut offset).is_empty());

        std::fs::write(
            guard.path(),
            "{\"text\":\"先查完日志啦，继续修代码\"}\n{\"text\":\"incomplete",
        )
        .expect("write partial progress");
        let first = read_tg_progress_messages(guard.path(), &mut offset);
        assert_eq!(first, vec!["先查完日志啦，继续修代码"]);

        use std::io::Write;
        let mut f = std::fs::OpenOptions::new()
            .append(true)
            .open(guard.path())
            .expect("reopen progress file");
        writeln!(f, " line\"}}").expect("append remainder");
        let second = read_tg_progress_messages(guard.path(), &mut offset);
        assert_eq!(second, vec!["incomplete line"]);
    }

    #[test]
    fn sanitizes_and_splits_streaming_previews_cleanly() {
        assert_eq!(sanitize_streaming_bubble_preview("[[nor", true), None);
        assert_eq!(sanitize_streaming_bubble_preview("[[noreply]]", true), None);
        assert_eq!(
            sanitize_streaming_bubble_preview("你好呀 [[sp", true),
            Some("你好呀".into())
        );
        assert_eq!(
            sanitize_streaming_bubble_preview("好开心 [sticker:hi]", true),
            Some("好开心".into())
        );
        assert_eq!(
            split_streaming_bubbles("第一条气泡 [[split]] 第二条还在打字 [stick", 6),
            vec!["第一条气泡".to_string(), "第二条还在打字".to_string()]
        );
        assert!(split_streaming_bubbles("[[noreply]]", 6).is_empty());
    }
}
