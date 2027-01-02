"use strict";
const $ = id => document.getElementById(id);
const plugins = {
  skland: ["森空岛","leaf","/9 skd","森空岛个人签到"],
  netease: ["网易云","music","/9 网易记录","网易云个人签到记录"],
  power: ["重庆大学电费","bolt","/9 电费","电费余额、用电详情与历史"],
};
const scopes = {friends:"好友", groups:"群聊"};
let directory, policy, draft, active="chat", busy=false, toastTimer, expiry;
const node = (tag, cls="", text="") => {
  const n=document.createElement(tag);
  n.className=cls;
  n.textContent=text;
  return n;
};
function icon(name) {
  const ns="http://www.w3.org/2000/svg";
  const svg=document.createElementNS(ns,"svg");
  const use=document.createElementNS(ns,"use");
  use.setAttribute("href","#"+name);
  svg.append(use);
  return svg;
}
function notify(text) {
  clearTimeout(toastTimer);
  $("toast").textContent=text;
  $("toast").hidden=false;
  toastTimer=setTimeout(()=>$("toast").hidden=true,2600);
}
const labels=["称呼","兴趣","偏好","常聊话题","互动风格"];
let room="", selected="", rows=[], query="", groupQuery="";
function clearProfiles(){
  room=selected=query=groupQuery="";
  rows=[];
  $("portrait").replaceChildren();
}
function memberName(row){
  const f=directory.friends.find(item=>item.id===row.id);
  return row.fields["称呼"] || row.card || row.nickname || (f && label(f)) || "未设置称呼";
}
function stamp(t){
  return t ? new Date(t*1000).toLocaleString("zh-CN",{hour12:false}) : "尚未总结";
}
function apiBody(op,extra={}){
  return {op,group:room,bot:directory.bot,owner:directory.owner,...extra};
}
async function fetchProfiles(group){
  const current=directory;
  const data=await request("profiles",apiBody("list",{group}));
  if(!policy || current!==directory || $("portrait").hidden) return;
  if(group!==room) selected=query="";
  room=group;
  rows=data.rows.sort((a,b)=>b.last-a.last);
  profilePanel();
}
function profilePanel(){
  const panel=$("portrait");
  panel.replaceChildren();
  const bar=node("div","profileBar");
  const intro=node("div");
  intro.append(node("h2","","群成员画像"),node("p","","仅显示本群已建档成员。优先显示锁定或聊天确认的称呼。仅当管理员也在本群且已开启「群称号识别」时显示称号。"));
  const refresh=node("button","","刷新画像");
  refresh.prepend(icon("refreshIcon"));
  refresh.disabled=!room;
  refresh.onclick=()=>run(()=>fetchProfiles(room));
  bar.append(intro,refresh);
  const work=node("div","profileGrid");
  const left=node("section","panel groupPicker"), right=node("section","panel members");
  panel.append(bar,work);
  work.append(left,right);
  function search(box,placeholder,value,onchange){
    const wrap=node("label","search"), input=node("input");
    input.type="search";
    input.placeholder=placeholder;
    input.setAttribute("aria-label",placeholder);
    input.value=value;
    input.oninput=()=>onchange(input.value);
    wrap.append(icon("search"),input);
    box.append(wrap);
  }
  function heading(box,text,count){
    const head=node("div","listhead"), title=node("h2","",text);
    title.append(node("span","counts",String(count)));
    head.append(title);
    box.append(head);
  }
  const groups=node("div","entries");
  heading(left,"选择群聊",directory.groups.length);
  search(left,"搜索群名或群号",groupQuery,v=>{groupQuery=v; drawGroups();});
  left.append(groups);
  function drawGroups(){
    groups.replaceChildren();
    for(const g of directory.groups){
      if(!(label(g)+" "+g.id).toLowerCase().includes(groupQuery.trim().toLowerCase())) continue;
      const btn=node("button","profileGroup"), who=node("span","who");
      who.append(node("b","",label(g)),node("small","","群号 "+g.id));
      btn.append(icon("people"),who);
      btn.setAttribute("aria-pressed",room===g.id);
      btn.onclick=()=>run(()=>fetchProfiles(g.id));
      groups.append(btn);
    }
    if(!groups.childElementCount) groups.append(node("div","empty","没有符合条件的群聊"));
    groups.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest"});
  }
  drawGroups();
  const g=directory.groups.find(x=>x.id===room);
  if(!g){
    right.append(node("div","empty","选择一个群聊，查看该群成员画像。"));
    return;
  }
  heading(right,label(g)+" · "+g.id,rows.length+" 人");
  search(right,"搜索称呼、名片、群称号、QQ 或画像",query,v=>{query=v; drawMembers();});
  const entries=node("div","profileRows");
  right.append(entries);
  function drawMembers(){
    entries.replaceChildren();
    for(const r of rows){
      const name=memberName(r);
      if(![name,r.card,r.nickname,r.groupTitle,r.id,...Object.values(r.fields)].join(" ").toLowerCase().includes(query.trim().toLowerCase())) continue;
      const card=node("article","personCard"), btn=node("button","profileMember");
      btn.setAttribute("aria-expanded",String(r.id===selected));
      const title=node("span","who");
      const identity=node("span","profileIdentity");
      const nick=r.card || r.nickname;
      if(r.groupTitle && nick && nick!==name){
        title.append(node("b","",name));
        identity.append(node("small","rosterName",(r.card?"群名片 · ":"QQ 昵称 · ")+nick));
      }else{
        identity.append(node("b","",name));
      }
      if(r.groupTitle){
        const badge=node("span","groupTitle",r.groupTitle);
        badge.title="群称号 · "+r.groupTitle;
        badge.setAttribute("aria-label",badge.title);
        identity.append(badge);
      }
      title.append(identity,node("small","","QQ "+r.id));
      title.title=nick && nick!==name ? name+" · "+nick : name;
      const meta=node("span","meta");
      meta.append(node("b","",r.status+" · "+r.count+" 条待处理"),node("small","",r.updated?"总结于 "+stamp(r.updated):"尚未生成模型摘要"));
      btn.append(node("span","avatar t2",Array.from(name)[0]),title,meta,node("span","fold",r.id===selected?"−":"+"));
      btn.onclick=()=>{selected=selected===r.id?"":r.id;drawMembers();};
      card.append(btn);
      if(r.id===selected) details(card,r,name);
      entries.append(card);
    }
    if(!entries.childElementCount) entries.append(node("div","empty",rows.length?"没有匹配的成员":"本群暂无画像。首次有效对话或七天内满 20 条有效文字后建档。"));
  }
  drawMembers();
  function details(card,r,name){
    const content=node("div","profileDetails");
    const tools=node("div","tools");
    const info=node("p","", "最近发言 "+stamp(r.last)+" · "+(r.updated?"63astra Low":"本地初始资料"));
    const table=node("dl","traits");
    for(const k of labels){
      const alias=k==="称呼";
      const dt=node("dt","",k),dd=node("dd","",alias?name:r.fields[k]||"暂无");
      if(k in r.locked) dd.append(node("small","pin","已锁定"));
      else if(alias) {
        const source=r.fields[k]?"聊天称呼":r.card?"群名片":r.nickname?"QQ 昵称":"";
        if(source) dd.append(node("small","pin",source));
      }
      if(alias && !r.groupTitle && r.card && r.card!==name) dd.append(node("div","muted","群名片 · "+r.card));
      table.append(dt,dd);
    }
    const update=node("button","","立即总结"),edit=node("button","primary","更正画像"),del=node("button","danger","删除画像");
    update.disabled=!r.count || ["总结中","排队中"].includes(r.status);
    const who=label(g)+" · "+g.id+"\n"+name+" · "+r.id;
    const action=async(op,extra={})=>{
      await request("profiles",apiBody(op,{id:r.id,rev:r.rev,...extra}));
      if(op==="delete") selected="";
      await fetchProfiles(room);
      notify(op==="update"?"已排队，稍后刷新查看结果":op==="delete"?"画像已删除":"更正已保存");
    };
    update.onclick=()=>ask("立即总结画像？",who+"\n将使用近期的 "+r.count+" 条待处理发言，额外消耗模型额度。","立即总结",()=>action("update"));
    del.onclick=()=>ask("删除这份群画像？",who+"\n将清空该成员在本群的画像和待处理片段。新发言仍可重新建档。该群下次聊天会开启新会话。","确认删除",()=>action("delete"));
    edit.onclick=()=>{
      const controls=[];
      ask("更正画像",who+"\n勾选需要锁定的字段，取消勾选可恢复自动更新。保存后该群下次聊天会开启新会话。","确认保存",async()=>{
        const locked=Object.fromEntries(controls.filter(x=>x.lock.checked).map(x=>[x.k,x.text.value.trim()]));
        await action("save",{locked});
      });
      for(const k of labels){
        const line=node("div","editLine"),labelEl=node("label"),lock=node("input"),text=node("input");
        lock.type="checkbox";lock.checked=k in r.locked;
        labelEl.append(lock,k);
        text.type="text";text.value=r.fields[k]||"";
        text.placeholder=k==="称呼" && (r.card||r.nickname) ? "当前使用 "+(r.card||r.nickname) : "最多 24 字";
        text.setAttribute("aria-label",k);
        text.maxLength=24;
        text.disabled=!lock.checked;
        lock.onchange=()=>{text.disabled=!lock.checked;if(lock.checked) text.focus();};
        controls.push({k,lock,text});
        line.append(labelEl,text);
        $("dialogText").append(line);
      }
    };
    tools.append(edit,update,del);
    content.append(info,table,tools);
    card.append(content);
  }
}
// Usage is fetched only while this tab is visible. Never persist the report in the browser.
let period="24h", grouping="kinds", series=null, meterTimer, meterSeq=0;
const fmtNum=n=>n.toLocaleString("zh-CN");
const ratio=v=>v.input?(v.cached/v.input*100).toFixed(1)+"%":"—";
const times={ "1h":"最近 1 小时","24h":"最近 24 小时","7d":"最近 7 天","30d":"最近 30 天" };
const tasks={chat:"自然聊天",diary:"日记与小结",profile:"画像总结",draw:"绘图",intent:"意图判断",ambient:"主动接话",slang:"热梗查询",notice:"系统提示",maintenance:"维护修改",research:"资料检索",privacy:"隐私复核"};
const scopesLegend={all:"全部来源",system:"系统任务",private:"私聊",other:"已退出群聊"};
const dims={kinds:"功能",models:"模型与推理档位",groups:"群聊或来源",members:"成员"};
tasks.sticker="表情取名";
tasks.stickerPick="表情挑选";
tasks.webQuiz="网页答题";
tasks.webBrowse="网页浏览";
tasks.agency="自主补查";
tasks.archive="长期记忆整理";
const shortDate=(time,mode="both")=>{
  const d=new Date(time*1000);
  const n=x=>String(x).padStart(2,"0");
  const day=(d.getMonth()+1)+"/"+d.getDate(), hm=n(d.getHours())+":"+n(d.getMinutes());
  return mode==="time"?hm:mode==="day"?day:day+" "+hm;
};
function stopMeter(){
  clearTimeout(meterTimer);
  meterSeq++;
}
function blankMeter(){
  clearArtRows();
  series=null;
  $("meterBody").hidden=true;
  $("weekNotice").textContent="";
  $("weekMembers").replaceChildren();
  $("fiveToggle").onclick=$("pickWeek").onclick=null;
  for(const id of ["rosterCount","rosterRows","personalCap","chartBars","chartTicks","numbers","limits","reportRows","reportHead","reportInfo","chartPoint","meterStatus","meterEmpty"]) $(id).replaceChildren();
}
function clearMeter(){
  $("artGroup").value="";
  $("artSearch").value="";
  stopMeter();
  blankMeter();
  period="24h";
  grouping="kinds";
  $("meterScope").replaceChildren();
  $("meterSearch").value="";
}
function startMeter(){
  const picker=$("meterScope"), previous=picker.value;
  picker.replaceChildren();
  for(const key of ["all","system","private"]) picker.add(new Option(scopesLegend[key],key));
  for(const g of directory.groups) picker.add(new Option(label(g)+" · "+g.id,g.id));
  if([...picker.options].some(x=>x.value===previous)) picker.value=previous;
  loadMeter();
}
async function loadMeter(auto=false){
  stopMeter();
  if(!$("maintenance").hidden||active!=="usage"||!policy||document.hidden) return;
  const seq=meterSeq, filter=$("meterScope").value;
  if(!auto) blankMeter();
  $("meterReload").disabled=true;
  for(const el of document.querySelectorAll("[data-period]")) el.setAttribute("aria-pressed",el.dataset.period===period);
  if(!series) $("meterStatus").textContent="正在读取用量…";
  try{
    const response=await request("usage",{bot:directory.bot,owner:directory.owner,filter,period});
    if(seq!==meterSeq) return;
    series=response;
    showMeter();
  } catch(e){
    if(seq!==meterSeq) return;
    blankMeter();
    $("meterStatus").textContent=e.message+"，请稍后刷新。";
  } finally{
    if(seq===meterSeq){
      $("meterReload").disabled=false;
      meterTimer=setTimeout(()=>loadMeter(true),30*1000);
    }
  }
}
$("meterScope").onchange=()=>loadMeter();
$("meterReload").onclick=()=>loadMeter();
$("meterSearch").oninput=()=>tableMeter();
for(const el of document.querySelectorAll("[data-period]")) el.onclick=()=>{period=el.dataset.period;loadMeter();};
for(const el of document.querySelectorAll("[data-dim]")) el.onclick=()=>{
  grouping=el.dataset.dim;
  $("meterSearch").value="";
  tableMeter();
};
document.addEventListener("visibilitychange",()=>{
  if(!$("maintenance").hidden) return pollStream();
  if(active!=="usage"||$("meter").hidden) return;
  if(document.hidden) stopMeter();
  else loadMeter(true);
});
let editingArt=null;
// Keep only the selected group's roster in this page. Daily usage always
// comes from the server, independent of the token chart's filters.
let artRequest=0, artDirectory=null, artPage=60;
function clearArtRows(){
  artRequest++;
  artDirectory=null;
  artPage=60;
  $("artRows").replaceChildren();
  $("artCount").textContent="";
  $("artDetail").hidden=true;
}
function artStatus(text){
  $("artRows").replaceChildren();
  $("artCount").textContent="";
  $("artMore").hidden=$("artList").hidden=true;
  $("artEmpty").hidden=false;
  $("artEmpty").textContent=text;
}
function showArtRanges(a){
  const pick=$("artGroup"), previous=pick.value;
  const valid=new Set(a.groups);
  const groups=directory.groups.filter(g=>valid.has(g.id));
  if([...pick.options].slice(1).map(o=>o.value).join()!==groups.map(g=>g.id).join()){
    pick.replaceChildren(new Option("今天画过的人",""));
    for(const g of groups) pick.add(new Option(label(g)+" · "+g.id,g.id));
    if(valid.has(previous)) pick.value=previous;
  }
  $("artDetail").hidden=false;
  if(!a.members){
    artRequest++;
    $("artScopeNote").textContent="";
    artStatus("暂时无法核对绘图明细，请刷新用量。");
    return;
  }
  loadArtGroup();
}
async function loadArtGroup(){
  const a=series?.art, gid=$("artGroup").value;
  if(!a?.members) return;
  const seq=++artRequest;
  $("artLocal").hidden=!gid;
  $("artScopeNote").textContent=(gid?"本群普通成员，含未绘图成员。":"选择群聊可查看未绘图成员。")+
    "今日已用合计所有群聊和私聊，个人剩余仍受全体额度限制。";
  if(!gid){
    artDirectory=null;
    return drawArtRows();
  }
  if(artDirectory?.gid===gid && Date.now()<artDirectory.until) return drawArtRows();
  artDirectory=null;
  artStatus("正在读取群成员…");
  try{
    const result=await request("quota",{...quotaPayload(a),op:"quotaMembers",source:gid});
    if(seq!==artRequest) return;
    const people=new Map();
    for(const person of result.items){
      if(person.id!==directory.bot && person.id!==directory.owner) people.set(person.id,person);
    }
    artDirectory={gid,people,until:Date.now()+5*60*1000};
    drawArtRows();
  }catch(err){
    if(seq===artRequest) artStatus(err.message+"，请刷新用量后重试。");
  }
}
function drawArtRows(){
  const a=series?.art, gid=$("artGroup").value;
  if(!a?.members || (gid && artDirectory?.gid!==gid)) return;
  const groups=new Map(directory.groups.map(g=>[g.id,label(g)]));
  const friends=new Map(directory.friends.map(f=>[f.id,f]));
  const ids=gid?[...artDirectory.people.keys()]:Object.keys(a.members);
  const needle=$("artSearch").value.trim().toLowerCase(), matches=[];
  for(const id of ids){
    const v=a.members[id], person=artDirectory?.people.get(id), friend=friends.get(id);
    const used=v?.used??0, local=v?.rooms[gid]??0, places=[];
    const name=friend?.name||person?.name||person?.card||v?.names[Object.keys(v.rooms)[0]]||Object.values(v?.names||{})[0]||"群成员";
    if(gid){
      places.push(groups.get(gid)+" · "+(person.card||person.name||"未设置群昵称"));
    }else{
      let left=used-v.direct;
      for(const [g,n] of Object.entries(v.rooms)){
        places.push((groups.get(g)||"原群聊")+" · "+(v.names[g]||"暂无群昵称")+" · "+n+" 张");
        left-=n;
      }
      if(left) places.push("未匹配的原群聊 · "+left+" 张");
      if(v.direct) places.push("私聊 · "+v.direct+" 张");
      if(v.direct===used) for(const [g,card] of Object.entries(v.names)){
        if(groups.has(g)) places.push("共同群 · "+groups.get(g)+" · "+card);
      }
    }
    if(needle && ![id,name,friend?.remark,...places].join(" ").toLowerCase().includes(needle)) continue;
    matches.push({id,name,places,used,local,remaining:v?.remaining??a.personal});
  }
  matches.sort((x,y)=>y.used-x.used||y.local-x.local||x.name.localeCompare(y.name,"zh-CN")||x.id.localeCompare(y.id));
  const rows=$("artRows");
  rows.replaceChildren();
  for(const r of matches.slice(0,artPage)){
    const tr=node("tr"), who=node("th"), place=node("td","artPlaces");
    who.scope="row";
    who.append(node("b","",r.name),node("small","","QQ "+r.id));
    for(const s of r.places) place.append(node("span","",s));
    tr.append(who,place);
    const cell=(title,n,cls="")=>{
      const td=node("td",cls,fmtNum(n)+" 张");
      td.dataset.label=title;
      tr.append(td);
    };
    if(gid) cell("本群已用",r.local);
    cell("今日已用",r.used);
    cell("个人剩余",r.remaining,r.remaining?"artBalance":"depleted");
    rows.append(tr);
  }
  if(!matches.length) artStatus(needle?"未找到匹配的成员":gid?"本群暂无普通成员":"今天还没人画图。选一个群聊就能查看大家的剩余额度。");
  else{
    $("artEmpty").hidden=true;
    $("artList").hidden=false;
    $("artMore").hidden=matches.length<=artPage;
  }
  $("artCount").textContent=(needle?matches.length+" / ":"")+ids.length+" 人";
}
$("artGroup").onchange=()=>{
  $("artSearch").value="";
  artPage=60;
  loadArtGroup();
};
$("artSearch").oninput=()=>{artPage=60;drawArtRows();};
$("artMore").onclick=()=>{artPage+=60;drawArtRows();};
function showArt(a){
  const ready=a && ["personal","total","used","revision"].every(k=>Number.isSafeInteger(a[k]) && a[k]>=0);
  $("artPolicy").hidden=false;
  $("editArt").disabled=!ready;
  $("artStats").hidden=!ready;
  if(!ready){
    clearArtRows();
    $("artHint").textContent="暂时无法读取绘图额度，请稍后刷新。";
    return;
  }
  showArtRanges(a);
  $("artEach").textContent=fmtNum(a.personal)+" 张";
  $("artUsed").textContent=fmtNum(a.used)+" 张";
  $("artLeft").textContent=a.total===0?"已暂停":fmtNum(Math.max(0,a.total-a.used))+" / "+fmtNum(a.total)+" 张";
  $("artHint").textContent="新画和改图共用，按账号跨群和私聊合计。每天北京时间零点刷新，管理员不占额度。";
}
function previewArt(){
  const used=series?.art?.used??editingArt.used, total=$("artPool").valueAsNumber;
  const valid=$("artPerson").validity.valid && $("artPool").validity.valid;
  $("saveArt").disabled=!valid;
  $("artPreview").textContent=!valid?"每人填 1 到 9,999 张，全体填 0 到 9,999 张，仅限整数。":
    "今天全体已用 "+fmtNum(used)+" 张，调整后"+(total===0?"暂停普通成员绘图。":"还剩 "+fmtNum(Math.max(0,total-used))+" 张。")+
    " 当日用量保留，下一次请求生效。全体填 0 可暂停。";
}
$("editArt").onclick=()=>{
  const a=series?.art;
  if(!a || $("editArt").disabled) return;
  editingArt={...a,...quotaPayload(a)};
  $("artPerson").value=a.personal;
  $("artPool").value=a.total;
  $("artError").textContent="";
  previewArt();
  $("artDialog").showModal();
};
$("artForm").oninput=previewArt;
$("cancelArt").onclick=()=>$("artDialog").close();
$("artDialog").onclose=()=>{editingArt=null;};
$("artForm").onsubmit=async e=>{
  e.preventDefault();
  if(!editingArt || $("saveArt").disabled || !$("artForm").checkValidity()) return;
  const {bot,owner,revision}=editingArt;
  stopMeter();
  $("saveArt").disabled=true;
  $("artError").textContent="";
  try{
    await request("quota",{bot,owner,op:"artLimit",revision,
      personal:$("artPerson").valueAsNumber,total:$("artPool").valueAsNumber});
    $("artDialog").close();
    notify("绘图额度已保存，今天的用量已保留");
  }catch(err){
    $("artError").textContent=err.message;
    if(!$("artDialog").open && policy) notify(err.message);
  }finally{
    $("saveArt").disabled=false;
    await loadMeter(true);
  }
};
let editingQuota=null;
function clearQuota(){
  editingArt=null;
  $("artDialog").close();
  $("artForm").reset();
  $("artPreview").textContent=$("artError").textContent="";
  $("artPolicy").hidden=true;
  clearArtRows();
  $("artGroup").replaceChildren(new Option("今天画过的人",""));
  $("artSearch").value="";
  editingQuota=null;
  closeWeekPicker();
  $("quotaDialog").close();
  $("quotaForm").reset();
  $("grantResult").hidden=true;
  $("grantResult").textContent="";
  $("quotaPreview").textContent=$("quotaError").textContent="";
  $("rosterSearch").value="";
  $("onlyWeekly").checked=false;
}
function quotaPayload(q){
  return {bot:directory.bot,owner:directory.owner,revision:q.revision};
}
function changeQuota(q,fields,title,details,action){
  const body={...quotaPayload(q),...fields};
  ask(title,details,action,async()=>{
    closeWeekPicker();
    stopMeter();
    try{
      await request("quota",body);
      notify("规则已保存，下次调用生效");
    }finally{await loadMeter(true);}
  });
}
function switchMember(q,id,name,source){
  const enabled=!q.roster[id]?.weekOnly;
  const details=enabled?"该账号在所有群只扣共享周额度。原有五小时记录和卡片保留，不增加其他权限。":
    q.fiveHour?"该账号重新受个人和共享五小时额度限制，沿用本周期已有用量。":
    "全局五小时限制仍然关闭。该账号将恢复五小时计量，重新开启时按本周期用量检查。";
  changeQuota(q,{op:"weekOnly",member:id,source:enabled?source:"roster",enabled},
    enabled?"加入仅限周额度名单？":"移出仅限周额度名单？",name+"（"+id+"）\n"+details,
    enabled?"确认加入":"确认移出");
}
function showQuotaPolicy(q){
  const toggle=$("fiveToggle"),pick=$("pickWeek"),members=$("weekMembers");
  members.replaceChildren();
  const ready=typeof q?.fiveHour==="boolean"&&Number.isSafeInteger(q.revision);
  $("quotaPolicy").hidden=!ready;
  toggle.disabled=pick.disabled=!ready;
  if(!ready) return;
  toggle.setAttribute("aria-checked",String(q.fiveHour));
  toggle.textContent=q.fiveHour?"已开启":"已关闭";
  toggle.onclick=()=>changeQuota(q,{op:"fiveHour",enabled:!q.fiveHour},
    q.fiveHour?"关闭全局五小时限制？":"开启全局五小时限制？",
    (q.fiveHour?"所有普通成员都能继续使用共享周额度。个人和全体五小时用量仍会记录。":
      "沿用原周期用量，已超出个人或共享五小时额度的成员将暂停调用。")+
    "\n仅限周额度名单不受影响。共享周限额始终生效。",q.fiveHour?"确认关闭":"确认开启");
  pick.onclick=()=>openWeekPicker(q);
  const friends=new Map(directory.friends.map(f=>[f.id,label(f)]));
  for(const [id,v] of Object.entries(q.roster)){
    if(!v.weekOnly) continue;
    const name=friends.get(id)||v.name||v.groups?.[0]?.name||"暂无昵称";
    const remove=node("button","weekChip");
    remove.append(node("span","",name+" · "+id),node("b","","×"));
    remove.title=remove.ariaLabel="移出名单 "+name+"（"+id+"）";
    remove.onclick=()=>switchMember(q,id,name,"roster");
    members.append(remove);
  }
  $("weekCount").textContent=members.childElementCount+" 人";
}
let weekSeq=0,weekRows=[],picking=null;
function closeWeekPicker(){
  weekSeq++;
  picking=null;
  weekRows=[];
  $("weekPicker").close();
  $("weekChoices").replaceChildren();
  $("weekSource").replaceChildren();
  $("weekSearch").value=$("weekStatus").textContent="";
}
function openWeekPicker(q){
  picking=q;
  const sources=$("weekSource");
  sources.replaceChildren(new Option("当前额度列表","roster"),new Option("好友","friends"));
  const groups=new Set(q.groups);
  for(const g of directory.groups) if(groups.has(g.id)) sources.add(new Option("群聊 · "+label(g)+"（"+g.id+"）",g.id));
  $("weekPicker").showModal();
  chooseSource();
}
async function chooseSource(){
  const seq=++weekSeq, q=picking, source=$("weekSource").value;
  const search=$("weekSearch");
  search.value="";
  search.disabled=true;
  weekRows=[];
  $("weekChoices").replaceChildren();
  $("weekStatus").textContent="正在读取成员…";
  try{
    if(source==="roster"){
      const friends=new Map(directory.friends.map(f=>[f.id,f]));
      weekRows=Object.entries(q.roster).filter(([,v])=>!v.historyOnly).map(([id,v])=>({
        id,name:friends.get(id)?.name||v.name,remark:friends.get(id)?.remark,
        card:(v.groups||[]).map(g=>g.name).join(" / ")
      }));
    }else if(source==="friends"){
      weekRows=directory.friends;
    }else{
      const result=await request("quota",{...quotaPayload(q),op:"quotaMembers",source});
      if(seq!==weekSeq) return;
      weekRows=result.items;
    }
    weekRows=weekRows.filter(v=>v.id!==directory.bot&&v.id!==directory.owner);
    search.disabled=false;
    showChoices();
  }catch(e){if(seq===weekSeq) $("weekStatus").textContent=e.message;}
}
function showChoices(limit=80){
  const source=$("weekSource").value, q=picking, list=$("weekChoices");
  const key=$("weekSearch").value.trim().toLowerCase();
  const items=weekRows.filter(v=>[v.name,v.id,v.remark,v.card].some(s=>s?.toLowerCase().includes(key)));
  list.replaceChildren();
  $("weekStatus").textContent=items.length?items.length+" 人 · 按 QQ 账号跨群生效":key?"没有匹配的成员":"此范围暂无可选成员";
  for(const v of items.slice(0,limit)){
    const row=node("div","policyLine"), who=node("div");
    const name=[...new Set([v.card,v.remark,v.name].filter(Boolean))].join(" · ")||"暂无昵称";
    who.append(node("strong","",name),node("small","","QQ "+v.id));
    const exists=q.roster[v.id]?.weekOnly;
    const action=node("button","giveCard",exists?"移出名单":"加入名单");
    action.onclick=()=>switchMember(q,v.id,name,source);
    row.append(who,action);
    list.append(row);
  }
  if(items.length>limit){
    const more=node("button","jump","显示更多");
    more.onclick=()=>showChoices(limit+80);
    list.append(more);
  }
}
$("closeWeek").onclick=closeWeekPicker;
$("weekPicker").oncancel=closeWeekPicker;
$("weekSource").onchange=chooseSource;
$("weekSearch").oninput=()=>showChoices();
function readCaps(){
  const pool=Number($("poolCap").value),personal=Number($("personCap").value);
  const weekTokens=$("weekCap").valueAsNumber;
  if(![pool,personal,weekTokens].every(n=>Number.isSafeInteger(n)&&n>0)) return null;
  return {pool,personal,weekTokens};
}
function previewCaps(){
  const q=editingQuota, caps=readCaps();
  if(!q) return;
  const preview=$("quotaPreview");
  if(!caps){
    preview.textContent="所有上限都需要填写正整数 Token。";
    return;
  }
  const left=Math.max(0,caps.pool-q.spent), week=Math.max(0,caps.weekTokens-q.weekUsed);
  preview.textContent=(q.fiveHour===false?"五小时限制已关闭，保存后保留新上限。":"保存后共享五小时还剩 "+fmtNum(left)+" Token。")+"本周还剩 "+fmtNum(week)+" Token。";
  if(!week) preview.textContent+="周额度已用尽，普通成员将暂停调用。";
  else if(q.fiveHour===false) return;
  else if(!left) preview.textContent+="五小时共享额度已用尽，仅限周额度的成员仍可调用。";
  else if(caps.personal>caps.pool) preview.textContent+="个人可用量仍受共享余额限制。";
}
$("editQuota").onclick=()=>{
  const q=series?.quota;
  if(!Number.isSafeInteger(q?.revision)) return;
  editingQuota={...q,...quotaPayload(q)};
  $("poolCap").value=q.pool;
  $("personCap").value=q.personal;
  $("weekCap").value=q.weekLimit;
  $("quotaError").textContent="";
  previewCaps();
  $("quotaDialog").showModal();
};
$("quotaForm").oninput=previewCaps;
$("cancelQuota").onclick=()=>$("quotaDialog").close();
$("quotaDialog").onclose=()=>{ editingQuota=null; };
$("quotaForm").onsubmit=async e=>{
  e.preventDefault();
  const q=editingQuota, caps=readCaps();
  if(!q || !caps || $("saveQuota").disabled) return;
  stopMeter();
  $("saveQuota").disabled=true;
  $("quotaError").textContent="";
  try{
    await request("quota",{bot:q.bot,owner:q.owner,revision:q.revision,op:"quota",...caps});
    $("quotaDialog").close();
    notify("额度已保存，下一次调用按新规则检查");
  }catch(err){
    $("quotaError").textContent=err.message;
    if(!$("quotaDialog").open && policy) notify(err.message);
  }finally{
    $("saveQuota").disabled=false;
    await loadMeter(true);
  }
};
function roster(){
  const q=series?.quota, rows=$("rosterRows"), empty=$("rosterEmpty");
  rows.replaceChildren();
  const friends=new Map(directory.friends.map(f=>[f.id,f]));
  const needle=$("rosterSearch").value.trim().toLowerCase();
  const only=$("onlyWeekly").checked, partial=q?.weekUnassigned>0;
  const notice=$("weekNotice");
  notice.hidden=$("oldChatHead").hidden=!partial;
  notice.textContent=partial?"本周已用仅列可核实的扣费。旧账中还有 "+fmtNum(q.weekUnassigned)+
    " Token 无法归到个人，已计入共享周用量。旧聊天参考可能与已用重叠，请勿相加。破折号表示暂无可核实记录。":"";
  const all=Object.entries(q?.roster||{}).sort((a,b)=>(b[1].weekUsed??0)-(a[1].weekUsed??0) ||
    a[1].remaining-b[1].remaining || b[1].cards-a[1].cards);
  for(const [id,v] of all){
    if(only&&!v.weekOnly) continue;
    const friend=friends.get(id);
    const groups=(v.groups||[]).map(g=>({...g,room:directory.groups.find(r=>r.id===g.id)?.name}))
      .filter(g=>g.room).sort((a,b)=>Number(b.id===v.lastGroup)-Number(a.id===v.lastGroup));
    const recent=groups.find(g=>g.id===v.lastGroup);
    const name=friend?.name||v.name||groups[0]?.name||"暂无昵称";
    if(![id,name,v.name,friend?.remark,...groups.flatMap(g=>[g.room,g.name])].some(s=>s?.toLowerCase().includes(needle))) continue;
    const tr=node("tr"), who=node("th");
    who.scope="row";
    who.append(node("span","",name),node("small","",id+(friend?.remark?" · "+friend.remark:"")));
    for(const g of groups){
      who.append(node("small","roomName"+(g===recent?" recentGroup":""),
        (g===recent?"最近 · ":"")+g.room+" ｜ "+g.name));
    }
    if(!groups.length&&!friend) who.append(node("small","roomName","暂未匹配共同群"));
    tr.append(who);
    const put=(title,value,cls="")=>{
      const cell=node("td",cls,value);
      cell.dataset.label=title;
      tr.append(cell);
      return cell;
    };
    put("本周已用",v.weekUsed==null||partial&&!v.weekUsed?"—":fmtNum(v.weekUsed),"weekAmount");
    if(partial) put("旧聊天参考",v.legacyChat==null?"—":fmtNum(v.legacyChat),"oldChat");
    put("五小时已用",fmtNum(v.used));
    const waiver=v.weekOnly?"仅限周额度":q.fiveHour===false?"限制已关闭":"";
    put("五小时剩余 / 上限",waiver||fmtNum(v.remaining)+" / "+fmtNum(q.personal),waiver||v.remaining?"hit":"depleted");
    put("持有重置卡",fmtNum(v.cards)+" 张");
    const grant=node("button","giveCard","发重置卡");
    const missing=!friend && (v.lastGroup?!recent:!groups.length);
    grant.disabled=missing;
    if(missing) grant.textContent=v.lastGroup?"最近群不可用":"未找到通知群";
    grant.onclick=()=>{
      const target=friend?"private":recent?.id;
      const dest=!ControlDesk.sendsCardNotice()?"已关闭发卡通知，仍需核对成员和来源。":friend?"将私聊通知好友。":recent?"将仅在最近使用额度的群「"+recent.room+"」@ "+recent.name+"。":"旧记录缺少来源，请指定一个共同群。";
      const body={...quotaPayload(q),op:"grant",member:id,target};
      const output=$("grantResult");
      ask("发放一张重置卡",name+"（"+id+"）当前持有 "+v.cards+" 张。\n卡片绑定本人，跨群可用。用卡只恢复个人五小时额度。\n\n"+dest+
        (friend?"":"群内不显示余额或持卡总数。"),"确认发卡",async()=>{
        if(!body.target) throw Error("请选择通知群");
        stopMeter();
        output.hidden=true;
        try{
          const result=await request("quota",body);
          const where=friend?"好友私聊":"「"+groups.find(g=>g.id===body.target).room+"」";
          output.className=(result.silent||result.notified)?"":"warn";
          output.textContent="已向 "+name+" 发放 1 张重置卡。"+(result.silent?"已关闭发卡通知。":where+(result.notified?"通知已发送。":"通知未确认，请勿重复发卡。"));
          output.hidden=false;
          notify(result.silent?"已发卡，通知已关闭":result.notified?"已发卡，通知已发送":"已发卡，通知未确认，请勿重复发卡");
        }finally{await loadMeter(true);}
      });
      if(!target){
        const select=node("select");
        select.id="noticeGroup";
        select.setAttribute("aria-label","通知群");
        select.add(new Option("请选择通知群",""));
        for(const g of groups) select.add(new Option(g.room+" ｜ "+g.name+"（"+g.id+"）",g.id));
        const confirm=$("proceed");
        confirm.disabled=true;
        select.onchange=()=>{body.target=select.value;confirm.disabled=!select.value;};
        $("dialogText").append(select);
        select.focus();
      }
    };
    const actions=node("div","quotaActions");
    if(!waiver&&v.canGrant!==false) actions.append(grant);
    if(v.historyOnly) actions.append(node("small","","仅供参考"));
    else if(typeof q.fiveHour==="boolean"){
      const edit=node("button","giveCard",v.weekOnly?"移出名单":"仅限周额度");
      edit.onclick=()=>switchMember(q,id,name,"roster");
      actions.append(edit);
    }
    put("操作","").append(actions);
    rows.append(tr);
  }
  $("rosterCount").textContent=needle||only?rows.childElementCount+" / "+all.length:all.length+" 人";
  empty.hidden=!!rows.childElementCount;
  empty.textContent=!q?.roster?"暂时无法读取个人额度":only&&!needle?"暂无仅限周额度的成员":all.length?"没有匹配的成员":"当前周期暂无用量或持卡记录";
}
$("rosterSearch").oninput=roster;
$("onlyWeekly").onchange=roster;
function showMeter(){
  const {report:r,now,quota:q}=series, t=r.total;
  $("meterBody").hidden=false;
  const info=[times[period], "更新于 "+shortDate(now,"time"),"每 30 秒刷新"];
  if(r.last) info.push("最近调用 "+shortDate(r.last));
  if(t.missing) info.push(fmtNum(t.missing)+" 次未返回用量");
  if(r.invalid) info.push(fmtNum(r.invalid)+" 条记录未能读取");
  $("meterStatus").textContent=info.join("  ·  ");
  const cards=$("numbers");
  cards.replaceChildren();
  for(const [title,value] of [["缓存命中率",ratio(t)],["输入",fmtNum(t.input)],["已缓存",fmtNum(t.cached)],["未缓存",fmtNum(t.input-t.cached)],["输出",fmtNum(t.output)],["调用次数",fmtNum(t.calls)]]){
    const c=node("div");
    c.append(node("span","",title),node("strong","",value));
    cards.append(c);
  }
  trendMeter();
  const limits=$("limits");
  limits.replaceChildren();
  $("editQuota").disabled=!Number.isSafeInteger(q?.revision);
  $("personalCap").textContent=q ? "每人五小时上限（Token） "+fmtNum(q.personal)+(q.fiveHour===false?" · 已暂停":"") : "";
  showQuotaPolicy(q);
  showArt(series.art);
  roster();
  if(q){
    for(const [text,remaining,max,reset] of [
      ["五小时",q.remaining,q.pool,q.until],
      ["本周",Math.max(0,q.weekLimit-q.weekUsed),q.weekLimit,q.weekUntil]
    ]){
      const row=node("div","limit"), line=node("div"), bar=node("progress");
      const paused=text==="五小时"&&q.fiveHour===false;
      line.append(node("span","",paused?"五小时已用":text+"剩余"),node("b","",paused?fmtNum(q.spent)+" · 不限":fmtNum(remaining)+" / "+fmtNum(max)));
      bar.max=max;
      bar.value=remaining;
      bar.hidden=paused;
      bar.setAttribute("aria-label",text+"剩余");
      row.append(line,bar,node("small","",reset>now?shortDate(reset)+" 刷新":"等待新周期"));
      limits.append(row);
    }
    limits.append(node("small","","本周已用 "+fmtNum(q.weekUsed)+" Token · 所有普通成员共享。"));
    if(q.pending) limits.append(node("small","","有调用待结算"));
  } else limits.append(node("p","","暂时无法读取额度"));
  const chat=r.kinds.chat, lines=[];
  if(chat) lines.push("聊天 "+fmtNum(chat.calls)+" 轮，其中 "+fmtNum(chat.delta)+" 轮使用增量上下文。");
  lines.push("用量单位为 Token，命中率按已缓存输入占总输入的比例计算。未返回用量的调用只计次数。");
  lines.push("额度展示所有普通成员当前的跨群余额，管理员免限额。额度账本独立于报表，包含统计启用前的本期用量。");
  lines.push("仅统计启用以来的记录。系统任务单独归类，绘图只计 CLI 返回的 Token。");
  $("reportInfo").textContent=lines.join(" ");
  tableMeter();
}
function trendMeter(){
  const {report:r,start,now,step}=series, count=(now-start)/step;
  const peak=Math.max(1,...Object.values(r.timeline).map(x=>x.input));
  const bars=$("chartBars"), ticks=$("chartTicks"), detail=$("chartPoint");
  bars.replaceChildren();
  ticks.replaceChildren();
  let last;
  const unit=step>=24*3600?"day":"time";
  for(let i=0;i<count;i++){
    const value=r.timeline[i]||{input:0,cached:0,output:0,calls:0};
    const a=start+i*step,b=a+step;
    const range=shortDate(a,unit)+" – "+shortDate(b,unit);
    const tip=[range,fmtNum(value.calls)+" 次","输入 "+fmtNum(value.input),"命中 "+ratio(value),"输出 "+fmtNum(value.output)].join(" · ");
    const bar=node("button","meterBarPoint");
    bar.setAttribute("aria-label",tip);
    const ns=document.querySelector("svg.defs").namespaceURI, svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 1 100");
    svg.setAttribute("preserveAspectRatio","none");
    svg.setAttribute("aria-hidden","true");
    const h=value.input/peak*100,c=value.cached/peak*100;
    for(const [cls,y,height] of [["cold",100-h,h-c],["warm",100-c,c]]){
      const rect=document.createElementNS(ns,"rect");
      rect.setAttribute("class",cls);
      rect.setAttribute("y",y);
      rect.setAttribute("width","1");
      rect.setAttribute("height",height);
      svg.append(rect);
    }
    bar.append(svg);
    const point=()=>{
      bars.querySelector(".point")?.classList.remove("point");
      bar.classList.add("point");
      detail.textContent=tip;
    };
    bar.onfocus=bar.onmouseenter=bar.onclick=point;
    bars.append(bar);
    if(value.calls) last=point;
  }
  for(let i=0;i<=4;i++) ticks.append(node("span","",shortDate(start+(now-start)*i/4,unit)));
  if(last) last();
  else detail.textContent="该时段暂无调用记录";
}
function tableMeter(){
  if(!series) return;
  const {report,quota}=series;
  const members=grouping==="members";
  const search=$("meterSearch"), needle=search.value.toLowerCase().trim();
  if(members) search.placeholder="搜索好友名或 QQ 号";
  else if(grouping==="groups") search.placeholder="搜索群名或群号";
  else search.placeholder="筛选明细";
  for(const el of document.querySelectorAll("[data-dim]")) el.setAttribute("aria-pressed",el.dataset.dim===grouping);
  const titles=[dims[grouping],"调用","输入","已缓存","未缓存","命中率","输出"];
  if(members) titles.push("个人五小时剩余");
  const heading=node("tr");
  for(const t of titles) heading.append(node("th","",t));
  $("reportHead").replaceChildren(heading);
  const rows=$("reportRows"), empty=$("meterEmpty");
  rows.replaceChildren();
  const groups=new Map(directory.groups.map(x=>[x.id,label(x)]));
  const friends=new Map(directory.friends.map(x=>[x.id,label(x)]));
  for(const [key,val] of Object.entries(report[grouping]).sort((a,b)=>b[1].input-a[1].input)){
    let title=key,sub="";
    if(grouping==="kinds") title=tasks[key]||key;
    if(grouping==="models") title=key.replace(/^default · /,"CLI 默认 · ");
    if(grouping==="groups"){
      title=scopesLegend[key]||groups.get(key)||"其他群";
      if(groups.has(key)) sub="群号 "+key;
    }
    if(members){
      title=friends.get(key)||quota?.roster?.[key]?.name||(key===directory.owner?"管理员":"群成员");
      sub="QQ "+key;
    }
    if(!(title+" "+sub).toLowerCase().includes(needle)) continue;
    const row=node("tr"),who=node("th"),primary=node("span","",title);
    who.scope="row";
    if(grouping==="groups" && key!=="other"){
      const button=node("button","jump",title);
      button.onclick=()=>{
        $("meterScope").value=key;
        grouping=key==="system"?"kinds":"members";
        search.value="";
        loadMeter();
        $("meter").scrollIntoView({block:"start"});
      };
      who.append(button);
    }else who.append(primary);
    if(sub) who.append(node("small","",sub));
    if(val.missing) who.append(node("small","",fmtNum(val.missing)+" 次缺少计数"));
    row.append(who);
    const cells=[fmtNum(val.calls),fmtNum(val.input),fmtNum(val.cached),fmtNum(val.input-val.cached),ratio(val),fmtNum(val.output)];
    if(members) cells.push(key===directory.owner?"不限":quota?.roster?.[key]?.weekOnly?"仅限周额度":
      quota?.fiveHour===false?"限制已关闭":quota?.members[key]!=null?fmtNum(quota.members[key]):"—");
    cells.forEach((v,i)=>{
      const cell=node("td",i===4?"hit":"",v);
      cell.dataset.label=titles[i+1];
      row.append(cell);
    });
    rows.append(row);
  }
  empty.hidden=!!rows.childElementCount;
  empty.textContent=needle?"没有匹配的记录":"当前范围暂无明细";
}
const phases={idle:"等待新任务",start:"核对需求和资料",model:"生成候选修改",privacy:"隐私预检",
  repair:"正在自动修正",retry:"正在调整方案",check:"复核候选",plugins:"插件测试",rust:"Rust 测试与构建",
  smoke:"模拟 QQ 测试",ready:"等待 QQ 确认部署",deploy:"部署和健康检查",online:"已上线",
  failed:"任务未完成",cancel:"已取消"};
