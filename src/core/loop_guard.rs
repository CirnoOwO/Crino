use std::collections::{HashMap, VecDeque};
use std::sync::Mutex as StdMutex;
use std::time::{Duration, Instant};

const WINDOW_SECS: u64 = 300;
const EXCHANGE_CHAIN_IDLE_SECS: u64 = 120;
const QUOTE_ONLY_COOLDOWN_SECS: u64 = 180;
const HARD_BOT_LOOP_COOLDOWN_SECS: u64 = 120;
const STALE_ENTRY_SECS: u64 = 3600;

const CIRCUIT_BREAKER_MIN_UNINTERRUPTED_QUOTES: u32 = 3;
const CIRCUIT_BREAKER_MIN_QUOTE_ONLY_WINDOW: usize = 5;
const CIRCUIT_BREAKER_MIN_FAST_EXCHANGES: u32 = 3;
const CIRCUIT_BREAKER_MIN_FAST_BOTLIKE: u32 = 2;

const WARNING_MIN_UNINTERRUPTED_QUOTES: u32 = 3;
const WARNING_MIN_QUOTE_ONLY_WINDOW: usize = 5;
const WARNING_MIN_FAST_EXCHANGES: u32 = 3;
const WARNING_MIN_FAST_BOTLIKE: u32 = 2;

const QUOTE_COOLDOWN_FAST_MIN_COUNT: usize = 6;
const QUOTE_COOLDOWN_FAST_MIN_BOTLIKE: u32 = 2;
const QUOTE_COOLDOWN_HARD_MAX_COUNT: usize = 10;

