//! Shared HTTP client builder with connection pooling, sensible timeouts,
//! and optional proxy support for LLM APIs, concurrent router, and Telegram Bot API.

use reqwest::{Client, Proxy};
use std::time::Duration;

pub fn build_http_client(proxy_url: &str, timeout_secs: u64) -> Result<Client, String> {
    let mut builder = Client::builder()
        .connect_timeout(Duration::from_secs(15))
        .pool_idle_timeout(Duration::from_secs(60))
        .pool_max_idle_per_host(8)
        .tcp_keepalive(Duration::from_secs(30))
        .user_agent(concat!("madoka/", env!("CARGO_PKG_VERSION")));

    if timeout_secs > 0 {
        builder = builder.timeout(Duration::from_secs(timeout_secs));
    }

    let trimmed_proxy = proxy_url.trim();
    if !trimmed_proxy.is_empty() {
        let proxy = Proxy::all(trimmed_proxy)
            .map_err(|e| format!("invalid proxy_url {trimmed_proxy:?}: {e}"))?;
        builder = builder.proxy(proxy);
    }

    builder
        .build()
        .map_err(|e| format!("failed to construct HTTP client: {e}"))
}
