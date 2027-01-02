"""Per-conversation feature preferences. These never grant chat or admin access."""
import hashlib
import json
import os
import re
import tempfile
import unicodedata


class Invalid(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def flag(title, hint="", scope="both", *, default=True):
    return dict(title=title, hint=hint, scope=scope, default=default)


def number(title, unit, default, low, high=None, hint="", scope="both"):
    result = dict(title=title, unit=unit, default=default, min=low, hint=hint, scope=scope)
    if high is not None:
        result["max"] = high
    return result


def group_opt_in(title, hint):
    return dict(flag(title, hint, "groups", default=False), groupOnly=True)


def clock(title, minute, hint=""):
    return dict(number(title, "", minute, 0, 24 * 60 - 1, hint, "groups"), clock=True)


# Scope limits are enforced on the server even when a client hides a field.
PAGES = {
    "chat": {
        "chat": flag("自然聊天", "关闭后不回答普通提问。独立插件和管理指令仍按各自的开关处理。"),
        "intentTextConsent": flag("允许模型判断本轮意图", "仅向现有模型发送本轮脱敏文字和必要状态，例如有无附件、是否在等待题数。管理员的方案确认、补充和续期也会由维护模型判断。意图识别不附账号、名片、引文、网页内容、维护草稿或历史。可能增加模型用量和等待时间。", "global", default=False),
        "pluginIntent": flag("插件意图识别", "先在全局允许模型判断本轮意图，再按群或好友选择是否使用本轮脱敏文字分配功能。明确指令直接执行。关闭后仍可使用原指令和专项功能。"),
        "modelNotices": flag("模型生成系统提示", "每次按接收方当前人格现写 ⚙ 提示语，增加等待和模型用量。只发固定场景与模板，超时用原提示。森空岛、网易云和电费由河童工坊代为发送🔧，不使用聊天人格。"),
        "typed": flag("文字 @", "群里手打机器人名字也能唤起聊天，原生 @ 不受影响。", "groups"),
        "reply": flag("直接回复免 @", "只接受直接回复机器人的消息。引用群友时仍需 @。", "groups"),
        "bubbles": flag("日常回复分条", "只拆分适合的短对话，讲题、列表和代码保持完整。"),
        "foldChars": number("长回复合并转发", "字", 0, 0, hint="本群回复达到此字数就合并转发。填 0 关闭，未设置时沿用原有转发规则。", scope="groups"),
        "bubbleCount": number("最多回复", "条", 3, 1),
        "textWaitMs": number("纯文字合并等待", "毫秒", 250, 0, hint="群内 @ 或直接回复时生效。等待越短，连发越容易分成多轮。私聊和媒体沿用原设置。", scope="groups"),
        "shortContext": flag("长对话自动换新会话", "按上一轮最后一次推理的输入量判断。保留近期安全文字，按现有开关读取群聊背景和画像。媒体追问可延后切换，旧记录不删除。"),
        "contextBudget": number("换新会话阈值", "Token", 60_000, 1),
        "carryTurns": number("换新时保留对话", "轮", 4, 0, hint="新会话、换模型或迁移后，按同一成员和人格衔接近期安全问答。填 0 不带旧问答。恢复文本合计不超过 64 KiB。"),
        "archive": flag("本地对话存档", "长期保存本人提问和已发送成功的安全文字回答。群聊按成员和人格隔离，私聊另存。关闭后保留旧档，暂停读写和整理。"),
        "longDigest": flag("长期话题和约定", "后台用低档模型整理。群内所有人可以参考本群摘要，私聊只在原私聊使用。只处理存档开启后的安全问答。"),
        "growth": flag("琪露诺的成长与习惯", "只积累表达方式，区分全局和本会话。不会改变身份或权限，也不会影响慧音。"),
        "digestTurns": number("合并整理", "轮", 10, 1, hint="首次攒足这些新问答即可整理。整理会使用模型额度，不回填导入的旧消息。"),
        "digestMinutes": number("整理间隔", "分钟", 60, 1, hint="距上次至少相隔此时长。低频会话等到最早一轮满此时长也会整理。"),
    },
    "diary": {
        "diaryMoments": flag("记录自己的活动", "记录琪露诺完成了哪类活动、次数和本地固定词表的去标识题材。可按群或好友单独关闭，不记录聊天原文、名字、图片和画像。"),
        "diaryDetails": flag("提炼具体小事", "默认关闭，仅限唯一管理员本人开启。开启后，仅对管理员本人与机器人的私聊（且该私聊已开启「记录自己的活动」）中的非敏感直接对话（含琪露诺自己的安全文字回复）与单人绘图、改图画题，用低档模型提炼并独立复核一句去标识的纯中文短事，方便日记与追问写出具体经过。绝不涉及群聊、其他好友、合照、引用消息、人名、账号或图片。", "global", default=False),
        "diaryAuto": flag("自动写作和小结", "灵感够了就等一会儿再挑题。北京时间 22:30 收小结，白天还没决定时再想一次。可以留白。", "global"),
        "diaryNotify": flag("私聊投稿", "每天最多主动发一篇给管理员。开启后，网页追问得到新稿也会私发。主动私聊追问仍在原会话答复。", "global"),
        "diaryCommand": flag("私聊审稿指令", "仅机器人管理员好友私聊可用。关闭后仍可在管理台审稿。", "global"),
        "diaryFollow": flag("日记追问", "在私藏本或私聊里选话题。她只看这一页的原稿、当天活动、固定词表题材与去标识小事卡片，自行决定要不要补写。", "global"),
        "diaryPublic": flag("逐篇公开到博客", "管理员私聊直接引用当前完整稿回复「公开」，或在私藏本预览后确认。关闭后仍可私藏、核对和撤稿，需连接日记接口。", "global"),
        "diarySingle": number("单条灵感触发", "分", 8, 1, hint="合照 8 分，绘图与改图 5 分，音视频 4 分，读图 3 分，普通接话每天合计 1 分。", scope="global"),
        "diaryTotal": number("累计灵感触发", "分", 12, 1, hint="单条或累计任一达标即可。是否写由琪露诺决定。", scope="global"),
        "diaryWait": number("提笔前至少等", "分钟", 15, 0, hint="从下一次安排起生效，最晚在睡前整理时判断。", scope="global"),
        "diaryJitter": number("额外随机等待", "分钟", 45, 0, hint="在基础等待上随机增加零到所填分钟数。填零表示不额外等待。", scope="global"),
    },
    "history": {
        "history": flag("读取近期群聊", "仅在普通群提问时附上同群经过过滤的近期文字。", "groups"),
        "historyCount": number("最多附带", "条", 20, 1, hint="修改后使用新聊天会话，旧记录不删除。", scope="groups"),
    },
    "search": {
        "search": flag("聊天联网检索", "允许聊天模型搜索和读取公开网页。音视频直链、维护检索另行处理。"),
        "webBrowse": flag("公开网页与订阅源", "需开启聊天联网检索。支持阅读、点击、站内搜索、筛选、翻页、截图和 RSS。公开内容与提问会交给模型，不登录，不提交普通表单。"),
        "namedFeeds": flag("按名称查询订阅", "需开启聊天联网检索。仅能读取「订阅管理」中向本会话开放的来源，不定时推送。"),
        "webIdle": number("页面空闲保留", "分钟", 5, 1, 15, hint="仅本人在同一会话继续。为限制浏览器内存，最长保留 15 分钟，繁忙时可能提前释放。"),
        "webQuiz": flag("网页答题", "需开启聊天联网检索。仅明确要求才按当前人格作答，支持指定卷别和无尽模式。群内结果和截图对全群可见。", default=False),
        "webQuizSubmit": flag("趣味测验署名交卷", "默认关闭。开启网页答题并允许交卷后，向原站提交答案，交卷时署名 Cirno，昵称和成绩可能公开。关闭后仅在页面内作答。", default=False),
        "blogDirect": flag("博客公开内容直读", "需开启聊天联网检索并配置站点。支持直接发送或引用公开文章、瞬间链接。配置日记作者和标签后，也能直接问最近公开了什么。"),
    },
    "voiceTab": {
        "readAloud": flag("手动转语音入口", "关闭后管理员也不能手动转语音。开启时仍遵守原有群权限。"),
        "spokenReply": flag("自动语音入口", "仅允许已开启自动语音的群。概率、冷却和群成员权限在「人格与权限」的语音设置中调整。", "groups"),
        "switchRole": flag("允许群内切换人格", "仅机器人管理员可操作，管理台始终可切换。", "groups"),
        "switchOwnerDm": flag("允许管理员私聊切换人格", "管理员私聊发送「切换人格」，只改变自己的私聊。其他好友由管理台指定。", "global"),
    },
    "agency": {
        "agencyPause": flag("全局暂停自主行动", "即使单个会话已开启，也暂停主动接话和本页所有自主调用。普通问答、原插件指令和其他独立任务照常。", "global", default=False),
        "agency": flag("自主决策", "允许使用本页单独开启的能力。关闭时仍沿用原本的问答和主动接话规则。", default=False),
        "agencyAssist": flag("提问时自主补查", "只在自然聊天中按需查证。需开启本轮意图判断和插件意图识别，不改变原指令和确认要求。", default=False),
        "agencyWeb": flag("提问时查公开资料", "默认只查内置话题。需开启联网检索和公开网页，不传聊天原文、账号或附件。", default=False),
        "agencyWebTerms": flag("提问时自主拟词", "需开启「提问时查公开资料」。她会按本轮提问生成脱敏搜索词，经本地过滤和独立复核后才联网。", default=False),
        "agencyFeed": flag("提问时查订阅", "只读当前群或当前好友获准的来源。仍须开启联网检索和按名称读取订阅。", default=False),
        "agencyMedia": flag("提问时参考图片", "只看本轮已核验的图片，包括本会话引用和已展开转发中的图片。需开启识图。", default=False),
        "agencyForward": flag("提问时查合并转发", "只按需读取本轮直接附带或同一会话明确引用的合并转发。只给模型脱敏短句，不带发言人信息。需开启合并转发。", default=False),
        "agencySteps": number("每轮最多查几次", "次", 2, 1, hint="每次只读查询都计数，失败也计入。不会自动重试同一个来源。"),
        "agencyWebLimit": number("其中公开资料", "次", 1, 1, hint="相同搜索词不重复查询。首次判断同时拟词。独立复核会消耗模型用量，未通过不联网。"),
        "agencyFeedLimit": number("其中订阅来源", "个", 1, 1, hint="每个已授权来源只读一次。"),
        "agencyMediaLimit": number("其中图片", "张", 1, 1, hint="每次只看一张。已查看的图片不重复选取。"),
        "agencyForwardLimit": number("其中合并转发", "份", 1, 1, hint="只在被唤起时使用。主动接话不展开转发。"),
        "agencySeconds": number("每轮等待时间", "秒", 45, 1, 120, hint="覆盖全部自主判断和工具查询。为防止占住聊天队列，最长 120 秒。超时跳过补查，主动接话保持安静。"),
        "agencyActive": flag("主动时自主选择", "只在已单独开启「主动接话」的普通群生效。可以选择下列一种动作，也可以保持安静。", "groups", default=False),
        "agencyVolume": flag("按消息量触发判断", "开启后按有效消息条数随机触发，替代时间间隔。保留原作息、话题保鲜和参考条数。", "groups", default=False),
        "agencyEvery": number("平均每隔多少条判断", "条", 200, 1, hint="只在按消息量触发时使用。达到触发条件仍可以沉默。", scope="groups"),
        "agencyCooldown": number("两次判断最短间隔", "分钟", 10, 0, hint="只限制自主接话。选择沉默也重新计时，填 0 不追加冷却。", scope="groups"),
        "agencyStale": number("允许后续新消息", "条", 2, 0, hint="判断期间超过此条数就不发送。撤回、切换人格或被禁言会立即作废。", scope="groups"),
        "agencyText": group_opt_in("允许读取近期脱敏文字", "按群单独授权。把未点名的近期短句、匿名发言顺序和回复关系交给模型。仅本轮临时使用，不写入档案或日记。关闭只看话题标签。"),
        "agencyRows": number("近期短句最多参考", "条", 10, 1, hint="取主动接话窗口内仍新鲜的消息。", scope="groups"),
        "agencyPhotos": group_opt_in("允许主动看图", "仅在本群获准参考近期文字且识图开启时，可以按需读取同一窗口的图片。不会主动展开转发或读取群文件。"),
        "agencyPlay": flag("允许接梗", "可接轻松的玩笑，求助、隐私和争执仍会避开。", "groups", default=False),
        "agencySay": flag("主动发文字", "允许不带引用发一句短话。主动引用可单独设置。", "groups", default=False),
        "agencyQuote": flag("主动引用回复", "仅引用本群当前窗口里经过过滤、仍然有效的一条消息。", "groups", default=False),
        "agencyWords": number("主动文字长度", "字", 48, 1, hint="适用于主动发文字和引用回复。", scope="groups"),
        "agencyReact": flag("给消息贴表情", "仅给本群窗口内的消息贴一个普通 QQ 表情。慧音不贴。", "groups", default=False),
        "agencySticker": flag("主动发表情包", "仅琪露诺可用。沿用自动配图开关、概率、张数与冷却，未匹配就不发。", "groups", default=False),
        "agencyPublic": group_opt_in("主动查公开资料", "默认只查内置话题。需开启联网检索和公开网页，不传群聊原文或图片。"),
        "agencyPublicTerms": group_opt_in("主动接话自主拟词", "需开启「主动查公开资料」。仅按本群已授权的话题生成脱敏搜索词，经本地过滤和独立复核后才联网。"),
        "agencySources": group_opt_in("主动查本群订阅", "仅查询已对本群开放的来源，需开启联网检索和订阅读取。不会定时推送订阅。"),
    },
    "ambient": {
        "ambient": group_opt_in("主动接话", "醒着时偶尔留意本群。本机汇总未点名的发言，默认只给模型话题和气氛。额外的文字和图片须在「自主决策」单独授权。看不懂就不插话。需开启自然聊天和群聊上下文。"),
        "wakeStart": clock("最早起床", 8 * 60, "按北京时间每天随机起床。把两个起床时间设成一样，就会准时醒来。"),
        "wakeEnd": clock("最晚起床", 10 * 60),
        "sleepAt": clock("休息时间", 23 * 60, "休息后停止主动接话，不影响直接提问。可设在次日凌晨。"),
        "glanceMin": number("最短查看间隔", "分钟", 20, 1, hint="间隔到期后等到话题合适再判断。没有新话题就继续等，模型判断后才重新计时。", scope="groups"),
        "glanceMax": number("最长查看间隔", "分钟", 60, 1, scope="groups"),
        "glanceFew": number("最少参考", "条", 10, 2, hint="从醒来开始算，条数不够就等。同一话题至少有两条线索才考虑接话。", scope="groups"),
        "glanceMany": number("最多参考", "条", 20, 2, hint="随机取最近若干条。主动判断单列为系统用量。", scope="groups"),
        "glanceFresh": number("话题保鲜时间", "分钟", 5, 1, hint="超过这段时间没人接话就不再插话。", scope="groups"),
    },
    "groupEvents": {
        "groupEssence": flag("群精华查询", "在普通群按页查看、搜索本群精华。只向原群发送过滤后的文字摘录，不显示作者或操作人，不交给模型或存入档案。与群事件提醒分开控制。", "groups"),
        "groupTitle": flag("群称号识别", "普通群聊天可参考发言人、明确 @ 或直接引用成员的本群专属头衔。默认开启，可按群关闭。称号原文在本地回填，模型只看对象、状态和概括主题。不写入画像或长期档案，不额外祝贺。", "groups"),
        "liftReply": group_opt_in("解禁发言", "机器人被禁言时始终停发。明确解禁或禁言到期后，可以按当前人格说一句。"),
        "liftDelay": number("解禁后等待", "秒", 5, 0, hint="等待时再次被禁言会取消本次发言。", scope="groups"),
        "eventWatch": group_opt_in("群事件感知", "需要时 @ 我问「查询群事件」。只在内存里记本群每类事件最近一次的时间，不记人名。可单独开启，不主动发言。"),
        "eventWindow": number("事件保留时间", "分钟", 10, 1, hint="到期、切换人格或重启后不再回忆。", scope="groups"),
        "eventReply": group_opt_in("群事件反应", "主动回应下面选中的事件。与群事件感知共用事件类型，可各自开关。"),
        "eventJoin": flag("新人入群", "向刚入群的新成员打个招呼。", "groups"),
        "eventPoke": flag("戳一戳", "只在机器人被戳时回应。", "groups"),
        "eventHonor": flag("群荣誉与头衔", "祝贺获得群荣誉或专属头衔的成员。", "groups"),
        "eventAdmin": flag("群管理变动", "感知管理员任免，不点名。", "groups", default=False),
        "eventCooldown": number("群事件冷却", "秒", 120, 0, hint="同一群内的事件共用冷却，解禁发言单独控制。", scope="groups"),
    },
    "slang": {
        "slang": group_opt_in("热梗查询", "需开启自然聊天和联网检索。只在明确问梗时，把过滤后的单个词发给公开梗库。"),
        "slangCooldown": number("查询冷却", "秒", 30, 0, hint="同一群共用。查不到或梗库暂不可用时，直接说明情况。", scope="groups"),
    },
    "repeat": {
        "repeat": flag("自动复读", "连续两位不同成员发送同一句安全纯文字后跟读一次。", "groups"),
        "repeatGap": number("相邻消息间隔上限", "秒", 300, 1, scope="groups"),
        "repeatCooldown": number("每群冷却", "秒", 10, 1, scope="groups"),
    },
    "portraits": {
        "profiles": flag("人物画像", "关闭后不采集、不自动总结，也不向聊天或绘图提供画像。保留已有资料，管理台仍可管理。"),
        "learn": flag("自动更新画像", "关闭后仅使用已有画像。"),
        "passive": flag("统计未 @ 的有效文字", "关闭后只从直接与机器人聊天的内容更新。", "groups"),
        "threshold": number("七天内建档门槛", "条", 20, 1, hint="直接聊天仍可首次建档。", scope="groups"),
        "batch": number("合并总结条数", "条", 25, 1, hint="低频发言仍会在等待一小时后合并总结。"),
    },
    "stickersTab": {
        "emoji": flag("自动发表情", "在琪露诺的群聊和好友私聊中按标题和标签配图。分条回复只抽一次，慧音不发。"),
        "chance": number("触发概率", "%", 25, 0, 100, "抽中且匹配成功才会发送。"),
        "window": number("滚动时间窗口", "秒", 60, 1),
        "burst": number("窗口内最多发送", "张", 2, 1, hint="每个群、每个私聊分别限频。"),
        "stickerRequests": flag("主动索图", "允许有聊天权限的成员向琪露诺要表情。独立限频，不受自动配图概率影响。慧音不发表情。"),
        "requestWindow": number("索图滚动窗口", "秒", 60, 1, hint="每个群、每个私聊分别计算。"),
        "requestBurst": number("窗口内最多索取", "张", 2, 1, hint="按实际发图张数计，不占自动配图次数。"),
        "collect": flag("QQ 添加表情", "仅机器人管理员可手动收录。普通群和设置群中，引用本群单张非闪照图片，明确 @ 机器人发送「存表情包」或「添加表情」。好友私聊随图发送「公开添加表情」。未指定名称时，模型会看图取名（动图抽帧），失败不发布。私聊可用「公开添加表情：标题」直接命名。图片和名称会公开同步到博客，关闭不影响管理台图库。"),
    },
    "drawing": {
        "draw": flag("绘图", "关闭后停止接收本会话的新订单。已有订单仍可查进度和取消。"),
        "edit": flag("允许改图", "可使用本轮或同一会话引用的原图。"),
        "portraitDraw": flag("点名绘图与合照", "仅依据本群成员的匿名特征构图。", "groups"),
        "drawTimeout": number("绘图超时", "分钟", 10, 1, hint="从开始生成时计时，不含排队。超时会停止本单，不扣绘图次数。"),
        "drawProgress": number("进度提醒间隔", "分钟", 2, 0, hint="绘图时引用原消息提醒已用时间。填 0 关闭，间隔达到或超过超时时间也不提醒。"),
        "queue": number("全局最多等待", "单", 10, 0, hint="不含正在生成的一单。每人仍限一单，调低不清空旧队列。", scope="global"),
        "priority": flag("管理员优先排队", "只影响新入队的管理员订单，正在生成的订单不会中断。", "global"),
    },
    "vision": {
        "vision": flag("聊天识图", "控制普通聊天对图片的读取。改图、收表情由各自的开关控制。"),
        "forward": flag("展开合并转发", "包含嵌套转发的文字与图片。"),
        "gifFrames": number("动图最多抽取", "帧", 12, 1, hint="填 1 只看首帧。"),
    },
    "media": {
        "sound": flag("语音与音频文件", "处理直接发送或同会话引用的语音、音频文件。"),
        "video": flag("视频文件", "包含本轮视频和同会话引用的视频及原声。"),
        "directLink": flag("公开音视频直链", "访问公开媒体地址，沿用原有网络和大小限制。"),
        "bili": flag("哔哩哔哩视频", "含公开链接、短链和分享卡片。"),
        "clips": number("单轮最多读取", "段", 2, 1),
        "minutes": number("单轮合计时长", "分钟", 20, 1, hint="按发送顺序使用。超出时会说明实际读取范围。"),
        "frames": number("每段视频抽帧", "帧", 24, 1),
    },
    "skland": {
        "skland": flag("森空岛指令", "好友只操作自己的绑定。关闭后不改变自动任务和报告，仍可在私聊解除自己的绑定。"),
        "sklandBind": flag("好友扫码绑定", "已授权的好友可在私聊扫码绑定或换绑。不会共享管理员的游戏账号。", "friends"),
        "sklandAuto": flag("好友自动签到", "还需开启每日签到总开关。首次绑定立即尝试一次，之后按本人选定的北京时间签到。", "friends"),
        "sklandReport": flag("好友签到报告", "还需开启签到报告总开关。结果仅私聊本人，不影响绑定通知或手动查询。", "friends"),
    },
    "netease": {
        "netease": flag("网易云指令", "好友还须在白名单中，只可查询分给自己的账号。整批手动签到只限管理员。"),
        "neteaseReport": flag("接收分配的报告", "按最终收件人的私聊设置生效。还需分配账号并开启签到报告总开关，与指令白名单无关。", "friends"),
    },
    "power": {"power": flag("电费指令", "只控制指令，不改变绑定、定时采集和低余额提醒。")},
    "usage": {
        "balance": flag("QQ 查询额度", "只允许成员查看自己的剩余额度及卡数。"),
        "artBalance": flag("QQ 查询绘图额度", "控制成员查询自己今日绘图余额的入口，不影响画图时的限额检查。"),
        "redeem": flag("QQ 使用重置卡", "只控制兑换入口，关闭不影响已持有的卡片。"),
        "cardNotice": flag("发卡时通知", "好友只私聊，非好友只在已核对的共同群通知。", "global"),
    },
    "admin": {
        "groupSettings": flag("群内自然语言调参", "仅机器人管理员可在本群 @ 或直接回复机器人。所有调整均先预览，五分钟内在本群确认才生效。不能更改管理入口或授权。", "groups"),
        "groupSuggestions": flag("群友建议自动提 Issue", "群友 @ 或回复机器人发送「提建议 内容」后才进入匿名复核，查重通过后提交本项目公开仓库。管理员在群里就 @，否则私聊。还需开启 GitHub 新建 Issue 和 QQ 维护入口。", "groups"),
        "issueBudget": number("自动提单每日上限", "条", 0, 0, hint="填 0 不设每日上限。群友建议和重复故障共用，每轮最多一条并查重，按北京时间自然日统计。手动发单不计入。", scope="global"),
        "faultIssues": flag("重复故障自动提 Issue", "仅上报重复出现的固定故障类型，不附日志、对话或账号。需要 GitHub 新建 Issue 和 QQ 维护入口。", "global"),
        "selfReview": flag("寺子屋 · 自审部署", "管理员明确同意开工后，隔离测试和独立复核通过才会自动部署。风险或结论不明时转人工。旧候选不追认。", "global", default=False),
        "friendNotice": flag("好友申请通知", "关闭后不再私发新申请，未处理的旧申请仍可在有效期内处理。", "global"),
        "restart": flag("QQ 重启指令", "仅限原有管理员。关闭后不影响宿主机管理。", "global"),
        "maintenance": flag("QQ 维护入口", "控制管理员私聊、设置群、群内调参与待办确认。关闭时也停用自动提单，网页维护仍可用。", "global"),
        "githubIssues": flag("GitHub · 新建 Issue", "需开启 QQ 维护入口和专用应用授权。手动发单限管理员好友私聊，核对预览后可投本项目或另行绑定的私有项目。自动提单还受建议与故障开关控制，只投本项目的公开仓库。", "global", default=False),
        "workshopNotes": flag("自动写工房手记", "仅对新部署生效。GitHub 确认公开后，用本次公开代码增量写一条手记。隐私复核未通过就不发布。关闭后保留已有手记。", "global"),
    },
}

# Only changes to the context or tool boundary rotate a model conversation.
ISOLATE = {"history", "historyCount", "profiles", "search", "blogDirect", "forward", "vision",
           "archive", "longDigest", "growth",
           "sound", "video", "bili", "directLink"}


def fields(pages=PAGES):
    return {k: v for page in pages.values() for k, v in page.items()}


# The host can append data to existing pages. This format never designates
# executable code, URLs, paths, HTML, permissions, or a new menu entry.
REGISTRY = "feature-catalog.json"
REGISTRY_LIMIT = 64 * 1024
# Numeric settings must round-trip exactly through the console and JSON.
MAX_SAFE_INTEGER = (1 << 53) - 1
EXT_KEY = re.compile(r"ext[A-Z][a-zA-Z]{1,28}")


def catalog(rows, *, previous=()):
    def label(value):
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())

    def plain(value, length):
        return (isinstance(value, str) and 0 < len(value) <= length and value == value.strip()
                and re.fullmatch(r"[一-鿿A-Za-z0-9 ，。；、（）·%]+", value)
                and not re.search(r"[0-9]{5}|[a-zA-Z0-9]{20}", value))

    if not isinstance(rows, list) or len(rows) > 64:
        raise Invalid("管理台声明应为列表，最多 64 项")
    pages = {page: dict(items) for page, items in PAGES.items()}
    keys = {key.casefold() for key in fields()}
    titles = {label(item["title"]) for item in fields().values()}
    for row in rows:
        required = {"page", "key", "title", "scope"}
        numeric = required | {"default", "min", "unit"}
        if not isinstance(row, dict) or set(row) - {"hint"} not in (
                required, numeric, numeric | {"max"}, numeric | {"max", "limit"}):
            raise Invalid("管理台声明字段不完整或含额外字段")
        page, key, title, scope = (row[k] for k in ("page", "key", "title", "scope"))
        if not isinstance(page, str) or page not in pages or page in ("admin", "diary"):
            raise Invalid("请选择已有的普通功能页")
        if not isinstance(key, str) or not EXT_KEY.fullmatch(key):
            raise Invalid("新设置键须用 ext 加大写字母开头的英文名称")
        if scope not in ("both", "groups", "friends", "global"):
            raise Invalid("管理台声明的范围无效")
        hint = row.get("hint", "")
        if (not plain(title, 24) or len(label(title)) < 2
                or hint != "" and not plain(hint, 80)):
            raise Invalid("请使用简短的纯文字标题和说明")
        if key.casefold() in keys or label(title) in titles:
            raise Invalid("管理台设置键或标题重复，请复用原控件")
        if "default" in row:
            low, value, high = row["min"], row["default"], row.get("max")
            unit = row["unit"]
            if (type(low) is not int or type(value) is not int or not 0 <= low <= value <= MAX_SAFE_INTEGER
                    or not plain(unit, 6) or ("max" in row and (
                        type(high) is not int or not low < high <= MAX_SAFE_INTEGER or high < value))):
                raise Invalid("管理台数值需注明单位，范围和默认值须为有效整数")
            # Only unchanged entries from the original bounded catalog can keep
            # the old format. New entries are checked again just before deploy.
            legacy = high is not None and "limit" not in row and high <= 10_000 and row in previous
            if not legacy:
                if unit == "%":
                    if (low, high) != (0, 100) or "limit" in row:
                        raise Invalid("概率必须使用 0 到 100 的百分比范围")
                elif high is not None:
                    if row.get("limit") != "resource" or not label(hint):
                        raise Invalid("普通参数请省略 max 并用 count 读取。必要资源上限须声明 limit 为 resource 并用 hint 说明原因")
            field = number(title, unit, value, low, high, hint, scope)
        else:
            field = flag(title, hint, scope)
        pages[page][key] = field
        keys.add(key.casefold())
        titles.add(label(title))
    return pages