const eventLabels={web:"网页",onebot:"QQ",assistant:"琪露诺",cli:"CLI",status:"进度",read:"读取",edit:"修改",answer:"Codex",test:"验证",usage:"用量",error:"异常"};
let streamSeq=0, streamTimer, lastEvents=[], following=true;
let desk=null, sending=false, review=null, writing=null;
const modeNames={draft:"讨论方案",pending:"等待确认部署",paused:"任务已暂停",locked:"维护已锁定",busy:"正在处理"};
function deskError(message=""){
  $("deskError").hidden=!message;
  $("deskError").textContent=message;
}
function clearReview(){
  review=null;
  $("releaseForm").reset();
  $("deployPass").value="";
  $("deployError").textContent="";
  $("versionInfo").textContent="";
  $("patchView").replaceChildren();
  if($("release").open) $("release").close();
}
// A private reference is a single reviewed page for a single proposal. Never
// put its text or verification handles into the timeline or browser storage.
let sourceSession=null;
function sourcePacket(s,op,fields={}){
  return request("workbench",{op,revision:s.revision,room:s.room,windowId:s.windowId,...fields});
}
function discardSource(s){
  if(s?.ticket && policy) sourcePacket(s,"sourceClose",{ticket:s.ticket}).catch(()=>{});
}
function resetPage(){
  $("sourceAdvice").textContent="";
  $("sourceAdvice").hidden=true;
  $("sourceBody").textContent=$("sourceNumber").textContent=$("sourceError").textContent="";
  $("sourceAccept").checked=false;
  $("sourcePrev").disabled=$("sourceNext").disabled=$("sourceAccept").disabled=$("sourceStart").disabled=true;
}
function closeSource(revoke=true){
  const s=sourceSession;
  sourceSession=null;
  clearTimeout(s?.timer);
  if(revoke) discardSource(s);
  $("sourceForm").reset();
  $("sourcePassword").value=$("sourceScope").textContent=$("sourcePlan").textContent="";
  $("sourceModule").replaceChildren();
  $("sourceModule").disabled=false;
  resetPage();
  if($("sourceReview").open) $("sourceReview").close();
}
function sourceCurrent(s){
  return s && s===sourceSession && desk?.canReference && desk.revision===s.revision &&
    desk.room===s.room && !sending && policy && !$("maintenance").hidden;
}
function sourceExpired(s){
  if(s!==sourceSession) return;
  closeSource();
  deskError("预览已失效，请重新核对方案。");
}
const normalSourceNotice=$("sourceNotice").textContent;
$("grantOpen").onclick=()=>openInspection(false);
$("debugOpen").onclick=()=>openInspection(true);
function openInspection(debug){
  if(!desk?.canReference || sending || sourceSession) return;
  if($("prompt").value.trim()) return deskError("还有未发送的补充，请先发送或清空。");
  deskError();
  const duration=$("taskDuration").value;
  const windowId=Array.from(crypto.getRandomValues(new Uint8Array(24)),b=>b.toString(16).padStart(2,"0")).join("");
  sourceSession={revision:desk.revision,room:desk.room,duration,serial:0,windowId,debug};
  $("sourceReview").classList.toggle("isDebug",debug);
  $("sourceHeading").textContent=debug?"隔离调试":"本次只读参考";
  $("sourceKind").textContent=debug?"故障参考":"业务模块";
  $("sourceNotice").textContent=debug?
    "先用虚构用例复现，再修补并重测。可选近半小时的错误摘要。频次只在这里显示，模型仅收到对应的回归测试编号。也可以只用方案。调试会额外运行测试并消耗模型用量，部署仍需确认。":normalSourceNotice;
  $("sourceConsent").textContent=debug?"已核对调试范围，仅本次使用":"我已核对建议，允许本次任务使用";
  $("sourceStart").textContent=debug?"确认并开始调试":"按所选建议开工";
  $("sourceBody").setAttribute("aria-label",debug?"调试参考预览":"公开接口索引");
  $("sourcePlan").textContent=desk.plan;
  $("sourceScope").textContent=(desk.room==="group"?"设置群":"管理员私聊")+" · "+
    (duration==="unlimited"?"不限时，会持续消耗模型额度":"60 分钟")+" · 验证后 3 分钟内有效";
  $("sourceAuth").hidden=$("sourceVerify").hidden=$("sourceVerify").disabled=false;
  $("sourcePassword").required=$("sourcePick").hidden=$("sourceStart").hidden=true;
  resetPage();
  $("sourceReview").showModal();
  $("sourcePassword").focus();
};
$("sourceBack").onclick=()=>closeSource();
$("sourceReview").oncancel=e=>{e.preventDefault();closeSource();};
window.addEventListener("pagehide",()=>closeSource());
$("sourceForm").onsubmit=async e=>{
  e.preventDefault();
  const s=sourceSession;
  if(!sourceCurrent(s) || s.ticket || $("sourceVerify").disabled) return;
  $("sourceVerify").disabled=true;
  $("sourceError").textContent="";
  try{
    const result=sourcePacket(s,s.debug?"debugList":"sourceList",{password:$("sourcePassword").value});
    $("sourcePassword").value="";
    const {ticket,paths,seconds}=await result;
    s.ticket=ticket;
    if(!sourceCurrent(s)) return discardSource(s);
    s.timer=setTimeout(()=>sourceExpired(s),seconds*1000);
    $("sourcePassword").required=$("sourcePick").hidden=$("sourceStart").hidden=false;
    $("sourceAuth").hidden=$("sourceVerify").hidden=true;
    const empty=node("option","",s.debug?"请选择调试范围":"请选择一个模块");
    empty.value="";
    $("sourceModule").replaceChildren(empty,...paths.map(path=>node("option","",path)));
    $("sourceModule").focus();
  }catch(err){
    if(sourceCurrent(s)){
      $("sourceVerify").disabled=false;
      $("sourceError").textContent=err.message;
    }
  }
};
async function showSourcePage(page){
  const s=sourceSession, module=$("sourceModule").value;
  if(!sourceCurrent(s) || !s.ticket) return;
  const serial=++s.serial;
  s.permit=null;
  resetPage();
  if(!module) return;
  $("sourceNumber").textContent="正在核对…";
  $("sourceModule").disabled=true;
  try{
    const result=await sourcePacket(s,"sourcePreview",{ticket:s.ticket,module,page:String(page)});
    if(!sourceCurrent(s) || serial!==s.serial) return;
    if(result.module!==module || result.page!==page || !result.permit || !result.preview) return sourceExpired(s);
    if(!s.debug){
      if(typeof result.advice!=="string" || !result.advice.trim()) return sourceExpired(s);
      $("sourceAdvice").textContent="模型将收到 · "+result.advice;
      $("sourceAdvice").hidden=false;
    }
    s.permit=result.permit;
    s.page=page;
    $("sourceNumber").textContent="第 "+page+" / "+result.pages+" 段";
    $("sourceBody").textContent=result.preview;
    $("sourceBody").scrollTop=0;
    $("sourcePrev").disabled=page<=1;
    $("sourceNext").disabled=page>=result.pages;
    $("sourceAccept").disabled=false;
  }catch(err){
    if(sourceCurrent(s) && serial===s.serial){
      $("sourceNumber").textContent="";
      $("sourceError").textContent=err.message;
    }
  }finally{
    if(sourceCurrent(s) && serial===s.serial) $("sourceModule").disabled=false;
  }
}
$("sourceModule").onchange=()=>showSourcePage(1);
$("sourcePrev").onclick=()=>showSourcePage(sourceSession.page-1);
$("sourceNext").onclick=()=>showSourcePage(sourceSession.page+1);
$("sourceAccept").onchange=()=>{
  $("sourceStart").disabled=!sourceSession?.permit || !$("sourceAccept").checked;
};
$("sourceStart").onclick=()=>{
  const s=sourceSession;
  if(!sourceCurrent(s) || !s.permit || !$("sourceAccept").checked || $("sourceStart").disabled) return;
  const fields={ticket:s.ticket,permit:s.permit,windowId:s.windowId};
  if(desk.canChooseTime && (s.duration==="unlimited" || desk.unlimited)) fields.duration=s.duration;
  closeSource(false);
  act("sourceStart",fields);
};
const reviewHistory=node("details","noteAudit");
const reviewHeading=node("summary");
const reviewStatus=node("span");
const reviewHint=node("span","reviewHint");
const reviewList=node("div","reviewList");
reviewHistory.hidden=true;
reviewHeading.append(icon("book"),node("strong","","手记审核"),reviewStatus,reviewHint);
reviewHistory.append(reviewHeading,reviewList);
$("timeline").before(reviewHistory);
let lastHistory="";
function showNoteReviews(view){
  const rows=view?.noteReviews||[];
  const missing=!!view?.noteReviewUnavailable;
  const signature=JSON.stringify([rows,missing]);
  if(lastHistory===signature) return;
  lastHistory=signature;
  const seen=new Set([...reviewList.querySelectorAll("details[open]")].map(item=>item.dataset.commit));
  const previous=reviewList.querySelector("details")?.dataset.commit;
  const scroll=reviewList.scrollTop;
  const focused=document.activeElement?.parentElement?.dataset.commit;
  reviewList.replaceChildren();
  reviewHistory.hidden=!rows.length&&!missing;
  if(reviewHistory.hidden){reviewHistory.open=false;return;}
  function badge(el,status){
    el.textContent=status;
    el.className="reviewBadge "+(status==="已发布"?"ok":["未通过","重写中断"].includes(status)?"issue":"");
  }
  badge(reviewStatus,missing?"记录不完整":rows[0].status);
  reviewHint.textContent=rows.length?"最近 "+rows.length+" 次":"查看详情";
  if(missing) reviewList.append(node("p","reviewWarning","本次审核明细未能完整保存，请检查维护服务的私有存储。"));
  rows.forEach((row,index)=>{
    const item=node("details","reviewItem");
    item.dataset.commit=row.commit;
    item.open=seen.has(row.commit)||(!index&&previous!==row.commit);
    const head=node("summary");
    const status=node("span");
    badge(status,row.status);
    head.append(node("time","",row.date),node("code","",row.commit),status);
    item.append(head);
    for(const step of row.steps){
      const group=node("section","reviewStep");
      group.append(node("strong","",step.phase+" · "+step.stage));
      for(const reason of step.reasons) group.append(node("p","",reason));
      item.append(group);
    }
    reviewList.append(item);
    if(focused===row.commit) head.focus({preventScroll:true});
  });
  reviewList.scrollTop=scroll;
}
function showSchool(next, frozen) {
  const list=$("schoolList"), section=$("schoolDesk");
  section.hidden=!next;
  if(!next){
    list.replaceChildren();
    delete list.dataset.view;
    section.open=false;
    return;
  }
  const rows=Array.isArray(next.todos)?next.todos:[];
  const idle=next.mode==="idle" && !frozen;
  const value=JSON.stringify([rows,idle,!!next.todoUnavailable,!!next.selfReview]);
  if(value===list.dataset.view) return;
  list.dataset.view=value;
  const remaining=rows.filter(item=>!item.parked).length;
  $("schoolCount").textContent=next.todoUnavailable?"未能读取":remaining+" 项待处理"+
    (remaining===rows.length?"":" · "+(rows.length-remaining)+" 项已搁置");
  $("schoolMode").textContent=next.selfReview?"自审部署已开启":"部署需确认";
  $("schoolInfo").textContent=next.todoUnavailable?"未能核对本机回执，请稍后刷新。":
    "来自本机已提交的公开 Issue。选择后先看方案，搁置不会关闭 GitHub 上的 Issue。"+
    (next.selfReview?"明确同意开工后，通过测试和独立复核可自动上线。":"");
  const fragment=document.createDocumentFragment();
  if(!rows.length && !next.todoUnavailable) fragment.append(node("p","schoolEmpty","暂无待办。新的群友建议和重复故障通过复核并提交后会出现在这里。"));
  for(const item of rows){
    if(!Number.isSafeInteger(item.number)||item.number<1) continue;
    const row=node("div","schoolRow");
    const label=node("div","schoolName");
    label.append(node("span","","#"+item.number),node("strong","",item.title));
    row.append(label);
    const actions=node("div","schoolActions");
    const action=(caption,word)=>{
      const btn=node("button","",caption);
      btn.type="button";
      btn.disabled=!idle;
      btn.setAttribute("aria-label",caption+" #"+item.number);
      btn.onclick=()=>{
        if(desk?.mode!=="idle"||sending||!desk.online) return;
        if($("prompt").value.trim()) return deskError("先发送或清空输入框中的内容，再操作待办。");
        const choose=desk.canChooseTime && $("taskDuration").value==="unlimited" && word==="选择";
        act("say",{text:word+" Issue #"+item.number,...(choose?{duration:"unlimited"}:{})});
      };
      actions.append(btn);
    };
    if(item.parked) action("恢复待办","恢复");
    else { action("搁置","搁置"); action("查看方案","选择"); }
    row.append(actions);
    fragment.append(row);
  }
  list.replaceChildren(fragment);
}
function updateTaskTime(){
  const open=$("taskDuration").value==="unlimited";
  $("durationRow").classList.toggle("openTime",open);
  $("durationHint").textContent=open
    ?"仅本次有效，持续消耗模型额度，可随时取消。"
    :desk?.renewal?"本次再给 60 分钟，到期前 5 分钟提醒。":"从开工开始计时，到期前 5 分钟申请续期。";
  if(desk?.mode==="draft" && desk.difficulty){
    const advice=!open && desk.suggestUnlimited?"，建议选不限时。":"。";
    $("durationHint").textContent="预估难度"+desk.difficulty+advice+$("durationHint").textContent;
  }
  if(desk?.renewal){
    $("approve").textContent=open?"改为不限时":"续期 60 分钟";
    $("planText").textContent=desk.mode==="paused"
      ?"续期后重新生成并测试，部署需你确认。"
      :open?"确认后本次任务不再申请续期，当前步骤会继续。":"从原截止时间顺延一小时，当前步骤会继续。";
  }
}
$("taskDuration").onchange=updateTaskTime;
function showDesk(data){
  const next=data?.desk;
  if(sourceSession && (sourceSession.revision!==next?.revision || !next?.canReference ||
      !next?.online || !data?.connected || next.room!==sourceSession.room)) sourceExpired(sourceSession);
  showNoteReviews(next);
  if(review && review.revision!==next?.revision){
    clearReview();
    deskError("候选或任务状态已变化，请重新核对。");
  }
  if(next?.mode==="idle" && desk?.mode!=="idle") $("room").value="private";
  if(next?.revision!==desk?.revision || !next?.canChooseTime)
    $("taskDuration").value=next?.mode==="draft" && next.unlimited?"unlimited":"hour";
  desk=next;
  const mode=desk?.mode, frozen=sending || !desk?.online || !data?.connected;
  showSchool(next,frozen);
  const pending=mode==="pending", draftMode=mode==="draft", renewal=!!desk?.renewal;
  $("schoolWarning").hidden=!(draftMode && desk.ready && desk.selfReview);
  const canType=["idle","working","draft"].includes(mode) || (pending && desk.revisable);
  if(modeNames[mode]) $("stageName").textContent=modeNames[mode];
  if(mode==="draft") $("stageStats").textContent="等待"+(desk.ready?"确认或补充":"补充需求");
  if(mode==="working" && desk.unlimited)
    $("stageStats").textContent+=" · 不限时 · 已运行 "+desk.elapsed+" 分钟";
  if(!desk?.online) linkState("维护通道未连接");
  $("room").options[1].disabled=!desk?.allowGroup;
  if(desk && mode!=="idle" && mode!=="busy") $("room").value=desk.room;
  $("room").disabled=frozen || mode!=="idle";
  $("planCard").hidden=!(draftMode||pending||renewal);
  $("grantOpen").hidden=!(draftMode && desk.canReference);
  $("grantOpen").disabled=frozen;
  $("autoReference").hidden=$("grantOpen").hidden;
  $("debugOpen").hidden=$("grantOpen").hidden;
  $("debugOpen").disabled=frozen;
  $("planTitle").textContent=renewal?(mode==="paused"?"等待续期":"维护时间即将用完"):draftMode?(desk.ready?"当前方案":"需要补充") : pending?"候选 "+desk.candidate:"";
  $("planText").textContent=draftMode?desk.plan:pending?"测试或核验已通过，请先核对差异。":"";
  if(desk?.expires) $("planTitle").textContent+=" · "+shortDate(desk.expires)+(draftMode?" 前确认":" 到期");
  $("durationRow").hidden=!desk?.canChooseTime;
  $("taskDuration").disabled=frozen||!desk?.canChooseTime;
  $("prompt").disabled=frozen||!canType;
  $("prompt").hidden=$("submitText").hidden=$("promptLabel").hidden=!canType;
  $("prompt").placeholder=mode==="working"?"补充要求，当前步骤结束后将重新生成并测试…":
    pending?"补充要求将重新讨论方案，原候选会在新方案生成后作废…":
    draftMode?"继续讨论，也可以补充约束或修改方案…":"描述要修改的功能，也可以先讨论方案…";
  $("submitText").disabled=frozen||!canType;
  $("submitText").textContent=pending?"提交修改":mode==="working"?"补充要求":"发送";
  $("submitText").classList.toggle("primary",!pending && !desk?.ready);
  $("approve").hidden=!(pending||renewal||mode==="paused"||(draftMode && desk.ready));
  $("approve").disabled=$("stopJob").disabled=frozen;
  $("approve").textContent=renewal?"续期 60 分钟":pending?"核对差异并部署":mode==="paused"?"继续维护":desk?.selfReview?"同意开工并自审":"同意并开工";
  updateTaskTime();
  $("stopJob").hidden=!["draft","working","paused","pending"].includes(mode);
  $("deskHint").textContent=mode==="busy"?"正在处理，请稍候":mode==="locked"?"暂时无法操作":
    $("room").value==="group"?"方案、进度和确认码对群成员可见":"同步到 QQ 私聊";
}
function clearDesk(){
  closeSource();
  clearReview();
  sending=false;
  writing=null;
  $("room").value="private";
  $("prompt").value="";
  deskError();
  showDesk(null);
}
$("room").onchange=()=>{
  $("taskDuration").value="hour";
  updateTaskTime();
  $("deskHint").textContent=$("room").value==="group"?"方案、进度和确认码对群成员可见":"同步到 QQ 私聊";
};
$("prompt").oninput=()=>{
  if(!$("prompt").value.trim()) writing=null;
  else if(!writing) writing=desk?.revision;
};
$("prompt").onkeydown=e=>{
  if(e.key==="Enter" && !e.shiftKey && !e.isComposing){
    e.preventDefault();
    $("composer").requestSubmit();
  }
};
async function act(op,fields={}){
  if(!desk || sending) return;
  const version=desk.revision, room=$("room").value;
  sending=true;
  stopStream();
  deskError();
  $("composer").inert=$("releaseForm").inert=true;
  try{
    const result=await request("workbench",{op,revision:version,room,...fields});
    if(!policy || $("maintenance").hidden) return;
    if(op==="review"){
      if(result.candidate!==desk.candidate || !result.diff) throw Error("候选已改变，请刷新后核对");
      review={revision:version,review:result.review,candidate:result.candidate};
      $("versionInfo").textContent="候选 "+result.candidate+" · "+shortDate(result.expires)+" 到期";
      const frag=document.createDocumentFragment();
      for(const line of result.diff.split("\n"))
        frag.append(node("span",line.startsWith("+")?"plus":line.startsWith("-")?"minus":"",line+"\n"));
      $("patchView").replaceChildren(frag);
      $("release").showModal();
      $("patchView").scrollTop=0;
    }else{
      if(op==="say"||op==="revise"){
        $("prompt").value="";
        writing=null;
      }
      clearReview();
      setFollow(true);
      notify("已提交，正在同步进度");
    }
  }catch(e){
    if($("release").open) $("deployError").textContent=e.message;
    else deskError(e.message);
  }finally{
    $("deployPass").value="";
    $("composer").inert=$("releaseForm").inert=false;
    sending=false;
    await pollStream();
  }
}
function approveMaintenance(title,detail,label,task){
  // Embedded consoles cannot use browser confirm(). Bind the decision to this revision.
  const revision=desk?.revision;
  ask(title,detail,label,async()=>{
    if(!desk || desk.revision!==revision) return deskError("任务已变化，请核对后再操作。");
    await task();
  });
}
$("composer").onsubmit=e=>{
  e.preventDefault();
  const text=$("prompt").value.trim();
  if(!desk || !text || $("prompt").disabled) return;
  if(writing && writing!==desk.revision){
    writing=desk.revision;
    return deskError("任务在输入时发生变化，请核对会话和内容后再次发送。");
  }
  if(desk.mode==="pending") return approveMaintenance("补充维护需求","新方案生成后，当前候选将作废，需要重新测试。","继续修改",()=>act("revise",{text}));
  const duration=$("taskDuration").value;
  const choose=desk.canChooseTime && (duration==="unlimited" || desk.unlimited) &&
    (desk.mode!=="working" || /^(?:维护续期|续期维护|同意续期|续期)[。！! ]*$/.test(text));
  act("say",choose?{text,duration}:{text});
};
$("approve").onclick=()=>{
  if($("prompt").value.trim()) return deskError("还有未发送的补充，请先发送或清空。");
  const op=desk.mode==="pending"?"review":(desk.renewal||desk.mode==="paused")?"resume":"start";
  const duration=$("taskDuration").value;
  const change=desk.canChooseTime && (duration==="unlimited" || desk.unlimited);
  act(op,change?{duration}:{});
};
$("stopJob").onclick=()=>{
  approveMaintenance("取消当前维护？","未上线的修改将不会部署。","确认取消维护",()=>act("cancel"));
};
$("quitRelease").onclick=clearReview;
$("release").oncancel=()=>clearReview();
$("releaseForm").onsubmit=e=>{
  e.preventDefault();
  if(!review || review.revision!==desk?.revision) return clearReview();
  $("deployError").textContent="";
  act("deploy",{candidate:review.candidate,review:review.review,password:$("deployPass").value});
};
function linkState(text,ok=false){
  $("linkState").textContent=text;
  $("linkState").classList.toggle("live",ok);
}
function setFollow(value){
  following=value;
  $("follow").setAttribute("aria-pressed",value);
  if(value) $("timeline").scrollTop=$("timeline").scrollHeight;
}
$("follow").onclick=()=>setFollow(!following);
$("timeline").onscroll=()=>{
  const box=$("timeline");
  if(following && box.scrollHeight-box.clientHeight-box.scrollTop>16) setFollow(false);
};
function displayStream(data){
  const box=$("timeline"), events=data.events;
  linkState(data.connected?"实时更新":"维护服务失联 · 上次记录",data.connected);
  $("stageName").textContent=phases[data.phase]||"未知阶段";
  $("stageStats").textContent=data.rounds?
    "第 "+data.rounds+" 轮  ·  已读 "+data.lines.toLocaleString()+" 行  ·  调整 "+data.retry+" 次":"最近一次维护";
  const last=events.at(-1);
  $("eventTime").textContent=last?"最后活动 "+shortDate(last.at):"";
  if(!last){
    box.replaceChildren(node("p","empty","暂无输出，任务开始后会在这里显示。"));
  }else{
    let n=0;
    while(n<events.length && n<lastEvents.length && JSON.stringify(events[n])===JSON.stringify(lastEvents[n])) n++;
    if(n!==lastEvents.length || !n){
      box.replaceChildren();
      n=0;
    }
    for(const row of events.slice(n)){
      const entry=node("div","feedRow "+row.kind);
      const time=new Date(row.at*1000).toLocaleTimeString("zh-CN",{hour12:false});
      entry.append(node("time","",time),node("span","kind",eventLabels[row.kind]),node("div","content",row.text));
      box.append(entry);
    }
    if(following && n<events.length) box.scrollTop=box.scrollHeight;
  }
  lastEvents=events;
}
function stopStream(){
  streamSeq++;
  clearTimeout(streamTimer);
}
async function pollStream(){
  stopStream();
  if(document.hidden || $("maintenance").hidden || !policy) return;
  const seq=streamSeq;
  try{
    const data=await request("maintenance");
    if(seq===streamSeq){ displayStream(data); showDesk(data); }
  }catch(err){
    if(seq===streamSeq){ showDesk(null); linkState("连接中断，正在重试"); }
  }
  if(seq===streamSeq) streamTimer=setTimeout(pollStream,2000);
}
// Keep only a page of private thumbnails in the DOM. Never expose storage URLs.
let stickers=[], stickerPage=0, stickerEpoch=0, editing=null, previewURL="", autoTags=true;
const perPage=18;
const stickerDialog=$("stickerDialog");
const stickerPreview=$("stickerPreview").querySelector("img");
function clearEditor(){
  if(previewURL) URL.revokeObjectURL(previewURL);
  previewURL="";
  editing=null;
  $("stickerForm").reset();
  $("stickerWarn").textContent="";
  stickerPreview.removeAttribute("src");
  stickerPreview.hidden=true;
  const empty=$("stickerPreview").querySelector("span");
  empty.hidden=false;
  empty.textContent="尚未选择图片";
}
function clearStickers(){
  stickerEpoch++;
  stickers=[];
  stickerPage=0;
  $("stickerQuery").value="";
  $("stickerFilter").value="active";
  $("stickerGrid").replaceChildren();
  stickerDialog.close();
  clearEditor();
}
async function thumbnail(item){
  const data=await request("emoji",{op:"thumb",path:item.path});
  return "data:image/png;base64,"+data.image;
}
function drawStickers(){
  const epoch=++stickerEpoch, grid=$("stickerGrid");
  const query=$("stickerQuery").value.trim().toLowerCase(), filter=$("stickerFilter").value;
  const results=stickers.filter(item=>
    (filter==="all" || (filter==="active" && !item.disabled) || (filter==="disabled" && item.disabled)
      || (filter==="empty" && !item.tags.length) || (filter==="custom" && !item.automatic)) &&
    [item.title,...item.tags].some(s=>s.toLowerCase().includes(query)));
  const pages=Math.max(1,Math.ceil(results.length/perPage));
  stickerPage=Math.max(0,Math.min(pages-1,stickerPage));
  $("prevStickers").disabled=stickerPage===0;
  $("nextStickers").disabled=stickerPage+1>=pages;
  $("stickerPage").textContent=(stickerPage+1)+" / "+pages;
  const disabled=stickers.filter(x=>x.disabled).length;
  $("stickerCount").textContent=results.length+" 张"+(filter==="active" && disabled?" · 已停用 "+disabled+" 张":"");
  $("stickers").querySelector(".stickerPager").hidden=pages===1;
  grid.replaceChildren();
  if(!results.length) grid.append(node("p","empty",!stickers.length?"还没有表情，点击「添加表情」上传图片":filter==="disabled"&&!query?"没有停用的表情":"没有匹配的表情"));
  const tasks=[];
  for(const item of results.slice(stickerPage*perPage,(stickerPage+1)*perPage)){
    const card=node("button","stickerCard"), frame=node("span","stickerArt");
    const label=node("strong","",item.title), tags=node("span","stickerTags");
    label.title=item.title;
    if(!item.tags.length) tags.append(node("small","","名称匹配"));
    for(const tag of item.tags.slice(0,2)) tags.append(node("span","",tag));
    if(item.tags.length>2) tags.append(node("small","","+"+(item.tags.length-2)));
    tags.title=item.tags.join("、");
    const img=node("img");
    img.alt="";
    frame.textContent="加载中";
    card.append(frame,label,tags);
    if(item.disabled) card.append(node("span","offBadge","已停用"));
    card.setAttribute("aria-label","编辑 "+item.title);
    card.onclick=()=>editSticker(item,img.src);
    grid.append(card);
    tasks.push(async()=>{
      try {
        img.src=await thumbnail(item);
        if(epoch===stickerEpoch) frame.replaceChildren(img);
      } catch {
        if(epoch===stickerEpoch) frame.textContent="预览不可用";
      }
    });
  }
  async function worker(){
    while(epoch===stickerEpoch && tasks.length) await tasks.shift()();
  }
  worker(); worker();
}
async function loadStickers(){
  const epoch=++stickerEpoch;
  $("stickerCount").textContent="正在读取…";
  $("stickerGrid").replaceChildren();
  $("stickers").querySelector(".stickerPager").hidden=true;
  $("newSticker").disabled=$("stickerQuery").disabled=$("stickerFilter").disabled=true;
  try {
    const data=await request("emoji",{op:"list"});
    if(epoch!==stickerEpoch || !policy || active!=="stickersTab") return;
    stickers=data.items.reverse();
    $("newSticker").disabled=$("stickerQuery").disabled=$("stickerFilter").disabled=false;
    drawStickers();
  }catch(err){
    if(epoch===stickerEpoch){
      $("stickerCount").textContent="读取失败";
      $("stickerGrid").append(node("p","empty",err.message));
    }
  }
}
function preview(src){
  stickerPreview.src=src;
  stickerPreview.hidden=false;
  $("stickerPreview").querySelector("span").hidden=true;
}
function tagMode(auto){
  autoTags=auto;
  $("autoTags").ariaPressed=String(auto);
  $("autoTags").textContent=auto?"已自动匹配":"恢复自动匹配";
  $("stickerHint").textContent=(auto?"保存后按名称自动匹配标签。":"手动标签将替换自动标签。")+
    (editing?"仅影响机器人，不会修改博客。":"上传后图片和名称将公开到博客，勿上传隐私内容。");
}
async function editSticker(item,src){
  clearEditor();
  editing=item;
  $("stickerTitle").textContent=item?"编辑表情":"添加表情";
  $("stickerPicker").hidden=!!item;
  $("stickerFile").required=!item;
  $("toggleSticker").hidden=!item;
  $("toggleSticker").textContent=item?.disabled?"恢复使用":"停用";
  $("toggleSticker").classList.toggle("restore",!!item?.disabled);
  $("submitSticker").textContent=item?"保存标签":"上传并公开";
  $("stickerName").value=item?.title||"";
  $("stickerName").readOnly=!!item;
  $("stickerTags").value=item?.tags.join("、")||"";
  tagMode(item?.automatic??true);
  stickerDialog.showModal();
  if(item){
    try {
      const image=src||await thumbnail(item);
      if(editing===item) preview(image);
    }catch{
      if(editing===item) $("stickerPreview").querySelector("span").textContent="预览不可用";
    }
  }
}
$("stickerFile").onchange=()=>{
  const f=$("stickerFile").files[0];
  if(previewURL) URL.revokeObjectURL(previewURL);
  previewURL="";
  stickerPreview.hidden=true;
  $("stickerPreview").querySelector("span").hidden=false;
  $("stickerWarn").textContent="";
  if(!f) return;
  if(!["image/png","image/jpeg","image/gif","image/webp"].includes(f.type) || !f.size || f.size>10*1024*1024){
    $("stickerWarn").textContent="请选择不超过 10 MB 的 PNG、JPEG、GIF 或 WebP 图片";
    $("stickerFile").value="";
    return;
  }
  previewURL=URL.createObjectURL(f);
  preview(previewURL);
};
$("stickerTags").oninput=()=>tagMode(false);
$("stickerName").oninput=()=>{
  if(autoTags) $("stickerTags").value=editing?.title===$("stickerName").value?editing.tags.join("、"):"";
};
$("autoTags").onclick=()=>{
  $("stickerTags").value=editing?.title===$("stickerName").value?editing.suggested.join("、"):"";
  tagMode(true);
};
function encodePicture(file){
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onerror=()=>reject(Error("无法读取图片"));
    reader.onload=()=>resolve(reader.result.split(",")[1]);
    reader.readAsDataURL(file);
  });
}
async function changeSticker(op){
  if($("stickerForm").inert) return;
  const item=editing, title=$("stickerName").value.trim();
  const tags=autoTags?null:Array.from(new Set($("stickerTags").value.trim().split(/[\s，,、；;]+/).filter(Boolean)));
  const fields=item?{path:item.path,rev:item.rev}:{};
  $("stickerWarn").textContent="";
  $("stickerForm").inert=true;
  try {
    if(op==="edit" || op==="add"){
      if(op==="add" && (!title || /[<>\p{C}]/u.test(title))) throw Error("请填写有效的公开名称");
      if(tags && (tags.length>12 || tags.some(t=>!/^([\p{L}\p{N}_!?！？]){1,16}$/u.test(t))))
        throw Error("最多 12 个标签，每个限 1–16 个字母、数字、汉字、下划线或问叹号");
      fields.tags=tags;
    }
    if(op==="add") Object.assign(fields,{title,image:await encodePicture($("stickerFile").files[0])});
    if(!policy || !stickerDialog.open) return;
    const result=await request(op==="add"?"emoji-upload":"emoji",{op,...fields});
    stickerDialog.close();
    clearEditor();
    if(op==="add"){
      $("stickerQuery").value=result.added?"":result.item.title;
      $("stickerFilter").value="all";
      stickerPage=0;
    }
    notify(op==="add"?(result.added?"已同步到博客表情库":"已有相同图片，未重复添加"):op==="disable"?"已停用，博客保持不变":op==="enable"?"已恢复使用":"聊天标签已更新");
    await loadStickers();
  }catch(err){
    $("stickerWarn").textContent=err.message;
  }finally{
    $("stickerForm").inert=false;
  }
}
$("stickerForm").onsubmit=e=>{e.preventDefault();changeSticker(editing?"edit":"add");};
$("toggleSticker").onclick=()=>{
  const enable=editing.disabled;
  const effect=enable?"琪露诺可以再次发送这张表情。":"琪露诺将不再发送这张表情。可在「已停用」中恢复。";
  ask(enable?"恢复这张表情？":"停用这张表情？","「"+editing.title+"」\n"+effect+"博客和已保存标签保持不变。",enable?"恢复使用":"确认停用",()=>changeSticker(enable?"enable":"disable"));
};
$("cancelSticker").onclick=()=>{stickerDialog.close();clearEditor();};
stickerDialog.oncancel=e=>{if($("stickerForm").inert)e.preventDefault();else clearEditor();};
$("newSticker").onclick=()=>editSticker(null);
$("stickerQuery").oninput=$("stickerFilter").onchange=()=>{stickerPage=0;drawStickers();};
function moveStickers(step){
  stickerPage+=step;
  drawStickers();
  $("stickers").scrollIntoView({block:"start"});
}
$("prevStickers").onclick=()=>moveStickers(-1);
$("nextStickers").onclick=()=>moveStickers(1);

