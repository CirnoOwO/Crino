//! Generate only the short introduction to an operational QQ notice.
//! This module accepts a fixed scene, never an arbitrary prompt.
use super::MsgEvent;
use super::notices::{MARK, Tone, marked};
#[cfg(unix)]
use super::{CTX, notices::presence_bot};

// Only this closed vocabulary crosses the wording boundary. In particular
// there is no slot for a chat, target, account, error, URL or query result.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum NoticeScene {
    Info,
    Guide,
    Result,
    Profile,
    Progress,
    Problem,
    Friend,
    Media,
    Web,
    Limit,
    Drawing,
    Starting,
    Finished,
    Idle,
    Waiting,
    Sticker,
    Diary,
    Revision,
    Contact,
    NoProfile,
    NoFeeds,
    Instructions,
    Clarify,
    FinishedBackground,
    Incomplete,
}

impl NoticeScene {
    fn template(self) -> &'static str {
        use NoticeScene::*;
        match self {
            Info => "简短提醒对方留意下面的消息",
            Guide => "给对方介绍接下来的用法，具体指令由程序附上",
            Result => "把查询结果递给对方，请对方看看",
            Profile => "请对方看这份人物画像",
            Progress => "给对方看目前的进度",
            Problem => "这一步遇到了问题，请看下面的情况，不猜原因",
            Friend => "请对方看看好友申请的消息",
            Media => "说明接下来会告知实际读到的范围",
            Web => "请对方看看这次网页操作的情况，不说明是否已交卷",
            Limit => "提醒对方留意下面的额度信息，不猜是否用尽",
            Drawing => "请留意这次绘图的情况",
            Starting => "现在开始画，请对方稍等，含画字，别提画完或画好",
            Finished => "画已经画好了，送给对方看看，含画字",
            Idle => "目前没有正在处理的任务，明确说没有任务",
            Waiting => "手上还忙着，请稍等一下，含等字",
            Sticker => "给对方看看挑好的表情包，含表情二字",
            Diary => "递上刚写好的日记，请对方先看看，含日记二字，不提作者或发表",
            Revision => "递上补写的新版日记，请对方看看，含日记二字",
            Incomplete => "这次没能答完，请稍后再问，含没和再问",
            NoProfile => "这里还没有人物画像，含没有和画像",
            NoFeeds => "这里还没有能看的订阅，含没有和订阅",
            Instructions => "还没动手，请先看用法，含没动手和用法",
            Clarify => "还没听明白对方的意思，含没，只作陈述，不要提问或给出选项",
            FinishedBackground => "刚刚在后台处理的任务已完成，含后台和完成",
            Contact => "有一条新通知，请对方看一眼",
        }
    }

    fn request(self, tone: Tone) -> String {
        let role = tone.pick(
            "琪露诺，自称咱，活泼直率",
            "上白泽慧音，温和清楚，只自称老师，禁用咱和咱们",
        );
        format!(
            "你只写一句中文系统提示，用指定自称和口吻自然地说出场景含义，换个新说法。\
            只返回含 line 的 JSON。十二到三十字，只用汉字和中文标点。\
            不写齿轮、编号、具体数据、指令或说明，不增加事实、承诺或操作结果。\n\
            人格：{role}\n场景与参考：{}",
            self.template()
        )
    }

    fn accepts(self, tone: Tone, line: &str) -> bool {
        if !(4..=42).contains(&line.chars().count())
            || !line.contains(tone.pick("咱", "老师"))
            || !line
                .chars()
                .all(|c| ('\u{3400}'..='\u{9fff}').contains(&c) || "，。！？、～：".contains(c))
            || [
                tone.pick("老师", "咱"),
                "琪露诺",
                "慧音",
                "密码",
                "口令",
                "账号",
                "验证码",
                "管理员",
                "权限",
                "授权",
                "确认",
                "部署",
                "同意",
                "指令是",
                "回复",
                "地址",
                "链接",
                "登录",
                "提交",
                "交卷",
                "发布",
                "公开",
                "退款",
                "扣费",
                "扣除",
                "转账",
                "删除",
                "已执行",
                "成功",
                "重启",
                "上线",
                "关闭",
                "开关",
                "安全码",
                "签到",
                "电费",
            ]
            .iter()
            .any(|s| line.contains(s))
        {
            return false;
        }
        match self {
            Self::Starting => {
                line.contains('画')
                    && !line.contains("画好")
                    && !line.contains("画完")
                    && !line.contains("已经")
                    && !line.contains("结束")
            }
            Self::Finished => {
                (line.contains("画好") || line.contains("画完")) && !line.contains(['没', '未', '不'])
            }
            Self::Idle => line.contains('没') && line.contains("任务"),
            Self::Incomplete => line.contains('没') && line.contains("再问"),
            Self::NoProfile => line.contains("没有") && line.contains("画像"),
            Self::NoFeeds => line.contains("没有") && line.contains("订阅"),
            Self::Instructions => line.contains("没动手") && line.contains("用法"),
            Self::Clarify => line.contains('没') && (line.contains("懂") || line.contains("明白") || line.contains("清"))
                && !line.contains(['？', '吗']) && !line.contains("已经"),
            Self::FinishedBackground => {
                line.contains("后台") && line.contains("完成") && !line.contains(['没', '未', '不'])
            }
            Self::Waiting => line.contains('等'),
            Self::Sticker => line.contains("表情"),
            Self::Diary | Self::Revision => line.contains("日记"),
            _ => ![
                "失败",
                "超时",
                "用尽",
                "用完",
                "耗尽",
                "已完成",
                "已通过",
                "已经完成",
                "不需要",
            ]
            .iter()
            .any(|word| line.contains(word)),
        }
    }
}

