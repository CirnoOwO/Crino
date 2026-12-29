// A page can describe questions, never prescribe an action or selector.
// Return short plain text plus local element handles. Nothing on this page
// chooses a network location for the reader.
() => {
  const clean = s => String(s || "").replace(/\s+/g, " ").trim();
  const visible = el => {
    if (!el || el.closest("[hidden],[inert],[aria-hidden=true]")) return false;
    const css = getComputedStyle(el);
    return css.display !== "none" && css.visibility === "visible" && el.getClientRects().length > 0;
  };
  const text = el => clean(el?.innerText || el?.textContent);
  const label = el => clean(el.getAttribute("aria-label")
    || text(el.labels?.[0]) || text(el.closest("label")) || text(el));
  const short = s => clean(s).toLowerCase().replace(/[\s→»›＞>！!]+/g,"");
  const start = /^(开始|开始测试|开始答题|开始测验|开始作答|进入测试|start|startquiz|begintest|begin)$/;
  const next = /^(下一题|下一步|下一页|继续答题|next|nextpage|nextquestion|continue)$/;
  const finish = /^(完成|完成测试|完成答题|查看结果|显示结果|查看报告|提交.*|提交并查看结果|交卷|submit.*|finish|see(results?|score)|done|showresults?)$/;
  const danger = /^(登录|登陆|注册|支付|付款|确认订单|购买|充值|立即报名|验证码|sign(in|up)|log(in|on)|pay|buy|checkout)$/i;
  const privacy = /真实姓名|身份证|家庭地址|账户|收货地址|手机号|验证码|手机号码|电话号码|邮箱|密码|银行卡|信用卡|登录凭证|QQ号码?|密码|签名|your (?:full name|address)|e[- ]?mail|passw(?:or)?d|credit card|phone number|social security/i;
  const questionBox = "fieldset,[role=radiogroup],[role=group],[data-question],.question,.quiz-question,.question-item,.form-group,.quiz-item";
  const heading = "legend,h1,h2,h3,h4,h5,h6,.question-title,.prompt,[data-title],[role=heading]";
  const controls = Array.from(document.querySelectorAll(
    "input,select,textarea,[contenteditable=true],[role=radio],[role=checkbox],button.option,button.choice,button[data-answer],[data-option],[role=option]"
  ));
  const actions = Array.from(document.querySelectorAll("a[href],button,[role=button],input[type=button],input[type=submit]"))
    .filter(visible);
  const name = el => short(label(el) || el.value);
  const blocked = () => ({view: {stop: "unsafe"}});
  if (actions.some(el => danger.test(name(el))) || controls.some(el =>
    visible(el) && (el.matches("input[type=password],input[type=email],input[type=tel],input[type=file],input[type=url],input[type=number],[contenteditable=true]")
      || /(?:password|email|phone|address|cc-|one-time|username|tel|name)/i.test(el.autocomplete || "")))) return blocked();

  const records = [], groups = new Map();
  for (const el of controls) {
    if (el.matches("input[type=hidden],input[type=button],input[type=reset],input[type=submit],option") ||
        el.matches(":disabled,[aria-disabled=true],[readonly]") || el.querySelector("input,select,textarea")) continue;
    const target = visible(el) ? el : el.labels?.[0];
    if (!visible(target)) continue;
    let kind = el.matches("textarea,input[type=text],input:not([type])") ? "text" :
      el.matches("select") ? "select" : el.matches("input[type=checkbox],[role=checkbox]") ? "many" : "one";
    if ((el.matches("input") && !["radio","checkbox","text"].includes(el.type)) ||
        el.matches("select[multiple],button[type=submit]") || (el.tagName === "BUTTON" && el.form && el.type === "submit")) return blocked();
    const box = el.closest(questionBox);
    const standalone = kind === "text" || kind === "select";
    const key = standalone ? el : el.name && kind === "one" ? el.name : (box || el.closest(".options,.choices") || document);
    if (!groups.has(key)) {
      const title = clean((standalone && label(el) && !el.matches("select") && label(el)) ||
        (standalone && text(el.labels?.[0])) || text(box?.querySelector(heading)) ||
        box?.getAttribute("aria-label") || text(Array.from(document.querySelectorAll(heading))
          .filter(h => visible(h) && h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).pop()) ||
        (standalone && el.getAttribute("placeholder")));
      if (!title || title.length > 240 || privacy.test(title) ||
          (standalone && privacy.test([el.name,el.id,el.placeholder,el.getAttribute("aria-label")].join(" ")))) return blocked();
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
      const val = label(el) || (after?.nodeType === Node.TEXT_NODE && clean(after.textContent));
      if (!val) return blocked();
      r.data.options.push(val);
    }
  }
  for (const {data: q} of records) {
    if (q.options.some(v => v.length > 160 || privacy.test(v)) || q.options.length > 32 ||
        (q.kind === "one" && q.options.length < 2) || (q.kind === "select" && !q.options.length)) return blocked();
  }
  const pick = pattern => actions.find(el => pattern.test(name(el)));
  const nav = pick(next), begin = pick(start);
  const allowed = el => el && !el.matches(":disabled,[aria-disabled=true],input[type=submit],[download],[target=_blank]") &&
      !(el.tagName === "BUTTON" && el.type === "submit" && el.form);
  const result = Array.from(document.querySelectorAll("[data-result],.result,.quiz-result,h1,h2,[role=status]"))
    .some(el => visible(el) && /^(?:答题完成|已完成测试|测试完成|你的测试结果|测试结果|全部完成|quiz complete|results?)/i.test(text(el)));
  const view = {questions: records.map(r => r.data), next: !!nav,
    canNext: !!allowed(nav), start: !!allowed(begin), finish: !!pick(finish), result};
  return {view, records, nav, begin};
}