// Role choices live in the same store as local QQ commands. A directory
// refresh never grants access and concurrent changes require a fresh revision.
let voiceScope="groups",voiceData=null,voiceSeq=0,voiceTimer;
const voiceNames={cirno:"琪露诺",keine:"上白泽慧音"};
function stopVoices(){
  clearTimeout(voiceTimer);
  voiceSeq++;
}
function clearVoices(){
  stopVoices();
  if($("speechDialog").open) $("speechDialog").close();
  $("speechGroup").textContent="";
  $("speechForm").reset();
  voiceData=null;
  voiceScope="groups";
  $("voiceRows").replaceChildren();
  $("voiceQuery").value=$("voiceStatus").textContent="";
}
function chooseVoice(item,entry,role,dm){
  const scope=voiceScope,isDm=dm!==entry.dm;
  const payload={op:"setVoice",scope,id:item.id,bot:directory.bot,owner:directory.owner,
    role,dm,revision:voiceData.revision};
  const title=isDm?(dm?"开启好友私聊问答？":"关闭好友私聊问答？"):"切换至"+voiceNames[role]+"？";
  const impact=isDm?(dm?"该好友可以直接私聊提问，与群聊按同一账号计费。不会增加维护、绘图或其他插件权限。":"该好友将不能再通过私聊问答。群聊、原插件权限和额度查询不变。"):
    scope==="groups"?"本群所有人的后续对话使用这个人格，不影响好友私聊。":
    "只改变与这位好友私聊时的人格，私聊问答权限不变。";
  ask(title,label(item)+"（"+item.id+"）\n"+impact+"\n更新后从新会话开始，保留画像和用量。",isDm?"确认更改":"确认切换",async()=>{
    stopVoices();
    try{
      const res=await request("voices",payload);
      notify(res.message);
    }finally{await loadVoices();}
  });
}
function speechSummary(s){
  if(!s.automatic) return "自动关闭";
  return "自动 "+s.probability+"% · "+(s.cooldown?s.cooldown+" 分钟":"无冷却");
}
function chooseSpeech(item,entry){
  const payload={op:"setSpeech",scope:"groups",id:item.id,bot:directory.bot,owner:directory.owner,
    revision:voiceData.revision};
  const form=$("speechForm"),dialog=$("speechDialog"),s=entry.speech;
  $("speechGroup").textContent=label(item)+" · "+item.id;
  $("speechRole").hidden=entry.role!=="keine";
  $("speechManual").checked=s.manual;
  $("speechAuto").checked=s.automatic;
  $("speechProbability").value=s.probability;
  $("speechCooldown").value=s.cooldown;
  const read=()=>({manual:$("speechManual").checked,automatic:$("speechAuto").checked,
    probability:$("speechProbability").valueAsNumber,cooldown:$("speechCooldown").valueAsNumber});
  form.oninput=()=>{
    const next=read();
    $("speechPreview").textContent=form.matches(":invalid")?"请输入范围内的整数":
      (next.manual?"手动向全群开放":"手动仅你可用")+" · "+speechSummary(next);
  };
  form.oninput();
  form.onsubmit=e=>{
    e.preventDefault();
    if(busy || !form.reportValidity()) return;
    payload.settings=read();
    dialog.close();
    run(async()=>{
      stopVoices();
      try{notify((await request("voices",payload)).message);}
      finally{await loadVoices();}
    });
  };
  dialog.showModal();
}
$("speechCancel").onclick=()=>$("speechDialog").close();
function showVoices(){
  const group=voiceScope==="groups",rows=$("voiceRows"),search=$("voiceQuery");
  $("voiceGroups").setAttribute("aria-pressed",String(group));
  $("voiceFriends").setAttribute("aria-pressed",String(!group));
  search.placeholder=group?"搜索群号或群名":"好友昵称、备注或 QQ 号";
  $("speechGuide").hidden=!group;
  $("voiceHelp").textContent=group?
    "群内仅机器人管理员可 @ 机器人发送「切换人格」，也可以指定「切换人格 慧音」或「切换人格 琪露诺」。":
    "好友私聊问答默认关闭。选择人格不会开放私聊。开通后与群聊共用原额度，群聊仍使用本群人格。";
  rows.replaceChildren();
  if(!voiceData) return;
  const key=search.value.trim().toLowerCase();
  const list=directory[voiceScope].filter(item=>(group||item.id!==directory.bot)&&
    [item.id,item.name,item.remark].some(v=>v?.toLowerCase().includes(key)));
  for(const item of list){
    const entry=voiceData[voiceScope][item.id],owner=!group&&item.id===directory.owner;
    const row=node("div","voiceRow"),who=node("div","voiceWho");
    who.append(node("strong","",label(item)),node("small","",group?"群号 "+item.id:"QQ "+item.id));
    row.append(who);
    if(!entry){
      row.append(node("small","","请刷新名单"));
      rows.append(row);
      continue;
    }
    const picker=node("div","voiceChoice");
    picker.setAttribute("role","group");
    picker.setAttribute("aria-label",label(item)+"的人格");
    for(const [role,name] of Object.entries(voiceNames)){
      const btn=node("button",role,name);
      btn.prepend(icon(role==="cirno"?"snow":"book"));
      btn.setAttribute("aria-pressed",String(role===entry.role));
      btn.onclick=()=>{if(role!==entry.role) chooseVoice(item,entry,role,entry.dm);};
      picker.append(btn);
    }
    row.append(picker);
    if(group && typeof entry.speech?.manual==="boolean"){
      const s=entry.speech,info=node("div","speechBadges");
      info.append(node("span",s.manual?"on":"",s.manual?"手动全群":"手动仅你"),
        node("span",s.automatic&&s.probability&&entry.role==="cirno"?"on":"",
          speechSummary(s)+(s.automatic&&entry.role==="keine"?" · 暂停":"")));
      who.append(info);
      const edit=node("button","speechEdit","语音设置");
      edit.setAttribute("aria-label",label(item)+" 语音设置");
      edit.setAttribute("aria-haspopup","dialog");
      edit.onclick=()=>chooseSpeech(item,entry);
      row.append(edit);
    }
    if(!group){
      if(owner) row.append(node("small","voiceOwner","管理员 · 已开放"));
      else{
        const dm=node("button","directSwitch",entry.dm?"私聊问答已开":"私聊问答已关");
        dm.setAttribute("role","switch");
        dm.setAttribute("aria-label",label(item)+" 私聊问答");
        dm.setAttribute("aria-checked",String(entry.dm));
        dm.onclick=()=>chooseVoice(item,entry,entry.role,!entry.dm);
        row.append(dm);
      }
    }
    rows.append(row);
  }
  $("voiceStatus").textContent=list.length?list.length+(group?" 个群聊":" 位好友")+" · 每 10 秒同步设置":"没有匹配的"+scopes[voiceScope];
}
async function loadVoices(fresh=false){
  stopVoices();
  if(!policy||active!=="voiceTab"||!$("maintenance").hidden||document.hidden) return;
  const seq=voiceSeq;
  if(fresh||!voiceData){
    voiceData=null;
    showVoices();
    $("voiceStatus").textContent="正在读取人格设置…";
  }
  try{
    const result=await request("voices",{op:"voices",bot:directory.bot,owner:directory.owner});
    if(seq!==voiceSeq) return;
    if(!voiceData||voiceData.revision!==result.revision){
      voiceData=result;
      showVoices();
    }
  }catch(e){
    if(seq!==voiceSeq) return;
    voiceData=null;
    showVoices();
    $("voiceStatus").textContent=e.message;
  }finally{
    if(seq===voiceSeq) voiceTimer=setTimeout(()=>loadVoices(),10*1000);
  }
}
function voiceTab(scope){
  voiceScope=scope;
  $("voiceQuery").value="";
  showVoices();
}
$("voiceGroups").onclick=()=>voiceTab("groups");
$("voiceFriends").onclick=()=>voiceTab("friends");
$("voiceQuery").oninput=showVoices;
$("voiceRefresh").onclick=()=>loadVoices(true);
document.addEventListener("visibilitychange",()=>{if(active==="voiceTab"&&!$("voicePanel").hidden) loadVoices();});
function openArea(maint){
  if(window===window.top && policy && (maint || location.hash==="#maintenance"))
    history.replaceState(null,"",maint?"#maintenance":location.pathname);
  $("maintenance").hidden=!maint;
  $("pluginArea").hidden=$("sync").hidden=maint;
  $("maintTab").setAttribute("aria-pressed",maint);
  $("pluginsTab").setAttribute("aria-pressed",!maint);
  if(maint){
    stopMeter();
    stopVoices();
    pollStream();
  }else{
    stopStream();
    closeSource();
    clearReview();
    if(policy && active==="usage" && !$("meter").hidden) loadMeter(true);
    if(policy && active==="voiceTab" && !$("voicePanel").hidden) loadVoices(true);
  }
}
$("maintTab").onclick=()=>openArea(true);
$("pluginsTab").onclick=()=>openArea(false);
function clearStream(){
  stopStream();
  clearDesk();
  lastEvents=[];
  $("timeline").replaceChildren();
  $("stageName").textContent="等待维护状态";
  $("stageStats").textContent=$("eventTime").textContent="";
  linkState("正在连接");
  setFollow(true);
  openArea(false);
}
function reset() {
  DiaryDesk.close();
  ControlDesk.clear();
  clearVoices();
  clearStickers();
  clearMeter();
  clearQuota();
  clearProfiles();
  active="chat";
  clearTimeout(expiry);
  $("confirm").close();
  for(const id of ["dialogText","lists","plugins","sync","notice","error","loginError"]) $(id).replaceChildren();
  directory=policy=draft=null;
  clearStream();
  $("console").hidden=$("toast").hidden=true;
  $("login").hidden=false;
  $("signin").reset();
}
async function request(action,body={}) {
  const resp=await fetch("/api/"+action,{
    method:"POST",headers:{"Content-Type":"application/json","X-Cirno":"1"},
    body:JSON.stringify(body),cache:"no-store"
  });
  if(resp.status===401) reset();
  const data=await resp.json();
  if(!resp.ok) throw Error(data.error || "请求失败，请重试");
  return data;
}
async function run(fn) {
  if(busy) return;
  busy=true;
  $("error").hidden=true;
  $("loginError").textContent="";
  $("console").inert=$("signin").inert=true;
  try { await fn(); }
  catch(err) {
    if(!policy) reset();
    if(policy && !$("maintenance").hidden) openArea(false);
    const msg=$(policy?"error":"loginError");
    msg.hidden=false;
    msg.textContent=err.message;
    msg.scrollIntoView({block:"nearest"});
  } finally {
    busy=false;
    $("console").inert=$("signin").inert=false;
  }
}
function label(item) {
  return item.remark && item.remark!==item.name ? item.remark+"（"+item.name+"）" : item.name;
}
function changes() {
  const diff=[];
  if(policy) for(const key in plugins) for(const scope in scopes) {
    const old=policy.plugins[key][scope], next=draft[key][scope];
    for(const id of new Set([...old,...next])) {
      if(old.includes(id)===next.includes(id)) continue;
      const item=directory[scope].find(x=>x.id===id);
      diff.push({key,scope,add:next.includes(id),who:(item?label(item):"已失效")+" · "+id});
    }
  }
  return diff;
}
function counts() {
  const diff=changes();
  $("save").hidden=!diff.length && $("lists").hidden;
  $("save").disabled=!diff.length;
  $("save").querySelector("span").textContent=diff.length?"保存更改 ("+diff.length+")":"保存更改";
  $("undo").hidden=!diff.length;
  $("notice").textContent=active==="skland" ?
    "勾选后，好友私聊发「/9 skd 绑定 08:30」扫码开通，发「/9 skd 时间 08:30」改时间。取消勾选会暂停签到和报告，保留绑定。":
    active==="netease" ? "这里只授权查询。好友还需要分到自己的账号才能查记录。接收报告请到「账号分配」设置。":
    "启用指令后，已勾选好友可在私聊使用。管理员私聊无需勾选。";
  for(const key in plugins) {
    const tab=$(key);
    tab.setAttribute("aria-pressed",key===active);
    tab.querySelector("small").textContent=draft[key].friends.length+" 好友 · "+draft[key].groups.length+" 群聊";
    tab.querySelector("i").textContent=diff.some(x=>x.key===key)?"未保存":"";
  }
  for(const scope in scopes) {
    if(!$(scope+"Count")) continue;
    const n=draft[active][scope].length;
    $(scope+"Count").textContent="已选 "+n;
    $(scope+"Clear").disabled=n===0;
  }
}
function panel(scope) {
  const friends=scope==="friends", rules=draft[active];
  const box=node("section","panel "+scope), head=node("div","listhead"), title=node("h2");
  const count=node("span","counts"), clear=node("button","clear","清空勾选");
  count.id=scope+"Count";
  clear.id=scope+"Clear";
  title.append(icon(friends?"person":"people"),scopes[scope],count);
  head.append(title,clear);
  const search=node("label","search"), field=node("input"), entries=node("div","entries");
  field.type="search";
  field.placeholder=friends?"搜索昵称、备注或 QQ 号":"搜索群名或群号";
  field.setAttribute("aria-label",field.placeholder);
  search.append(icon("search"),field);
  box.append(head,search,entries);
  function list() {
    entries.replaceChildren();
    const items=directory[scope].slice();
    for(const id of rules[scope]) if(!items.some(x=>x.id===id)) items.unshift({id,name:"已失效，请取消勾选"});
    const owner=item=>friends && item.id===directory.owner;
    items.sort((a,b)=>Number(owner(b))-Number(owner(a)));
    items.forEach((item,index)=>{
      const name=label(item);
      if(!(name+" "+item.id).toLowerCase().includes(field.value.trim().toLowerCase())) return;
      const row=node("label","entry"), info=node("span","identity");
      info.title=name;
      info.append(node("strong","",name),node("small","",(friends?"QQ ":"群号 ")+item.id));
      row.append(node("span","avatar t"+index%5,Array.from(name)[0]),info);
      if(owner(item)) {
        const fixed=node("span","fixed","管理员");
        fixed.prepend(icon("lock"));
        row.append(fixed);
      } else {
        const input=node("input");
        input.type="checkbox";
        input.checked=rules[scope].includes(item.id);
        input.onchange=()=>{
          if(input.checked) rules[scope].push(item.id);
          else rules[scope]=rules[scope].filter(id=>id!==item.id);
          counts();
        };
        row.append(input);
      }
      entries.append(row);
    });
    if(!entries.childElementCount) entries.append(node("div","empty",field.value?"没有匹配的"+scopes[scope]:"暂无"+scopes[scope]));
  }
  field.oninput=list;
  clear.onclick=()=>{rules[scope]=[]; list(); counts();};
  list();
  return box;
}
function render() {
  const detail=ControlDesk.render();
  const notebook=detail && active==="diary";
  if(notebook) DiaryDesk.open(); else DiaryDesk.close();
  const voices=detail && active==="voiceTab", profiles=detail && active==="portraits";
  const metering=detail && active==="usage", gallery=detail && active==="stickersTab";
  const readOnly=!detail || !plugins[active];
  $("voicePanel").hidden=!voices;
  if(!voices) clearVoices();
  $("portrait").hidden=!profiles;
  if(!profiles) clearProfiles();
  $("stickers").hidden=!gallery;
  $("refresh").lastChild.textContent=notebook?"刷新日记":gallery?"刷新表情":"刷新名单";
  if(!gallery) stickerEpoch++;
  $("meter").hidden=!metering;
  $("lists").hidden=$("save").hidden=$("notice").parentElement.hidden=readOnly;
  if(!readOnly) $("example").textContent=active==="skland" ?
    "好友和管理员各用自己的森空岛账号。群里可发 /9 skd、/9 skd status 或 /9 skd help。绑定和改时间请私聊。":
    active==="netease" ? "好友可发送「/9 网易状态」或「/9 网易记录」，结果只私发本人。群里触发还需勾选该群。整批签到仅限管理员。":
    "群内可直接发送 "+plugins[active][2]+"，也可先 @琪露诺 再发指令。";
  $("example").parentElement.parentElement.hidden=readOnly;
  stopMeter();
  if(readOnly) {
    $("lists").replaceChildren();
    if(voices) loadVoices(true);
    else if(profiles) profilePanel();
    else if(gallery) loadStickers();
    else if(metering) startMeter();
  } else $("lists").replaceChildren(...Object.keys(scopes).map(panel));
  $("sync").textContent="通讯录更新于 "+new Date(directory.timestamp*1000).toLocaleTimeString("zh-CN",{hour12:false});
  counts();
}
function load(data) {
  clearProfiles();
  directory=data.directory;
  policy=data.policy;
  ControlDesk.init(data);
  draft=structuredClone(policy.plugins);
  $("login").hidden=true;
  $("console").hidden=false;
  clearTimeout(expiry);
  if(!data.remember) expiry=setTimeout(reset,Math.max(1,data.remaining || 3600)*1000);
  render();
  if(location.hash==="#maintenance") openArea(true);
}
function ask(title,details,action,fn) {
  $("dialogTitle").textContent=title;
  $("dialogText").textContent=details;
  $("proceed").disabled=false;
  $("proceed").textContent=action;
  $("proceed").onclick=()=>{$("confirm").close(); run(fn);};
  $("confirm").showModal();
}
function discard(fn) {
  if(changes().length || ControlDesk.dirty() || DiaryDesk.dirty()) ask("放弃未保存的更改？","未保存的设置和名单将恢复到上次保存的状态。","放弃更改",fn);
  else run(fn);
}
$("cancel").onclick=()=>$("confirm").close();
$("signin").onsubmit=event=>{
  event.preventDefault();
  run(async()=>{
    await request("login",{user:$("user").value,password:$("password").value,remember:$("remember").checked});
    $("password").value="";
    load(await request("data"));
  });
};
$("refresh").onclick=()=>active==="diary" && !$("diaryPanel").hidden?DiaryDesk.refresh():active==="stickersTab" && !$("stickers").hidden?loadStickers():discard(async()=>{load(await request("data",{refresh:true})); notify("通讯录已刷新");});
$("logout").onclick=()=>discard(async()=>{await request("logout"); reset();});
$("undo").onclick=()=>discard(()=>{draft=structuredClone(policy.plugins); render();});
$("save").onclick=()=>{
  const diff=changes();
  if(ControlDesk.dirty()) return notify("请先保存或撤销当前功能设置。");
  if(!diff.length) return;
  const rows=diff.map(x=>(x.add?"新增":"移除")+" · "+plugins[x.key][0]+" · "+scopes[x.scope]+" · "+x.who);
  if(diff.some(x=>x.key==="skland" && x.add))
    rows.unshift("森空岛只授权成员操作自己的账号。扫码授权、设置时间和解绑仅限本人好友私聊。\n");
  if(diff.some(x=>x.key==="skland" && !x.add && x.scope==="friends"))
    rows.unshift("移出名单后暂停这位好友的森空岛签到和报告，保留绑定。重新勾选后恢复，不补签。\n");
  if(diff.some(x=>x.key==="netease"))
    rows.unshift("网易云白名单只控制查询。好友只能查询分配给自己的账号，接收私聊报告由账号分配单独控制。\n");
  const grants=[...new Set(diff.filter(x=>x.add && x.key==="power").map(x=>plugins[x.key][3]))];
  if(grants.length) rows.unshift("使用你的绑定。获授权的好友可以使用或查看"+grants.join("、")+"。结果只私发给触发人。\n");
  ask("确认 "+diff.length+" 项更改",rows.join("\n"),"确认保存",async()=>{
    load(await request("save",{revision:policy.revision,bot:policy.bot,owner:policy.owner,plugins:draft}));
    notify("设置已保存");
  });
};
window.addEventListener("beforeunload",event=>{
  if(changes().length || ControlDesk.dirty() || DiaryDesk.dirty()) {event.preventDefault();event.returnValue="";}
});
window.addEventListener("pageshow",event=>{if(event.persisted) location.reload();});
run(async()=>load(await request("data")));