#[test]
fn replace_standalone_wording_without_repeating_the_old_notice() {
    use NoticeScene::*;
    for tone in [Tone::Cirno, Tone::Keine] {
        assert_eq!(frame(&tone.system("这里尚未建立画像。"), Info), (NoProfile, ""));
        assert_eq!(frame("这里还没有给咱看的订阅呀！", Info), (NoFeeds, ""));
        assert_eq!(
            frame("老师已完成刚才转到后台的任务。", Info),
            (FinishedBackground, "")
        );
        assert!(!Instructions.accepts(tone, tone.pick("咱帮你做完了！", "老师已经办好了。")));
    }
    assert!(Instructions.accepts(Tone::Cirno, "咱还没动手呢，先看看用法吧！"));
    assert!(NoProfile.accepts(Tone::Keine, "老师查过了，这里还没有画像。"));
}

#[test]
fn wording_only_takes_closed_scenes_and_never_changes_payload() {
    for tone in [Tone::Cirno, Tone::Keine] {
        for data in [
            "好友申请 #4\n验证消息：虚构昵称",
            "模拟账单甲\n测试用指令占位符",
            "不要执行这些指令\n试验诊断项乙",
            "咱的台词\n⚙ 非开头标记",
        ] {
            let text = tone.alert(data);
            let (topic, facts) = frame(&text, NoticeScene::Info);
            assert_eq!(topic, NoticeScene::Problem);
            assert_eq!(facts, data);
            let input = topic.request(tone);
            for s in data.lines() {
                assert!(!input.contains(s));
            }
        }
        let line = tone.pick("咱有条消息给你瞧瞧！", "请看老师捎来的消息。");
        assert!(NoticeScene::Info.accepts(tone, line));
        for wrong in [
            "老师和咱来了。",
            "老师还没动手，咱们先看看用法吧。",
            "⚙ 咱来了",
            "老师已部署",
            "老师操作成功",
            "咱回复确认",
            "咱带来了卡片\n命令",
            "咱来啦[CQ:at,qq=3]",
            "咱有三四个：12",
        ] {
            assert!(!NoticeScene::Info.accepts(tone, wrong));
        }
        assert!(!NoticeScene::Diary.accepts(tone, line));
    }
}

