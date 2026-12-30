// A page can describe questions, never prescribe an action or selector.
// Return short plain text plus local element handles, never website scripts.
() => {
  const clean = s => String(s || "").replace(/\s+/g, " ").trim();
  const visible = el => {
    if (!el || el.closest("[hidden],[inert],[aria-hidden=true]")) return false;
    const css = getComputedStyle(el);
    return css.display !== "none" && css.visibility === "visible" && el.getClientRects().length > 0 &&
      el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  };
  const text = el => clean(el?.innerText || el?.textContent);
  const label = el => clean(el.getAttribute("aria-label")
    || text(el.labels?.[0]) || text(el.closest("label")) || text(el));
  const short = s => clean(s).toLowerCase().replace(/[\s→»›＞>！!]+/g,"");
  const start = /^(开始|开始测试|开始答题|开始测验|开始作答|进入测试|start|startquiz|begintest|begin)$/;
  const next = /^(下一题|下一步|下一页|继续答题|next|nextpage|nextquestion|continue)$/;
  const finish = /^(完成|完成测试|完成答题|.*(?:提交|交卷).*|.*submit.*|finish|done)$/;
  const reveal = /^(?:查看|显示|看看)(?:我的|测试|测验)?(?:结果|报告|得分|分数)$|^(?:see|show|view)(?:my)?(?:results?|score|report)$/;
  const danger = /^(登录|登陆|注册|支付|付款|确认订单|购买|充值|立即报名|验证码|sign(in|up)|log(in|on)|pay|buy|checkout)$/i;
  const privacy = /真实姓名|身份证|家庭地址|账户|收货地址|手机号|验证码|手机号码|电话号码|邮箱|密码|银行卡|信用卡|登录凭证|QQ号码?|密码|签名|your (?:full name|address)|e[- ]?mail|passw(?:or)?d|credit card|phone number|social security/i;
  const questionBox = "fieldset,[role=radiogroup],[role=group],[data-question],.question,.quiz-question,.question-item,.form-group,.quiz-item";
  const heading = "legend,h1,h2,h3,h4,h5,h6,.question-title,.prompt,[data-title],[role=heading]";
  const nickname = el => el.matches("input[type=text],input:not([type])")
    && /^(?:上榜昵称|昵称|排行榜昵称|展示昵称|nickname|displayname)(?:（选填）|\(optional\))?$/i.test(short(label(el)))
    && !/email|account|username|password/i.test([el.name,el.id,el.autocomplete].join(" "));
  const controls = Array.from(document.querySelectorAll(
    "input,select,textarea,[contenteditable=true],[role=radio],[role=checkbox],button.option,button.choice,button[data-answer],[data-option],[role=option],.quiz-match,[data-matching]"
  )).filter(el => !nickname(el));
  const actions = Array.from(document.querySelectorAll("a[href],button,[role=button],input[type=button],input[type=submit]"))
    .filter(visible);
  const name = el => short(label(el) || el.value);
  const blocked = () => ({view: {stop: "unsafe"}});
  if (actions.some(el => danger.test(name(el))) || controls.some(el =>
    visible(el) && (el.matches("input[type=password],input[type=email],input[type=tel],input[type=file],input[type=url],input[type=number],[contenteditable=true]")
      || /(?:password|email|phone|address|cc-|one-time|username|tel|name)/i.test(el.autocomplete || "")))) return blocked();

  const records = [], groups = new Map();
  for (const el of controls) {
    if (el.matches(".quiz-match,[data-matching]") && visible(el)) {
      const columns = Array.from(el.children).map(div => Array.from(div.querySelectorAll("button[type=button]"))
        .filter(x => visible(x) && !x.disabled)).filter(col => col.length);
      if (!columns.length) continue;
      if (columns.length !== 2 || columns[0].length !== columns[1].length || columns[0].length < 2) return blocked();
      const [left,right] = columns;
      const prompt = text(el.closest(questionBox)?.querySelector(heading));
      const title = prompt + " 左列依次为 " + left.map(text).join("、");
      if (!prompt || title.length > 240 || privacy.test(title) || !left.every(x => text(x))) return blocked();
      records.push({data:{title,kind:"match",options:right.map(text)},targets:left,inputs:right,indices:[]});
      continue;
    }
    if (el.matches("input[type=hidden],input[type=button],input[type=reset],input[type=submit],option") ||
        el.matches(":disabled,[aria-disabled=true],[readonly]") || el.querySelector("input,select,textarea")) continue;
    const target = (el.type === "radio" || el.type === "checkbox") && visible(el.labels?.[0])
      ? el.labels[0] : visible(el) ? el : el.labels?.[0];
    if (!visible(target)) continue;
    let kind = el.matches("textarea,input[type=text],input:not([type])") ? "text" :
      el.matches("select") ? "select" : el.matches("input[type=checkbox],[role=checkbox]") ? "many" : "one";
    if ((el.matches("input") && !["radio","checkbox","text"].includes(el.type)) ||
        el.matches("select[multiple],button[type=submit]") || (el.tagName === "BUTTON" && el.form && el.type === "submit")) return blocked();
    const box = el.closest(questionBox);
    const blanks = kind === "text" && el.closest(".quiz-blanks,[data-blanks]");
    if (blanks) kind = "blanks";
    const standalone = kind === "text" || kind === "select";
    const key = blanks || (standalone ? el : el.name && kind === "one" ? el.name : (box || el.closest(".options,.choices") || document));
    if (!groups.has(key)) {
      let title = clean(text(box?.querySelector(heading)) || (standalone && label(el) && !el.matches("select") && label(el)) ||
        (standalone && text(el.labels?.[0])) || text(box?.querySelector(heading)) ||
        box?.getAttribute("aria-label") || text(Array.from(document.querySelectorAll(heading))
          .filter(h => visible(h) && h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).pop()) ||
        (standalone && el.getAttribute("placeholder")));
      const diagram = box?.querySelector(".quiz-exposure[aria-label],figure[aria-label],[role=img][aria-label]");
      if (diagram && visible(diagram)) title += " " + clean(diagram.getAttribute("aria-label"));
      if (!title || title.length > 240 || privacy.test(title) ||
          ((standalone || blanks) && privacy.test([label(el),el.name,el.id,el.placeholder,el.getAttribute("aria-label")].join(" ")))) return blocked();
      const rec = {data: {title, kind, options: []}, targets: [], inputs: [], indices: []};
      groups.set(key,rec);
      records.push(rec);
    }
    const r = groups.get(key);
    if (r.data.kind !== kind) return blocked();
    r.targets.push(target);
    r.inputs.push(el);
    if (kind === "select") {
      for (const opt of el.options) {
        if (opt.disabled || opt.hidden || !opt.value || !text(opt)) continue;
        r.data.options.push(text(opt));
        r.indices.push(opt.index);
      }
    } else if (kind !== "text") {
      const after = el.nextSibling;
      const val = label(el) || (after?.nodeType === Node.TEXT_NODE && clean(after.textContent)) ||
        (kind === "blanks" && "第 " + r.inputs.length + " 空");
      if (!val) return blocked();
      r.data.options.push(val);
    }
  }
  for (const {data: q} of records) {
    if (q.options.some(v => v.length > 160 || privacy.test(v)) || q.options.length > 32 ||
        (q.kind === "one" && q.options.length < 2) || (q.kind === "select" && !q.options.length)) return blocked();
  }
  const pick = pattern => actions.find(el => pattern.test(name(el)));
  const nav = pick(next), begin = pick(start), show = pick(reveal);
  // Only act on an unambiguous local control. In particular, a button in a
  // form defaults to submit even when its label says "view results".
  const allowed = (el, pattern) => {
    if (!el || el.matches(":disabled,[aria-disabled=true],[download],[target],[formaction],[formmethod],[formtarget],input[type=submit],button[type=submit]") ||
        (el.tagName === "BUTTON" && el.type === "submit" && el.form) ||
        el.closest("a,button") && el.closest("a,button") !== el) return false;
    if (el.tagName === "A" && (!el.href.startsWith(location.origin + "/") || el.hasAttribute("ping"))) return false;
    const caption = short(text(el) || el.value);
    return !!caption && pattern.test(caption);
  };
  // A result needs a visible heading AND content. A button or an empty
  // "Results" tab alongside the questions is not evidence of a score.
  const marker = /^(?:(?:你|您)的)?(?:测试结果|测验结果|答题结果|测评结果|测试报告|结果|得分|成绩|(?:your )?results?|(?:your )?score)(?:\s*(?:[：:]\s*|为|是)\s*|$)/i;
  const titles = "[data-result],#result,.result,.quiz-result,.result-title,h1,h2,h3,[role=status],[role=heading]";
  const headingResult = Array.from(document.querySelectorAll(titles))
    .find(el => visible(el) && !el.closest("button,a,[role=button]") && marker.test(text(el)));
  let result = "", focus = headingResult;
  if (headingResult) {
    const inline = text(headingResult).replace(marker, "");
    if (!inline) {
      const area = headingResult.closest("#result,.result,.quiz-result,main,section,article") || document.body;
      focus = Array.from(area.querySelectorAll(".title,.result-title,[data-result-title],h1,h2,h3,h4,[role=heading],strong,b,p"))
        .find(el => visible(el) && !el.closest("button,a,[role=button],label,fieldset") && text(el) &&
          (headingResult.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
    }
    result = clean(inline || text(focus));
    if (!result || result.length > 80 || marker.test(result) ||
        /加载|计算中|请稍候|请等待|正在生成|等待结果|尚未|请先|广告|(?:^loading|^calculating)|^[.。…—\s-]+$/i.test(result)) result = "";
  }
  const exposed = result && clean(document.body.innerText);
  const sensitive = Array.from(document.querySelectorAll("[data-private]")).some(visible) ||
    !!exposed && (privacy.test(exposed) ||
    /(?:\d[\s-]*){7}|[\w.+-]+@[\w.-]+|密码|私钥|聊天记录|群号|授权码|口令|访问令牌|Bearer\s|https?:\/\/|\[CQ:/i.test(exposed));
  const view = {questions: records.map(r => r.data), next: !!nav,
    canNext: allowed(nav, next), start: allowed(begin, start), finish: !!pick(finish),
    reveal: !!show, canReveal: allowed(show, reveal), result, sensitive};
  return {view, records, nav, begin, show, focus};
}