def registry(path):
    source = path.with_name(REGISTRY)
    try:
        with source.open("rb") as handle:
            raw = handle.read(REGISTRY_LIMIT + 1)
        if len(raw) > REGISTRY_LIMIT:
            raise ValueError
        rows = json.loads(raw)
        return catalog(rows, previous=rows), hashlib.sha256(raw).hexdigest() if rows else ""
    except FileNotFoundError:
        return PAGES, ""
    except (Invalid, ValueError, RecursionError, OSError) as exc:
        raise Invalid("功能目录异常，请核对后再保存", 503) from exc


def check(items, schema, scope, *, stored=False):
    if not isinstance(items, dict):
        raise Invalid("无效的设置格式")
    for key, value in items.items():
        field = schema.get(key)
        # A rollback can retire a field just after a successful save. Keep its
        # value dormant. Requests can never create or change an unknown field.
        if (stored and not field and EXT_KEY.fullmatch(key)
                and (type(value) is bool or type(value) is int and 0 <= value <= MAX_SAFE_INTEGER)):
            continue
        if not field or scope != "global" and field["scope"] not in ("both", scope):
            raise Invalid("此设置不适用于所选范围")
        if field.get("groupOnly") and scope != "groups" and value is not False:
            raise Invalid("请在按群聊中单独开启此功能")
        if type(value) is not type(field["default"]):
            raise Invalid("请填写有效的开关或整数")
        # The browser and JSON must round-trip the exact integer.
        if type(value) is int and not field["min"] <= value <= field.get("max", MAX_SAFE_INTEGER):
            raise Invalid("请检查数值范围")