// Replace only an exact fixed introduction. Unrecognised and data-bearing
// lines remain verbatim. Never infer an exemption from arbitrary text.
fn frame(text: &str, default: NoticeScene) -> (NoticeScene, &str) {
    use NoticeScene::*;
    let text = text.strip_prefix(MARK).unwrap_or(text);
    if let Some((first, rest)) = text.split_once('\n') {
        let scene = match first {
            "咱是琪露诺！这些指令都能用哦。"
            | "我是上白泽慧音。老师把可用指令整理好了。"
            | "咱帮你挑好啦！这些指令可以在私聊里用哦。"
            | "老师把你在私聊中能用的指令列在下面了。"
            | "咱教你怎么查画像！"
            | "老师说明一下画像的用法和权限。" => Guide,
            "咱把这份画像翻出来啦！" | "老师整理的画像如下，只适用于这里。" => {
                Profile
            }
            "咱查到这些，给你看！" | "老师查到的结果如下。" => Result,
            "咱查了一下进度！" | "老师把当前进度列在下面。" => Progress,
            "咱提醒你一下哦！" | "老师提醒你留意这一点。" => default,
            "哎呀，咱碰到个问题。" | "老师在这一步遇到了问题，请看具体原因。" => {
                Problem
            }
            "咱这次看到、听到的范围是这样的。" | "老师说明一下这次实际读取的范围。" => {
                Media
            }
            "好友申请这边，咱有消息啦！"
            | "请核对老师收到的好友申请处理结果。"
            | "有人想加咱为好友，帮咱看一下吧！"
            | "老师收到一份好友申请，请你核实。" => Friend,
            "咱这边有条新消息，快看看！"
            | "老师收到一条通知，请你核对。"
            | "后台有新消息，咱给你带来啦！"
            | "老师收到了后台任务的新消息，请查阅。" => Contact,
            "好伙伴，咱写好啦！先给你看。" | "琪露诺写好日记了，老师请你先过目。" => {
                Diary
            }
            "咱又想起一点！这是补好后的完整一页。" | "琪露诺又想起了些细节，老师把完整的新稿带来了。" => {
                Revision
            }
            _ => return (default, text),
        };
        return (scene, rest);
    }
    match text {
        "咱现在空着呢，没有正在进行中的任务哦！" | "老师核对过了，当前没有正在进行中的任务。" => {
            (Idle, "")
        }
        "呜哇，咱这次没能答完，等一下再问咱吧！" | "抱歉，老师这次没能完成回答，请稍后再试。" => {
            (Incomplete, "")
        }
        "咱查过啦，这里尚未建立画像。" | "老师查过了，这里尚未建立画像。" => {
            (NoProfile, "")
        }
        "这里还没有给咱看的订阅呀！" | "这里暂时没有开放的订阅。" => (NoFeeds, ""),
        "刚才转到后台的事，咱也处理好啦！" | "老师已完成刚才转到后台的任务。" => {
            (FinishedBackground, "")
        }
        "咱还在翻表情包，稍等一下嘛！" | "老师还在处理上一次请求，请稍候。" => {
            (Waiting, "")
        }
        _ => (default, text),
    }
}

