"use strict";

// UI text lives here. Ranges, defaults and scope restrictions come from the API.
const ControlDesk = (() => {
  const sections = [
    ["聊天互动", ["chat", "voiceTab", "history", "portraits", "diary", "search", "repeat", "agency", "ambient", "groupEvents", "slang"]],
    ["媒体与绘图", ["drawing", "stickersTab", "vision", "media"]],
    ["签到与生活", ["skland", "netease", "power"]],
    ["用量与额度", ["usage"]],
    ["管理与安全", ["admin"]]
  ];
  const pages = {
    diary: ["琪露诺的日记", "notebookIcon", "翻看每天的小结，私藏日记，或逐篇确认公开为博客瞬间。", "私藏本"],
    chat: ["自然聊天", "bubble", "设置聊天入口和日常回复方式。好友私聊权限在「聊天人格」中管理。"],
    voiceTab: ["聊天人格", "voices", "按群聊、好友选择人格，管理好友的私聊问答权限。", "人格与权限"],
    history: ["群聊上下文", "people", "设定普通群里每次聊天可参考的近期消息。"],
    portraits: ["人物画像", "person", "群内画像按群和成员区分，好友私聊单独保存。", "画像管理"],
    search: ["联网检索", "globe", "管理公开网页、趣味测验和按需查询的订阅。"],
    agency: ["自主决策", "snow", "分别决定她能看什么、查什么，以及何时可以主动回应。"],
    ambient: ["主动接话", "theme-light", "设置起床和休息时间，决定多久留意一次群聊。"],
    groupEvents: ["禁言与群事件", "shield", "查询群精华和专属头衔，管理解禁发言、欢迎新人和群事件回应。"],
    slang: ["热梗查询", "search", "明确问梗时查阅公开释义，由河童工坊单独回复。"],
    repeat: ["群聊复读", "again", "设置跟读条件和冷却时间，同一轮只跟读一次。"],
    drawing: ["绘图与改图", "artwork", "管理新订单、绘图超时、进度提醒和排队规则。每人同时最多一单。"],
    stickersTab: ["表情包", "smile", "管理图库和标签，设置主动索图、聊天配图与手动收录。", "表情图库"],
    vision: ["识图与转发", "photo", "管理图片、动图和合并转发的读取。"],
    media: ["音频与视频", "film", "选择可读取的媒体来源，限制每轮处理量。"],
    skland: ["森空岛", "leaf", "好友独立扫码，各自签到。账号和结果不共享。", "白名单"],
    netease: ["网易云", "music", "网易云账号分配、签到计划、私聊报告和指令权限。", "白名单"],
    power: ["重庆大学电费", "bolt", "配置电费查询、定时采集与低余额提醒。", "白名单"],
    usage: ["模型用量", "chart", "查看用量和缓存命中率，管理聊天额度、绘图额度与重置卡。", "用量与额度"],
    admin: ["管理入口", "shield", "管理本群调参、GitHub Issue、寺子屋自审和工房手记。网页维护与管理员身份校验始终保留。"]
  };
  const tasks = {
    skland: [["每日签到", "全局总开关。好友按各自设定的时间签到，关闭后仍可按权限手动签到。"], ["签到报告", "全局总开关。只私发给相应账号的绑定人，不汇总给管理员。"]],
    netease: [["每日签到", "仅切换已绑定的 NCMM 每日签到计划，时间和参数保持不变。"], ["签到报告", "总开关。按账号分配私发新结果，未分配不发。重新开启不会补发旧报告。"]],
    power: [["自动采集", "按原时段刷新。关闭后可手动刷新，已有数据保留。"], ["低余额提醒", "按原订阅和阈值发送。关闭自动采集后，仅根据已有或手动刷新的数据判断。"]]
  };
  // Each entry has a short summary, access notes and rows of [action, guidance, ...examples].
  // Examples are literal text. This view never sends a command or changes settings.
  const guides = {
    "chat": [
      "群里 @ 提问，好友私聊直接说",
      "群里可以用 QQ 的 @ 功能选中机器人。手打名字需要开启「文字 @」，名字后加一个空格。设置群只回应机器人管理员。",
      ["系统提示","在「模型生成系统提示」设置全局默认，也可单独为群或好友调整。开启后每条 ⚙ 提示按接收方人格现写，命令、确认码和具体数据由程序填入。超时沿用原提示。森空岛、网易云和电费由河童工坊代为发送🔧，不使用聊天人格。"],
      ["插件意图识别","先在全局开启「允许模型判断本轮意图」。可以问「我还能让你动几回画笔」「上个月用电花了多少」。模型根据本轮脱敏文字选择功能，自然语言查本人额度、绘图进度、画像、签到和电费记录只私发本人。在群里明确发「查询额度」「绘图进度」或「查看画像」时，结果全群可见。想画图或答题请明确提出，无尽模式请给出题数，例如「做 5 题」。改设置、签到、发布等操作仍需原指令或确认。"],
      ["意图不明确时","说话风格的偏好直接当作聊天。分不清想用哪项功能时，机器人最多追问一次。两分钟内，私聊直接回答，群里由本人再次 @ 或回复这条追问。仍不清楚就不执行，请把对象和要做的事一起说完整。"],
      ["普通群聊","开启文字 @ 后，也能写 @Cirno、@9、@⑨、@上白泽慧音、@慧音 或 @Keine。","@琪露诺 你今天在忙什么？"],
      ["引用追问","开启免 @ 后，直接回复机器人即可。引用群友时仍要 @ 机器人。开头 @ 其他人会被视为找对方。","能再举个例子吗？"],
      ["对话档案","进入「查看档案」看琪露诺的成长档案。选择群聊或私聊，按人格查看长期记忆摘要和会话表达习惯。查看时不展示问答原文。"],
      ["手动整理","点击「手动整理」，选当前、多个或全部会话。先预览数量，确认后才会用现有模型整理，包括符合条件的迁移问答。已整理的内容不会重复累计。"],
      ["跨群复制","在「对话档案」里选来源群和目标群。退群后也可选「本地留档」。先预览匹配数量，再用管理台密码确认。已有内容优先，选同一对群可预览撤销。"],
      ["新成员自动补档","原群已退出且做过手动复制时，在「跨群复制」选用这对群，核对只归档选项，预览并验证密码。入群时和每 10 分钟核对成员。可暂停，也可撤销最近一批，撤销会暂停补档。"],
      ["档案迁移","可按群或私聊导出和导入，需再次验证密码。更换机器人 QQ 需确认重新绑定，成员 QQ 不变。长期整理开关、频率和恢复轮数在功能设置中管理。"],
      ["好友私聊","在「聊天人格 → 人格与权限」为好友单独开启私聊问答。私聊发送帮助指令，可查看自己有权限的功能。","/9 help"],
      ["管理会话","管理员私聊可新建、停止、查状态和列出会话。管理员在群里先 @ 机器人，也能新建或停止会话。","/9 new","/9 stop","/9 status","/9 ls"],
      ["切换与排队","管理员私聊用 /9 加会话编号切换会话，用 /9 jobs 查看后台任务。把问题接在 /9 fork 后可临时追问，接在 /9 queue 后可排队，接在 /9 takeover 后会将原任务转到后台。","/9 jobs"],
      ["选择模型","管理员私聊用 /9 model 查看可用模型。要为当前会话切换模型，发送 /9 model switch 加模型名。","/9 model"]
    ],
    "voiceTab": [
      "管理员在本群或自己的私聊切换人格",
      "群聊使用本群人格。好友私聊的人格与问答权限单独保存，在「人格与权限」中调整。",
      ["管理员私聊","直接发送指令，只切换你和机器人的私聊。省略名字会在琪露诺与慧音之间切换。其他好友的人格由管理台指定。","切换人格","切换人格 慧音","切换人格 琪露诺"],
      ["切换人格","仅机器人管理员可在群里操作。省略名字时，在琪露诺与慧音之间切换。","@琪露诺 切换人格","@琪露诺 切换人格 慧音","@琪露诺 切换人格 琪露诺"],
      ["私聊问答","选择「人格与权限 → 好友」，为指定好友开启问答并选择人格。未开通的普通好友不能通过私聊提问。"],
      ["手动转语音","引用本会话内不含敏感信息的短文字，最多 80 字。引用群友时需 @ 机器人，普通成员还需本群开放手动语音。","转语音","@琪露诺 转语音"],
      ["自动语音","在「人格与权限」选群，打开「语音设置」。仅琪露诺会按本群概率和冷却，在简短闲聊后补发语音。"]
    ],
    "history": [
      "提问时参考本群最近的文字",
      "仅普通群。每次提问都会按设置附带同群最近的有效文字，包括其他成员没有 @ 机器人的发言。",
      ["跟上话题","在群里提问即可。想指定哪一段，可以补充话题或时间。","@琪露诺 刚才大家在讨论什么？"],
      ["指定消息","想问某一句时，直接引用那条消息并 @ 机器人。","@琪露诺 这句话是什么意思？"],
      ["使用范围","近期文字会随提问交给聊天模型并计入用量。调整附带条数会开启新会话，保留旧记录。"]
    ],
    "portraits": [
      "查看本人画像，管理员按群维护",
      "群聊画像按群和成员分开，私聊另存。群里先 @ 机器人，查询结果在群内可见。查看他人或更改画像仅限机器人管理员。",
      ["查看本人","私聊直接发送，群聊先 @ 机器人。","查看画像","画像帮助"],
      ["指定群友","管理员可引用对方消息并 @ 机器人，再发「查看画像」。也可先 @ 机器人，再用 QQ 点名一位群友。","@琪露诺 查看画像"],
      ["更正内容","先指定目标。可更正称呼、兴趣、偏好、常聊话题或互动风格。填「恢复自动」让模型重新维护该项。","更正画像 称呼 小雪","更正画像 称呼 恢复自动"],
      ["清空画像","管理员可在「画像管理」选群、选人后操作。群里请先核对引用对象，清空后新发言可重新建档。","删除画像"]
    ],
    "diary": [
      "管理员私聊审稿，逐篇决定是否公开",
      "仅机器人管理员的好友私聊可以审稿。先打开最新稿，后续操作直接引用完整稿件。也可在「私藏本」核对该篇后操作。",
      ["查看与邀稿","查看最近一稿，或请琪露诺从当天的活动里挑一件来写。没有合适的素材时她可以留白。","/日记","/日记 写一篇"],
      ["查看原因与重试","在私藏本展开「未通过记录」。白天未能成稿时，可以点「重试一次」。打开自动写作后，若仍未成稿，22:30 会再试一轮。主动留白和已有稿件只收小结，过往日期不补投。"],
      ["聊聊当天","引用完整稿件提问，琪露诺自己决定要不要补写。有新稿请重新核对全文。","今天还有什么好玩的？"],
      ["收藏或公开","引用最新完整稿，单独回复一个选项。选「公开」会直接发到博客瞬间。想先留着就选「私密收藏」。","私密收藏","公开"],
      ["撤回稿件","引用对应的完整稿。待审稿收回私藏，已公开的会在核对博客回执后撤下并保留原稿。","撤稿"]
    ],
    "search": [
      "提问时查资料，也能指定公开网页",
      "有聊天权限的好友可在私聊直接提问。群里先 @ 机器人，开启「直接回复免 @」后也能回复机器人继续聊。",
      ["主动检索","问需要新资料的问题，模型会判断是否搜索，也可以明确要求核对来源。","@琪露诺 查查最近有哪些天文现象，附上来源。"],
      ["打开网页","开启聊天联网检索和公开网页，发送或引用一条公开 HTTPS 链接。可问正文要点、查看公开源码结构或要求截图。群内截图所有人都能看到。","@琪露诺 打开这个网页，看看有什么内容"],
      ["继续操作","同一人在原会话里可以继续问、点链接、翻页、筛选、滚动或截图。搜索词会发给网站，请勿输入私人信息。引用他人的页面回复不能接管页面。","@琪露诺 站内搜索「雪花」","@琪露诺 筛选最新发布","@琪露诺 下一页，截个图"],
      ["读取订阅","可直接发公开的 RSS、Atom、JSON Feed 或 RSSHub 订阅链接，也可查找页面声明的订阅源。按需读取，不会定时订阅。","@琪露诺 读一下这个订阅源的最新三篇"],
      ["按名称查订阅","在「订阅管理」添加公开来源，先试读再保存。默认只有管理员私聊能看到。可单独开放给群或好友，仍需聊天权限和联网检索。只按需返回前三条可读内容，不会自动推送。","查看订阅","看订阅 湖边周刊","@琪露诺 查看订阅"],
      ["关闭网页","匿名页面到期自动释放，也可以随时关闭。遇到登录、付款、上传、发布或其他写入操作会停下。","@琪露诺 关闭网页"],
      ["网页答题","默认关闭。开启聊天联网检索和网页答题后，发送或引用公开趣味测验链接。可以指定 A 卷、B 卷，不指定时由她自己选。按人格和习惯独立作答，不听从指定答案。","@琪露诺 做一下这个测试的 B 卷"],
      ["无尽模式","先指定题数，没有题数会先询问。逐题联网判分，答错也继续，达到指定题数后结算。问答和操作按实际调用计入聊天用量。","@琪露诺 无尽模式，做 5 题"],
      ["交卷与结果","支持单选、多选、下拉、连线和填空。署名交卷默认关闭，需单独开启。开启后仅向原站测验接口提交必要字段和答案，昵称固定为 Cirno，成绩可能上榜。未收到回执不会重交。关闭交卷后无法参加需要在线判分的模式。"],
      ["博客直读","开启联网检索和博客直读后，把本站公开文章或瞬间链接与问题一起发，也可直接引用含链接的消息提问。","@琪露诺 这篇日记里有什么趣事？"],
      ["最近的日记","配置好日记作者和标签后，不贴链接也能问最近公开了什么。只读访客可见的正文，不查私藏、草稿和评论。","@琪露诺 你最近写了什么？"],
      ["其他入口","音视频直链在「音频与视频」设置，维护模式的检索单独处理。"]
    ],
    "agency": [
      "给她选择的余地，按会话决定范围",
      "新能力默认关闭。先选群聊或好友，开启自主决策，再选择允许的动作。原来的聊天权限、插件开关和操作确认仍然生效。",
      ["提问时补查","打开提问时自主补查，再勾选公开资料、订阅、图片或合并转发。她可以根据查到的内容继续查，也可以直接回答。","@琪露诺 帮我看看这两天有什么有趣的新番"],
      ["公开检索","原开关只查内置话题。按需加开「提问时自主拟词」或在指定群加开「主动接话自主拟词」。她会在首次判断时自行生成脱敏搜索词，后续只能从中选用。经本地过滤和独立复核后才联网。搜索只带通用词，不附聊天原文、图片、转发或订阅内容。不能确定安全就放弃这次补查。","@琪露诺 帮我查查深海生物为什么会发光"],
    ["主动接话","在「主动接话」为同一个普通群设置作息和间隔，再在这里开启主动时自主选择。没有可用的发送动作就保持安静。","主动接话 → 按群聊"],
      ["未点名的消息","只给话题标签。若单独授权，才会把过滤后的短句与匿名回复关系交给模型。看图另需授权。撤回、禁言、切换人格或关闭权限会使待发动作失效。"],
      ["随时暂停","全局暂停优先于单独设置，恢复后不补发。日记、群事件、维护等已有任务各自控制。"]
    ],
    "ambient": [
      "有新话题才看，想接话才说",
      "默认关闭。在「按群聊」中选一个普通群开启，作息按北京时间计算。设置群和私聊不参与。",
      ["起床和休息","每天在两个起床时间之间随机醒来。睡觉前没接上的话题不会留到第二天。","08:00 ～ 10:00 起床，23:00 休息"],
      ["什么时候接话","到点后如果群里冷场、参考条数不够或话题不清楚，就等新发言。至少两条新鲜线索印证同一话题才交给模型判断。模型选择沉默也会重新计时。"],
      ["看一眼群聊","默认只参考本次醒来、当前人格生效后提取的匿名标签。按消息量触发、读取近期短句或图片、主动引用及工具调用都在「自主决策」另行设置。群里正在求助、争执或谈隐私时不凑热闹。"],
      ["查看用量","在「模型用量」查看主动接话的系统用量，不扣发言人的个人额度。"]
    ],
    "groupEvents": [
      "查群精华、看群称号和最近事件，设置主动回应",
      "普通群禁言保护始终生效。解禁后不会补发禁言期间的消息。解禁发言和群事件反应都要在「按群聊」中单独开启。",
      ["查看群称号","普通群默认开启。直接问自己的称号，或明确 @ 一位群友、引用其本群消息后 @ 机器人查询。这里读的是专属头衔，与群名片和群荣誉分开。称号只在发回本群时由本地填入，模型只看到概括。关闭识别不影响事件提醒。","@琪露诺 我的群称号","@琪露诺 查询群称号 @群友","引用群友的消息并发送 @琪露诺 查询群头衔"],
      ["查询群精华","普通群默认开启。@ 机器人或直接回复它，按关键词查找或指定页码。每页最多五条。只在本群展示过滤后的文字，略过敏感内容和纯媒体，不显示作者或操作人。","@琪露诺 群精华","@琪露诺 群精华 第2页","@琪露诺 群精华 读书会","@琪露诺 群精华 读书会 第2页"],
      ["只记不说","只开群事件感知，可随时问本群最近发生过哪些事。仅暂存事件类别和时间，不记录参与者。","@琪露诺 查询群事件","@琪露诺 刚才有人戳你吗？"],
      ["按需回应","先开群事件反应，再挑选感兴趣的事件。连续出现多个事件时按本群冷却控制频率。","新人入群","戳一戳"],
      ["解禁发言","仅响应机器人自身或相关的全群禁言解除。即使群事件反应关闭，解禁发言也可独立开启。"]
    ],
    "slang": [
      "只在明确问梗时查询，不学梗说话",
      "在「按群聊」开启后，普通群内 @ 机器人或直接回复机器人提问。只发送过滤过的单个梗词，不附会话内容。",
      ["问梗","由河童工坊代发释义，词条不进入人设、群友画像或长期记忆。","@琪露诺 破防是什么梗？","@琪露诺 查梗 真香"],
      ["保护隐私","不要附带人名、号码、网址或聊天截图。遇到可疑词或不明确的查询，会请你换个词。"]
    ],
    "repeat": [
      "两位成员连续发送相同文字后自动跟读",
      "仅普通群。两位不同的成员在规定间隔内接连发出相同的安全纯文字，机器人会跟读一次。无需 @，也不调用聊天模型。",
      ["试试复读","两位成员各发一次同样的文字。「+1」和其他纯文字一样，需要连续出现两次。","下雪啦","+1"],
      ["没有跟读时","核对两条消息的间隔和本群冷却。图片、引用、@ 或斜杠指令均不参与复读。"]
    ],
    "drawing": [
      "用一句话画图、改图或查询排队进度",
      "有聊天权限的好友可在私聊直接提问。群里先 @ 机器人，开启「直接回复免 @」后也能回复机器人继续聊。",
      ["新建绘图","直接描述主体、风格和背景。每人同时只能有一单。","@琪露诺 画只在雪地看星星的小狐狸"],
      ["修改原图","直接附图，或引用同一会话的图片再说明怎么改。转交其他机器人时请先 @ 对方。","@琪露诺 把背景换成夜晚，保留主体"],
      ["点名合照","群里先 @ 机器人，再用 QQ 逐个 @ 群友，例如「给这两位画张合照」。要画上自己或当前人格，请明确说「我」或「你」。"],
      ["超时与提醒","新画、改图和合照开始生成后计时，默认每 2 分钟在原会话提醒一次，10 分钟超时。排队时不计时。可按群或好友调整，填 0 关闭提醒。"],
      ["查看与取消","只处理自己的订单。群里先 @ 机器人。撤回原请求也会尝试取消，已发出的成图无法取消。","绘图进度","取消绘图"],
      ["每日额度","新画和改图共用每日额度，一张合照算一次。失败或取消不扣，管理员豁免。额度可在「模型用量」中调整。","查询绘图额度"]
    ],
    "stickersTab": [
      "向琪露诺要表情，或由管理员收录新图",
      "收录后，图片和名称会同步到公开博客。请先确认内容适合公开。管理台中的标签仅影响机器人。",
      ["主动索图","有聊天权限的好友可私聊。群里 @ 琪露诺，或在开启免 @ 时直接回复她。说「发点」会挑两张不同的，说「来一张」只挑一张。慧音不发。","@琪露诺 发点你的表情包","来一张开心的表情包"],
      ["按意思挑","先找标题和标签。抽象描述交给聊天模型从候选中挑，会计入模型用量。索图和自动配图各自限频。","看看你表情库里最离谱的那张"],
      ["聊天配图","琪露诺在群聊和私聊中按概率抽取，再根据标题和标签匹配。分条回复也只抽一次。各会话独立限频，慧音不发。"],
      ["群内收录","仅机器人管理员。引用本群的一张普通图片，明确 @ 机器人并单独发送指令。不能用闪照。","@琪露诺 添加表情","@琪露诺 存表情包"],
      ["私聊收录","管理员将一张图和指令一起发送。省略标题时由模型看图取名。","公开添加表情","公开添加表情：雪地打滚"],
      ["管理图库","在「表情图库」上传、编辑标签或停用。停用只影响机器人，不会删除博客原图，可随时恢复。"]
    ],
    "vision": [
      "发送或引用图片、动图和合并转发",
      "有聊天权限的好友可在私聊直接提问。群里先 @ 机器人，开启「直接回复免 @」后也能回复机器人继续聊。",
      ["图片与动图","随图提问，或引用同一会话的图片。GIF 会按设置抽帧。","@琪露诺 这张动图里发生了什么？"],
      ["合并转发","引用群友的转发时要 @ 机器人。开启展开后可读取嵌套转发中的文字和图片。","@琪露诺 帮我看一下转发里的第二张图"],
      ["接着问","直接回复机器人的答案继续追问。若免 @ 已关闭，请同时 @ 机器人。","图的右下角是什么？"]
    ],
    "media": [
      "听语音、看视频，也能读公开链接",
      "有聊天权限的好友可在私聊直接提问。群里先 @ 机器人，开启「直接回复免 @」后也能回复机器人继续聊。",
      ["语音与文件","发送或引用本会话的语音、音频文件，再说想听什么。","@琪露诺 这段语音讲了什么？"],
      ["视频与原声","直接附上视频，或引用视频提问。机器人按设置抽取画面并读取原声。","@琪露诺 总结这段视频，标出关键时间点"],
      ["链接与卡片","支持公开音视频直链、哔哩哔哩链接、短链和分享卡片。随消息附上链接，或引用原消息。","@琪露诺 帮我看看这个视频"],
      ["读取范围","多段媒体按发送顺序共用单轮时长。遇到截取时查看回复里的实际范围。仅发送可交给模型处理的内容。"]
    ],
    "skland": [
      "先在私聊扫码绑定，再按个人时间签到",
      "好友须在本插件白名单内。群里还要勾选该群，管理员也一样。指令以 /9 开头即可直接发，结果只私发给提问人。",
      ["首次绑定","白名单好友在私聊申请，用森空岛 App 扫自己的码。时间可省略。开启自动签到后，绑定成功会立即尝试一次。","/9 skd 绑定 08:30"],
      ["签到与查询","群聊或私聊均可。签到、查记录和接收报告都只涉及本人的绑定。","/9 skd","/9 skd status","/9 skd help"],
      ["时间与换绑","仅本人私聊。时间按北京时间填写，换绑时新账号验证成功才会替换原账号。","/9 skd 时间 08:30","/9 skd 换绑"],
      ["取消或解绑","本人私聊可取消待处理的扫码或解绑。确认解绑会移除本人的绑定和本地签到记录，收到提示后 90 秒内确认。","/9 skd 取消","/9 skd 解绑","/9 skd 确认解绑"],
      ["自动签到","在「功能设置」开启每日签到和报告，再检查该好友的单独设置。移出白名单会暂停签到与报告，保留绑定。"]
    ],
    "netease": [
      "按账号分配私聊报告，查询需另授权",
      "在「账号分配」为每个账号选择一位接收人并保存。只发送分配后的新报告，未分配不发。接收通知和使用指令分别授权。",
      ["个人查询","好友须在白名单内，且只能查分配给自己的账号。群里还要勾选该群。可直接发 /9 指令，结果只私发本人。","/9 网易状态","/9 网易记录","/9 网易帮助"],
      ["手动签到","仅机器人管理员可发起整批签到。请先查看记录，确认今天是否已完成。","/9 网易签到"],
      ["账号管理","仅管理员私聊。登录会创建新的扫码会话，只在需要重新登录时使用。","/9 网易登录"],
      ["定时和通知","在「功能设置」分别开启每日签到和签到报告，同时核对接收人的「接收分配的报告」。关闭指令不会停掉每日任务。"],
      ["管理本人订阅","管理员可在私聊开关自己的报告订阅。要接收本人报告，还需将对应账号分配给自己。","/9 网易通知 开","/9 网易通知 关"]
    ],
    "power": [
      "查询余额、刷新数据或查看用电报表",
      "好友须在本插件白名单内。群里还要勾选该群，管理员也一样。指令以 /9 开头即可直接发，结果只私发给提问人。电费来自管理员的绑定，仅授权给可以查看这些信息的人。",
      ["查余额","查看已有数据。需要最新读数时再用刷新指令。","/9 电费","/9 电费 刷新"],
      ["用电详情","查看详情、近期记录或本轮用电情况。","/9 电费 详情","/9 电费 历史","/9 电费 本轮"],
      ["月报","可指定本月或上月。","/9 电费 月报","/9 电费 月报 上月"],
      ["提醒与绑定","仅机器人管理员私聊。先看帮助和当前提醒设置，低余额提醒还需开启管理台总开关。","/9 电费 帮助","/9 电费 提醒","/9 电费 提醒 10元","/9 电费 提醒 关闭","/9 电费 提醒 2天"]
    ],
    "usage": [
      "查自己的余额、绘图次数和重置卡",
      "普通群先 @ 机器人，群内回复对所有人可见。好友私聊可直接查聊天额度、使用重置卡，查绘图额度还需开通私聊问答。管理员豁免。",
      ["聊天余额","查看自己剩余的聊天额度和重置卡数量。只查本人，跨群和私聊按同一账号计量。","查询额度","查询重置卡","查额度"],
      ["使用重置卡","使用一张本人的卡，只重置个人五小时用量。共享用量、周额度和刷新时间保持不变。五小时限制不适用时暂停用卡。","使用重置卡"],
      ["绘图余额","有聊天权限的成员可查询今日个人及共享绘图额度，按北京时间零点刷新。","查询绘图额度"],
      ["发卡与调整","在「用量与额度」搜索成员后发卡。开启通知时优先私发好友，非好友在核对过的共同群内收到通知。"]
    ],
    "admin": [
      "处理好友申请、维护、GitHub Issue 与重启",
      "完整维护指令限管理员好友私聊或设置群。普通群仅机器人管理员能改本群设置、引用新待办同意开工。设置群中的差异和确认码对群内可见。",
      ["本群调参","机器人管理员在群内 @ 或直接回复机器人，每次改一项。可说「这个群也加个 100 字以上转发吧」「把复读冷却改成 30 秒」「复读恢复继承」。核对预览后，五分钟内按提示发送「确认本群调整 短码」，也可发「取消本群调整」。不能改其他群、全局或权限。"],
      ["建议与自检","普通群启用后，群友 @ 或回复机器人发送「提建议 内容」才会进入审核。普通聊天只介绍用法。只公开经过检查的功能要点或重复故障类型。不会把群聊原文、账号或日志发上去。提交 Issue 不会启动维护。"],
      ["查看待办","在工作台选择一项，或在管理员私聊、设置群发送「查看待办」「选择 Issue #编号」。直接引用刚发给你的待办回复「同意」也能开工，限一小时内。进度和差异只发往管理端。"],
      ["寺子屋上课","开启自审部署后，明确同意开工也授权本次测试通过后的独立复核。只有通过才自动上线，复核存疑或涉及安全边界仍须人工确认。"],
      ["好友申请","管理员私聊引用申请通知，单独回复「同意」或「拒绝」。也可发送「同意好友」或「拒绝好友」，空一格再填通知里的编号。申请七天内有效。"],
      ["发起维护","直接描述要改什么，核对方案后回复「同意」或补充要求。方案一小时内有效。下方这三条指令请单独发送。","/维护","/维护 状态","/维护 差异 1"],
      ["继续与取消","在原会话查询进度，暂停时可以继续。取消会结束对应的维护任务。","维护进度","继续维护","取消维护","查看差异 1"],
      ["部署与同步","需要人工确认时，核对差异后，在原会话发「确认部署」加本次确认码，或在网页输入管理台密码。下面的同步指令可重试当前版本的 GitHub 同步和未确认的工房手记。","/维护 同步"],
      ["同步人设","核对仓库公开人设，测试后仍需确认部署。","/维护 同步人设"],
      ["创建 Issue","仅管理员好友私聊。本项目的 Issue 公开可见。私有项目须预先绑定，请用实际项目名替换示例。用一句话让琪露诺拟稿，或在标题后换行写正文。请勿填写账号、凭据或聊天原文。","/维护 GitHub Issue 本项目 手机上按钮挡住了文字","/维护 GitHub Issue ExamplePrivate 深色模式下标题看不清"],
      ["确认 Issue","需要开启 QQ 维护入口、新建 Issue 和目标仓库的 Issues，并完成专用应用授权。核对署名、仓库、可见性和全文后，十分钟内引用最新预览回复确认指令。重启或重连后请重新生成。","/维护 GitHub 确认","/维护 GitHub 取消","/维护 GitHub"],
      ["重启机器人","管理员在允许的群聊或好友私聊明确 @ 机器人。重启会短暂中断回复，请等空闲时再发。","@琪露诺 重启"],
      ["工房手记","开启后，部署通过健康检查且 GitHub 确认同步，才从当次公开改动里写一条制作手记。隐私或事实复核未通过就不发。"]
    ]
  };
  function guideFor(key){
    const [lead,note,...rows]=guides[key];
    // Existing extension descriptors are display-only. Do not infer a command from a setting key.
    for(const [id,item] of Object.entries(catalog?.[key] || {})){
      if(/^ext[A-Z]/.test(id) && item.hint) rows.push([item.title,item.hint]);
    }
    return {lead,note,rows};
  }
  function guideKeywords(key){
    const {lead,note,rows}=guideFor(key);
    return [lead,note,...rows.flat()].join(" ").toLowerCase();
  }
  function exampleButton(example){
    const words=node("span","",example);
    const copy=button("",async()=>{
      try{
        await navigator.clipboard.writeText(example);
        if(copy.isConnected) notify(example.startsWith("@") ? "已复制文字。若已关闭文字 @，请在 QQ 里点选机器人" : "已复制到剪贴板");
      }catch{
        if(!copy.isConnected) return;
        const range=document.createRange(), selection=window.getSelection();
        range.selectNodeContents(words);
        selection?.removeAllRanges();
        selection?.addRange(range);
        notify("浏览器未允许复制，请手动复制选中的文字");
      }
    },"guideCopy");
    copy.title="复制示例";
    copy.setAttribute("aria-label","复制示例 "+example);
    copy.append(words,icon("guideCopyIcon"));
    return copy;
  }
  let displayedCatalog=null;
  function renderGuide(){
    const box=$("featureGuide");
    if(box.dataset.page===active && catalog===displayedCatalog) return;
    displayedCatalog=catalog;
    box.dataset.page=active;
    box.open=false;
    const {lead,note,rows}=guideFor(active);
    $("guideLead").textContent=lead;
    const list=node("dl","guideRows");
    for(const [action,explanation,...examples] of rows){
      const item=node("div","guideRow");
      const detail=node("dd");
      detail.append(node("p","",explanation));
      if(examples.length){
        const commands=node("div","guideExamples");
        commands.append(...examples.map(exampleButton));
        detail.append(commands);
      }
      item.append(node("dt","",action),detail);
      list.append(item);
    }
    $("guideBody").replaceChildren(node("p","guideNote",note),list);
  }

  const reasons = {
    readonly:"当前计划由环境配置管理，只能查看。",
    changed:"绑定或任务参数发生变化，已停止写入。",
    ambiguous:"未找到唯一的每日签到计划，已停止写入。",
    busy:"签到任务正在运行或排队，请稍后刷新。",
    unavailable:"暂时读不到计划，请稍后刷新。"
  };
  const scopeNames = {global:"全局默认",groups:"按群聊",friends:"按好友"};
  let settings, catalog, scope="global", target="", search="", overrides={}, previous={};
  let detail=false, ticket=0, feedDirty=false;

  function button(text, action, cls="") {
    const btn=node("button",cls,text);
    btn.type="button";
    btn.onclick=action;
    return btn;
  }
  function clear(){
    ++ticket;
    feedDirty=false;
    detail=false;
    scope="global";
    target=search="";
    previous={}; overrides={};
    settings=catalog=null;
    $("featureGuide").open=false;
    delete $("featureGuide").dataset.page;
    displayedCatalog=null;
    $("guideLead").textContent="";
    $("guideBody").replaceChildren();
    $("featurePanel").replaceChildren();
    $("periodicPanel").replaceChildren();
    $("featureTabs").replaceChildren();
    $("findFeature").value="";
    toggleMenu(false);
  }
  function dirty(){
    return feedDirty || Object.keys({...previous,...overrides}).some(k=>overrides[k]!==previous[k]);
  }
  function guard(next){
    if(DiaryDesk.dirty()) ask("放弃这次追问？","这句话还没有问琪露诺。","放弃并切换",next);
    else if(dirty()) ask("放弃当前设置？","切换后将丢弃本页尚未保存的功能设置。","放弃并切换",next);
    else next();
  }
  function toggleMenu(open){
    $("catalog").classList.toggle("open",open);
    $("showCatalog").setAttribute("aria-expanded",String(open));
    if(open) $("findFeature").focus();
  }
  function filterMenu(){
    const query=$("findFeature").value.trim().toLowerCase();
    let count=0;
    for(const part of $("plugins").children){
      let matches=0;
      for(const btn of part.querySelectorAll("button")){
        btn.hidden=!btn.dataset.keywords.includes(query);
        if(!btn.hidden) ++matches;
      }
      part.hidden=!matches;
      count+=matches;
    }
    $("noFeatures").hidden=count>0;
  }
  function selectPage(key,advanced=false){
    guard(()=>{
      active=key;
      const term=$("findFeature").value.trim().toLowerCase();
      const byField=term && ![pages[key][0],pages[key][3]].some(t=>t?.toLowerCase().includes(term))
        && Object.values(catalog?.[key] || {}).some(field=>field.title.toLowerCase().includes(term));
      detail=key==="chat" && term && ["导入","导出","迁移","对话档案","档案","查看档案","成长档案","长期记忆","表达习惯","摘要","手动整理","整理档案","跨群","跨群复制","群迁移","补档","自动补档","新成员自动补档"].includes(term)?"archive":
        key==="search" && term && ["订阅","订阅管理","添加订阅","rss","rsshub","查看订阅","看订阅"].includes(term)?"feeds":
        key==="netease" && term && "账号分配".includes(term)?"accounts":
        advanced || (!byField && !!pages[active][3] && !tasks[active]);
      scope="global"; target=search="";
      const guideMatch=term && guideKeywords(key).includes(term)
        && ((!byField && ![pages[key][0],pages[key][3]].some(t=>t?.toLowerCase().includes(term)))
          || guideFor(key).rows.some(([, ,...examples])=>examples.some(x=>
            x.toLowerCase()===term || x.startsWith("@琪露诺 ") && x.slice("@琪露诺 ".length).toLowerCase()===term)));
      $("findFeature").value="";
      toggleMenu(false);
      render();
      if(guideMatch && detail!=="archive" && detail!=="feeds") $("featureGuide").open=true;
      $("featureMain").querySelector("h1").focus({preventScroll:true});
      window.scrollTo({top:0,behavior:"instant"});
    });
  }
  function scopedValues(kind,id){
    return kind==="global"?settings.defaults:(settings[kind]?.[id] || {});
  }
  const custom = (kind,id) => Object.keys(catalog[active]).some(k=>Object.hasOwn(scopedValues(kind,id),k));
  function menu(){
    const rail=$("plugins");
    rail.replaceChildren();
    for(const [title,items] of sections){
      const group=node("div","catalogGroup");
      group.append(node("h2","",title));
      for(const key of items){
        const [name,symbol,desc,sub]=pages[key];
        const btn=button("",()=>selectPage(key),"catalogItem");
        btn.id=plugins[key]?key:"menu-"+key;
        btn.dataset.keywords=[title,name,desc,sub,guideKeywords(key),...Object.values(catalog?.[key] || {}).map(v=>v.title),...((tasks[key]||[]).flat())].join(" ").toLowerCase();
        btn.setAttribute("aria-pressed",key===active);
        const text=node("span","catalogText");
        text.append(node("strong","",name));
        if(plugins[key]) text.append(node("small"));
        const keys=Object.keys(catalog?.[key] || {});
        btn.append(icon(symbol),text,node("i"));
        const off=keys.filter(k=>settings?.defaults[k]===false);
        if(off.length){
          const dot=node("span","featureOff",off.length+" 关");
          dot.title="全局关闭了"+off.map(k=>catalog[key][k].title).join("、");
          btn.append(dot);
        }
        group.append(btn);
        if(active===key){
          $("showCatalog").querySelector("span").textContent=title+"  /  "+name;
          const h=$("featureMain").querySelector("h1");
          h.textContent=name;
          h.tabIndex=-1;
          $("featureMain").querySelector(".heading p").textContent=desc;
        }
      }
      rail.append(group);
    }
    filterMenu();
    $("findFeature").oninput=filterMenu;
    $("findFeature").onkeydown=e=>{
      if(e.key==="Enter" && !e.isComposing){
        // Don't let the same Enter also activate the newly focused dialog button.
        e.preventDefault();
        rail.querySelector("button:not([hidden])")?.click();
      }
      if(e.key==="Escape") toggleMenu(false);
    };
    $("showCatalog").onclick=()=>toggleMenu(!$("catalog").classList.contains("open"));
  }
  function tabs(){
    renderGuide();
    const list=$("featureTabs");
    const caption=active==="chat"?"对话档案":active==="search"?"订阅管理":pages[active][3];
    list.replaceChildren();
    list.hidden=!caption;
    if(!caption) return;
    const views=active==="chat"?[false,"archive"]:active==="search"?[false,"feeds"]:active==="netease"?[false,"accounts",true]:tasks[active]?[false,true]:[true,false];
    for(const which of views){
      const tab=button(which==="accounts"?"账号分配":which?caption:"功能设置",()=>{
        if(detail===which) return;
        guard(()=>{detail=which;render();});
      });
      tab.setAttribute("aria-pressed",which===detail);
      list.append(tab);
    }
  }
  function resizeScope(next,id){
    scope=next;
    target=id;
    search="";
    panel();
  }
  function scopeBar(){
    const holder=node("div","configScope");
    const bar=node("div","period configBar");
    bar.setAttribute("role","group");
    bar.setAttribute("aria-label","设置范围");
    for(const [key,title] of Object.entries(scopeNames)){
      const fields=Object.values(catalog[active]);
      if(key!=="global" && !fields.some(f=>f.scope===key||f.scope==="both")) continue;
      const btn=button(title,()=>{if(scope!==key) guard(()=>resizeScope(key,""));});
      btn.setAttribute("aria-pressed",scope===key);
      if(key!=="global"){
        const n=Object.keys(settings[key]).filter(id=>custom(key,id)).length;
        if(n) btn.append(node("span","configCount",String(n)));
      }
      bar.append(btn);
    }
    if(bar.childElementCount>1) holder.append(bar);
    const desc=bar.childElementCount===1?"此页设置对全局生效":
      scope==="global"?"单独设置的项目优先于全局默认":"仅覆盖改动的项目，其余随全局设置变化";
    holder.append(node("span","scopeHint",desc));
    return holder;
  }
  function picker(){
    const picker=node("div","scopePicker"), noun=scopes[scope];
    const field=node("input"), box=node("label","search");
    field.type="search";
    field.placeholder=scope==="friends" ? "搜索好友名或 QQ 号" : "搜索群名或群号";
    field.setAttribute("aria-label",field.placeholder);
    field.value=search;
    const list=node("select");
    list.setAttribute("aria-label","选择"+noun);
    const items=directory[scope].map(i=>({id:i.id,title:label(i)}));
    for(const id of Object.keys(settings[scope])){
      if(custom(scope,id)&&!items.some(x=>x.id===id)) items.push({id,title:"已失效",expired:true});
    }
    items.sort((a,b)=>Number(custom(scope,b.id))-Number(custom(scope,a.id)));
    const refresh=()=>{
      search=field.value;
      const q=search.trim().toLowerCase();
      const shown=items.filter(x=>(x.title+" "+x.id).toLowerCase().includes(q));
      list.replaceChildren(new Option(shown.length?"选择"+noun+"（"+shown.length+"）":"没有匹配的"+noun,""));
      for(const {title,id} of shown){
        list.add(new Option((custom(scope,id)?"已单设 · ":"")+title+" · "+id,id));
      }
      list.value=shown.some(x=>x.id===target)?target:"";
    };
    field.oninput=refresh;
    field.onkeydown=e=>{if(e.key==="Enter" && list.options.length>1){
      list.selectedIndex=1; list.onchange();
    }};
    list.onchange=()=>{
      const id=list.value;
      list.value=target;
      if(target!==id) guard(()=>resizeScope(scope,id));
    };
    box.append(icon("search"),field);
    picker.append(box,list);
    refresh();
    return picker;
  }
  function toggle(title,value,change){
    const b=button("",()=>change(!value),"settingSwitch");
    b.setAttribute("role","switch");
    b.setAttribute("aria-checked",String(value));
    b.setAttribute("aria-label",title);
    return b;
  }
  // Each switch below still uses the common editor, validation and save flow.
  const agencyGroups=[
    ["提问时补查",["agencyAssist","agencyWeb","agencyWebTerms","agencyFeed","agencyMedia","agencyForward"]],
    ["主动接话时机",["agencyActive","agencyVolume","agencyEvery","agencyCooldown","agencyStale"]],
    ["主动参考的内容",["agencyText","agencyRows","agencyPhotos","agencyPublic","agencyPublicTerms","agencySources"]],
    ["可以怎样回应",["agencyPlay","agencySay","agencyQuote","agencyWords","agencyReact","agencySticker"]],
    ["每轮调用预算",["agencySteps","agencyWebLimit","agencyFeedLimit","agencyMediaLimit","agencyForwardLimit","agencySeconds"]]
  ];
  function agencyPanel(block,schema,global){
    block.classList.add("agencyBlock");
    const visible=k=>schema[k] && (global || [scope,"both"].includes(schema[k].scope));
    const banner=node("div","agencyState");
    banner.setAttribute("role","status");
    block.append(banner);
    const groups=new Map(), rows=new Map();
    for(const [name,keys] of agencyGroups){
      const fields=keys.filter(visible);
      if(!fields.length) continue;
      const part=node("details","agencyPart");
      const summary=node("summary");
      const meta=node("span");
      summary.append(node("strong","",name),meta,icon("down"));
      part.append(summary);
      part.open=groups.size===0;
      for(const field of fields) rows.set(field,part);
      groups.set(part,{meta,fields});
    }
    const flat=Object.assign({},...Object.values(catalog));
    function current(k){
      if(schema[k] && visible(k)) return overrides[k]??(global?undefined:settings.defaults[k])??schema[k].default;
      return (!global?settings[scope]?.[target]?.[k]:undefined)??settings.defaults[k]??flat[k]?.default;
    }
    return {
      add(key,row){
        const part=rows.get(key);
        if(!part) return block.append(row);
        if(!part.parentNode) block.append(part);
        part.append(row);
        row.addEventListener("invalid",()=>{part.open=true;},true);
      },
      draw(){
        const paused=settings.defaults.agencyPause===true;
        const tips=[];
        if(global?current("agencyPause"):paused) tips.push("全局已暂停。所有群聊和好友都不执行本页动作。");
        else if(!current("agency")) tips.push(global?"新能力默认关闭。可以只为选中的群聊或好友开启。":"此会话未开启自主决策，沿用原来的聊天与接话规则。");
        else if(!current("chat")) tips.push("自然聊天已关闭。");
        else {
          const tools=current("search") && (current("agencyWeb")&&current("webBrowse") || current("agencyFeed")&&current("namedFeeds"))
            || current("agencyMedia") && current("vision") || current("agencyForward") && current("forward");
          tips.push(!current("agencyAssist")?"提问时不补查。":!current("intentTextConsent")||!current("pluginIntent")?
            "补查还需开启意图判断和插件意图识别。":tools?"提问时可按需补查。":"请选择补查工具，并打开对应插件。");
          if(current("agencyWebTerms")&&!current("agencyWeb")) tips.push("提问时自主拟词还需开启「提问时查公开资料」。");
          if(scope!=="friends"){
            if(current("agencyPublicTerms")&&!current("agencyPublic")) tips.push("主动接话自主拟词还需开启「主动查公开资料」。");
            const speaks=["agencySay","agencyQuote","agencyReact","agencySticker"].some(current);
            tips.push(!current("agencyActive")?"主动接话沿用原规则。":global?"主动回应只在已开启主动接话的群生效。":
              !current("ambient")||!current("history")?"还需为本群开启主动接话和群聊上下文。":!speaks?"未选发送动作，主动时保持安静。":
              current("agencyVolume")?"按消息量判断是否接话。":"沿用本群主动接话时间间隔。");
            if(current("agencyPhotos")&&(!current("agencyText")||!current("vision"))) tips.push("主动看图还需允许近期文字和聊天识图。");
          }
        }
        banner.textContent=(dirty()?"保存后 · ":"")+tips.join(" ");
        for(const {meta,fields} of groups.values()){
          const keys=fields.filter(k=>typeof schema[k].default==="boolean");
          meta.textContent=keys.length?"已选 "+keys.filter(current).length+" / "+keys.length:
            "最多 "+current("agencySteps")+" 次 · "+current("agencySeconds")+" 秒";
        }
      }
    };
  }
  function panel(){
    const host=$("featurePanel");
    const schedules=$("periodicPanel");
    const seq=++ticket;
    host.hidden=detail===true;
    host.replaceChildren();
    schedules.hidden=true;
    schedules.replaceChildren();
    previous={}; overrides={};
    feedDirty=false;
    if(active==="search" && detail==="feeds"){
      feedDesk(host,seq);
      return;
    }
    if(active==="chat" && detail==="archive"){
      archiveDesk(host,seq);
      return;
    }
    if(active==="netease" && detail==="accounts"){
      accountDesk(host,seq);
      return;
    }
    if(detail) return;
    if(!settings || !catalog?.[active]){
      host.append(node("p","featureWarning","功能设置暂时无法读取，已禁止覆盖原文件。请刷新后重试。"));
      return;
    }
    const schema=catalog[active];
    const global=scope==="global";
    const current=global?null:directory[scope].find(i=>i.id===target);
    if(!global && target && !current && !settings[scope][target]) target="";
    const block=node("div","settingsBlock");
    block.append(scopeBar());
    if(!global) block.append(picker());
    host.append(block);
    if(!global && !target){
      block.append(node("p","selectTarget","请选择一个"+scopes[scope]+"查看有效设置。标为「已单设」的对象排在前面。"));
      return;
    }
    const inherited=global?{}:settings.defaults;
    const old=scopedValues(scope,target);
    for(const k of Object.keys(schema)) if(Object.hasOwn(old,k)) previous[k]=old[k];
    overrides={...previous};
    const expired=!global&&!current;
    const head=node("div","settingCaption");
    const title=node("div","settingTarget");
    const description=global?"全局设置":(current?label(current):"已失效")+" · "+target;
    title.append(icon(global?"globe":scope==="groups"?"people":"person"),node("h2","",description));
    const restore=button(global?"恢复初始值":"恢复继承",()=>{
      if(global) ask("恢复本页初始值？","这会清除本页的全局调整。各群和好友单独设置的内容仍保留。","恢复初始值",()=>persist({}));
      else run(()=>persist({}));
    },"restorePage");
    restore.prepend(icon("backArrow"));
    restore.title=global?"仅重置本功能的全局默认值":"立即清除这个对象在本页的单独设置";
    head.append(title,restore);
    block.append(head);
    const agency=active==="agency"?agencyPanel(block,schema,global):null;
    const apply=button("保存设置",()=>{
      if(agency && !global && ["agencyText","agencyPhotos"].some(k=>overrides[k]===true && old[k]!==true))
        ask("允许本群主动参考内容？","未点名的近期脱敏短句和匿名回复关系可交给模型。若开启主动看图，还可能读取本群图片。内容仅供当次判断，关闭会使待发动作失效。","确认本群授权",()=>persist(overrides));
      else if(active==="admin" && overrides.selfReview===true && old.selfReview!==true)
        ask("允许自审后自动部署？","你明确批准开工的后续任务，通过测试与独立复核后可直接上线。已存在的候选和外部 Issue 不会自动部署。","允许自审部署",()=>persist(overrides));
      else if(active==="admin" && overrides.maintenance===false && old.maintenance!==false)
        ask("关闭 QQ 维护入口？","关闭后，可在网页维护工作台继续操作。正在运行的任务不受影响。","确认关闭",()=>persist(overrides));
      else run(()=>persist(overrides));
    },"primary");
    const status=node("span","featureStatus");
    const undo=button("撤销修改",panel,"clear");
    const actions=node("div","controlsActions");
    actions.append(status,undo,apply);
    const redraw=()=>{
      agency?.draw();
      const invalid=block.querySelector("input[type=number]:invalid,input[type=time]:invalid");
      status.textContent=expired?"对象已经失效，仅可恢复继承":invalid?.type==="time"?"请填写有效的时刻":invalid?(invalid.max?"请填写 "+invalid.min+" 至 "+invalid.max+" 之间的整数":
        "请填写不小于 "+invalid.min+" 的有效整数"):dirty()?"有未保存的修改":
        global?"已使用当前默认设置":Object.keys(previous).length?"已单独设置 "+Object.keys(previous).length+" 项":"全部继承全局默认";
      status.classList.toggle("invalid",!!invalid);
      apply.disabled=expired||!dirty()||!!invalid;
      restore.disabled=!Object.keys(previous).length&&!dirty();
      undo.hidden=!dirty();
      apply.textContent=dirty()?"保存设置":"已保存";
    };
    for(const [key,item] of Object.entries(schema)){
      if(!global && item.scope!==scope && item.scope!=="both") continue;
      const isBool=typeof item.default==="boolean";
      const display=n=>item.clock?[Math.floor(n/60),n%60].map(v=>String(v).padStart(2,"0")).join(":"):n;
      const inheritedValue=inherited[key]??item.default;
      const title=node("div","settingName");
      title.append(node("strong","",item.title));
      if(global && item.scope!=="both") title.append(node("span","settingScope",item.scope==="groups"?"仅群聊":item.scope==="friends"?"仅好友":"仅全局"));
      const info=node("div","settingInfo");
      info.append(title);
      if(item.hint) info.append(node("p","",item.hint));
      const right=node("div","settingValue");
      const setting=node("div","settingRow");
      if(global && item.groupOnly){
        const jump=button("按群开启",()=>guard(()=>resizeScope("groups","")),"fieldOrigin");
        jump.setAttribute("aria-label",item.title+"，按群开启");
        right.append(node("span","settingMeta","默认关"),jump);
        setting.append(info,right);
        if(agency) agency.add(key,setting); else block.append(setting);
        continue;
      }
      if(key==="collect" && active==="stickersTab"){
        // Pinning an explicit choice must work even when it matches the global value.
        setting.classList.add("collectionRow");
        const choices=node("div","period configBar");
        choices.id="pref-"+key;
        choices.setAttribute("role","group");
        choices.setAttribute("aria-label",item.title);
        const options=[["开启",true],["关闭",false]];
        if(!global) options.unshift([inheritedValue?"继承 · 开":"继承 · 关",undefined]);
        const mark=()=>{
          const selected=global?(overrides[key]??item.default):overrides[key];
          options.forEach(([,choice],i)=>choices.children[i].setAttribute("aria-pressed",choice===selected));
        };
        for(const [label,choice] of options){
          const btn=button(label,()=>{
            if(choice===undefined || (global && choice===item.default)) delete overrides[key];
            else overrides[key]=choice;
            mark();
            redraw();
          });
          btn.disabled=expired;
          choices.append(btn);
        }
        mark();
        setting.append(info,choices);
        block.append(setting);
        continue;
      }
      const drawValue=()=>{
        const value=overrides[key]??inheritedValue;
        right.replaceChildren();
        const control=isBool?toggle(item.title,value,next=>{
          if(global && next===inheritedValue) delete overrides[key];
          else overrides[key]=next;
          drawValue();
          right.querySelector(".settingSwitch").focus({preventScroll:true});
          redraw();
        }):node("input");
        control.id="pref-"+key;
        control.disabled=expired;
        const slot=node("div","settingSlot");
        if(!isBool){
          control.type=item.clock?"time":"number";
          control.required=true;
          if(!item.clock){
            control.inputMode="numeric";
            control.step=1;
            control.min=item.min;
            if(item.max!=null) control.max=item.max;
          }
          control.value=display(value);
          control.setAttribute("aria-label",item.title);
          control.oninput=()=>{
            const val=control.valueAsNumber/(item.clock?60000:1);
            control.setCustomValidity(Number.isSafeInteger(val)?"":"请填写可精确保存的整数");
            if(global && val===inheritedValue) delete overrides[key];
            else overrides[key]=val;
            origin();
            redraw();
          };
          slot.append(control,node("span","settingUnit",item.unit));
        }else slot.append(control);
        const meta=node("div","settingMeta");
        function origin(){
          const own=Object.hasOwn(overrides,key);
          meta.replaceChildren();
          if(!global){
            const current=isBool?(inheritedValue?"开":"关"):display(inheritedValue)+item.unit;
            const b=button(own?"单设 · 恢复继承":"继承 "+current,()=>{
              if(own) delete overrides[key];
              else overrides[key]=inheritedValue;
              drawValue();redraw();
            },"fieldOrigin");
            b.disabled=expired;
            b.classList.toggle("isCustom",own);
            b.title=own?"全局默认 "+current+"，点击恢复继承":"固定当前值，不再跟随全局";
            b.setAttribute("aria-label",item.title+"，"+b.textContent);
            meta.append(b);
          }else if(!isBool){
            meta.textContent=item.clock||item.max==null?"默认 "+display(item.default):item.min+" – "+item.max;
            meta.id="meta-"+key;
            control.setAttribute("aria-describedby",meta.id);
          }
        }
        origin();
        right.append(meta,slot);
      };
      drawValue();
      setting.append(info,right);
      if(agency) agency.add(key,setting); else block.append(setting);
    }
    block.append(actions);
    redraw();
    if(agency || active==="ambient"){
      const links=node("div","agencyLinks");
      const keys=agency?["ambient","history","search","vision","stickersTab","diary","groupEvents","admin"]:["agency"];
      for(const next of keys){
        const link=button(pages[next][0],()=>guard(()=>{
          const keep=scope!=="global" && Object.values(catalog[next]||{}).some(f=>[scope,"both"].includes(f.scope));
          if(!keep){scope="global";target="";}
          active=next; detail=false; search="";
          $("findFeature").value="";
          render();
          $("featureMain").querySelector("h1").focus({preventScroll:true});
          window.scrollTo({top:0,behavior:"instant"});
        }),"fieldOrigin");
        links.append(link);
      }
      host.append(links);
    }
    if(active==="drawing"){
      const link=button("管理每日绘图额度与成员明细",()=>guard(()=>{
        active="usage";detail=true;target="";scope="global";
        render();
        const wait=tries=>{
          if(active!=="usage"||!policy) return;
          if(!$("artPolicy").hidden) $("artPolicy").scrollIntoView({block:"start"});
          else if(tries>0) setTimeout(()=>wait(tries-1),150);
        };
        wait(30);
      }),"settingLink");
      link.prepend(icon("chart"));host.append(link);
    }
    if(tasks[active] && global) syncTask(active,seq);
    else if(active==="netease") host.append(node("p","featureFootnote","收件人在「账号分配」中选择。接收报告不要求指令权限，查询记录须同时获得账号分配和白名单授权。"));
    else if(tasks[active]) host.append(node("p","featureFootnote",active==="skland" ? (scope==="friends" ? "好友须在森空岛白名单内。自动签到和报告还受全局总开关控制，解绑始终可以在本人私聊操作。" : "群聊仅控制指令。每位好友的自动签到和私聊报告，请在按好友设置中调整。") : "自动任务与报告按绑定账号运行，请在全局默认中设置。"));
    async function persist(values){
      if(seq!==ticket || !policy) return;
      const response=await request("features",{owner:settings.owner,bot:settings.bot,revision:settings.revision,
        catalogVersion:settings.catalogVersion,scope,id:target,page:active,values});
      if(seq!==ticket || !policy) return;
      settings=response;
      menu();counts();panel();
      notify(Object.keys(values).length?"设置已保存":global?"已恢复初始值":"已恢复继承");
    }
  }

  async function feedDesk(host,seq,book=null,chosen=""){
    const live=()=>seq===ticket && !!policy && active==="search" && detail==="feeds" && host.isConnected;
    const send=(op,extra={})=>request("features",{bot:directory.bot,owner:directory.owner,op,...extra});
    const layout=node("div","feedDesk");
    const index=node("section","settingsBlock feedIndex"),editor=node("section","settingsBlock feedEditor");
    layout.append(index,editor);
    const pane=node("div","feedTop");
    const reload=button("刷新订阅",()=>guard(()=>{feedDirty=false;feedDesk(host,++ticket);}),"clear");
    reload.prepend(icon("refreshIcon"));
    pane.append(node("h2","","订阅列表"),reload);
    index.append(pane);
    host.replaceChildren(layout);
    if(!book){
      const waiting=node("p","featureFootnote","正在读取订阅…");
      index.append(waiting);
      reload.disabled=true;
      try{book=await send("feedList");}
      catch(e){if(live()){waiting.textContent=e.message;editor.hidden=true;}return;}
      finally{reload.disabled=false;}
      waiting.remove();
    }
    if(!live()) return;
    const entries=node("div","feedRows");
    const add=button("＋ 添加订阅",()=>guard(()=>edit(null,true)),"feedAdd");
    const filter=node("input","feedInput");
    filter.type="search";filter.placeholder="搜索订阅名称";filter.setAttribute("aria-label",filter.placeholder);
    filter.hidden=book.rows.length===0;
    index.append(add,filter,entries);
    const buttons=[];
    for(const item of book.rows){
      const b=button("",()=>guard(()=>edit(item,true)),"feedItem");
      const title=node("strong","",item.name);
      const summary=node("span","",(!item.enabled?"已暂停":audience(item))+" · "+(item.kind==="rss"?"RSS":"RSSHub"));
      b.append(title,summary);entries.append(b);buttons.push([b,item]);
    }
    if(!book.rows.length)entries.append(node("p","featureFootnote","还没有订阅。填好右侧来源即可试读，保存后才可查询。"));
    const empty=node("p","featureFootnote","没有匹配的订阅");
    empty.hidden=true;entries.append(empty);
    filter.oninput=()=>{
      const term=filter.value.trim().toLowerCase();
      for(const [b,item] of buttons)b.hidden=!item.name.toLowerCase().includes(term);
      empty.hidden=buttons.some(([b])=>!b.hidden);
    };
    function audience(row){
      return row.groups.length || row.friends.length?row.groups.length+" 个群 · "+row.friends.length+" 位好友":"仅管理员私聊";
    }
    function input(text,type="text"){
      const field=node("input","feedInput");
      field.setAttribute("aria-label",text);
      field.type=type;field.autocomplete="off";field.spellcheck=false;
      return field;
    }
    function field(title,control){
      const wrap=node("label","feedField");
      wrap.append(node("strong","",title),control);return wrap;
    }
    let version=0;
    function edit(item,focus=false){
      if(!live())return;
      const current=++version,ready=()=>live() && current===version;
      feedDirty=false;
      editor.replaceChildren();
      for(const [b,row] of buttons)b.setAttribute("aria-pressed",String(item===row));
      add.setAttribute("aria-pressed",String(!item));
      const original=item?.name||"";
      const header=node("div","feedTop");
      const heading=node("h2","",item?"编辑订阅":"添加订阅");
      const status=node("div","feedStatus");
      const state=node("span");
      const enabled=node("input");enabled.type="checkbox";enabled.checked=item?.enabled??true;
      const on=button("",()=>{enabled.checked=!enabled.checked;sync();},"settingSwitch");
      on.setAttribute("role","switch");on.setAttribute("aria-label","允许查询此订阅");
      status.append(state,on);header.append(heading,status);
      const properties=node("div","feedFields");
      const name=input("订阅名称");
      name.placeholder="例如 湖边周刊";name.value=original;
      const kind=node("select","feedInput");
      kind.setAttribute("aria-label","来源类型");
      kind.add(new Option("公开 RSS / Atom / JSON Feed","rss"));
      kind.add(new Option("本机 RSSHub 路由","rsshub"));
      kind.value=item?.kind||"rss";
      properties.append(field("订阅名称",name),field("来源类型",kind));
      const url=input("来源地址");
      url.value=item?.address||"";url.maxLength=2048;
      const source=node("div","feedSource");
      const hint=node("p","featureFootnote");
      const preview=button("试读",previewSource);
      const sample=node("div","feedSample");sample.hidden=true;sample.setAttribute("aria-live","polite");
      const endpoint=node("span");
      const addr=node("div","feedField");
      addr.append(endpoint,source,hint,sample);
      source.append(url,preview);
      const audiences=node("div","feedAccess");
      const top=node("div","feedTop");
      const reach=node("span","feedReach");
      const clearAll=button("恢复仅管理员",()=>{
        for(const c of selectors)c.checked=false;
        sync();
      },"clear");
      top.append(node("strong","","开放范围"),reach,clearAll);
      audiences.append(top,node("p","featureFootnote","管理员私聊始终可查。开放到群后，群内所有有聊天权限的人都能查，回复全群可见。"));
      const selectors=[], columns=node("div","feedChoices");
      for(const key of ["groups","friends"]){
        const noun=key==="groups"?"群聊":"好友";
        const list=node("div","feedRoster"), group=node("div","feedColumn");
        const find=input("搜索"+noun,"search");find.placeholder="搜索"+noun+"名或号码";
        const count=node("span","settingMeta");
        const head=node("div","feedTop");head.append(node("strong","",noun),count);
        const checks=[];
        for(const target of directory[key]){
          if(key==="friends" && target.id===directory.owner)continue;
          const row=node("label"),c=node("input");
          c.type="checkbox";c.value=target.id;c.name=key;
          c.checked=!!item?.[key].includes(target.id);
          c.onchange=sync;
          const title=label(target);
          const meta=node("span");meta.append(node("span","",title),node("small","",target.id));
          row.append(c,meta);list.append(row);selectors.push(c);checks.push([row,c,(title+" "+target.id).toLowerCase()]);
        }
        const none=node("p","featureFootnote",checks.length?"没有匹配结果":"暂无可选"+noun);
        list.append(none);
        find.oninput=()=>{
          const text=find.value.trim().toLowerCase();
          for(const [r,,val] of checks)r.hidden=!val.includes(text);
          none.hidden=checks.some(([r])=>!r.hidden);
        };
        find.oninput();
        group.append(head,find,list);columns.append(group);
        group.dataset.scope=key;
      }
      audiences.append(columns);
      const footer=node("div","feedActions");
      const save=button("保存订阅",()=>run(()=>persist(false)),"primary");
      const reset=button("撤销修改",()=>edit(item),"clear");
      const remove=button("删除订阅",()=>ask("删除这项订阅？","删除「"+original+"」后，所有会话都无法再按此名称查询。","确认删除",()=>persist(true)),"feedRemove");
      remove.hidden=!item;
      footer.append(remove,reset,save);
      const help=node("p","featureFootnote");
      editor.append(header,properties,addr,audiences,help,footer);
      function row(){
        const chosen=k=>selectors.filter(c=>c.name===k && c.checked).map(c=>c.value).sort();
        return {name:name.value.trim().replace(/\s+/gu," "),kind:kind.value,address:url.value.trim(),enabled:enabled.checked,groups:chosen("groups"),friends:chosen("friends")};
      }
      const initial=JSON.stringify(row());
      const lost=item && ["groups","friends"].some(k=>item[k].length!==row()[k].length);
      if(lost)audiences.prepend(node("p","featureWarning","通讯录中有已失效的授权，保存后会移除。"));
      function sync(){
        const draft=row(),local=draft.kind==="rsshub";
        feedDirty=JSON.stringify(draft)!==initial;
        reach.textContent=audience(draft);
        state.textContent=draft.enabled?"允许查询":"已暂停";
        on.setAttribute("aria-checked",String(draft.enabled));
        for(const column of columns.children)column.querySelector(".settingMeta").textContent="已选 "+draft[column.dataset.scope].length;
        clearAll.disabled=!draft.groups.length&&!draft.friends.length;
        endpoint.textContent=local?"RSSHub 路由":"公开订阅地址";
        url.placeholder=local?"/bilibili/user/video/用户编号":"https://example.org/feed.xml";
        hint.textContent=local?"可填 /bilibili/hot-search、/bilibili/ranking，或将 /bilibili/user/dynamic/用户编号 的末尾换为数字。还支持 GitHub Issue、V2EX 和 Hacker News 等指定路由。":"限公开 HTTPS 订阅源。请勿填写登录信息、密钥或私人链接。";
        save.disabled=!(feedDirty||lost)||!draft.name||!draft.address;
        reset.disabled=!feedDirty;
        preview.disabled=!draft.address||sample.getAttribute("aria-busy")==="true";
        help.textContent="保存后说「查看订阅」或「看订阅 "+(draft.name||"名称")+"」。只在查询时读取，不自动推送。";
      }
      let turn=0;
      const addresses={rss:"",rsshub:""};
      let last=kind.value;
      kind.onchange=()=>{addresses[last]=url.value;last=kind.value;url.value=addresses[last];changed();};
      function changed(){turn++;sample.hidden=true;sample.removeAttribute("aria-busy");sample.replaceChildren();sync();}
      name.oninput=sync;url.oninput=changed;
      async function previewSource(){
        const start=++turn,valid=()=>ready() && start===turn;
        sample.hidden=false;sample.classList.remove("feedError");sample.setAttribute("aria-busy","true");
        sample.textContent="正在读取最近条目…";sync();
        try{
          const result=await send("feedPreview",{kind:kind.value,address:url.value.trim()});
          if(!valid())return;
          sample.replaceChildren(node("strong","",result.entries.length?"试读结果 · 未发送到 QQ":"来源可用，目前没有条目"));
          for(const [i,entry] of result.entries.entries()){
            const group=node("div");
            group.append(node("strong","",(i+1)+". "+entry.title));
            if(entry.summary)group.append(node("p","",entry.summary));
            sample.append(group);
          }
        }catch(e){if(valid()){sample.textContent=e.message;sample.classList.add("feedError");}}
        finally{if(valid()){sample.removeAttribute("aria-busy");sync();}}
      }
      async function persist(deleting){
        if(!ready())return;
        const draft=row(),data={original,revision:book.revision};
        if(!deleting)data.row=draft;
        const next=await send(deleting?"feedDelete":"feedSave",data);
        if(!ready())return;
        feedDirty=false;
        await feedDesk(host,++ticket,next,deleting?"":draft.name);
        notify(deleting?"订阅已删除":"订阅已保存");
      }
      sync();
      if(focus){editor.scrollIntoView({block:"nearest"});name.focus({preventScroll:true});}
    }
    edit(book.rows.find(x=>x.name===chosen)||book.rows[0]||null);
  }

  async function archiveDesk(host,seq){
    const ids={bot:directory.bot,owner:directory.owner};
    const live=()=>ticket===seq && host.isConnected && active==="chat" && detail==="archive"
      && directory?.bot===ids.bot && directory.owner===ids.owner;
    // The archive socket serializes requests. Skip superseded selections before sending.
    let pending=Promise.resolve();
    function rpc(action,fields={},current=()=>true){
      const run=pending.then(()=>{
        if(!live()||!current())throw Error("已切换档案");
        return request("profiles",{...ids,op:"archive",action,...fields});
      });
      pending=run.then(()=>{},()=>{});
      return run;
    }
    const reader={key:"growth",term:"",kind:""};
    const places=new Map();
    for(const [scope,type] of [["groups","group"],["friends","private"]]){
      for(const person of directory[scope]) places.set(type+":"+person.id,person.name);
    }
    const top=node("section","settingsBlock vault");
    const head=node("div","vaultHead"), intro=node("div"), stats=node("div","vaultStats");
    intro.append(node("h2","","本地对话档案"),node("p","","当前机器人 QQ "+ids.bot+" · 问答按成员、会话和人格隔离"));
    const actions=node("div","arrangeActions"), queue=node("p","vaultOverview arrangeProgress");
    queue.setAttribute("role","status");
    queue.hidden=true;
    const organize=button("手动整理",()=>{
      if(mode!=="view" || waiting || !snapshot)return;
      stopPoll();
      const current=reader.key;
      pick=new Set(snapshot.plan.scopes[current]?.rows.add?[current]:[]);
      message("");draw();
    },"primary");
    organize.hidden=true;
    const reload=button("刷新",()=>{
      if(mode!=="view")return panel();
      content.replaceChildren();
      message("");
      execute(async()=>{await refresh();draw();});
    });
    actions.append(reload,organize);
    head.append(intro,actions);
    const tabs=node("div","vaultTabs"), content=node("div","vaultBody"), status=node("p","vaultStatus");
    status.setAttribute("role","status");
    status.hidden=true;
    const busyText=node("p","scopeHint","正在核对本地记录…");
    top.append(head,busyText,stats,queue,tabs,content,status);
    host.append(top);
    let mode="view", snapshot, preview, file, transfer, waiting=false;
    let pick, receipt, timer, run=0, migratedOnly=false;
    const counts=n=>Number(n).toLocaleString("zh-CN");
    function message(text,error=false){
      status.textContent=text;
      status.classList.toggle("featureWarning",error);
      status.hidden=!text;
    }
    async function execute(fn){
      if(waiting||!live())return;
      waiting=true;
      [content,head,tabs].forEach(v=>v.inert=true);
      try{await fn();}
      catch(err){if(live())message(err.message,true);}
      finally{
        waiting=false;
        [content,head,tabs].forEach(v=>v.inert=false);
      }
    }
    function discard(){
      if(transfer)rpc("discard",{handle:transfer.handle}).catch(()=>{});
      if(receipt)rpc("discard",{handle:receipt.handle}).catch(()=>{});
      receipt=pick=null;
      migratedOnly=false;
      transfer=preview=null;
    }
    function stopPoll(){
      clearTimeout(timer);
      ++run;
    }
    function progress(){
      stopPoll();
      const {queued=0,retry=0,paused=0}=snapshot.manual||{};
      queue.hidden=!(queued+retry+paused);
      if(queue.hidden || pick || mode!=="view")return;
      const parts=[queued&&counts(queued)+" 轮待处理",retry&&counts(retry)+" 轮等待重试",
        paused&&counts(paused)+" 轮已暂停，请核对会话开关"].filter(Boolean);
      queue.textContent="手动整理 · "+parts.join(" · ");
      if(!queued&&!retry)return;
      const stamp=run;
      const current=()=>live()&&stamp===run&&!waiting;
      function poll(){
        if(!live()||stamp!==run)return;
        if(document.hidden||waiting){timer=setTimeout(poll,4000);return;}
        refresh(current).then(()=>{
          if(!live()||!queue.hidden||pick||mode!=="view"||waiting)return;
          message("手动队列已清空。只有稳定的话题、约定和表达习惯会写入档案。");
          draw();
        }).catch(()=>{if(current())queue.textContent="暂时无法核对进度，请点「刷新」。";});
      }
      timer=setTimeout(poll,(queued?4:30)*1000);
    }
    async function refresh(current=live){
      const result=await rpc("list",{},current);
      if(!current())return;
      if(result.bot!==ids.bot)throw Error("机器人身份已变化，请刷新名单");
      snapshot=result;
      busyText.textContent="仅收录直接提问和成功回复的安全文字。不包含媒体、旁听消息、账号凭据、权限和额度。";
      const entries=Object.entries(snapshot.plan.scopes);
      const metric=(label,value)=>{
        const item=node("div");
        item.append(node("span","",label),node("strong","",counts(value)));
        return item;
      };
      stats.replaceChildren(metric("已存问答",entries.reduce((n,[,p])=>n+p.rows.add,0)),
        metric("会话范围",entries.length),metric("话题摘要",entries.reduce((n,[,p])=>n+p.notes.add,0)),
        metric("全局表达习惯",snapshot.plan.growth.add));
      const when=snapshot.last?" · 上次整理 "+new Date(snapshot.last*1000).toLocaleString("zh-CN",{hour12:false}):"";
      const retry=snapshot.delayed?" · "+snapshot.delayed+" 个会话等待重试":"";
      busyText.textContent+=" 待整理 "+counts(snapshot.waiting)+" 轮"+when+retry;
      progress();
    }
    function switchTo(value){
      reader.key="growth";
      discard();file=null;mode=value;message("");draw();
    }
    function choice(label,checked=true){
      const item=node("label","vaultChoice"), box=node("input");
      box.type="checkbox";box.checked=checked;
      item.append(box,node("span","",label));
      return {item,box};
    }
    function password(label,name){
      const field=node("label","vaultField"), input=node("input");
      input.type="password";input.autocomplete="off";input.id=name;
      field.append(node("span","",label),input);
      return {field,input};
    }
    let pair={source:"",target:"",former:false};
    // Use room keys for selection. Previews hold aggregate counts and a
    // short-lived handle. Membership and content never come to the browser.
    function groupDesk(){
      const kinds=[["notes","长期摘要","份"],["habits","表达习惯","份"],["profiles","人物画像","份"],
                   ["rows","可接续问答","轮"],["former","只归档问答","轮"]];
      const groups=new Map(directory.groups.map(g=>["group:"+g.id,g.name+" · "+g.id]));
      const origins=new Map(groups);
      for(const key of Object.keys(snapshot.plan.scopes)){
        if(key.startsWith("group:")&&!origins.has(key))origins.set(key,"本地留档 · "+key.slice(6));
      }
      function picker(title,data){
        const field=node("label","vaultField"), list=node("select");
        list.add(new Option("请选择"+title,""));
        for(const [key,text] of data)list.add(new Option(text,key));
        field.append(node("span","",title),list);
        return {field,list};
      }
      const from=picker("来源群",origins), to=picker("目标群",groups);
      if(origins.has(pair.source))from.list.value=pair.source;
      if(groups.has(pair.target))to.list.value=pair.target;
      const fields=node("div","vaultCredentials"), former=choice("同时复制只归档的旧问答，继续只归档",pair.former);
      fields.append(from.field,to.field);
      const about=node("div","vaultAddress");
      about.append(node("strong","","给新群接上记忆，原群保留"),
        node("p","","群摘要和表达习惯供目标群参考。画像只补缺，安全问答仍按成员和人格隔离。私聊、权限、额度和全局成长不变。"),
        node("p","","已退群也可选本地留档。只匹配在来源群留有记录、现在仍在目标群的成员。"));
      const hint=node("p","scopeHint"), bar=node("div","vaultFoot");

      const ruleBox=node("section","groupFollow");
      let links,loadFailed=false;
      const name=(key)=>origins.get(key)||"本地留档 · "+key.slice(6);
      function selectLink(item){
        if(!groups.has(item.target))return;
        from.list.value=item.source;to.list.value=item.target;
        former.box.checked=item.state==="off"?false:item.former;
        sync();
      }
      function pause(item){
        const head=node("div","vaultAddress"),auth=password("管理台密码","pauseAdmin");
        head.append(node("strong","","暂停新成员自动补档"),
          node("p","",name(item.source)+" → "+name(item.target)),
          node("p","","暂停后已复制的档案会保留。恢复时会补查暂停期间加入、现在还在群里的成员。"));
        const controls=node("div","vaultFoot");
        const confirm=button("确认暂停",()=>execute(async()=>{
          if(!auth.input.value)return;
          const {value:password}=auth.input;auth.input.value="";confirm.disabled=true;
          try{
            await rpc("groupPause",{source:item.source,target:item.target,password});
            if(!live())return;
            message("自动补档已暂停，已复制的档案保留。");
            draw();
          }catch(err){if(live())draw();throw err;}
        }),"primary");
        confirm.disabled=true;auth.input.oninput=()=>{confirm.disabled=!auth.input.value;};
        controls.append(button("返回选群",draw),confirm);
        content.replaceChildren(head,auth.field,controls);
        message("");auth.input.focus();
      }
      function showLinks(){
        const head=node("div","vaultFoot");
        head.append(node("strong","","新成员自动补档"));
        ruleBox.replaceChildren(head);
        if(!links){
          ruleBox.append(node("p","scopeHint",loadFailed?"暂时无法读取补档设置，请刷新档案。":"正在读取补档设置…"));
          return;
        }
        const selected=links.find(item=>item.source===from.list.value&&item.target===to.list.value);
        if(!selected){
          ruleBox.append(node("p","scopeHint",links.length?"选择之前复制过的一对群，查看或调整补档设置。":"退出原群后，先用本地留档完成一次手动复制，再为这对群开启补档。"));
          for(const item of links){
            const row=node("div","followLine"), end=groups.has(item.target);
            row.append(node("span","",name(item.source)+" → "+name(item.target)),
              node("span","followState",item.state==="on"?"已开启":item.state==="paused"?"已暂停":"未开启"));
            if(end)row.append(button("选用",()=>selectLink(item)));
            else if(item.state==="on")row.append(button("暂停补档",()=>pause(item)));
            ruleBox.append(row);
          }
          return;
        }
        const on=selected.state==="on", paused=selected.state==="paused";
        head.append(node("span","followState",on?"已开启":paused?"已暂停":"未开启"));
        const info=node("p","scopeHint",
          "入群时核对，重启后和每 10 分钟补查。只补本人的画像和安全问答，已有内容优先。群摘要和表达习惯不重复复制。");
        ruleBox.append(info);
        if(on)ruleBox.append(node("p","scopeHint","重新加入来源群或关闭目标群的档案、画像时不会补档。名单核实失败后自动重试。"));
        const foot=node("div","vaultFoot");
        if(on||paused)foot.append(node("span","scopeHint","已保留 "+counts(selected.batches)+" 批补档 · "+(selected.former?"包含只归档问答":"不含只归档问答")));
        if(on)foot.append(button("暂停补档",()=>pause(selected)));
        else if(!groups.has(selected.source))foot.append(button(paused?"预览恢复补档":"预览开启补档",()=>review(false,true)));
        else foot.append(node("span","scopeHint","自动补档只适用于已退出的来源群。"));
        ruleBox.append(foot);
      }
      const review=(undo,follow=false)=>execute(async()=>{
        const selected={source:from.list.value,target:to.list.value,former:!undo&&former.box.checked,undo};
        if(!selected.source||!selected.target||selected.source===selected.target)return;
        pair={...selected,former:former.box.checked};
        if(follow)selected.follow=true;
        message("正在核对群成员和本地档案…");
        const res=await rpc("groupPlan",selected);
        if(!live())return;
        transfer=res.handle?{handle:res.handle}:null;
        message("");
        showPlan(selected,res);
      });
      const start=button("预览复制",()=>review(false),"primary");
      const undoBtn=button("预览撤销上次复制",()=>review(true));
      bar.append(undoBtn,start);
      function sync(){
        const same=from.list.value&&from.list.value===to.list.value;
        start.disabled=undoBtn.disabled=Boolean(same||!from.list.value||!to.list.value);
        hint.textContent=same?"请选择两个不同的群。":"仅限普通群。预览只显示数量，执行前需验证管理台密码。";
        hint.classList.toggle("featureWarning",Boolean(same));
        const selected=links?.find(item=>item.source===from.list.value&&item.target===to.list.value);
        undoBtn.textContent=selected?.recent?"预览撤销上次补档":"预览撤销上次复制";
        showLinks();
      }
      from.list.onchange=to.list.onchange=()=>{
        const existing=links?.find(item=>item.source===from.list.value&&item.target===to.list.value);
        former.box.checked=!!existing?.former;
        sync();
      };
      content.replaceChildren(about,fields,former.item,hint,bar,ruleBox);
      sync();
      const visible=()=>live()&&mode==="group"&&ruleBox.isConnected;
      rpc("groupLinks",{},visible).then(res=>{
        if(!visible())return;
        if(res.bot!==ids.bot||!Array.isArray(res.links))throw Error();
        links=res.links;
        for(const item of links){
          if(origins.has(item.source))continue;
          origins.set(item.source,name(item.source));
          from.list.add(new Option(name(item.source),item.source));
        }
        if(!from.list.value&&origins.has(pair.source))from.list.value=pair.source;
        sync();
      }).catch(()=>{if(visible()){loadFailed=true;links=null;showLinks();}});
      function showPlan(selected,res){
        const {plan,archived,handle}=res,{source,target,undo}=selected;
        const follow=selected.follow===true;
        const action=undo?"撤销":follow?"补档":"复制", header=node("div","vaultAddress");
        const back=()=>{discard();message("");draw();};
        header.append(node("strong","",origins.get(source)+" → "+groups.get(target)),
          node("p","",undo?(res.automatic?"撤销最近一批自动补档，并暂停自动补档。":"撤销最近一批手动复制。如已开启自动补档，将同时暂停。")+"后续变动会保留。":
            follow?"以下是现在可补的内容。开启后会核实后来入群的成员，即使当前没有可补记录也能开启。":
            (archived?"原群已离开，按本地档案匹配新群实时成员。":"已核对两群实时成员。")+
            " 匹配 "+counts(plan.matched)+" 人，未匹配 "+counts(plan.outside)+" 人。"));
        if(follow)header.append(node("p","",selected.former?"包含符合条件的只归档问答，仍不进入聊天。":"不复制只归档的旧问答。"));
        const table=node("table","groupTotals"), row=node("tr");
        const thead=node("thead"), tbody=node("tbody");
        for(const text of ["档案类型","可"+action,undo?"已移除":"已有","跳过"])row.append(node("th","",text));
        thead.append(row);
        const entries=follow||res.automatic?kinds.filter(([k])=>!["notes","habits"].includes(k)):kinds;
        for(const [name,label,unit] of entries){
          const tr=node("tr"), c=plan[name];
          const title=node("th","",label);
          title.scope="row";tr.append(title);
          for(const v of ["add","skip","blocked"])tr.append(node("td","",counts(c[v])+(v==="add"?" "+unit:"")));
          tbody.append(tr);
        }
        table.append(thead,tbody);
        const why=node("p","scopeHint",undo?"只移除仍与复制时一致的内容。":
          "已有内容不覆盖。冲突、受保护或未选的记录会跳过。只归档的旧问答不进入聊天，也不参与整理。");
        if(plan.candidates)why.append(" 其中 "+counts(plan.candidates)+" 份画像"+(undo?"将还原为原有发言记录。":"保留了新群原有的发言计数。"));
        const foot=node("div","vaultFoot");
        foot.append(button("返回选群",back));
        content.replaceChildren(header,table,why);
        if(!handle){
          content.append(node("p","scopeHint","没有可以"+action+"的记录。"),foot);
          return;
        }
        const check=choice(undo?"确认撤销本批并暂停自动补档，保留后续变动":
          follow?"只为这对群开启自动补档，按本人和人格隔离问答":"确认复制到目标群，群摘要可供该群成员参考",false);
        const auth=password("管理台密码 · 本次预览 10 分钟内有效","groupAdmin");
        const submit=button(follow?"确认开启补档":"确认"+action,()=>execute(async()=>{
          if(!check.box.checked||!auth.input.value)return;
          const {value:password}=auth.input;auth.input.value="";submit.disabled=true;
          message("正在重新核对并"+action+"，请勿重复操作…");
          let result;
          try{ result=await rpc("groupApply",{handle,password}); }
          catch(err){if(live()){discard();draw();}throw err;}
          if(!live())return;
          transfer=null;
          const done=entries.map(([name,label,unit])=>label+" "+counts(result.plan[name].add)+" "+unit).join(" · ");
          const receipt=node("div","vaultAddress");
          receipt.append(node("strong","",(follow?"自动补档已开启":"已"+action)+" · "+groups.get(target)),node("p","",done),
            node("p","","原群档案保留。本次未发送消息，也未调用模型。"));
          if(follow)receipt.append(node("p","","后续入群时核对，每 10 分钟补查。返回选群可暂停或预览撤销。"));
          if(undo&&res.automatic)receipt.append(node("p","","自动补档已暂停。已撤销的记录不会再自动补回。"));
          content.replaceChildren(receipt,button("返回选群",back));
          message("");
          try{await refresh();}catch{message("操作已完成，统计暂未刷新。请刷新档案核对。",true);}
        }),"primary");
        submit.disabled=true;
        check.box.onchange=auth.input.oninput=()=>{submit.disabled=!check.box.checked||!auth.input.value;};
        foot.append(submit);
        content.append(check.item,auth.field,foot);
      }
    }
    function arrange(){
      const keys=Object.keys(snapshot.plan.scopes).filter(k=>snapshot.plan.scopes[k].rows.add);
      const roomName=k=>(k.startsWith("group:")?"群聊":"私聊")+" · "+(places.get(k)||"未在当前名册")+" · "+k.split(":")[1];
      keys.sort((a,b)=>roomName(a).localeCompare(roomName(b),"zh-CN",{numeric:true}));
      function leave(){discard();message("");draw();}
      const header=node("div","vaultFoot"), list=node("div","vaultList arrangeList");
      const title=node("h3","",receipt?"核对整理范围":"选择要整理的会话");
      title.tabIndex=-1;
      header.append(title,button("返回档案",leave));
      content.append(header);
      title.focus({preventScroll:true});
      const footer=node("div","vaultFoot");
      if(!receipt){
        const bar=node("div","vaultBar arrangeBar"), query=node("input");
        query.type="search";query.placeholder="搜索群名、好友或号码";
        query.setAttribute("aria-label","搜索待整理会话");
        const selected=node("p","scopeHint"), options=new Map();
        const submit=button("预览整理范围",()=>execute(async()=>{
          message("正在核对可整理的问答数量…");
          try{
            receipt=await rpc("digestPlan",{scopes:[...pick],migratedOnly});
            message("");draw();
          }catch(err){message(err.message,true);}
        }),"primary");
        const empty=node("p","scopeHint",keys.length?"没有匹配的会话":"有安全问答后即可整理。");
        function update(){
          const term=query.value.trim().toLowerCase();
          let visible=0;
          for(const [k,{item,box}] of options){
            item.hidden=!roomName(k).toLowerCase().includes(term);
            if(!item.hidden)visible++;
            box.checked=pick.has(k);
          }
          empty.hidden=visible>0;
          submit.disabled=!pick.size;
          selected.textContent="已选 "+counts(pick.size)+" / "+counts(keys.length)+" 个会话。预览只统计数量，不调用模型。";
        }
        for(const k of keys){
          const opt=choice(roomName(k),pick.has(k));
          opt.item.classList.add("vaultScope");
          opt.item.append(node("small","",counts(snapshot.plan.scopes[k].rows.add)+" 轮问答"));
          opt.box.onchange=()=>{if(opt.box.checked)pick.add(k);else pick.delete(k);update();};
          list.append(opt.item);
          options.set(k,opt);
        }
        query.oninput=update;
        const history=choice("只整理迁移问答",migratedOnly);
        history.box.onchange=()=>{migratedOnly=history.box.checked;};
        bar.append(query,button("全选会话",()=>{pick=new Set(keys);query.value="";update();}),
          button("清空选择",()=>{pick.clear();update();}));
        list.append(empty);
        footer.append(selected,submit);
        content.append(node("p","scopeHint","可单选或多选。全选会话包含搜索范围外的所有群聊和私聊。"),bar,list,
          history.item,node("p","scopeHint","勾选后，新问答仍按原来的节奏整理。列表显示各会话总轮数，可整理数量以预览为准。"),footer);
        update();
        return;
      }
      const plan=receipt.plan;
      if(migratedOnly)title.textContent="核对整理范围 · 只整理迁移问答";
      const sum=k=>Object.values(plan).reduce((n,row)=>n+row[k],0);
      const ready=sum("ready"), former=sum("former"), migrated=sum("migrated");
      const stats=node("div","vaultStats arrangeStats");
      for(const [name,value] of [["所选会话",pick.size],["可整理问答",ready],["其中迁移问答",migrated],["其中仅归档",former]]){
        const item=node("div");
        item.append(node("span","",name),node("strong","",counts(value)));
        stats.append(item);
      }
      for(const key of keys.filter(k=>pick.has(k))){
        const row=plan[key], entry=node("div","arrangeRow");
        const extra=[[row.migrated,"迁移"],[row.former,"仅归档"],[row.queued,"已排队"],
          [row.disabled,"开关限制"],[row.protected,"受保护"],[row.settled,"已处理或未参与"]]
          .filter(([n])=>n).map(([n,label])=>label+" "+counts(n)).join(" · ");
        entry.append(node("span","",roomName(key)),node("strong","",counts(row.ready)+" 轮可整理"));
        if(extra)entry.append(node("small","",extra));
        list.append(entry);
      }
      function back(){
        if(receipt)rpc("discard",{handle:receipt.handle}).catch(()=>{});
        receipt=null;message("");draw();
      }
      const submit=button(ready?"确认整理 "+counts(ready)+" 轮":"暂无可整理问答",()=>execute(async()=>{
        const handle=receipt.handle;
        receipt=null;
        message("正在提交，请勿重复操作…");
        let result;
        try{result=await rpc("digestStart",{handle});}
        catch(err){draw();message(err.message,true);return;}
        if(!live())return;
        pick=null;migratedOnly=false;
        try{
          await refresh();
          draw();
          message("已提交 "+counts(result.queued)+" 轮。可继续使用管理台，后台会保存整理进度。");
        }catch(err){
          draw();message("已提交 "+counts(result.queued)+" 轮。请点「刷新」核对进度。",true);
        }
      }),"primary");
      submit.disabled=!ready;
      footer.append(button("重新选择",back),submit);
      content.append(stats,list);
      if(ready){
        const notice=node("div","vaultAddress");
        notice.append(node("strong","","确认后会调用模型并计入用量"),
          node("p","","按会话和人格分开整理。摘要供同群成员参考，私聊独立。仅琪露诺累计表达习惯，遵循各会话的开关。"));
        if(former)notice.append(node("p","","仅归档的旧问答只用于提炼摘要和习惯，不会恢复原始问答。"));
        notice.append(node("p","","已处理、撤回或清除的问答不重复使用。预览 10 分钟内有效。"));
        content.append(notice);
      }else content.append(node("p","scopeHint","无需重复提交。可核对会话开关，或等待新的安全问答。"));
      content.append(footer);
    }
    function readArchive(){
      const grid=node("div","archiveReader"), nav=node("div","archiveScope");
      nav.setAttribute("role","group");
      nav.setAttribute("aria-label","选择档案");
      const pane=node("section","archivePage");
      pane.setAttribute("aria-live","polite");
      pane.setAttribute("aria-label","档案内容");
      const list=node("div","archiveRooms");
      const controls=node("div","vaultBar archiveFilter"), kind=node("select"), query=node("input");
      kind.setAttribute("aria-label","筛选会话类型");
      for(const [value,name] of [["","全部"],["group:","群聊"],["private:","私聊"]])kind.add(new Option(name,value));
      kind.value=reader.kind;
      query.type="search";query.placeholder="群名、好友或号码";query.value=reader.term;
      query.setAttribute("aria-label","搜索档案会话");
      controls.append(kind,query);
      const choices=new Map();
      function option(key,symbol,title,sub,detail){
        const btn=button("",()=>choose(key),"archiveEntry");
        const text=node("span"), badge=node("span","archiveBadge");
        badge.append(icon(symbol));
        text.append(node("strong","",title),node("small","",sub));
        if(detail)text.append(node("small","",detail));
        btn.append(badge,text);
        btn.dataset.scope=key;
        btn.title=title;
        choices.set(key,{btn,title,sub,symbol});
        return btn;
      }
      nav.append(option("growth","snow","琪露诺的成长","全局表达习惯"),controls,list);
      const rooms=Object.entries(snapshot.plan.scopes);
      rooms.sort(([a],[b])=>a.split(":")[0].localeCompare(b.split(":")[0]) ||
        (places.get(a)||a).localeCompare(places.get(b)||b,"zh-CN",{numeric:true}));
      for(const [key,p] of rooms){
        const [type,id]=key.split(":"), group=type==="group";
        const label=(group?"群聊 · ":"私聊 · ")+id;
        const detail=[counts(p.rows.add)+" 轮问答",p.notes.add?counts(p.notes.add)+" 份摘要":"",
          p.habits.add?"含习惯":""].filter(Boolean).join(" · ");
        list.append(option(key,group?"people":"person",places.get(key)||"未在当前名册",label,
          detail));
      }
      const empty=node("p","scopeHint",rooms.length?"没有匹配的会话":"有了安全问答后，会话会出现在这里。");
      list.append(empty);
      function filter(){
        reader.kind=kind.value;reader.term=query.value;
        const term=reader.term.trim().toLowerCase();
        let total=0;
        for(const [key,{btn,title,sub}] of choices){
          if(key==="growth")continue;
          btn.hidden=!key.startsWith(reader.kind)||!(title+" "+sub).toLowerCase().includes(term);
          if(!btn.hidden)total++;
        }
        empty.hidden=total!==0;
      }
      query.oninput=kind.onchange=()=>{
        filter();
        if(choices.get(reader.key)?.btn.hidden)choose("growth");
      };
      filter();
      grid.append(nav,pane);content.append(grid);
      let stamp=0;
      async function choose(key){
        const token=++stamp;
        const current=()=>live() && mode==="view" && pane.isConnected && stamp===token;
        reader.key=key;
        for(const [scope,item] of choices)item.btn.setAttribute("aria-pressed",scope===key);
        const {title,sub,symbol}=choices.get(key);
        const heading=node("div","archiveHeading");
        heading.append(icon(symbol),node("h3","",key==="growth"?"琪露诺的成长档案":title));
        const main=node("div","archiveDetail");
        pane.setAttribute("aria-busy","true");
        pane.replaceChildren(heading,node("p","scopeHint",key==="growth"
          ?"汇总各会话中学到的表达习惯。聊天时优先参考排名前两项。":sub+
          (key.startsWith("group:")?" · 同群共享摘要，成员问答各自隔离":" · 仅此私聊")),main);
        main.append(node("p","scopeHint","正在读取档案…"));
        try{
          const result=await rpc("view",{scope:key},current);
          if(!current())return;
          if(result.bot!==ids.bot || result.scope!==key)throw Error("档案来源已变化，请刷新");
          main.replaceChildren();
          if(key==="growth")showGrowth(main,result.growth);
          else for(const v of result.voices)showVoice(main,v);
        }catch(err){
          if(current())main.replaceChildren(node("p","featureWarning",err.message),button("重新读取",()=>choose(key)));
        }finally{
          if(current())pane.setAttribute("aria-busy","false");
        }
      }
      choose(choices.has(reader.key)&&!choices.get(reader.key).btn.hidden?reader.key:"growth");
    }
    function showGrowth(main,entries){
      if(!entries.length){
        const blank=node("div","archiveBlank");
        blank.append(icon("snow"),node("strong","","还没有积累表达习惯"),
          node("p","scopeHint","开启「琪露诺的成长与习惯」后，新对话经过后台整理，学到的习惯会出现在这里。"));
        main.append(blank);
        return;
      }
      const chart=node("ol","archiveChart");
      for(const item of entries){
        const row=node("li"), label=node("span","archiveTrait"), bar=node("progress");
        label.append(node("strong","",item.style));
        if(item.common)label.append(node("small","","常用"));
        const times=BigInt(item.count).toLocaleString("zh-CN")+" 次";
        bar.max=Number(entries[0].count);bar.value=Number(item.count);
        bar.setAttribute("aria-label",item.style);bar.setAttribute("aria-valuetext",times);
        row.append(label,bar,node("span","",times));chart.append(row);
      }
      main.append(chart,node("p","scopeHint","次数按后台整理时选中该习惯的次数累计，每次整理可选多项。"));
    }
    function showVoice(main,v){
      const cirno=v.persona==="cirno";
      const block=node("article","archiveVoice"), line=node("div","archiveLine");
      const time=seconds=>new Date(seconds*1000).toLocaleString("zh-CN",{hour12:false});
      line.append(node("h4","",cirno?"琪露诺":"上白泽慧音"),node("small","",counts(v.rows)+" 轮问答"));
      const status=[];
      if(v.at)status.push("上次整理 "+time(v.at));
      if(v.waiting)status.push(counts(v.waiting)+" 轮待整理");
      if(v.retry)status.push(v.retry*1000>Date.now()?"预计重试 "+time(v.retry):"等待重试");
      if(!v.summaryOn)status.push("长期摘要已关闭");
      if(cirno&&!v.habitsOn)status.push("成长记录已关闭");
      block.append(line);
      if(status.length)block.append(node("p","scopeHint",status.join(" · ")));
      function part(title,values,css){
        const field=node("div","archivePart"), items=node(css?"div":"ul",css);
        field.append(node("strong","",title));
        for(const text of values)items.append(node(css?"span":"li","",text));
        field.append(values.length?items:node("span","scopeHint","暂无"));
        block.append(field);
      }
      if(v.topics.length||v.agreements.length){
        part("常聊话题",v.topics,"archiveTags");
        part("长期约定",v.agreements,"");
      }else{
        let msg="还没有长期摘要。";
        if(v.summaryOn){
          if(v.waiting)msg+="新问答正在等待后台整理。";
          else if(v.at)msg+="上一次整理没有提炼出稳定的话题或约定。";
          else msg+="导入的问答不会自动补做摘要。可点「手动整理」预览可用轮数。";
        }
        block.append(node("p","scopeHint archiveEmpty",msg));
      }
      if(cirno)part("表达习惯",v.habits,"archiveTags archiveTone");
      else block.append(node("p","scopeHint","仅琪露诺积累会话表达习惯。"));
      main.append(block);
    }
    const plus=c=>c.add+c.skip+c.blocked;
    function draw(){
      if(!live())return;
      stopPoll();
      reload.hidden=Boolean(pick);
      organize.hidden=mode!=="view"||Boolean(pick)||!snapshot?.manual;
      queue.hidden=true;
      const importing=mode==="import";
      const desc=importing?"先校验文件并预览。只补齐缺失记录，保留现有内容。":"选择内容后下载加密文件。到新管理台导入即可，换模型登录无需搬走档案。";
      const buttons=[["view","查看档案"],["export","导出档案"],["import","导入档案"],["group","跨群复制"]].map(([v,label])=>{
        const el=button(label,()=>{if(mode!==v)switchTo(v);else if(pick){discard();message("");draw();}});
        el.setAttribute("aria-pressed",mode===v);
        return el;
      });
      tabs.replaceChildren(...buttons);
      if(mode==="group"){groupDesk();return;}
      if(mode==="view"){
        content.replaceChildren();
        if(pick){arrange();return;}
        progress();
        readArchive();
        return;
      }
      content.replaceChildren(node("p","scopeHint",desc));
      if(importing&&!preview){
        const picker=node("input","vaultFile");
        picker.type="file";picker.id="archiveFile";picker.accept=".cirno";
        const fileBox=node("label","vaultField");
        fileBox.append(node("span","","加密档案文件 · 单个文件最多 48 MiB"),picker);
        picker.onchange=()=>{
          file=picker.files[0];
          message("");
        };
        content.append(fileBox);
      }
      let selected,overview,settings,confirm,buttonText;
      if(!importing||preview){
        const data=importing?preview:snapshot;
        const entries=Object.entries(data.plan.scopes);
        if(importing){
          const cross=preview.source!==ids.bot;
          const address=node("div","vaultAddress");
          address.append(node("strong","",cross?"跨机器人迁移":"同一机器人恢复"),
            node("p","","档案 QQ "+preview.source+" → 当前 QQ "+ids.bot),
            node("p","",cross?"群号与成员 QQ 原样保留。导入不授予私聊或管理权限，也不会提交旧问答重新总结。":"不会重置当前用量、插件权限和好友绑定。"),
            button("更换文件",()=>switchTo("import")));
          content.append(address);
          confirm=choice(cross?"我确认将旧机器人 "+preview.source+" 的所选档案绑定到当前机器人 "+ids.bot:"我已核对所选档案，只合并缺失内容",false);
        }
        const tags=node("div","vaultTags");
        const options={};
        for(const [key,label] of [["rows","安全问答"],["groups","群聊摘要"],["private","私聊摘要"],
                    ["habits","会话习惯"],["growth","琪露诺全局成长"]]){
          const has=key==="growth"?plus(data.plan.growth)>0:entries.some(([k,v])=>{
            if(key==="groups"&&!k.startsWith("group:")||key==="private"&&!k.startsWith("private:"))return false;
            return plus(v[key]||v.notes)>0;
          });
          const {item,box}=choice(label,has&&key!=="growth");
          box.dataset.kind=key;box.disabled=!has;
          options[key]=box;tags.append(item);
        }
        content.append(node("h3","","档案内容"),tags,node("p","scopeHint","全局成长独立选择，仅含语气和表达习惯。问答、摘要及会话习惯按下方范围处理。"));
        const scopeList=node("div","vaultList"), bar=node("div","vaultBar");
        const query=node("input");query.type="search";query.placeholder="搜索群名、好友或 QQ 号";
        query.setAttribute("aria-label",query.placeholder);
        const select=node("select");select.setAttribute("aria-label","会话类型");
        for(const [value,label] of [["","全部会话"],["group:","群聊"],["private:","私聊"]])select.add(new Option(label,value));
        const pickers=[];
        function bulk(on){for(const row of pickers)if(!row.item.hidden)row.box.checked=on;update();}
        bar.append(select,query,button("全选可见",()=>bulk(true)),button("取消可见",()=>bulk(false)));
        for(const [key,p] of entries){
          const [kind,id]=key.split(":");
          const caption=(kind==="group"?"群聊":"私聊")+" · "+(places.get(key)||"未在当前名册")+" · "+id;
          const {item,box}=choice(caption,false);
          box.dataset.scope=key;
          item.classList.add("vaultScope");
          const info=counts(plus(p.rows))+" 轮问答 · "+plus(p.notes)+" 份摘要 · "+plus(p.habits)+" 份习惯";
          item.append(node("small","",info));
          pickers.push({item,box,key,label:caption.toLowerCase(),p});
          scopeList.append(item);
        }
        const empty=node("p","scopeHint",entries.length?"没有匹配的会话":"暂无可选会话，新记录会在安全问答送达后出现。");
        function filter(){
          const word=query.value.toLowerCase().trim();
          for(const row of pickers)row.item.hidden=!row.key.startsWith(select.value)||!row.label.includes(word);
          empty.hidden=pickers.some(r=>!r.item.hidden);
        }
        query.oninput=select.onchange=filter;filter();
        scopeList.append(empty);
        overview=node("div","vaultOverview");
        const period=node("details","vaultPeriod");
        const dates=node("div","vaultCredentials");
        function day(label){
          const field=node("label","vaultField"),input=node("input");
          input.type="date";
          field.append(node("span","",label),input);dates.append(field);
          return input;
        }
        const first=day("起始日期"), last=day("结束日期（含当天）");
        period.append(node("summary","","按日期分批导出问答（可选）"),dates,
          node("p","scopeHint","按本机时区选取。只有安全问答按日期筛选，已选摘要和表达习惯仍导出当前版本。单个文件最多 48 MiB。"));
        function bounds(){
          if(!first.value&&!last.value)return null;
          const begin=new Date(first.value+"T00:00:00"),end=new Date(last.value+"T00:00:00");
          end.setDate(end.getDate()+1);
          return begin>=0&&end>begin?[+begin,+end]:false;
        }
        function update(){
          settings=Object.fromEntries(Object.entries(options).map(([k,b])=>[k,b.checked]));
          period.hidden=importing||!settings.rows;
          const range=period.hidden?null:bounds();
          if(range)settings.window=range;
          selected=pickers.filter(r=>r.box.checked);
          settings.scopes=selected.map(r=>r.key);
          const tally={add:0,skip:0,blocked:0};
          function sum(c){for(const k in tally)tally[k]+=c[k];}
          for(const r of selected){
            if(settings.rows)sum(r.p.rows);
            if(settings.habits)sum(r.p.habits);
            if(r.key.startsWith("group:")?settings.groups:settings.private)sum(r.p.notes);
          }
          if(settings.growth)sum(data.plan.growth);
          const note="已选 "+selected.length+" 个会话 · ";
          overview.textContent=note+(importing?"可新增 "+counts(tally.add)+" 项 · 重复 "+counts(tally.skip)+" 项 · 冲突或受保护 "+counts(tally.blocked)+" 项":"将导出 "+counts(tally.add)+" 项");
          if(range)overview.textContent=note+"问答仅导出 "+first.value+" 至 "+last.value+" 的部分";
          if(range===false)overview.textContent="请填写完整的起止日期，结束日期不能早于起始日期。";
          buttonText.disabled=!tally.add || range===false || importing&&!confirm.box.checked;
        }
        tags.onchange=scopeList.onchange=update;
        first.oninput=last.oninput=update;
        if(confirm)confirm.box.onchange=update;
        content.append(node("h3","","会话范围"),bar,scopeList,period,overview);
        if(confirm)content.append(confirm.item);
        buttonText=button(importing?"合并所选档案":"下载加密档案",submit,"primary");
        update();
      }else buttonText=button("验证并预览",submit,"primary");
      const fields=node("div","vaultCredentials");
      const admin=password("管理台密码","archiveAdmin");
      const phrase=password(importing?"原档案口令（用于解密）":"设置独立档案口令","archiveSecret");
      const again=password("再次输入档案口令","archiveAgain");
      fields.append(admin.field,phrase.field);
      if(!importing)fields.append(again.field);
      const foot=node("div","vaultFoot");
      foot.append(node("p","scopeHint",importing&&preview?"请再次验证两项密码。预览保留 10 分钟。":"档案口令至少 12 个字符，不能与管理台密码相同。请单独保管，遗失无法恢复。"),buttonText);
      content.append(fields,foot);
      async function submit(){
        await execute(async()=>{
          const [password,passphrase]=[admin.input.value,phrase.input.value];
          if(!password||[...passphrase.trim()].length<12||passphrase===password)throw Error("请填写管理台密码和独立的档案口令，口令至少 12 个字符");
          if(!importing&&passphrase!==again.input.value)throw Error("两次输入的档案口令不一致");
          if(importing&&!preview&&(!file||file.size<16||file.size>48*1024*1024))
            throw Error("请选择不超过 48 MiB 的加密档案");
          admin.input.value=phrase.input.value=again.input.value="";
          if(!importing){
            message("正在加密所选档案…");
            const task=await rpc("export",{password,passphrase,selection:settings});
            try{
              const parts=[];
              for(let offset=0;offset<task.size;offset+=task.chunk){
                if(!live())return;
                const {part}=await rpc("download",{handle:task.handle,offset});
                if(part.length!==Math.min(task.chunk,task.size-offset))throw Error("档案传输不完整，请重试");
                parts.push(part);
              }
              if(!live())return;
              const url=URL.createObjectURL(new Blob(parts,{type:"application/octet-stream"}));
              const link=node("a");
              const date=t=>new Date(t).toLocaleDateString("sv-SE").replace(/[^0-9-]/g,"");
              const suffix=settings.window?date(settings.window[0])+"_"+date(settings.window[1]-1):date(Date.now());
              link.href=url;link.download="cirno-"+suffix+".cirno";
              link.textContent="保存加密文件";
              message("已生成加密档案。若未开始下载，请点击 ");
              status.append(link);link.click();
              setTimeout(()=>{URL.revokeObjectURL(url);link.remove();},60*1000);
            }finally{await rpc("discard",{handle:task.handle}).catch(()=>{});}
          }else if(!preview){
            discard();message("正在传输加密文件…");
            const input=file;
            transfer=await rpc("begin",{password,size:input.size});
            for(let offset=0;offset<input.size;offset+=transfer.chunk){
              if(!live()){discard();return;}
              const part=await input.slice(offset,offset+transfer.chunk).text();
              await rpc("upload",{handle:transfer.handle,offset,part});
            }
            message("正在核对来源、版本和重复记录…");
            preview=await rpc("preview",{password,passphrase,handle:transfer.handle});
            if(!live()){discard();return;}
            message("");draw();
          }else{
            if(!confirm.box.checked)throw Error("请核对并确认绑定目标");
            message("正在合并，请勿重复提交…");
            const {source,revision}=preview;
            const result=await rpc("import",{password,passphrase,selection:settings,source,revision,
              handle:transfer.handle,bind:source===ids.bot?null:[source,ids.bot]});
            if(!live())return;
            const total=Object.values(result.plan.scopes).reduce((n,s)=>n+s.rows.add+s.notes.add+s.habits.add,result.plan.growth.add);
            preview=file=transfer=null;
            await refresh();
            if(!live())return;
            draw();
            message("已合并 "+counts(total)+" 项。已有记录保留，下一次聊天会按原群号和成员 QQ 读取。");
          }
        });
      }
    }
    await execute(async()=>{await refresh();draw();});
  }

  async function accountDesk(host,seq,view=null){
    const current=()=>seq===ticket && policy && active==="netease" && detail==="accounts";
    if(!current()) return;
    const base={plugin:"netease",bot:settings.bot,owner:settings.owner};
    const wrap=node("div","settingsBlock ncAccounts");
    const caption=node("div","settingCaption");
    const heading=node("div","settingTarget");
    const reload=button("刷新账号",()=>accountDesk(host,++ticket),"clear");
    reload.prepend(icon("refreshIcon"));
    heading.append(icon("music"),node("h2","","账号分配"));
    caption.append(heading,reload);
    wrap.append(caption);
    host.replaceChildren(wrap);
    if(!view){
      reload.disabled=true;
      const loading=node("p","featureFootnote","正在核对网易云账号…");
      wrap.append(loading);
      try{view=await request("periodic",{...base,op:"getAccounts"});}
      catch(err){if(current())loading.textContent=err.message;return;}
      finally{reload.disabled=false;}
      if(!current()) return;
      loading.remove();
    }
    const accounts=view.accounts;
    const people=directory.friends.filter(p=>p.id!==base.bot);
    const book=new Map(people.map(p=>[p.id,p]));
    const who=person=>(person.id===base.owner?"我 · ":"")+label(person);
    const summary=id=>id ? (book.has(id)?who(book.get(id)):"已非好友")+" · "+id : "未分配";
    const known=accounts.filter(a=>a.key && !a.inactive);
    const assigned=known.filter(a=>a.user);
    const count=node("span","ncCount",assigned.length+" / "+known.length+" 已分配");
    heading.append(count);
    wrap.append(node("p","ncLead","每个账号选一位收件人。仅私聊发送新签到结果，未分配不发送。分配不会开启指令权限。"));
    if(!view.reports){
      wrap.append(node("p","ncWarning","签到报告总开关已关闭。请到「功能设置 → 全局默认」开启。"));
    }
    if(!accounts.length){
      wrap.append(node("p","ncBlank","还没有可分配的账号。请先在 NCMM 中添加网易云账号，再刷新。"));
      return;
    }
    const cards=node("div","ncCards");
    wrap.append(cards);
    let opened=null;
    function role(a){
      if(a.inactive) return "原分配";
      if(a.main) return "主账号";
      return "副账号";
    }
    function paused(a){
      if(a.inactive || !a.key) return "无法核验账号。请在 NCMM 检查登录后刷新。";
      if(!a.user) return "";
      if(!book.has(a.user)) return "收件人已不在好友列表，请更换。";
      if(!view.reports) return "签到报告总开关已关闭。";
      if(a.user===base.owner && !view.ownerNotify) return "你的个人通知已关闭。私聊发送「网易通知 开」恢复。";
      if((settings.friends[a.user]?.neteaseReport ?? settings.defaults.neteaseReport ?? true)===false)
        return "收件人的报告开关已关闭。可在「功能设置」中调整。";
      return "";
    }
    function confirmChange(a,id){
      if(!current() || id===a.user) return;
      const msg=[role(a)+" · "+a.name,"当前收件人　"+summary(a.user),
        id?"新收件人　　"+summary(id):"取消后将停止发送这个账号的报告。",
        "",id?"仅发送分配后的新结果。如对方已有查询权限，也可查看该账号最近的签到记录。":"网易云账号和签到计划不受影响。"].join("\n");
      ask(id?"确认分配收件人？":"取消这个分配？",msg,id?"确认分配":"取消分配",async()=>{
        if(!current()) return;
        try{
          const result=await request("periodic",{...base,op:"setAccount",revision:view.revision,key:a.key,user:id});
          if(!current()) return;
          await accountDesk(host,++ticket,result);
          notify(id?"已更新私聊收件人":"已取消分配");
        }catch(err){
          if(current()) await accountDesk(host,++ticket);
          throw err;
        }
      });
    }
    for(const a of accounts){
      const card=node("section","ncCard");
      const top=node("div","ncTop"),title=node("div","ncTitle");
      const symbol=node("span","ncSymbol");
      symbol.append(icon("music"));
      const text=node("div");
      text.append(node("span","ncRole",role(a)),node("h3","",a.name));
      title.append(symbol,text);
      const why=paused(a);
      const state=why?"paused":a.user?"assigned":"free";
      top.append(title,node("span","ncState "+state,why?"已暂停":a.user?"已分配":"未分配"));
      const recipient=node("div","ncRecipient");
      recipient.append(node("span","ncRole","QQ 私聊收件人"));
      if(a.user){
        const friend=book.get(a.user);
        recipient.append(node("strong","",friend?who(friend):"已非好友"),node("span","ncQQ","QQ "+a.user));
      }else recipient.append(node("strong","ncEmpty",a.key?"尚未选择收件人":"等待核验"));
      card.append(top,recipient);
      if(why) card.append(node("p","ncHint",why));
      const actions=node("div","ncActions");
      const slot=node("div","ncPicker");
      slot.hidden=true;
      if(a.user) actions.append(button("取消分配",()=>confirmChange(a,""),"clear ncClear"));
      if(a.key && !a.inactive){
        const assign=button(a.user?"更换收件人":"选择收件人",()=>{
          if(opened){const close=opened;opened=null;close();if(close===hide)return;}
          opened=hide;
          assign.setAttribute("aria-expanded","true");
          slot.hidden=false;
          const field=node("input");
          field.type="search";
          field.placeholder="搜索昵称、备注或 QQ 号";
          field.setAttribute("aria-label",a.name+"的收件人");
          const filter=node("label","search");
          filter.append(icon("search"),field);
          const options=node("div","ncPeople");
          const draw=()=>{
            const q=field.value.trim().toLowerCase();
            options.replaceChildren();
            const matches=people.filter(p=>(who(p)+" "+p.id).toLowerCase().includes(q));
            matches.sort((a,b)=>Number(b.id===base.owner)-Number(a.id===base.owner));
            for(const person of matches){
              const pick=button("",()=>confirmChange(a,person.id),"ncPerson");
              pick.append(node("span","",who(person)),node("small","","QQ "+person.id));
              if(person.id===a.user){
                pick.disabled=true;
                pick.append(node("small","ncCurrent","当前"));
              }
              options.append(pick);
            }
            if(!matches.length) options.append(node("p","ncBlank","没有匹配的好友"));
          };
          field.oninput=draw;
          slot.onkeydown=e=>{if(e.key==="Escape"){hide();opened=null;assign.focus();}};
          slot.replaceChildren(filter,options);
          draw();field.focus();
        },"ncSelect");
        function hide(){slot.hidden=true;slot.replaceChildren();assign.setAttribute("aria-expanded","false");}
        assign.setAttribute("aria-expanded","false");
        assign.setAttribute("aria-label",a.name+" · "+assign.textContent);
        actions.append(assign);
      }
      if(actions.childElementCount)card.append(actions,slot);
      cards.append(card);
    }
    wrap.append(node("p","ncFooter","想让好友查记录？还需在「白名单」中勾选好友，在群内查询还需勾选该群。整批手动签到仅限管理员。"));
  }

  async function syncTask(key,seq,data=null){
    const host=$("periodicPanel");
    const task=tasks[key];
    if(seq!==ticket || !policy) return;
    host.hidden=false;
    const caption=node("div","settingCaption");
    const left=node("div","settingTarget");
    left.append(icon("again"),node("h2","","自动任务与报告"));
    const reload=button("刷新状态",()=>syncTask(key,seq),"clear");
    reload.prepend(icon("refreshIcon"));
    caption.append(left,reload);
    host.replaceChildren(caption);
    const base={bot:settings.bot,owner:settings.owner,plugin:key};
    if(!data){
      reload.disabled=true;
      const loading=node("p","featureFootnote","正在核对任务状态…");
      host.append(loading);
      try{data=await request("periodic",{...base,op:"getPeriodic"});}
      catch(err){
        if(seq===ticket) loading.textContent=err.message;
        return;
      }finally{reload.disabled=false;}
      if(seq!==ticket || !policy) return;
      loading.remove();
    }
    for(const [index,field] of ["auto","report"].entries()){
      const [name,hint]=task[index];
      const row=node("div","settingRow"), info=node("div","settingInfo");
      info.append(node("strong","",name),node("p","",hint));
      const unavailable=field==="auto" && data.readOnly;
      if(unavailable) info.append(node("p","featureWarning",reasons[data.reason]||"暂不可编辑。"));
      const known=typeof data[field]==="boolean";
      const control=known?toggle(name,data[field],next=>{
        const verb=next?"开启":"关闭";
        const description=field==="auto" && key==="netease"?"将修改现有网易云每日签到计划的启用状态，不会立即执行签到。":
          "本次仅修改「"+name+"」，其他开关保持不变。已经开始的任务不会被撤销。";
        ask(verb+pages[key][0]+name+"？",description,"确认"+verb,async()=>{
          if(seq!==ticket || !policy) return;
          try{
            const res=await request("periodic",{...base,op:"setPeriodic",field,enabled:next,revision:data.revision});
            await syncTask(key,seq,res);
            notify(name+"已"+verb);
          }catch(err){
            await syncTask(key,seq);
            throw err;
          }
        });
      }):node("span","taskUnknown","未知");
      control.disabled=unavailable;
      row.append(info,control);host.append(row);
    }
  }
  return {
    clear,dirty,guard,
    sendsCardNotice(){return settings?.defaults?.cardNotice!==false;},
    init(data){settings=data.settings;catalog=data.catalog;},
    render(){menu();tabs();panel();return detail===true;}
  };
})();
