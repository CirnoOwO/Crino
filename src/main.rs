mod channel;
mod core;
mod runtime;

use crate::channel::qq::QqOneBotChannel;
use crate::channel::telegram::TelegramChannel;
use crate::channel::ChannelAdapter;
use crate::core::config::AppConfig;
use crate::runtime::RuntimeBackend;

fn validate_runtime(cfg: &AppConfig) -> Result<(), String> {
    match cfg.model_backend {
        RuntimeBackend::AgyAcp => Ok(()),
        RuntimeBackend::CodexAppServer => {
            if cfg.codex.bin.trim().is_empty() {
                return Err(
                    "model_backend = \"codex_app_server\" requires [codex].bin or CODEX_BIN"
                        .to_string(),
                );
            }
            Ok(())
        }
        RuntimeBackend::ClaudeAcp => {
            if cfg.claude_acp.bin.trim().is_empty() {
                return Err(
                    "model_backend = \"claude_acp\" requires [claude_acp].bin or CLAUDE_ACP_BIN"
                        .to_string(),
                );
            }
            Ok(())
        }
        RuntimeBackend::OpenAiApi => {
            if cfg.openai.api_key.trim().is_empty() {
                return Err(
                    "model_backend = \"openai_api\" requires [openai].api_key or OPENAI_API_KEY"
                        .to_string(),
                );
            }
            Ok(())
        }
        RuntimeBackend::ClaudeApi => {
            if cfg.claude.api_key.trim().is_empty() {
                return Err(
                    "model_backend = \"claude_api\" requires [claude].api_key or ANTHROPIC_API_KEY"
                        .to_string(),
                );
            }
            Ok(())
        }
    }
}

fn check_enabled_channels(cfg: &AppConfig) -> Result<Vec<&'static str>, String> {
    let mut active = Vec::new();
    if cfg.qq_enabled() {
        QqOneBotChannel.check_config(cfg)?;
        active.push(QqOneBotChannel.kind().as_str());
    }
    if cfg.telegram_enabled() {
        TelegramChannel.check_config(cfg)?;
        active.push(TelegramChannel.kind().as_str());
    }
    if active.is_empty() {
        return Err("no IM channel is enabled".to_string());
    }
    Ok(active)
}

fn main() {
    #[cfg(unix)]
    if std::env::args().nth(1).as_deref()==Some("--inspect-qq-archive"){
        if !channel::qq::inspect_offline(){std::process::exit(1)}
        return;
    }
    #[cfg(target_os = "linux")]
    channel::qq::restart::take_handoff();
    run();
}

#[tokio::main]
async fn run() {
    let check_only = std::env::args().any(|a| a == "--check");
    let cfg = AppConfig::load().expect("Failed to load cirno config");
    validate_runtime(&cfg).expect("Invalid runtime backend configuration");
    if cfg.allow_owner_group_mentions && !cfg.owner_private_only {
        panic!("allow_owner_group_mentions requires owner_private_only = true");
    }
    if cfg.qq_enabled() && cfg.owner_private_only
        && (cfg.owner_qq.is_empty() || cfg.owner_qq.iter().any(|id| *id <= 0))
    {
        panic!("owner_private_only requires a valid owner_qq");
    }

    if check_only {
        let channels = check_enabled_channels(&cfg).expect("Channel configuration check failed");
        println!(
            "cirno config check OK (channels={}, runtime={})",
            channels.join("+"),
            cfg.model_backend.as_str()
        );
        return;
    }

    let qq_on = cfg.qq_enabled();
    let tg_on = cfg.telegram_enabled();

    match (qq_on, tg_on) {
        (true, true) => {
            TelegramChannel
                .check_config(&cfg)
                .expect("Invalid Telegram configuration");
            let tg_cfg = cfg.clone();
            tokio::spawn(async move {
                if let Err(e) = crate::channel::telegram::run_telegram_bot(tg_cfg).await {
                    eprintln!("[telegram] background channel exited with error: {e}");
                }
            });
            QqOneBotChannel.run(cfg).await;
        }
        (true, false) => {
            QqOneBotChannel.run(cfg).await;
        }
        (false, true) => {
            TelegramChannel
                .check_config(&cfg)
                .expect("Invalid Telegram configuration");
            TelegramChannel.run(cfg).await;
        }
        (false, false) => {
            panic!("No IM channel is enabled in cirno configuration");
        }
    }
}