def read(path, data, pages=None):
    if pages is None:
        pages, _ = registry(path)
    if not path.exists():
        return dict(version=1, revision=0, bot=data["bot"], owner=data["owner"], defaults={},
                    groups={}, friends={}, epochs=dict(groups={}, friends={}))
    try:
        book = json.loads(path.read_bytes())
        if (book["version"] != 1 or type(book["revision"]) is not int
                or book["bot"] != data["bot"] or book["owner"] != data["owner"]):
            raise Invalid("机器人身份或配置版本已变化，请先核对", 409)
        schema = fields(pages)
        check(book["defaults"], schema, "global", stored=True)
        for scope in ("groups", "friends"):
            for row in book[scope].values():
                check(row, schema, scope, stored=True)
            if not isinstance(book["epochs"][scope], dict):
                raise ValueError
        return book
    except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
        raise Invalid("设置文件不可用，未覆盖原文件", 503) from exc


def write(path, book):
    raw = json.dumps(book, separators=(",", ":")).encode()
    if len(raw) > 1024 * 1024:
        raise Invalid("单独设置过多，请先清理不再使用的规则")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = type(path)(f.name)
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def preferences(path, data):
    pages, version = registry(path)
    book = read(path, data, pages)
    if version:
        book["catalogVersion"] = version
    return book, pages


