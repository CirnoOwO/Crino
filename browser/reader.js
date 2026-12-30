// The browser returns descriptions and handles separately. Only descriptions
// reach the text model, which can select an index, never a URL, code or text.
({source, search, rss}) => {
  const clean = s => String(s || "").replace(/\s+/g, " ").trim();
  const visible = e => e && !e.closest("[hidden],[inert],[aria-hidden=true]") &&
    e.getClientRects().length && e.checkVisibility({opacityProperty:true, visibilityProperty:true});
  const text = e => clean(e?.innerText || e?.textContent);
  const label = e => clean(e.getAttribute("aria-label") || text(e.labels?.[0]) ||
    text(e) || e.title || e.querySelector("img")?.alt);
  const sensitive = /(?:\d[ -]*){7}|[\w.+-]+@[\w.-]+|密码|私钥|群号|授权码|手机号|手机号码|验证码|登录凭证|口令|访问令牌|Bearer\s|\[CQ:|passw(?:or)?d|[a-z0-9_-]{36,}/i;
  const hidden = /https?:\/\/\S+|[\w.+-]+@[\w.-]+|(?:\d[ -]*){7,}|[a-z0-9_-]{36,}|[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/gi;
  const risk = /登录|登陆|注销|退出|注册|付款|支付|转账|打赏|捐赠|购买|购物车|订单|下单|删除|清空|添加|发送|下载|上传|导出|回复|转发|发帖|报名|预订|订阅|关注|签到|投票|收藏|点赞|打卡|分享|同意|接受|授权|保存|修改|编辑|绑定|验证|提交|交卷|完成答题|答题|测验|抽奖|兑换|创建|加入|邀请|设置|\b(?:log\s*(in|out)|sign\s*(in|up|out)|register|checkout|order|buy|pay|delete|remove|create|send|publish|post|upload|download|vote|like|star|edit|subscribe|follow|reply|save|accept|submit|apply now|join|donate|login|logout|authorize)\b/i;
  const redact = s => clean(s).replace(hidden, "…").replace(/[\[\]<>@\\{}]/g," ");
  const safeLink = raw => {
    if (!raw || raw.length > 640) return "";
    try {
      const u = new URL(raw, location.href);
      if (u.protocol !== "https:" || u.username || u.password || u.port) return "";
      u.hash = "";
      return u.href;
    } catch { return ""; }
  };
  const controls = [], targets = [], handles = [], seen = new Set();
  const add = (el, kind, title, dest="", idx=-1) => {
    const name = redact(title).slice(0,86).trim();
    const sig = kind + "\n" + name + "\n" + dest;
    if (!name || seen.has(sig) || controls.length >= 48 || sensitive.test(name)) return;
    seen.add(sig);
    controls.push({kind,label:name});
    targets.push(dest);
    handles.push({el,idx});
  };
  const root = document.querySelector("main,[role=main]") || document.body;
  if (!root) return null;
  const critical = Array.from(document.querySelectorAll(
    "input[type=password],input[type=tel],input[type=file],input[autocomplete=one-time-code]"
  )).some(visible);
  let hasPrivate = critical;
  let feed = "";
  for (const e of document.querySelectorAll("link[rel~=alternate]")) {
    if (/rss|atom|feed\+json/i.test(e.type)) {
      feed = safeLink(e.href);
      if (feed) break;
    }
  }
  const scope = Array.from(document.querySelectorAll(
    "a[href],button,summary,[role=button],[role=tab],[role=link],select,input[type=search],input[type=text],input:not([type]),input[type=checkbox],input[type=radio]"
  )).filter(e => visible(e) && !e.matches(":disabled,[aria-disabled=true],[readonly],[download],[ping],[formaction],[formtarget],[formmethod]"));
  const searchName = /^(?:q|query|s|search|term|wd|keyword|keywords|text)$/i;
  const pickSearch = el => /search|查找|关键字|站内搜|搜索|检索/i.test(
    [el.type,el.placeholder,el.getAttribute("aria-label"),el.closest("[role=search]")?.getAttribute("role"),el.name].join(" "));
  const next = /^(?:下一?页|后页|后?一页|下一章|下篇|后一篇|下页|更多|加载更多|显示更多|next(?: page)?|load more|show more|older|[›»→>])[\s>›»→]*$/i;
  const prev = /^(?:上一页|前一页|上页|上一章|上篇|previous(?: page)?|prev|newer|[‹«←<])[\s<‹«←]*$/i;
  const order = e => e.matches("input[type=search],select") || e.rel === "next" || next.test(label(e)) || prev.test(label(e)) ? 0 :
    e.closest("main,[role=main]") && e.getBoundingClientRect().bottom > 0 ? 1 : 2;
  scope.sort((a,b) => order(a)-order(b));
  if (rss && feed) add(null, "link", "打开本页声明的公开订阅源", feed);
  if (scrollY + innerHeight + 8 < document.documentElement.scrollHeight) add(null,"down","向下滚动一屏");
  if (scrollY > 8) add(null,"up","向上滚动一屏");
  if (feed && !rss) add(null,"link","本页的公开 RSS 订阅",feed);
  for (const el of scope) {
    const f = el.form || el.closest("form");
    if (f && (f.method !== "get" || f.querySelector("input[type=password],input[type=email],input[type=file],input[type=tel],textarea,[contenteditable=true]"))) continue;
    if (el.matches("input[type=search],input[type=text],input:not([type])")) {
      if (search && pickSearch(el) && (!el.name || searchName.test(el.name)) &&
          (!f || (safeLink(f.action) && new URL(f.action || location.href).origin===location.origin)) &&
          !/user|account|address|mail|secret|login|code|手机号/i.test([el.name,el.id,el.placeholder].join(" ")))
        add(el,"search",label(el) || el.placeholder || "站内搜索");
      continue;
    }
    if (el.matches("select")) {
      if (!el.multiple && !el.closest(".quiz-question,fieldset.quiz") &&
          /filter|sort|筛选|年份|年级|类别|分类|顺序|排序|过滤|标签|时间|地区|语言|类型|category|tag|year|language|order|type|page|主题|种类/i.test(
            [el.id,el.name,el.getAttribute("aria-label"),text(el.labels?.[0]),el.className].join(" "))) {
        for (const o of el.options) {
          if (!o.hidden && !o.disabled && !o.selected && text(o) && !risk.test(text(o)))
            add(el,"filter",clean((el.getAttribute("aria-label") || text(el.labels?.[0])) + " " + text(o)),"",o.index);
        }
      }
      continue;
    }
    const name = label(el);
    if (!name || risk.test(name) || sensitive.test(name) || name.length>180 ||
        el.closest(".quiz-question,.quiz-submit,[contenteditable=true]")) continue;
    const isNext = next.test(name) || el.rel==="next", isPrev = prev.test(name) || el.rel==="prev";
    if (el.matches("a[href]") && !el.getAttribute("href").startsWith("#")) {
      const target = safeLink(el.href);
      if (!target || risk.test(new URL(target).pathname.replace(/[_/-]/g," "))) continue;
      add(el,isNext?"next":isPrev?"previous":"link",name,target);
      continue;
    }
    if ((el.tagName==="BUTTON" && el.type==="submit" && f) ||
        el.matches("input[type=checkbox],input[type=radio]") &&
        !/filter|sort|category|筛选|排序|分类|tag|year|type/i.test([el.name,el.id,el.className,el.parentElement?.className].join(" "))) continue;
    const filter = el.matches("input,[role=tab],[aria-pressed]") || /filter|sort|category|筛选|排序/i.test([name,el.className,el.parentElement?.className].join(" "));
    add(el,isNext?"next":isPrev?"previous":filter?"filter":"button",name);
  }
  // Prefer visible article text, never inline scripts, cookies, hidden fields,
  // page comments or embedded state objects. Source mode reports public structure.
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const lines = [];
  let bytes = 0, node, truncated = false, first = null, visited = 0;
  while ((node = walk.nextNode()) && ++visited < 24000) {
    const parent = node.parentElement;
    if (!parent || parent.closest("script,style,template,noscript,svg,textarea,option,[contenteditable=true]") ||
        !visible(parent)) continue;
    const line = clean(node.nodeValue);
    if (!line) continue;
    const rect = parent.getBoundingClientRect();
    const inView = rect.bottom>0 && rect.top<innerHeight;
    if (sensitive.test(line)) {
      if (inView) hasPrivate = true;
      continue;
    }
    if (scrollY > 16 && rect.bottom < 0) continue;
    if (first === null && inView) first = lines.length;
    const safe = redact(line);
    if (bytes + safe.length > 4400) {truncated = true;lines.push(safe.slice(0,4400-bytes));break;}
    bytes += safe.length + 1;
    lines.push(safe);
  }
  if (source) {
    const info = ["公开页面结构", "脚本 "+document.scripts.length+" 个，表单 "+document.forms.length+" 个，链接 "+document.links.length+" 个"];
    const lang = document.documentElement.lang;
    if (/^[a-z]{2,3}(?:-[a-z]{2,4})?$/i.test(lang)) info.push("文档语言 "+lang);
    // Give the reader a small HTML outline. Never copy attribute values from
    // arbitrary elements, code, hidden inputs, tracking URLs or form values.
    const outline = Array.from(root.querySelectorAll("article,section,nav,h1,h2,h3,details,table,form,fieldset,button,select"))
      .filter(visible).slice(0,42).map(e=>e.localName);
    if (outline.length) info.push("可见结构 "+outline.join(" "));
    for (const e of Array.from(document.querySelectorAll("form,link[rel~=alternate],script[src],script[type='application/ld+json'],meta[name=description],h1,h2")).slice(0,36)) {
      let item = "";
      if (e.tagName==="FORM" && visible(e)) item = "form "+e.method+" "+Array.from(e.elements).filter(x=>visible(x)).map(x=>x.type).join(" ");
      else if (e.tagName==="SCRIPT") {
        const src=safeLink(e.src);
        item="script "+(src?new URL(src).pathname.split("/").pop().slice(-38):e.type);
      }
      else if (e.tagName==="LINK") item = "alternate "+e.type;
      else if (e.tagName==="META") item = "description "+e.content;
      else if (visible(e)) item = e.localName+" "+text(e);
      if (item && !sensitive.test(item)) info.push(redact(item).slice(0,90));
    }
    const head = info.join(" · ").slice(0,1300);
    if (head.length+bytes>4800) truncated = true;
    lines.unshift(head);
  }
  const title = sensitive.test(document.title) ? "" : redact(document.title).slice(0,100);
  const screen = Array.from(document.querySelectorAll("input:not([type=hidden]),[contenteditable=true],textarea,[data-private]"))
    .filter(visible).some(e => (e.value && !e.matches("[type=checkbox],[type=radio],button,[type=button],[type=submit]") &&
          (!pickSearch(e) || sensitive.test(e.value))) ||
         e.matches("[contenteditable=true],[data-private]"));
  // The browser rechecks the full visible viewport before and after a capture.
  // A contact block far below the fold is not part of this screenshot.
  const unsafe = hasPrivate || screen;
  const view = {title,text:lines.join("\n").slice(0,4800),controls,truncated:truncated||visited>=24000,source};
  return {view,targets,handles,unsafe,critical,feed};
}
