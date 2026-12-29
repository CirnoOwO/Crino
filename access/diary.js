"use strict";

// Only authenticated views come from the bot. No browser storage is used.
const DiaryDesk = (() => {
  let serial=0, current=null, timer, asking=false, sending=false, mode="all";
  const label={Review:"待审",Hold:"暂存",Saved:"已私藏",Rejected:"已退稿",ConfirmDrop:"待审"};
  const delivery={Verified:"QQ 私聊已核对",Submitted:"QQ 已接收",Unclear:"私聊回执待核实，不会重发",Sending:"私聊投递中",
    Queued:"等待私聊投递",Silent:"仅存管理台"};
  const pad=n=>String(n).padStart(2,"0");
  function dateText(date,full=false){
    const d=new Date(date*86400000);
    return (full?d.getUTCFullYear()+" 年 ":"")+(d.getUTCMonth()+1)+" 月 "+d.getUTCDate()+" 日";
  }
  function clock(sec,precise=false){
    const d=new Date((sec+8*3600)*1000);
    return pad(d.getUTCHours())+":"+pad(d.getUTCMinutes())+(precise?":"+pad(d.getUTCSeconds()):"");
  }
  function button(title,act,cls=""){
    const b=node("button",cls,title);
    b.type="button"; b.onclick=act;
    return b;
  }
  function title(p){
    if(p.publication==="Published")return "已公开";
    if(p.publication==="Checking" || p.publication==="Withdrawing")return "待核对";
    if(p.publication==="Withdrawn")return "已撤稿 · 私藏";
    if(p.busy) return p.job==="Recap"?"整理小结中":"正在处理";
    return label[p.status] || (p.failed?"待重试":p.decided||p.summary?"留白":"攒灵感");
  }
  function close(){
    serial++;
    clearTimeout(timer);
    current=null;asking=sending=false;mode="all";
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
    if(asking) ask("放弃这次追问？","这句话还没有问琪露诺。","放弃追问",()=>{asking=false;const field=$("diaryQuestion");if(field){field.value="";field.dispatchEvent(new Event("input"));}return fn();});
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
      asking=false;
      draw();
      $("diaryPanel").querySelector(".diaryDays").scrollTop=focus;
      if(action==="publicPreview")reviewPublic(next);
      else if(action==="makePublic" || action==="checkPublic"){
        const result=next.page.publication;
        notify(result==="Published"?"已核对，这篇在博客公开可见。":result==="Withdrawn"?
          "博客已撤下，原稿存入私藏本。":"未查到公开记录。保留私稿，若要发布请重新预览。");
      }else if(action!=="view") notify(({keep:"已私密收藏。",write:"已请琪露诺挑题。",retry:"已安排重试。",reflect:"已请琪露诺回想这一天。",
        withdraw:"这篇已撤回日记本，原文保留。"})[action] || "日记已更新");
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
        if(current && !asking) poll();
      }
    }
  }
  function poll(){
    clearTimeout(timer);
    timer=setTimeout(async()=>{
      if(!current || asking || $("diaryPanel").hidden) return;
      if(document.hidden || $("pluginArea").hidden || $("confirm").open) {poll();return;}
      // Don't replace the user's selection or scroll position on an unchanged page.
      const requestVersion=serial;
      const date=current.page.day;
      try{
        const next=await request("diary",{bot:directory.bot,owner:directory.owner,action:"view",day:date});
        if(requestVersion!==serial || !current || asking || !policy) return;
        if(JSON.stringify(current)!==JSON.stringify(next)){
          const host=$("diaryPanel");
          const y=host.querySelector(".diaryDays")?.scrollTop || 0;
          const expanded=[...host.querySelectorAll("details")].map(e=>e.open);
          current=next; draw();
          host.querySelector(".diaryDays").scrollTop=y;
          host.querySelectorAll("details").forEach((e,i)=>{e.open=!!expanded[i];});
        }
      }catch{ if(requestVersion===serial && current)notify("暂未取得日记更新，可手动刷新。"); }
      if(requestVersion===serial && current && !asking)poll();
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
      "\n\n任何人都能看到上面的标题和正文。私藏小结不会公开。若要撤下，可在日记本选择撤稿。";
    ask("公开这一稿？",contents,"确认公开",()=>{
      if(!current || current.page!==p || !policy || !current.publicEnabled || asking || $("diaryPanel").hidden){
        notify("稿件已变化，请重新预览。"); return;
      }
      return load("makePublic",{version:p.version,preview:proof},p.day);
    });
    $("confirm").addEventListener("close",()=>{$("proceed").onclick=null;},{once:true});
  }
  function withdraw(p){
    const online=p.publication==="Published";
    const contents="《"+p.draft.title+"》 · 第 "+p.version+" 稿\n\n"+(online?
      "核对博客作者、标签、收据和全文后，将这一篇瞬间改为私密。日记本保留原文，这篇不再向博客投稿。":
      "结束这次审阅，保留日记原文。之前的私聊邀请会失效，之后仍可从日记本重新预览。");
    ask(online?"从博客撤下这一篇？":"把这篇撤回日记本？",contents,"撤稿并私藏",()=>{
      if(!current || current.page!==p || !policy || $("diaryPanel").hidden){
        notify("这页已经变了，请刷新后核对。");return;
      }
      return load("withdraw",{version:p.version},p.day);
    });
    $("confirm").addEventListener("close",()=>{$("proceed").onclick=null;},{once:true});
  }
  function blogActions(letter,p,data){
    const area=node("section","diaryDecide");
    const actions=node("div","diaryActions");
    if(p.publication==="Withdrawn"){
      area.append(node("p","diaryHint","这篇已从博客撤下，原稿留在日记本里。"));
    }else if(p.publication==="Published"){
      area.append(node("strong","","已公开到博客瞬间"),node("p","diaryHint","琪露诺 · #琪露诺的日记　小结和追问仅你可见。"));
      if(data.connected && !p.busy)actions.append(button("撤稿",()=>withdraw(p),"diaryDanger"));
    }else if(p.publication==="Checking" || p.publication==="Withdrawing"){
      area.append(node("strong","",p.publication==="Withdrawing"?"需要核对撤稿结果":"需要核对发布结果"),
        node("p","diaryHint",data.connected?"只查回执，不会重复提交。":"请先连接日记接口再核对回执。"));
      if(data.connected && !p.busy)actions.append(button("核对回执",()=>load("checkPublic",{version:p.version})));
    }else if(p.publication==="Private" && !p.busy){
      if(data.publicEnabled)actions.append(button("预览公开稿",()=>guard(()=>load("publicPreview",{version:p.version})),"primary"));
      if(p.status!=="Saved"){
        actions.append(button("私密收藏",()=>guard(()=>load("keep")),data.publicEnabled?"":"primary"),
          button("撤稿",()=>guard(()=>withdraw(p)),"diaryDanger"));
      }
      const status=p.status==="Saved"?"已私密收藏。":"";
      area.append(node("p","diaryHint",status+(data.publicEnabled?"确认公开后，博客访客可见这一稿的标题和正文。":"博客发布已关闭，这一页只留在日记本里。")));
    }else return;
    if(actions.childElementCount)area.append(actions);
    letter.append(area);
  }
  function followUp(letter,p,data){
    if(p.answer){
      const reply=node("section","diaryAnswer");
      reply.append(node("strong","","琪露诺的回答"),node("span","diaryHint","仅你可见"),node("p","",p.answer));
      letter.append(reply);
    }
    if(!data.canAsk || p.busy || p.publication!=="Private" || !p.written)return;
    const box=node("form","diaryFollow");
    const title=node("label","","问问琪露诺");
    const input=node("input");
    input.id="diaryQuestion";
    input.placeholder="今天还有什么好玩的？";
    input.autocomplete="off";input.maxLength=180;input.required=true;
    title.htmlFor=input.id;
    const submit=node("button","","追问");
    submit.type="submit";submit.disabled=true;
    input.oninput=()=>{
      asking=!!input.value.trim();submit.disabled=!asking;
      if(asking) clearTimeout(timer);else poll();
    };
    box.onsubmit=event=>{
      event.preventDefault();
      if(asking && current?.page===p && !sending)load("reflect",{question:input.value.trim(),version:p.version});
    };
    const row=node("div","diaryQuestionRow");
    row.append(input,submit);
    const hint=node("p","diaryHint","只回想这一天的活动，由她决定要不要补写。"+(data.notify?"有新稿会私聊发来全文，等你重新选择。":"私聊投稿已关，请在这里查看新稿。"));
    hint.id="diaryQuestionHint";input.setAttribute("aria-describedby",hint.id);
    box.append(title,row,hint);
    letter.append(box);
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
    const todo=p=>p.publication==="Checking" || p.publication==="Withdrawing" || (p.publication!=="Published" && ["Review","ConfirmDrop"].includes(p.status));
    const count=data.days.filter(todo).length;
    head.append(node("h2","","日记目录"),node("span","diaryHint",count+" 篇待审"));
    const filters=node("div","diaryFilters");
    for(const [key,name] of [["all","全部"],["todo","待审"],["saved","私藏"],["public","已公开"]]){
      const b=button(name,()=>{mode=key;rail.replaceWith(archive(data));});
      b.setAttribute("aria-pressed",key===mode);
      filters.append(b);
    }
    const rows=node("div","diaryDays");
    for(const day of data.days){
      if(mode==="saved" && (day.status!=="Saved" || !["Private","Withdrawn"].includes(day.publication)))continue;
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
  function progress(data,panel){
    const p=data.page, today=p.day===data.today, log=p.failures||[], last=log.at(-1);
    const now=Math.floor(Date.now()/1000);
    const waiting=p.busy && last && p.retry>now;
    if(p.busy && !waiting){
      panel.append(node("div","diaryHint",p.job==="Reflect"?"琪露诺正在回想那天的事，原稿先留在这里。":
        p.job==="Recap"?"正在收好今天的小结。":"正在挑题、写作或核对稿件，请稍等。"));
    }else if(p.failed || waiting){
      const box=node("section","diaryIssue"),copy=node("div","");
      box.setAttribute("role","status");
      const recap=p.failed==="Recap" || (!today && p.failed!=="Reflect");
      const upcoming=today && data.auto && p.eveningRetry;
      const plan=waiting?"将在 "+clock(p.retry,true)+" 自动重试。":
        p.failed==="Reflect"?"原稿已保留，可以重新追问。":
        recap?"重试只整理私藏小结，不会再投稿。":
        upcoming?(data.bedtime>now?"若仍未成稿，今晚 "+clock(data.bedtime)+" 会再试一轮。":"已到晚间重试时间，等琪露诺提笔。"):
        "本轮已结束，可手动重试。";
      const headline=last?last.step+" · "+last.reason:"旧版未记录具体原因";
      copy.append(node("strong","",headline),node("p","",plan));
      box.append(copy);
      if(!p.busy && p.failed!=="Reflect" && p.publication==="Private")
        box.append(button(recap?"重试小结":"重试一次",()=>load("retry")));
      panel.append(box);
    }
    if(log.length){
      const details=node("details","diaryHistory");
      details.append(node("summary","","未通过记录（"+log.length+"）"));
      for(const item of [...log].reverse()){
        const row=node("div","diaryHistoryRow");
        const time=item.at?(Math.floor((item.at+28800)/86400)===p.day?"":dateText(Math.floor((item.at+28800)/86400))+" ")+clock(item.at,true):"旧版记录";
        row.append(node("span","",time),node("span","",item.step+" · "+item.reason));
        details.append(row);
      }
      panel.append(details);
    }
  }
  function pageBody(data){
    const p=data.page;
    const panel=node("article","diaryPage");
    const cap=node("div","diaryHead");
    cap.append(node("span","",dateText(p.day,true)),node("span","diaryState"+(p.failed&&!p.busy&&!p.draft?" diaryNeedsRetry":""),title(p)));
    panel.append(cap);
    progress(data,panel);
    const letter=node("div","diaryLetter");
    if(p.draft){
      letter.append(node("h2","",p.draft.title),node("p","diaryText",p.draft.body));
      const stamp=node("div","diaryStamp");
      stamp.append(icon("snow"),node("span","","琪露诺  ·  第 "+p.version+" 稿"));
      letter.append(stamp);
      if(p.delivery!=="None"){
        const line=node("p","diaryHint","本稿 · "+(delivery[p.delivery]||"未核对"));
        letter.append(line);
      }
      blogActions(letter,p,data);
      followUp(letter,p,data);
      if(p.initial){
        const first=node("details","diaryOriginal");
        first.append(node("summary","","翻看最初的一稿"),node("p","","《"+p.initial.title+"》"),node("p","",p.initial.body));
        letter.append(first);
      }
    } else if(!p.busy && !p.failed){
      const invite=p.day===data.today && !p.version && (!data.opened || p.score>0) && !p.failed;
      const pending=data.auto && p.day===data.today && p.scheduled;
      letter.append(node("h2","",p.status==="Rejected"?"这一页退回了":p.decided?"今天就留白吧":pending?
        (pending*1000>Date.now()?"等到 "+clock(pending)+" 再想想":"已经到提笔时间了"):data.opened?"今天会遇到什么呢？":"从第一页开始"));
      if(invite)letter.append(button(data.opened?"请她写一篇":"请她写开本第一篇",()=>ask("请琪露诺提笔？",
        "她会自己挑题，没灵感可以留白。"+(data.notify?"成稿后将私发给机器人管理员。":"这次不会主动私发。")+"不会发布到博客。",
        "请她写",()=>load("write")),"primary"));
    }
    if(letter.childElementCount)panel.append(letter);
    const notes=node("div","diaryNotes");
    const sub=node("div","diaryHead");
    sub.append(node("h3","","私藏小结"),node("span","diaryHint","只供写日记回想"));
    notes.append(sub,node("p","",p.summary || (p.day===data.today ? (!data.auto?"自动写作已关闭。":
      data.bedtime*1000>Date.now()?"北京时间 22:30 再收好今天的小事。":"今天的小结还没写好。"):"这一天没有小结。")));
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
    const hint=node("p","diaryHint","私聊发「/日记」看最新稿，直接引用全文回复「私密收藏」"+
      (current.publicEnabled?"或「公开」":"")+"。引用回复「撤稿」可撤回并保留原文。");
    $("diaryPanel").replaceChildren(cover(current),columns,hint);
  }
  return {open,close,refresh,dirty:()=>asking};
})();