def update(path, data, body):
    return locked_update(path, _update, data, body)


def locked_update(path, action, data, body):
    # The web process and the trusted host share the same directory inode
    # even across atomic replacement of features.json. Check revision inside.
    if os.name != "posix":
        return action(path, data, body)
    import fcntl
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return action(path, data, body)
    finally:
        os.close(fd)


FEED_OPS = ("feedList", "feedPreview", "feedSave", "feedDelete")


def feed_row(row):
    if (not isinstance(row, dict) or set(row) != {"name", "kind", "address", "enabled", "groups", "friends"}
            or type(row["enabled"]) is not bool
            or not isinstance(row["name"], str) or not re.fullmatch(r"[\w一-鿿][\w一-鿿 ·-]{0,47}", row["name"])
            or row["name"] != " ".join(row["name"].split())):
        raise Invalid("名称请用文字、数字、空格、中点、横线或下划线，最多 48 个字符")
    feed_address(row)
    for key in ("groups", "friends"):
        entries = row[key]
        if (not isinstance(entries, list)
                or not all(isinstance(i, str) and re.fullmatch(r"[1-9][0-9]*", i) for i in entries)
                or len(set(entries)) != len(entries)):
            raise Invalid("请检查开放范围")
    return row


def feed_address(row):
    address = row.get("address")
    if (row.get("kind") not in ("rss", "rsshub") or not isinstance(address, str)
            or not address.startswith("https://" if row["kind"] == "rss" else "/")
            or not 1 < len(address) <= 2048 or not address.isprintable() or any(c.isspace() for c in address)):
        raise Invalid("请填写公开 HTTPS 订阅地址或支持的本机路由")