const HARD_AT_LOOP_MIN_EXCHANGES: u32 = 8;
const HARD_AT_LOOP_MIN_FAST_BOTLIKE: u32 = 4;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct LoopGuidance {
    pub strip_quote_and_at_sender: bool,
    pub warning_prompt: Option<String>,
    pub rolling_exchanges: u32,
    pub consecutive_uninterrupted: u32,
    pub fast_botlike_count: u32,
    pub quote_only_in_window: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LoopDecision {
    Allow(LoopGuidance),
    DropQuoteCooldown { remaining_secs: u64, reason: String },
    DropHardBotLoop { remaining_secs: u64, reason: String },
}

#[derive(Debug, Clone)]
struct PeerLoopState {
    last_activity: Instant,
    last_bot_reply_at: Option<Instant>,
    counted_since_last_reply: bool,
    bystander_interrupted_since_reply: bool,
    rolling_exchanges: u32,
    consecutive_uninterrupted: u32,
    consecutive_quote_uninterrupted: u32,
    fast_botlike_count: u32,
    last_latency_ms: Option<u64>,
    last_msg_chars: usize,
    recent_trigger_times: VecDeque<Instant>,
    recent_quote_only_times: VecDeque<Instant>,
    quote_only_cooldown_until: Option<Instant>,
    hard_bot_cooldown_until: Option<Instant>,
    last_guidance: LoopGuidance,
}

impl PeerLoopState {
    fn new(now: Instant) -> Self {
        Self {
            last_activity: now,
            last_bot_reply_at: None,
            counted_since_last_reply: false,
            bystander_interrupted_since_reply: false,
            rolling_exchanges: 0,
            consecutive_uninterrupted: 0,
            consecutive_quote_uninterrupted: 0,
            fast_botlike_count: 0,
            last_latency_ms: None,
            last_msg_chars: 0,
            recent_trigger_times: VecDeque::new(),
            recent_quote_only_times: VecDeque::new(),
            quote_only_cooldown_until: None,
            hard_bot_cooldown_until: None,
            last_guidance: LoopGuidance::default(),
        }
    }

    fn prune_windows(&mut self, now: Instant) {
        let win = Duration::from_secs(WINDOW_SECS);
        while let Some(&front) = self.recent_trigger_times.front() {
            if now.saturating_duration_since(front) > win {
                self.recent_trigger_times.pop_front();
            } else {
                break;
            }
        }
        while let Some(&front) = self.recent_quote_only_times.front() {
            if now.saturating_duration_since(front) > win {
                self.recent_quote_only_times.pop_front();
            } else {
                break;
            }
        }
    }
}

pub fn is_fast_botlike_reply(latency_ms: u64, msg_chars: usize) -> bool {
    (latency_ms <= 2_500 && msg_chars >= 15)
        || (latency_ms <= 6_000 && msg_chars >= 35)
        || (latency_ms <= 12_000 && msg_chars >= 90)
}

pub struct GroupLoopGuard {
    /// Partitioned by `group_id -> (user_id -> PeerLoopState)` so bystander events
    /// on inactive groups return in O(1) without scanning other groups.
    groups: StdMutex<HashMap<i64, HashMap<i64, PeerLoopState>>>,
}

impl GroupLoopGuard {
    pub fn new() -> Self {
        Self {
            groups: StdMutex::new(HashMap::new()),
        }
    }

    fn prune_if_oversized(groups: &mut HashMap<i64, HashMap<i64, PeerLoopState>>, now: Instant) {
        let total: usize = groups.values().map(HashMap::len).sum();
        if total <= 256 {
            return;
        }
        let stale = Duration::from_secs(STALE_ENTRY_SECS);
        groups.retain(|_, peers| {
            peers.retain(|_, p| now.saturating_duration_since(p.last_activity) <= stale);
            !peers.is_empty()
        });
    }

    pub fn observe_bystander(&self, group_id: i64, user_id: i64) {
        self.observe_bystander_at(group_id, user_id, Instant::now());
    }

    pub fn observe_bystander_at(&self, group_id: i64, user_id: i64, now: Instant) {
        let mut groups = self.groups.lock().unwrap_or_else(|e| e.into_inner());
        let Some(peers) = groups.get_mut(&group_id) else {
            return;
        };
        for (&uid, peer) in peers.iter_mut() {
            if uid != user_id {
                peer.bystander_interrupted_since_reply = true;
                peer.consecutive_uninterrupted = 0;
                peer.consecutive_quote_uninterrupted = 0;
            }
        }
        Self::prune_if_oversized(&mut groups, now);
    }

    pub fn evaluate_trigger(
        &self,
        group_id: i64,
        user_id: i64,
        is_at_bot: bool,
        is_reply_to_bot: bool,
        msg_chars: usize,
    ) -> LoopDecision {
        self.evaluate_trigger_at(
            group_id,
            user_id,
            is_at_bot,
            is_reply_to_bot,
            msg_chars,
            Instant::now(),
        )
    }

    pub fn evaluate_trigger_at(
        &self,
        group_id: i64,
        user_id: i64,
        is_at_bot: bool,
        is_reply_to_bot: bool,
        msg_chars: usize,
        now: Instant,
    ) -> LoopDecision {
        let is_quote_only = is_reply_to_bot && !is_at_bot;
        let mut groups = self.groups.lock().unwrap_or_else(|e| e.into_inner());
        Self::prune_if_oversized(&mut groups, now);

        let peers = groups.entry(group_id).or_default();

        // Another peer triggering the bot in the same group counts as group activity for other peers.
        for (&uid, other) in peers.iter_mut() {
            if uid != user_id {
                other.bystander_interrupted_since_reply = true;
                other.consecutive_uninterrupted = 0;
                other.consecutive_quote_uninterrupted = 0;
            }
        }

        let peer = peers
            .entry(user_id)
            .or_insert_with(|| PeerLoopState::new(now));
        let since_last_activity = now.saturating_duration_since(peer.last_activity);
        if peer.counted_since_last_reply && since_last_activity > Duration::from_secs(15) {
            peer.counted_since_last_reply = false;
        }
        peer.last_activity = now;
        peer.prune_windows(now);

        // 1. Check hard automated bot-loop cooldown (applies even to explicit @).
        if let Some(until) = peer.hard_bot_cooldown_until {
            if now < until {
                let remaining_secs = until.saturating_duration_since(now).as_secs().max(1);
                return LoopDecision::DropHardBotLoop {
                    remaining_secs,
                    reason: "automated rapid-fire ping-pong cooldown active".to_string(),
                };
            }
            peer.hard_bot_cooldown_until = None;
        }

        // 2. Check quote-only cooldown (explicit @madoka bypasses & clears it for real humans!).
        if let Some(until) = peer.quote_only_cooldown_until {
            if now < until {
                if is_quote_only {
                    let remaining_secs = until.saturating_duration_since(now).as_secs().max(1);
                    return LoopDecision::DropQuoteCooldown {
                        remaining_secs,
                        reason: "quote-only loop cooldown active (explicit @ still allowed)"
                            .to_string(),
                    };
                } else if is_at_bot {
                    peer.quote_only_cooldown_until = None;
                }
            } else {
                peer.quote_only_cooldown_until = None;
            }
        }

        // 3. Only increment exchange counters once per bot-reply -> user-follow-up turn
        //    so a human's coalesced multi-bubble burst doesn't get double-counted.
        if !peer.counted_since_last_reply {
            let latency_ms = peer
                .last_bot_reply_at
                .map(|t| now.saturating_duration_since(t).as_millis() as u64);
            let within_chain = peer.last_bot_reply_at.is_some_and(|t| {
                now.saturating_duration_since(t) <= Duration::from_secs(EXCHANGE_CHAIN_IDLE_SECS)
            });

            if within_chain {
                peer.rolling_exchanges = peer.rolling_exchanges.saturating_add(1);
                if peer.bystander_interrupted_since_reply {
                    peer.consecutive_uninterrupted = 1;
                    peer.consecutive_quote_uninterrupted = u32::from(is_quote_only);
                } else {
                    peer.consecutive_uninterrupted =
                        peer.consecutive_uninterrupted.saturating_add(1);
                    if is_quote_only {
                        peer.consecutive_quote_uninterrupted =
                            peer.consecutive_quote_uninterrupted.saturating_add(1);
                    } else {
                        peer.consecutive_quote_uninterrupted = 0;
                    }
                }
                if let Some(ms) = latency_ms {
                    if is_fast_botlike_reply(ms, msg_chars) {
                        peer.fast_botlike_count = peer.fast_botlike_count.saturating_add(1);
                    }
                }
            } else {
                peer.rolling_exchanges = 1;
                peer.consecutive_uninterrupted = 1;
                peer.consecutive_quote_uninterrupted = u32::from(is_quote_only);
                peer.fast_botlike_count = 0;
            }

            peer.last_latency_ms = latency_ms;
            peer.last_msg_chars = msg_chars;
            peer.recent_trigger_times.push_back(now);
            if is_quote_only {
                peer.recent_quote_only_times.push_back(now);
            }
            peer.counted_since_last_reply = true;

            let quote_only_in_window = peer.recent_quote_only_times.len();

            // 4. Trigger quote-only cooldown if clearly looping on pure quotes.
            if is_quote_only
                && ((quote_only_in_window >= QUOTE_COOLDOWN_FAST_MIN_COUNT
                    && peer.fast_botlike_count >= QUOTE_COOLDOWN_FAST_MIN_BOTLIKE)
                    || quote_only_in_window >= QUOTE_COOLDOWN_HARD_MAX_COUNT)
            {
                let cooldown = Duration::from_secs(QUOTE_ONLY_COOLDOWN_SECS);
                peer.quote_only_cooldown_until = Some(now + cooldown);
                peer.counted_since_last_reply = false;
                return LoopDecision::DropQuoteCooldown {
                    remaining_secs: QUOTE_ONLY_COOLDOWN_SECS,
                    reason: format!(
                        "triggered quote-only cooldown (quote_only_5m={quote_only_in_window}, fast_botlike={}, exchanges={})",
                        peer.fast_botlike_count, peer.rolling_exchanges
                    ),
                };
            }

            // 5. Trigger hard automated-loop cooldown only on unmistakable superhuman rapid ping-pong.
            if peer.rolling_exchanges >= HARD_AT_LOOP_MIN_EXCHANGES
                && peer.fast_botlike_count >= HARD_AT_LOOP_MIN_FAST_BOTLIKE
            {
                let cooldown = Duration::from_secs(HARD_BOT_LOOP_COOLDOWN_SECS);
                peer.hard_bot_cooldown_until = Some(now + cooldown);
                peer.counted_since_last_reply = false;
                return LoopDecision::DropHardBotLoop {
                    remaining_secs: HARD_BOT_LOOP_COOLDOWN_SECS,
                    reason: format!(
                        "triggered hard bot-loop cooldown (exchanges={}, fast_botlike={})",
                        peer.rolling_exchanges, peer.fast_botlike_count
                    ),
                };
            }

            // 6. Compute soft guidance & protocol-level circuit breaker.
            // Normal humans explicitly @-mentioning the bot (or chatting with bystanders in
            // between) should never have their reply quote stripped. Only cut the quote/mention
            // wire when:
            //   (a) pure quote-only ping-pong hits >= 3 uninterrupted turns (or >= 5 pure quotes in 5m), OR
            //   (b) rapid bot-like replies hit >= 2 within an active >= 3-turn exchange chain.
            let strip_quote_and_at_sender = (is_quote_only
                && (peer.consecutive_quote_uninterrupted
                    >= CIRCUIT_BREAKER_MIN_UNINTERRUPTED_QUOTES
                    || quote_only_in_window >= CIRCUIT_BREAKER_MIN_QUOTE_ONLY_WINDOW))
                || (peer.fast_botlike_count >= CIRCUIT_BREAKER_MIN_FAST_BOTLIKE
                    && peer.rolling_exchanges >= CIRCUIT_BREAKER_MIN_FAST_EXCHANGES);

            let should_warn = (is_quote_only
                && (peer.consecutive_quote_uninterrupted >= WARNING_MIN_UNINTERRUPTED_QUOTES
                    || quote_only_in_window >= WARNING_MIN_QUOTE_ONLY_WINDOW))
                || (peer.fast_botlike_count >= WARNING_MIN_FAST_BOTLIKE
                    && peer.rolling_exchanges >= WARNING_MIN_FAST_EXCHANGES);

            let warning_prompt = if should_warn {
                Some(build_loop_warning_prompt(
                    peer.rolling_exchanges,
                    peer.consecutive_uninterrupted,
                    peer.consecutive_quote_uninterrupted,
                    quote_only_in_window,
                    peer.fast_botlike_count,
                    peer.last_latency_ms,
                    peer.last_msg_chars,
                    is_quote_only,
                    strip_quote_and_at_sender,
                ))
            } else {
                None
            };

            peer.last_guidance = LoopGuidance {
                strip_quote_and_at_sender,
                warning_prompt,
                rolling_exchanges: peer.rolling_exchanges,
                consecutive_uninterrupted: peer.consecutive_uninterrupted,
                fast_botlike_count: peer.fast_botlike_count,
                quote_only_in_window,
            };
        }

        LoopDecision::Allow(peer.last_guidance.clone())
    }

    pub fn current_guidance(&self, group_id: i64, user_id: i64) -> LoopGuidance {
        let groups = self.groups.lock().unwrap_or_else(|e| e.into_inner());
        groups
            .get(&group_id)
            .and_then(|peers| peers.get(&user_id))
            .map(|p| p.last_guidance.clone())
            .unwrap_or_default()
    }

    pub fn record_bot_reply(&self, group_id: i64, user_id: i64) {
        self.record_bot_reply_at(group_id, user_id, Instant::now());
    }

    pub fn record_bot_reply_at(&self, group_id: i64, user_id: i64, now: Instant) {
        let mut groups = self.groups.lock().unwrap_or_else(|e| e.into_inner());
        let peer = groups
            .entry(group_id)
            .or_default()
            .entry(user_id)
            .or_insert_with(|| PeerLoopState::new(now));
        peer.last_activity = now;
        peer.last_bot_reply_at = Some(now);
        peer.counted_since_last_reply = false;
        peer.bystander_interrupted_since_reply = false;
    }

    pub fn record_bot_noreply(&self, group_id: i64, user_id: i64) {
        let mut groups = self.groups.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(peer) = groups.get_mut(&group_id).and_then(|p| p.get_mut(&user_id)) {
            peer.counted_since_last_reply = false;
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn build_loop_warning_prompt(
    rolling_exchanges: u32,
    consecutive_uninterrupted: u32,
    consecutive_quote_uninterrupted: u32,
    quote_only_in_window: usize,
    fast_botlike_count: u32,
    last_latency_ms: Option<u64>,
    last_msg_chars: usize,
    is_quote_only: bool,
    strip_quote_and_at_sender: bool,
) -> String {
    let mut facts = vec![format!("连续来回已达 {rolling_exchanges} 轮")];
    if consecutive_quote_uninterrupted >= 2 {
        facts.push(format!("中间无他人插话纯引用 {consecutive_quote_uninterrupted} 轮"));
    } else if consecutive_uninterrupted >= 2 {
        facts.push(format!("中间无他人插话 {consecutive_uninterrupted} 轮"));
    }
    if quote_only_in_window >= 2 {
        facts.push(format!("近 5 分钟纯引用触发 {quote_only_in_window} 次"));
    }
    if let Some(ms) = last_latency_ms {
        let secs = ms as f64 / 1000.0;
        facts.push(format!("上一条间隔 {secs:.1} 秒回复了 {last_msg_chars} 字"));
    }
    if fast_botlike_count >= 2 {
        facts.push(format!("已有 {fast_botlike_count} 次疑似机器人节奏的极速长回复"));
    }
    if is_quote_only {
        facts.push("本条为纯引用触发（未显式 @ 你）".to_string());
    }

    let breaker_note = if strip_quote_and_at_sender {
        "（本轮系统已自动去掉引用和 @ 对方以切断互相触发链路）"
    } else {
        ""
    };

    format!(
        "[防循环预警：你与当前发言人在本群{}。请留意判断对方是不是另一个 QQ 机器人、复读测试，或者已经陷入无意义的礼貌客套死循环：若是，请直接只输出 [[noreply]] 静默结束；若确认是正常群友在认真聊天，正常回复即可{}]\n",
        facts.join("，"),
        breaker_note
    )
}

/// Remove `[at:<user_id>]` and `[CQ:at,qq=<user_id>]` tags targeting a specific user while
/// keeping mentions of other users, stickers, images, and `[[split]]` untouched.
pub fn strip_at_for_user(text: &str, user_id: i64) -> String {
    let target_at = format!("[at:{user_id}]");
    let target_cq = format!("[CQ:at,qq={user_id}]");
    if !text.contains(&target_at) && !text.contains(&target_cq) {
        return text.to_string();
    }

    let mut out = String::with_capacity(text.len());
    for (idx, line) in text.split('\n').enumerate() {
        if idx > 0 {
            out.push('\n');
        }
        let cleaned = line.replace(&target_at, "").replace(&target_cq, "");
        let mut collapsed = String::with_capacity(cleaned.len());
        let mut prev_space = false;
        for ch in cleaned.trim_matches(' ').chars() {
            if ch == ' ' {
                if !prev_space {
                    collapsed.push(' ');
                    prev_space = true;
                }
            } else {
                collapsed.push(ch);
                prev_space = false;
            }
        }
        out.push_str(&collapsed);
    }
    out.trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_quote_only_bot_hits_breaker_then_cooldown_while_explicit_at_bypasses() {
        let guard = GroupLoopGuard::new();
        let t0 = Instant::now();
        let gid = 100001;
        let bot_b = 3000000001;

        // Turn 1: fresh quote-only trigger -> normal, no breaker yet.
        let d1 = guard.evaluate_trigger_at(gid, bot_b, false, true, 60, t0);
        match d1 {
            LoopDecision::Allow(g) => {
                assert!(!g.strip_quote_and_at_sender);
                assert!(g.warning_prompt.is_none());
                assert_eq!(g.rolling_exchanges, 1);
            }
            other => panic!("expected Allow on turn 1, got {other:?}"),
        }
        guard.record_bot_reply_at(gid, bot_b, t0 + Duration::from_secs(2));

        // Turn 2: fast 60-char reply 3s later -> rolling=2, fast_botlike=1 (still allow normal).
        let t2 = t0 + Duration::from_secs(5);
        let d2 = guard.evaluate_trigger_at(gid, bot_b, false, true, 60, t2);
        match d2 {
            LoopDecision::Allow(g) => {
                assert!(!g.strip_quote_and_at_sender);
                assert!(g.warning_prompt.is_none());
                assert_eq!(g.rolling_exchanges, 2);
                assert_eq!(g.fast_botlike_count, 1);
            }
            other => panic!("expected Allow on turn 2, got {other:?}"),
        }
        guard.record_bot_reply_at(gid, bot_b, t2 + Duration::from_secs(2));

        // Turn 3: fast 60-char reply 3s later -> rolling=3, fast_botlike=2 -> circuit breaker + warning!
        let t3 = t2 + Duration::from_secs(5);
        let d3 = guard.evaluate_trigger_at(gid, bot_b, false, true, 60, t3);
        match d3 {
            LoopDecision::Allow(g) => {
                assert!(g.strip_quote_and_at_sender);
                assert!(g.warning_prompt.is_some());
                assert_eq!(g.rolling_exchanges, 3);
                assert_eq!(g.fast_botlike_count, 2);
            }
            other => panic!("expected Allow+breaker on turn 3, got {other:?}"),
        }
        guard.record_bot_reply_at(gid, bot_b, t3 + Duration::from_secs(2));

        // Turns 4 & 5: stubborn bot keeps quoting rapidly -> still allowed with breaker+warning.
        let mut cursor = t3 + Duration::from_secs(2);
        for expected in 4..=5 {
            cursor += Duration::from_secs(3);
            let d = guard.evaluate_trigger_at(gid, bot_b, false, true, 55, cursor);
            match d {
                LoopDecision::Allow(g) => {
                    assert!(g.strip_quote_and_at_sender);
                    assert!(g.warning_prompt.is_some());
                    assert_eq!(g.rolling_exchanges, expected);
                }
                other => panic!("expected Allow on turn {expected}, got {other:?}"),
            }
            cursor += Duration::from_secs(2);
            guard.record_bot_reply_at(gid, bot_b, cursor);
        }

        // Turn 6: 6th fast quote-only trigger in 5m -> drops with quote-only cooldown!
        cursor += Duration::from_secs(3);
        let d6 = guard.evaluate_trigger_at(gid, bot_b, false, true, 55, cursor);
        assert!(matches!(d6, LoopDecision::DropQuoteCooldown { .. }));

        // Subsequent quote-only trigger 10s later is still dropped.
        let d7 = guard.evaluate_trigger_at(gid, bot_b, false, true, 10, cursor + Duration::from_secs(10));
        assert!(matches!(d7, LoopDecision::DropQuoteCooldown { .. }));

        // Explicit @madoka bypasses & clears quote-only cooldown for real humans!
        let d_at = guard.evaluate_trigger_at(gid, bot_b, true, false, 10, cursor + Duration::from_secs(12));
        assert!(matches!(d_at, LoopDecision::Allow(_)));
    }

    #[test]
    fn normal_slow_human_quote_chat_is_never_dropped() {
        let guard = GroupLoopGuard::new();
        let mut now = Instant::now();
        let gid = 100002;
        let human = 123456789;

        // 7 turns of normal human Q&A via quote-reply (~25s per turn, short 12-char questions).
        for turn in 1..=7 {
            let d = guard.evaluate_trigger_at(gid, human, false, true, 12, now);
            match d {
                LoopDecision::Allow(g) => {
                    assert_eq!(g.fast_botlike_count, 0);
                    if turn >= 3 {
                        assert!(g.strip_quote_and_at_sender);
                    }
                }
                other => panic!("human turn {turn} must not be dropped, got {other:?}"),
            }
            now += Duration::from_secs(3);
            guard.record_bot_reply_at(gid, human, now);
            now += Duration::from_secs(25);
        }
    }

    #[test]
    fn coalesced_multi_message_burst_counts_once_per_turn() {
        let guard = GroupLoopGuard::new();
        let t0 = Instant::now();
        let gid = 100003;
        let user = 555666;

        // User sends 4 quote messages in 2 seconds before madoka replies once.
        for i in 0..4 {
            let d = guard.evaluate_trigger_at(gid, user, false, true, 20, t0 + Duration::from_millis(i * 400));
            match d {
                LoopDecision::Allow(g) => {
                    assert_eq!(g.rolling_exchanges, 1);
                    assert_eq!(g.quote_only_in_window, 1);
                    assert!(!g.strip_quote_and_at_sender);
                }
                other => panic!("burst message {i} should be allowed, got {other:?}"),
            }
        }
    }

    #[test]
    fn normal_slow_human_explicit_at_with_or_without_bystanders_is_never_stripped() {
        let guard = GroupLoopGuard::new();
        let mut now = Instant::now();
        let gid = 100005;
        let human = 222333444;
        let bystander = 555666777;

        for turn in 1..=6 {
            let d = guard.evaluate_trigger_at(gid, human, true, true, 14, now);
            match d {
                LoopDecision::Allow(g) => {
                    assert_eq!(g.fast_botlike_count, 0);
                    assert!(
                        !g.strip_quote_and_at_sender,
                        "explicit @ human turn {turn} must not lose quote"
                    );
                    assert!(
                        g.warning_prompt.is_none(),
                        "explicit @ human turn {turn} must not trigger loop warning"
                    );
                }
                other => panic!("human explicit @ turn {turn} must be allowed, got {other:?}"),
            }
            now += Duration::from_secs(3);
            guard.record_bot_reply_at(gid, human, now);
            if turn % 2 == 0 {
                now += Duration::from_secs(5);
                guard.observe_bystander_at(gid, bystander, now);
            }
            now += Duration::from_secs(20);
        }
    }

    #[test]
    fn normal_human_quote_chat_interrupted_by_bystanders_keeps_quote_until_window_limit() {
        let guard = GroupLoopGuard::new();
        let mut now = Instant::now();
        let gid = 100006;
        let human = 333444555;
        let bystander = 666777888;

        // 4 slow quote-only turns with bystanders speaking between every turn -> never stripped.
        for turn in 1..=4 {
            let d = guard.evaluate_trigger_at(gid, human, false, true, 12, now);
            match d {
                LoopDecision::Allow(g) => {
                    assert_eq!(g.consecutive_uninterrupted, 1);
                    assert!(
                        !g.strip_quote_and_at_sender,
                        "bystander-interrupted human quote turn {turn} must keep quote"
                    );
                    assert!(g.warning_prompt.is_none());
                }
                other => panic!("turn {turn} should allow, got {other:?}"),
            }
            now += Duration::from_secs(3);
            guard.record_bot_reply_at(gid, human, now);
            now += Duration::from_secs(5);
            guard.observe_bystander_at(gid, bystander, now);
            now += Duration::from_secs(20);
        }
    }

    #[test]
    fn bystander_resets_uninterrupted_but_fast_bot_still_triggers_breaker() {
        let guard = GroupLoopGuard::new();
        let mut now = Instant::now();
        let gid = 100004;
        let bot_b = 900001;
        let bystander = 800002;

        for turn in 1..=3 {
            let d = guard.evaluate_trigger_at(gid, bot_b, false, true, 70, now);
            if turn == 3 {
                match d {
                    LoopDecision::Allow(g) => {
                        assert_eq!(g.rolling_exchanges, 3);
                        assert_eq!(g.consecutive_uninterrupted, 1);
                        assert_eq!(g.fast_botlike_count, 2);
                        assert!(g.strip_quote_and_at_sender);
                    }
                    other => panic!("expected breaker even with bystander laughing, got {other:?}"),
                }
            }
            now += Duration::from_secs(2);
            guard.record_bot_reply_at(gid, bot_b, now);
            // Human bystander types "哈哈哈两个bot吵起来了"
            now += Duration::from_secs(1);
            guard.observe_bystander_at(gid, bystander, now);
            now += Duration::from_secs(2);
        }
    }

    #[test]
    fn extreme_automated_at_flood_triggers_hard_cooldown() {
        let guard = GroupLoopGuard::new();
        let mut now = Instant::now();
        let gid = 100004;
        let rogue_bot = 900099;

        for turn in 1..=7 {
            let d = guard.evaluate_trigger_at(gid, rogue_bot, true, false, 100, now);
            assert!(matches!(d, LoopDecision::Allow(_)), "turn {turn} should allow");
            now += Duration::from_secs(2);
            guard.record_bot_reply_at(gid, rogue_bot, now);
            now += Duration::from_secs(4);
        }

        // Turn 8: 8th rolling exchange with 7 fast bot-like replies -> hard cooldown!
        let d8 = guard.evaluate_trigger_at(gid, rogue_bot, true, false, 100, now);
        assert!(matches!(d8, LoopDecision::DropHardBotLoop { .. }));
    }

    #[test]
    fn strip_at_for_user_removes_only_target_user_mentions() {
        assert_eq!(
            strip_at_for_user("[at:12345] 你好呀 [at:99999]", 12345),
            "你好呀 [at:99999]"
        );
        assert_eq!(
            strip_at_for_user("哈哈 [CQ:at,qq=12345] 没事啦\n第二行 [sticker:hi]", 12345),
            "哈哈 没事啦\n第二行 [sticker:hi]"
        );
        assert_eq!(
            strip_at_for_user("普通回复没带at", 12345),
            "普通回复没带at"
        );
    }
}
