mod channel;
mod core;
mod runtime;

use crate::channel::qq::QqOneBotChannel;
use crate::channel::{ChannelAdapter, ChannelKind};
use crate::core::config::AppConfig;
use crate::runtime::RuntimeBackend;

fn resolve_channel(cfg: &AppConfig) -> Result<Box<dyn ChannelAdapter>, String> {
    match cfg.channel_backend {
        ChannelKind::QqOneBot => Ok(Box::new(QqOneBotChannel)),
        ChannelKind::Telegram => Err(
            "channel_backend = \"telegram\" is reserved as a pluggable adapter slot; implement src/channel/telegram/ to enable it"
                .to_string(),
        ),
    }
}

fn validate_runtime(cfg: &AppConfig) -> Result<(), String> {
    match cfg.model_backend {
        RuntimeBackend::AgyAcp => Ok(()),
        other => Err(format!(
            "model_backend = {:?} is reserved as a pluggable runtime slot; currently built-in runtime is \"agy_acp\"",
            other.as_str()
        )),
    }
}

#[tokio::main]
async fn main() {
    let check_only = std::env::args().any(|a| a == "--check");
    let cfg = AppConfig::load().expect("Failed to load madoka config");
    validate_runtime(&cfg).expect("Invalid runtime backend configuration");
    let adapter = resolve_channel(&cfg).expect("Invalid channel backend configuration");

    if check_only {
        adapter
            .check_config(&cfg)
            .expect("Channel configuration check failed");
        println!(
            "madoka config check OK (channel={}, runtime={})",
            adapter.kind().as_str(),
            cfg.model_backend.as_str()
        );
        return;
    }

    adapter.run(cfg).await;
}