def feed_key(name):
    return unicodedata.normalize("NFKC", name).casefold()


def feed_book(path, data):
    if not path.exists() and not path.is_symlink():
        return dict(version=1, revision=0, bot=data["bot"], owner=data["owner"], rows=[])
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError
        book = json.loads(path.read_bytes())
        if (not isinstance(book, dict) or set(book) != {"version", "revision", "bot", "owner", "rows"}
                or type(book["version"]) is not int or book["version"] != 1
                or type(book["revision"]) is not int or not 0 <= book["revision"] < MAX_SAFE_INTEGER
                or not isinstance(book["rows"], list)
                or len({feed_key(feed_row(row)["name"]) for row in book["rows"]}) != len(book["rows"])):
            raise ValueError
    except (Invalid, TypeError, OSError, ValueError, RecursionError) as err:
        raise Invalid("订阅配置不可用，已保留原文件", 503) from err
    if (book["bot"], book["owner"]) != (data["bot"], data["owner"]):
        raise Invalid("订阅所属账号已变化，请先核对", 409)
    return book


def feeds(path, data, body, probe):
    if body.get("bot") != data["bot"] or body.get("owner") != data["owner"]:
        raise Invalid("身份已变化，请刷新", 409)
    base = {"op", "bot", "owner"}
    op = body.get("op")
    if op == "feedList" and set(body) == base:
        return feed_book(path, data)
    if op == "feedPreview" and set(body) == base | {"kind", "address"}:
        feed_address(body)
        return probe(body["kind"], body["address"], True)
    keys = base | {"revision", "original"}
    if (op not in ("feedSave", "feedDelete") or not isinstance(body.get("original"), str)
            or type(body.get("revision")) is not int
            or set(body) != (keys | {"row"} if op == "feedSave" else keys)):
        raise Invalid("请先核对订阅和版本")
    if op == "feedSave":
        row = feed_row(body["row"])
        # Validate against the reader's route list without contacting the source.
        old = next((x for x in feed_book(path, data)["rows"] if x["name"] == body["original"]), None)
        if not old or any(row[k] != old[k] for k in ("kind", "address")):
            probe(row["kind"], row["address"], False)
    return locked_update(path, _save_feed, data, body)