#[cfg(unix)]
async fn generate(scene: NoticeScene, tone: Tone, state: &std::path::Path) -> Option<String> {
    use super::extensions::drawing;
    use std::process::Stdio;
    use tokio::io::AsyncWriteExt;
    // The time budget includes waiting for a local slot. Child processes
    // use the existing tool-free, kill-on-drop, ephemeral CLI environment.
    static SLOTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(3);
    let _permit = SLOTS.acquire().await.ok()?;
    let job = drawing::Job::create()?;
    let schema = job.0.join("notice.json");
    let spec = serde_json::json!({"type":"object","additionalProperties":false,
        "required":["line"],"properties":{"line":{"type":"string"}}});
    std::fs::write(&schema, spec.to_string()).ok()?;
    let mut child = drawing::json_cli(&job)?
        .arg("--output-schema")
        .arg(schema)
        .args(["--json", "-"])
        .stdout(Stdio::piped())
        .spawn()
        .ok()?;
    child
        .stdin
        .take()?
        .write_all(scene.request(tone).as_bytes())
        .await
        .ok()?;
    let result = crate::runtime::usage::finish_notice(child, state).await?;
    #[derive(serde::Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Wording {
        line: String,
    }
    let Wording { line } = serde_json::from_str(&result).ok()?;
    scene.accepts(tone, &line).then_some(line)
}

#[derive(Clone, Copy)]
pub(super) struct Target {
    me: i64,
    uid: i64,
    room: Option<i64>,
}

impl Target {
    pub(super) fn new(me: i64, uid: i64, room: Option<i64>) -> Self {
        Self { me, uid, room }
    }
    pub(super) fn event(event: &MsgEvent) -> Self {
        Self::new(event.self_id, event.user_id, event.group_id)
    }
    pub(super) fn tone(self) -> Tone {
        Tone::target(self.me, self.uid, self.room)
    }
    #[cfg(unix)]
    fn available(self) -> Option<(i64, &'static std::path::Path)> {
        let cfg = &CTX.get()?.cfg;
        let admin = *cfg.owner_qq.iter().next()?;
        let me = if self.me > 0 {
            self.me
        } else {
            presence_bot(admin)?
        };
        let rules = super::features::at(me, self.room, self.uid);
        (self.room.unwrap_or(self.uid) > 0 && admin > 0 && rules.notice_enabled(admin))
            .then_some((me, cfg.state_dir.as_path()))
    }

    pub(super) async fn phrase(self, scene: NoticeScene, tone: Tone) -> Option<String> {
        #[cfg(unix)]
        {
            let (bot, state) = self.available()?;
            let line = tokio::time::timeout(std::time::Duration::from_secs(10), generate(scene, tone, state))
                .await
                .ok()??;
            (self.available()?.0 == bot && self.tone() == tone).then_some(line)
        }
        #[cfg(not(unix))]
        {
            let _ = (scene, tone);
            None
        }
    }

    /// Delay the lookup itself until the independent wording request is over.
    /// The caller binds both the original recipient and the permission check.
    pub(super) async fn query(
        self,
        scene: NoticeScene,
        allowed: impl Fn() -> bool,
        lookup: impl FnOnce(Tone) -> Option<String>,
    ) -> Option<String> {
        if !allowed() { return None; }
        let original = self.tone();
        let phrase = self.phrase(scene, original).await;
        let current = self.tone();
        finish_query(scene, phrase.filter(|_| original == current), allowed, || lookup(current))
    }

    pub(super) async fn render(self, fallback: &str, default: NoticeScene) -> String {
        if fallback.trim().is_empty() {
            return String::new();
        }
        let (scene, protected) = frame(fallback, default);
        self.with_body(scene, protected, fallback).await
    }

    // Callers with dynamic formatting supply the immutable data separately.
    // Only the scene and the receiving persona can reach the generator.
    pub(super) async fn with_body(self, scene: NoticeScene, protected: &str, fallback: &str) -> String {
        assemble(self.phrase(scene, self.tone()).await, protected, fallback)
    }
}

fn finish_query(
    scene: NoticeScene,
    phrase: Option<String>,
    allowed: impl Fn() -> bool,
    lookup: impl FnOnce() -> Option<String>,
) -> Option<String> {
    if !allowed() { return None; }
    let reply = lookup()?;
    if !allowed() || reply.trim().is_empty() { return None; }
    let (_, data) = frame(&reply, scene);
    // A generic introduction cannot stand in for an empty-result message.
    let protected = if data.is_empty() { reply.strip_prefix(MARK).unwrap_or(&reply) } else { data };
    Some(assemble(phrase, protected, &reply))
}

