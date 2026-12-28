"use strict";

// Only authenticated views come from the bot. No browser storage is used.
const DiaryDesk = (() => {
  let serial=0, current=null, timer, editing=false, sending=false, mode="all";
  const label={Review:"待审",Hold:"暂存",Saved:"已收好",Rejected:"已退稿",ConfirmDrop:"待确认退稿"};
  const delivery={Verified:"QQ 私聊已核对",Submitted:"QQ 已接收",Unclear:"私聊回执待核实，不会重发",Sending:"私聊投递中",
    Queued:"等待私聊投递",Silent:"仅存管理台"};
  const pad=n=>String(n).padStart(2,"0");
  function dateText(date,full=false){
    const d=new Date(date*86400000);
    return (full?d.getUTCFullYear()+" 年 ":"")+(d.getUTCMonth()+1)+" 月 "+d.getUTCDate()+" 日";
  }
  function clock(sec){
    const d=new Date((sec+8*3600)*1000);
    return pad(d.getUTCHours())+":"+pad(d.getUTCMinutes());
  }
  function button(title,act,cls=""){
    const b=node("button",cls,title);
    b.type="button"; b.onclick=act;
    return b;
  }
  function title(p){
    if(p.publication==="Published")return "已公开";
    if(p.publication==="Checking")return "待核对";
    if(p.busy) return p.job==="Recap"?"整理小结中":"正在处理";
    return label[p.status] || (p.failed?"待重试":p.decided||p.summary?"留白":"攒灵感");
  }
  function close(){
    serial++;
    clearTimeout(timer);
    current=null;editing=sending=false;mode="all";
    $("diaryPanel").inert=false;
    $("diaryPanel").hidden=true;
    $("diaryPanel").replaceChildren();
  }
  function open(){
    close();
    $("diaryPanel").hidden=false;
    $("diaryPanel").append(node("p","diaryHint","正在翻开日记本…"));
    refresh();
  }
  function guard(fn){
    if(editing) ask("放弃正在改的稿子？","本页尚未保存。","放弃编辑",()=>{editing=false;return fn();});
    else fn();
  }
  function refresh(){
    guard(()=>load("view",{},current?.page.day));
  }
  async function load(action,extra={},day=current?.page.day){
    if(!policy || $("diaryPanel").hidden || sending) return;
    clearTimeout(timer);
    const requestVersion=++serial;
    const host=$("diaryPanel");
    const packet={bot:directory.bot,owner:directory.owner,action,...extra};
    if(day!==undefined) packet.day=day;
    if(action!=="view"){
      packet.rev=current.page.rev;
      host.inert=sending=true;
    }
    try{
      const next=await request("diary",packet);
      if(requestVersion!==serial || !policy || host.hidden) return;
      const focus=host.querySelector(".diaryDays")?.scrollTop || 0;
      current=next;
      editing=false;
      draw();
      $("diaryPanel").querySelector(".diaryDays").scrollTop=focus;
      if(action==="publicPreview")reviewPublic(next);
      else if(action==="makePublic" || action==="checkPublic")notify(next.page.publication==="Published"?
        "已核对，日记已公开到博客瞬间。":"未查到公开记录。保留私稿，若要发布请重新预览。");
      else if(action!=="view") notify(({keep:"这篇已收好，仅供私下查看。",write:"已请琪露诺挑题。",edit:"已保存新稿，待重新审阅。",
        confirmDrop:"稿件已退回，小结保留。",hold:"已暂存这篇稿件。",shorten:"已请她写短些。",boast:"已请她再得意一点。"})[action] || "日记已更新");
    }catch(e){
      if(requestVersion!==serial || !policy || host.hidden) return;
      let err=host.querySelector(".diaryProblem");
      if(!err){
        err=node("div","diaryProblem");
        err.setAttribute("role","alert");
        if(!current)host.replaceChildren();
        host.prepend(err);
      }
      err.textContent=e.message;
      err.append(button("重新载入",refresh));
    }finally{
      if(requestVersion===serial){
        host.inert=sending=false;
        if(current && !editing) poll();
      }
    }
  }
  function poll(){
    clearTimeout(timer);
    timer=setTimeout(async()=>{
      if(!current || editing || $("diaryPanel").hidden) return;
      if(document.hidden || $("pluginArea").hidden || $("confirm").open) {poll();return;}
      // Don't replace the user's selection or scroll position on an unchanged page.
      const requestVersion=serial;
      const date=current.page.day;
      try{
        const next=await request("diary",{bot:directory.bot,owner:directory.owner,action:"view",day:date});
        if(requestVersion!==serial || !current || editing || !policy) return;
        if(JSON.stringify(current)!==JSON.stringify(next)){
          const host=$("diaryPanel");
          const y=host.querySelector(".diaryDays")?.scrollTop || 0;
          const expanded=host.querySelector("details")?.open;
          current=next; draw();
          host.querySelector(".diaryDays").scrollTop=y;
          if(expanded && host.querySelector("details")) host.querySelector("details").open=true;
        }
      }catch{ if(requestVersion===serial && current)notify("暂未取得日记更新，可手动刷新。"); }
      if(requestVersion===serial && current && !editing)poll();
    },current.page.busy?2400:30000);
  }
  function reviewPublic(next){
    const p=next.page, proof=next.preview;
    // Keep the one-time proof in this dialog only. Never cache it with the notebook.
    next.preview=null;
    if(!next.publicEnabled || !proof || !p.draft || p.publication!=="Private" || p.busy){
      notify("请刷新后重新预览，尚未发送。"); return;
    }
    const heading="博客瞬间  ·  琪露诺  ·  #琪露诺的日记";
    const contents=heading+"\n"+dateText(p.day,true)+"  ·  第 "+p.version+" 稿\n\n《"+p.draft.title+"》\n\n"+p.draft.body+
      "\n\n任何人都能看到上面的标题和正文。私藏小结不会公开。确认后请在博客管理这条瞬间。";
    ask("公开这一稿？",contents,"确认公开",()=>{
      if(!current || current.page!==p || !policy || !current.publicEnabled || editing || $("diaryPanel").hidden){
        notify("稿件已变化，请重新预览。"); return;
      }
      return load("makePublic",{version:p.version,preview:proof},p.day);
    });
    $("confirm").addEventListener("close",()=>{$("proceed").onclick=null;},{once:true});
  }
  function blogActions(letter,p,data){
    const row=node("div","diaryJournal");
    if(p.publication==="Published"){
      row.append(node("strong","","已公开到博客瞬间"),node("p","diaryHint","琪露诺 · #琪露诺的日记　这份稿件已锁定，私藏小结仍仅你可见。"));
    } else if(p.publication==="Checking"){
      row.append(node("strong","","需要核对发布结果"),node("p","diaryHint",data.publicEnabled?
        "核对只查回执，不会再发。确认结果之前，先保留这版原稿。":"请开启「逐篇公开到博客」并连接日记接口后核对回执。"));
      if(data.publicEnabled && !p.busy)row.append(button("核对回执",()=>load("checkPublic",{version:p.version})));
    } else if(data.publicEnabled && !p.busy && p.publication==="Private" && ["Review","Saved","Hold"].includes(p.status)){
      row.append(node("div","", "博客瞬间"),node("p","diaryHint","收好只存私藏本。预览并确认后，才会以琪露诺署名公开这一稿。"),
        button("预览公开稿",()=>load("publicPreview",{version:p.version})));
    } else return;
    letter.append(row);
  }
  function cover(data){
    const strip=node("div","diaryCover");
    const top=node("div","diaryLock","仅管理员可见");
    top.prepend(icon("shield"));
    strip.append(top,node("h2","",data.page.busy?"嘘，咱在写呢。":data.page.publication==="Published"?"这篇大家都能看啦！":data.page.status==="Review"?"这页你先看！":"雾之湖边的小本子"));
    const status=[data.auto?"每天 22:30 收小结":"自动写作已关",data.notify?"私聊投稿开启":"不主动私发",data.publicEnabled?"逐篇确认公开":"仅私藏"];
    const line=node("p");
    for(const item of status) line.append(node("span","",item));
    strip.append(line);
    return strip;
  }
  function archive(data){
    const rail=node("div","diaryArchive"),head=node("div","diaryHead");
    const todo=p=>p.publication==="Checking" || (p.publication!=="Published" && ["Review","ConfirmDrop"].includes(p.status));
    const count=data.days.filter(todo).length;
    head.append(node("h2","","日记目录"),node("span","diaryHint",count+" 篇待审"));
    const filters=node("div","diaryFilters");
    for(const [key,name] of [["all","全部"],["todo","待审"],["saved","已收好"],["public","已公开"]]){
      const b=button(name,()=>{mode=key;rail.replaceWith(archive(data));});
      b.setAttribute("aria-pressed",key===mode);
      filters.append(b);
    }
    const rows=node("div","diaryDays");
    for(const day of data.days){
      if(mode==="saved" && (day.status!=="Saved" || day.publication!=="Private"))continue;
      if(mode==="public" && day.publication!=="Published")continue;
      if(mode==="todo" && !todo(day))continue;
      const row=button("",()=>guard(()=>load("view",{},day.day)),"diaryRow");
      row.setAttribute("aria-current",day.day===data.page.day?"page":"false");
      const line=node("div");
      line.append(node("span","",day.day===data.today?"今天":dateText(day.day)),node("span","",title(day)));
      row.append(line,node("strong","",day.title || (day.status==="Rejected"?"已退回稿件":day.summary?"只有小结":"还没落笔")));
      rows.append(row);
    }
    if(!rows.childElementCount)rows.append(node("p","diaryHint","这里暂时没有稿件。"));
    rail.append(head,filters,rows);
    if(data.page.day!==data.today)rail.append(button("回到今天",()=>guard(()=>load("view",{},data.today)),"diaryToday"));
    return rail;
  }
  function edit(host,p){
    clearTimeout(timer);editing=true;
    const box=node("div","diaryEditor");
    const name=node("input"),body=node("textarea");
    name.value=p.draft.title; body.value=p.draft.body;
    name.setAttribute("aria-label","日记标题");body.setAttribute("aria-label","日记正文");
    name.maxLength=32;body.maxLength=440;body.rows=7;
    const save=button("另存为新稿",()=>load("edit",{title:name.value.trim(),body:body.value.trim()}),"primary");
    const cancel=button("取消",()=>{editing=false;draw();poll();});
    const line=node("div","diaryActions");
    line.append(save,cancel);
    box.append(name,body,node("p","diaryHint","请用中文，正文 12～440 字。只保存到私藏本，手改内容不交给模型。"),line);
    host.replaceChildren(box);name.focus();
  }
  function pageBody(data){
    const p=data.page;
    const panel=node("article","diaryPage");
    const cap=node("div","diaryHead");
    cap.append(node("span","",dateText(p.day,true)),node("span","diaryState",title(p)));
    panel.append(cap);
    const notice=p.busy?(p.job==="Shorten"||p.job==="Boast"?"琪露诺在改稿，原稿先留在这里。":
      p.job==="Recap"?"正在收好今天的小结。":"正在挑题、写作或核对稿件，请稍等。"):p.failed?
      "这次生成或复核没有通过，未发新稿。原有内容保留。":"";
    if(notice){
      const hint=node("div","diaryHint",notice);
      if(!p.busy && p.failed && p.publication==="Private")hint.append(button("重试一次",()=>load("retry")));
      panel.append(hint);
    }
    const letter=node("div","diaryLetter");
    if(p.draft){
      letter.append(node("h2","",p.draft.title),node("p","diaryText",p.draft.body));
      const stamp=node("div","diaryStamp");
      stamp.append(icon("snow"),node("span","","琪露诺  ·  第 "+p.version+" 稿"));
      letter.append(stamp);
      if(p.delivery!=="None"){
        const line=node("p","diaryHint","首稿 · "+(delivery[p.delivery]||"未核对"));
        letter.append(line);
      }
      if(!p.busy && p.publication==="Private"){
        const tools=node("div","diaryActions");
        if(p.status==="ConfirmDrop"){
          letter.append(node("p","diaryHint","退稿会移除这一篇的原稿和改稿，保留小结，不会撤回已发的私聊。"));
          tools.append(button("确认退稿",()=>load("confirmDrop"),"diaryDanger"),button("取消退稿",()=>load("back")));
        } else {
          if(p.status!=="Saved")tools.append(button("收好",()=>load("keep"),"primary"));
          if(p.status!=="Hold" && p.status!=="Saved")tools.append(button("先别发",()=>load("hold")));
          tools.append(button("改一改",()=>edit(letter,p)));
          if(p.status==="Saved"||p.status==="Hold")tools.append(button("重新审阅",()=>load("back")));
          tools.append(button("退稿",()=>load("drop"),"diaryDanger"));
        }
        letter.append(tools);
        if(p.status!=="ConfirmDrop"){
          const revise=node("div","diaryRevisions");
          revise.append(node("span","diaryHint","按初稿改写"),button("再短一点",()=>load("shorten")),
            button("再得意点",()=>load("boast")));
          if(p.hasOriginal)revise.append(button("换回原稿",()=>load("original")));
          letter.append(revise);
        }
      }
      blogActions(letter,p,data);
    } else if(!p.busy){
      const invite=p.day===data.today && !p.version && (!data.opened || p.score>0) && !p.failed;
      letter.append(node("h2","",p.status==="Rejected"?"这一页退回了":p.decided?"今天就留白吧":p.scheduled?
        "等到 "+clock(p.scheduled)+" 再想想":data.opened?"今天会遇到什么呢？":"从第一页开始"));
      if(invite)letter.append(button(data.opened?"请她写一篇":"请她写开本第一篇",()=>ask("请琪露诺提笔？",
        "她会自己挑题，没灵感可以留白。"+(data.notify?"成稿后将私发给机器人管理员。":"这次不会主动私发。")+"不会发布到博客。",
        "请她写",()=>load("write")),"primary"));
    }
    panel.append(letter);
    const notes=node("div","diaryNotes");
    const sub=node("div","diaryHead");
    sub.append(node("h3","","私藏小结"),node("span","diaryHint","只供写日记回想"));
    notes.append(sub,node("p","",p.summary || (p.day===data.today ? (data.auto?"北京时间 22:30 再收好今天的小事。":"自动写作已关闭。"):"这一天没有小结。")));
    const details=node("details"), story=node("summary","","她怎么想的  ·  "+p.score+" 分灵感");
    details.append(story);
    if(p.reason)details.append(node("p","",p.reason));
    for(const e of p.moments)details.append(node("p","diaryHint",e.label+(e.count>1?"  × "+e.count:"")));
    if(!p.moments.length) details.append(node("p","diaryHint","还没有可记的活动。"));
    if(data.tomorrow && p.day===data.today)details.append(node("p","diaryHint","睡前之后的 "+data.tomorrow+" 分留到明天。"));
    notes.append(details);panel.append(notes);
    return panel;
  }
  function draw(){
    const columns=node("div","diarySpread");
    columns.append(archive(current),pageBody(current));
    const hint=node("p","diaryHint","私聊发「/日记」查看最新稿，引用稿件可说「收好」「先别发」或「再短一点」。收好只存私藏本，普通聊天读不到。"+(current.publicEnabled?"要发博客，请直接引用当前稿件，单独回复「确认公开」。":""));
    $("diaryPanel").replaceChildren(cover(current),columns,hint);
  }
  return {open,close,refresh,dirty:()=>editing};
})();