def _save_feed(path, data, body):
    book = feed_book(path, data)
    if book["revision"] != body["revision"]:
        raise Invalid("订阅已被修改，请刷新订阅后重试", 409)
    rows = book["rows"]
    index = next((i for i, r in enumerate(rows) if r["name"] == body["original"]), None)
    if index is None and (body["original"] or body["op"] == "feedDelete"):
        raise Invalid("找不到原订阅，请刷新订阅", 409)
    if body["op"] == "feedDelete":
        rows.pop(index)
    else:
        row = body["row"]
        if any(feed_key(r["name"]) == feed_key(row["name"]) and i != index for i, r in enumerate(rows)):
            raise Invalid("已有同名订阅，请更换名称", 409)
        for kind in ("groups", "friends"):
            if not set(row[kind]).issubset({item["id"] for item in data[kind]}):
                raise Invalid("只能选择当前好友或群聊，请刷新名单", 403)
        if index is None:
            rows.append(row)
        else:
            rows[index] = row
    book["revision"] += 1
    write(path, book)
    return book


def validate_rhythm(book, scope, target):
    # A global edit must not invalidate an existing partial group override.
    common = {k: item["default"] for k, item in PAGES["ambient"].items()}
    common.update(book["defaults"])
    groups = book["groups"]
    overrides = [groups.get(target, {})] if scope == "groups" else [{}, *groups.values()]
    for row in overrides:
        vals = {**common, **row}
        if vals["wakeStart"] > vals["wakeEnd"] or vals["wakeStart"] <= vals["sleepAt"] <= vals["wakeEnd"]:
            raise Invalid("最早起床不能晚于最晚起床，休息时间须在起床时段之外。请同时核对各群单独设置。")
        if vals["glanceMin"] > vals["glanceMax"] or vals["glanceFew"] > vals["glanceMany"]:
            raise Invalid("查看间隔或参考条数的下限超过了上限，请同时核对各群单独设置。")