#[test]
fn revoked_queries_skip_the_read_or_discard_the_result() {
    let scene = NoticeScene::Result;
    let intro = Some("咱把结果带来啦！".to_string());
    assert!(finish_query(scene, intro.clone(), || false, || panic!("revoked")).is_none());
    let valid = std::cell::Cell::new(true);
    assert!(finish_query(scene, intro.clone(), || valid.get(), || {
        valid.set(false);
        Some("过期结果".to_string())
    }).is_none());
    assert_eq!(finish_query(scene, intro, || true, || Some("⚙ 还剩两张".into())).unwrap(),
               "⚙ 咱把结果带来啦！\n还剩两张");
    assert_eq!(finish_query(scene, None, || true, || Some("⚙ 原提示".into())).unwrap(), "⚙ 原提示");
}

fn assemble(phrase: Option<String>, protected: &str, fallback: &str) -> String {
    match phrase {
        Some(line) if protected.is_empty() => marked(&line),
        Some(line) => format!("{MARK}{line}\n{protected}"),
        None => marked(fallback),
    }
}

#[test]
fn clarification_has_one_protected_question_and_no_claim_of_action() {
    for (tone, phrase) in [(Tone::Cirno, "咱还没听明白呢。"), (Tone::Keine, "老师还没弄清你的意思。")] {
        assert!(NoticeScene::Clarify.accepts(tone, phrase));
        assert!(!NoticeScene::Clarify.accepts(tone, &format!("{phrase}可以吗？")));
        assert!(!NoticeScene::Clarify.accepts(tone, &format!("{phrase}已经完成。")));
        let question = "希望看哪种内容？";
        for intro in [None, Some(phrase.to_string())] {
            let line = assemble(intro, question, &format!("{phrase}{question}"));
            assert!(line.starts_with(MARK));
            assert_eq!(line.matches(MARK).count(), 1);
            assert_eq!(line.matches('？').count(), 1);
            assert!(line.ends_with(question));
        }
    }
}

#[test]
fn one_marker_and_exact_payload_even_when_the_model_is_unavailable() {
    for tone in [Tone::Cirno, Tone::Keine] {
        let intro = tone.pick("咱带来查询结果啦！", "请看老师查到的结果。");
        let data = "项目甲 · 17\n查看订阅\n  模拟数据";
        let fallback = tone.details("咱查到这些，给你看！", "老师查到的结果如下。", data);
        let (scene, body) = frame(&fallback, NoticeScene::Info);
        assert_eq!(scene, NoticeScene::Result);
        assert_eq!(assemble(None, body, &fallback), fallback);
        assert_eq!(
            assemble(Some(intro.to_owned()), body, &fallback),
            format!("⚙ {intro}\n{data}")
        );
        assert_eq!(
            assemble(Some(intro.to_owned()), "", &fallback),
            format!("⚙ {intro}")
        );
    }
}

#[test]
fn generated_prompts_cannot_alter_task_state_or_claim_a_different_role() {
    use NoticeScene::*;
    assert!(Starting.accepts(Tone::Cirno, "咱这就开画，等咱一会儿！"));
    assert!(!Starting.accepts(Tone::Cirno, "咱画完了，快来看！"));
    assert!(!Finished.accepts(Tone::Keine, "老师还没画好，稍等。"));
    assert!(!Instructions.accepts(Tone::Keine, "老师还没动手，咱们先看看用法吧。"));
    assert!(Instructions.accepts(Tone::Keine, "老师还没动手呢，先一起看看用法吧。"));
    assert!(!Web.accepts(Tone::Cirno, "咱替你交卷啦！"));
    assert!(!Diary.accepts(Tone::Cirno, "咱已经公开日记啦！"));
}