def _update(path, data, body):
    book, pages = preferences(path, data)
    body = dict(body)
    version = book.pop("catalogVersion", "")
    if body.pop("catalogVersion", "") != version:
        raise Invalid("插件目录已更新，请刷新名单后重试", 409)
    if (body.get("bot") != book["bot"] or body.get("owner") != book["owner"]
            or type(body.get("revision")) is not int or body["revision"] != book["revision"]):
        raise Invalid("设置已更新，请重新加载后再修改", 409)
    if set(body) != {"bot", "owner", "revision", "scope", "id", "page", "values"}:
        raise Invalid("请求字段不完整")
    page, scope, target = (body[k] for k in ("page", "scope", "id"))
    if not isinstance(page, str) or page not in pages or scope not in ("global", "groups", "friends"):
        raise Invalid("请选择有效功能和范围")
    if not isinstance(target, str):
        raise Invalid("请选择有效对象")
    if scope == "global":
        if target:
            raise Invalid("全局设置不指定对象")
        old = book["defaults"]
    else:
        if target not in {r["id"] for r in data[scope]} and not (
                body["values"] == {} and target in book[scope]):
            raise Invalid("只能为当前好友或群聊设置，请刷新名单", 403)
        old = book[scope].get(target, {})
    schema, values = pages[page], body["values"]
    check(values, schema, scope)
    after = {k: v for k, v in old.items() if k not in schema}
    after.update(values)
    if old == after:
        return dict(book, catalogVersion=version) if version else book
    book["revision"] += 1
    if scope == "global":
        book["defaults"] = after
    elif after:
        book[scope][target] = after
    else:
        book[scope].pop(target, None)
    if page == "ambient":
        validate_rhythm(book, scope, target)
    # Retire only group chat threads that could contain the previous titles.
    # Changing this setting must not invalidate social reminders or private chats.
    if old.get("groupTitle") != after.get("groupTitle"):
        titles = book["epochs"].setdefault("titles", {})
        if scope == "global":
            titles["global"] = book["revision"]
        else:
            titles.setdefault("groups", {})[target] = book["revision"]
    if old.get("groupEssence") != after.get("groupEssence"):
        queries = book["epochs"].setdefault("essence", {})
        if scope == "global":
            queries["global"] = book["revision"]
        else:
            queries.setdefault("groups", {})[target] = book["revision"]
    if page == "agency" or any(old.get(k) != after.get(k) for k in (
            "chat", "history", "pluginIntent", "intentTextConsent", "search", "webBrowse",
            "namedFeeds", "forward", "vision", "emoji", "chance", "burst", "window")):
        # Even a quick off/on must retire any pending decision. This counter
        # never rolls an unrelated model conversation or changes the group ACL.
        agency = book["epochs"].setdefault("agency", {})
        if scope == "global":
            agency["global"] = book["revision"]
        else:
            agency.setdefault(scope, {})[target] = book["revision"]
    if scope != "friends" and (page in {"ambient", "slang"}
                               or (page == "groupEvents" and any(
                                   old.get(k) != after.get(k) for k in schema
                                   if k not in ("groupTitle", "groupEssence")))
                               or any(old.get(k) != after.get(k) for k in ("chat", "history", "search"))):
        generations = book["epochs"].setdefault("social", {})
        if scope == "global":
            generations["global"] = book["revision"]
        else:
            generations.setdefault("groups", {})[target] = book["revision"]
    if any(old.get(k) != after.get(k) for k in ISOLATE):
        if scope == "global":
            book["epochs"]["global"] = book["revision"]
        else:
            book["epochs"][scope][target] = book["revision"]
    if registry(path)[1] != version:
        raise Invalid("插件目录已更新，请刷新名单后重试", 409)
    write(path, book)
    return dict(book, catalogVersion=version) if version else book
