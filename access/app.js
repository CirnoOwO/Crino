"use strict";
const $ = id => document.getElementById(id);
const plugins = {
  skland: ["森空岛","leaf","/9 skd","森空岛账号签到与状态"],
  netease: ["网易云","music","/9 网易云签到","网易云账号签到与状态"],
  power: ["重庆大学电费","bolt","/9 电费","电费余额、用电详情与历史"],
  memory: ["群共享记忆","book"]
};
const scopes = {friends:"好友", groups:"群聊"};
let directory, policy, draft, active="skland", busy=false, toastTimer, expiry;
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
  return row.fields["称呼"] || (f && label(f)) || "未设置称呼";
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
  if(!policy || current!==directory) return;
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
  intro.append(node("h2","","群成员画像"),node("p","","只展示已建档成员。每人每群独立，私聊资料不在这里显示。"));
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
  search(right,"搜索称呼、QQ 号或画像关键词",query,v=>{query=v; drawMembers();});
  const entries=node("div","profileRows");
  right.append(entries);
  function drawMembers(){
    entries.replaceChildren();
    for(const r of rows){
      const name=memberName(r);
      if(![name,r.id,...Object.values(r.fields)].join(" ").toLowerCase().includes(query.trim().toLowerCase())) continue;
      const card=node("article","personCard"), btn=node("button","profileMember");
      btn.setAttribute("aria-expanded",String(r.id===selected));
      const title=node("span","who");
      title.append(node("b","",name),node("small","","QQ "+r.id));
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
      const dt=node("dt","",k),dd=node("dd","",r.fields[k]||"暂无");
      if(k in r.locked) dd.append(node("small","pin","已锁定"));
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
        text.type="text";text.value=r.fields[k]||"";text.placeholder="最多 24 字";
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
const tasks={chat:"自然聊天",profile:"画像总结",draw:"绘图",intent:"意图判断",maintenance:"维护修改",research:"资料检索",privacy:"隐私复核"};
const scopesLegend={all:"全部来源",system:"系统任务",private:"私聊",other:"已退出群聊"};
const dims={kinds:"功能",models:"模型与推理档位",groups:"群聊或来源",members:"成员"};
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
  series=null;
  $("meterBody").hidden=true;
  for(const id of ["rosterCount","rosterRows","personalCap","chartBars","chartTicks","numbers","limits","reportRows","reportHead","reportInfo","chartPoint","meterStatus","meterEmpty"]) $(id).replaceChildren();
}
function clearMeter(){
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
  if(active!=="usage") return;
  if(document.hidden) stopMeter();
  else loadMeter(true);
});
let editingQuota=null;
const quotaPercent=n=>n.toLocaleString("zh-CN",{maximumFractionDigits:4})+"%";
function clearQuota(){
  editingQuota=null;
  $("quotaDialog").close();
  $("quotaForm").reset();
  $("grantResult").hidden=true;
  $("grantResult").textContent="";
  $("quotaPreview").textContent=$("quotaError").textContent="";
  $("rosterSearch").value="";
}
function quotaPayload(q){
  return {bot:directory.bot,owner:directory.owner,revision:q.revision};
}
function readCaps(){
  const pool=Number($("poolCap").value),personal=Number($("personCap").value);
  const percent=$("weekCap").valueAsNumber, basis=Math.round(percent*100);
  if(![pool,personal].every(n=>Number.isSafeInteger(n)&&n>0) ||
      !Number.isInteger(basis) || basis<1 || basis>100*100 || Math.abs(basis-percent*100)>1e-7) return null;
  return {pool,personal,basis};
}
function previewCaps(){
  const q=editingQuota, caps=readCaps();
  if(!q) return;
  const preview=$("quotaPreview");
  if(!caps){
    preview.textContent="Token 请输入正整数，周额度支持 0.01% 至 100%，最多两位小数。";
    return;
  }
  const left=Math.max(0,caps.pool-q.spent), week=Math.max(0,caps.basis/100-q.weekUsed);
  preview.textContent="按当前用量估算，保存后全体五小时还剩 "+fmtNum(left)+" Token，本周还剩 "+quotaPercent(week)+"。";
  if(!left||!week) preview.textContent+="有共享额度已用尽，普通成员将暂停调用。";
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
  const all=Object.entries(q?.roster||{}).sort((a,b)=>a[1].remaining-b[1].remaining || b[1].cards-a[1].cards);
  for(const [id,v] of all){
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
    put("个人已用",fmtNum(v.used));
    put("剩余 / 上限",fmtNum(v.remaining)+" / "+fmtNum(q.personal),v.remaining?"hit":"depleted");
    put("持有重置卡",fmtNum(v.cards)+" 张");
    const grant=node("button","giveCard","发重置卡");
    const missing=!friend && (v.lastGroup?!recent:!groups.length);
    grant.disabled=missing;
    if(missing) grant.textContent=v.lastGroup?"最近群不可用":"未找到通知群";
    grant.onclick=()=>{
      const target=friend?"private":recent?.id;
      const dest=friend?"将私聊通知好友。":recent?"将仅在最近使用额度的群「"+recent.room+"」@ "+recent.name+"。":"旧记录缺少来源，请指定一个共同群。";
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
          output.className=result.notified?"":"warn";
          output.textContent="已向 "+name+" 发放 1 张重置卡。"+where+(result.notified?"通知已发送。":"通知未确认，请勿重复发卡。");
          output.hidden=false;
          notify(result.notified?"已发卡，通知已发送":"已发卡，通知未确认，请勿重复发卡");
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
    put("操作","").append(grant);
    rows.append(tr);
  }
  $("rosterCount").textContent=needle?rows.childElementCount+" / "+all.length:all.length+" 人";
  empty.hidden=!!rows.childElementCount;
  empty.textContent=!q?.roster?"暂时无法读取个人额度":all.length?"没有匹配的成员":"当前周期暂无用量或持卡记录";
}
$("rosterSearch").oninput=roster;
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
  $("personalCap").textContent=q ? "每人五小时上限（Token） "+fmtNum(q.personal) : "";
  roster();
  if(q){
    for(const [text,remaining,max,reset,unit] of [
      ["五小时",q.remaining,q.pool,q.until,""],
      ["本周",Math.max(0,q.weekLimit-q.weekUsed),q.weekLimit,q.weekUntil,"%"]
    ]){
      const row=node("div","limit"), line=node("div"), bar=node("progress");
      line.append(node("span","",text+"剩余"+(unit?"（估算）":"")),node("b","",unit?quotaPercent(remaining)+" / "+quotaPercent(max):fmtNum(remaining)+" / "+fmtNum(max)));
      bar.max=max;
      bar.value=remaining;
      bar.setAttribute("aria-label",text+"剩余");
      row.append(line,bar,node("small","",reset>now?shortDate(reset)+" 刷新":"等待新周期"));
      limits.append(row);
    }
    limits.append(node("small","","按普通成员调用前后的订阅用量差估算，取整、延迟和并发会影响周余额。"));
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
    if(members) cells.push(key===directory.owner?"不限":quota?.members[key]!=null?fmtNum(quota.members[key]):"—");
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
function showDesk(data){
  const next=data?.desk;
  if(review && review.revision!==next?.revision){
    clearReview();
    deskError("候选或任务状态已变化，请重新核对。");
  }
  if(next?.mode==="idle" && desk?.mode!=="idle") $("room").value="private";
  desk=next;
  const mode=desk?.mode, frozen=sending || !desk?.online || !data?.connected;
  const pending=mode==="pending", draftMode=mode==="draft";
  const canType=["idle","working","draft"].includes(mode) || (pending && desk.revisable);
  if(modeNames[mode]) $("stageName").textContent=modeNames[mode];
  if(mode==="draft") $("stageStats").textContent="等待"+(desk.ready?"确认或补充":"补充需求");
  if(!desk?.online) linkState("维护通道未连接");
  $("room").options[1].disabled=!desk?.allowGroup;
  if(desk && mode!=="idle" && mode!=="busy") $("room").value=desk.room;
  $("room").disabled=frozen || mode!=="idle";
  $("planCard").hidden=!(draftMode||pending);
  $("planTitle").textContent=draftMode?(desk.ready?"当前方案":"需要补充") : pending?"候选 "+desk.candidate:"";
  $("planText").textContent=draftMode?desk.plan:pending?"测试或核验已通过，请先核对差异。":"";
  if(desk?.expires) $("planTitle").textContent+=" · "+shortDate(desk.expires)+" 到期";
  $("prompt").disabled=frozen||!canType;
  $("prompt").hidden=$("submitText").hidden=$("promptLabel").hidden=!canType;
  $("prompt").placeholder=mode==="working"?"补充要求，当前步骤结束后将重新生成并测试…":
    pending?"补充要求将重新讨论方案，原候选会在新方案生成后作废…":
    draftMode?"继续讨论，也可以补充约束或修改方案…":"描述要修改的功能，也可以先讨论方案…";
  $("submitText").disabled=frozen||!canType;
  $("submitText").textContent=pending?"提交修改":mode==="working"?"补充要求":"发送";
  $("submitText").classList.toggle("primary",!pending && !desk?.ready);
  $("approve").hidden=!(pending||mode==="paused"||(draftMode && desk.ready));
  $("approve").disabled=$("stopJob").disabled=frozen;
  $("approve").textContent=pending?"核对差异并部署":mode==="paused"?"继续维护":"同意并开工";
  $("stopJob").hidden=!["draft","working","paused","pending"].includes(mode);
  $("deskHint").textContent=mode==="busy"?"正在处理，请稍候":mode==="locked"?"暂时无法操作":
    $("room").value==="group"?"方案、进度和确认码对群成员可见":"同步到 QQ 私聊";
}
function clearDesk(){
  clearReview();
  sending=false;
  writing=null;
  $("room").value="private";
  $("prompt").value="";
  deskError();
  showDesk(null);
}
$("room").onchange=()=>{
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
$("composer").onsubmit=e=>{
  e.preventDefault();
  const text=$("prompt").value.trim();
  if(!desk || !text || $("prompt").disabled) return;
  if(writing && writing!==desk.revision){
    writing=desk.revision;
    return deskError("任务在输入时发生变化，请核对会话和内容后再次发送。");
  }
  if(desk.mode==="pending" && !confirm("新方案生成后，当前候选将作废，需要重新测试。继续吗？")) return;
  act(desk.mode==="pending"?"revise":"say",{text});
};
$("approve").onclick=()=>{
  if($("prompt").value.trim()) return deskError("还有未发送的补充，请先发送或清空。");
  act(desk.mode==="pending"?"review":desk.mode==="paused"?"resume":"start");
};
$("stopJob").onclick=()=>{
  if(confirm("确认取消当前维护？未上线的修改将不会部署。")) act("cancel");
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
function openArea(maint){
  if(policy && (maint || location.hash==="#maintenance"))
    history.replaceState(null,"",maint?"#maintenance":location.pathname);
  $("maintenance").hidden=!maint;
  $("pluginArea").hidden=$("sync").hidden=maint;
  $("maintTab").setAttribute("aria-pressed",maint);
  $("pluginsTab").setAttribute("aria-pressed",!maint);
  if(maint){
    stopMeter();
    pollStream();
  }else{
    stopStream();
    clearReview();
    if(policy && active==="usage") loadMeter(true);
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
  clearMeter();
  clearQuota();
  clearProfiles();
  active="skland";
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
  $("save").disabled=!diff.length;
  $("save").querySelector("span").textContent=diff.length?"保存更改 ("+diff.length+")":"保存更改";
  $("undo").hidden=!diff.length;
  $("notice").textContent=active==="memory"?"关闭后暂停读写，原有群约定保留。重新开启后可继续使用。":"勾选好友即允许其私聊使用该插件。管理员私聊始终可用，不计入勾选数。";
  for(const key in plugins) {
    const tab=$(key);
    tab.setAttribute("aria-pressed",key===active);
    tab.querySelector("small").textContent=key==="memory"?"已开启 "+draft[key].groups.length+" 个群":draft[key].friends.length+" 好友 · "+draft[key].groups.length+" 群聊";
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
  $("plugins").replaceChildren();
  for(const [key,[name,symbol]] of Object.entries(plugins)) {
    const tab=node("button"), glyph=node("span","icon "+key), info=node("span");
    tab.id=key;
    glyph.append(icon(symbol));
    info.append(node("strong","",name),node("small"));
    tab.append(glyph,info,node("i"));
    tab.onclick=()=>{active=key; render(); $(key).focus({preventScroll:true});};
    $("plugins").append(tab);
  }
  const profiles=active==="portraits", metering=active==="usage", readOnly=profiles||metering;
  for(const [key,name,symbol,sub] of [["portraits","人物画像","person","按群管理"],["usage","模型用量","chart","缓存与额度"]]){
    const tab=node("button"), glyph=node("span","icon "+key), info=node("span");
    glyph.append(icon(symbol));
    info.append(node("strong","",name),node("small","",sub));
    tab.id=key;
    tab.append(glyph,info);
    tab.setAttribute("aria-pressed",key===active);
    tab.onclick=()=>{active=key; render(); $(key).focus({preventScroll:true});};
    $("plugins").append(tab);
  }
  $("portrait").hidden=!profiles;
  $("meter").hidden=!metering;
  $("lists").hidden=$("save").hidden=$("notice").parentElement.hidden=readOnly;
  document.querySelector(".heading h1").textContent=metering?"模型用量":"插件与记忆";
  document.querySelector(".heading p").textContent=metering?"查看 Token 消耗、输入缓存命中率和普通成员剩余额度":"管理插件白名单、群共享记忆与人物画像";
  if(!readOnly && active!=="memory") $("example").textContent="群内可直接发送 "+plugins[active][2]+"，也可先 @琪露诺 再发指令。";
  const memory=active==="memory";
  $("example").parentElement.parentElement.hidden=memory||readOnly;
  $("memoryInfo").hidden=!memory;
  stopMeter();
  if(readOnly) {
    $("lists").replaceChildren();
    if(profiles) profilePanel();
    else startMeter();
  } else if(memory) {
    const help=node("section","panel guide");
    help.append(node("h2","","在群里使用"),node("p","","管理员可直接 @琪露诺 开启群共享记忆 或 关闭群共享记忆。刷新名单即可查看最新状态。"),
      node("strong","","成员贡献约定"),node("p","","@琪露诺 我们群约定每周五晚上八点读书。"),
      node("strong","","查看与删除"),node("p","","@琪露诺 查看群记忆"),node("p","","@琪露诺 删除群记忆 1（仅管理员）"),
      node("strong","","人物画像"),node("p","","发送「查看画像」查看自己在本群的资料。群内回复所有人可见，请勿发送隐私信息。"));
    $("lists").replaceChildren(panel("groups"),help);
  } else $("lists").replaceChildren(...Object.keys(scopes).map(panel));
  $("sync").textContent="通讯录更新于 "+new Date(directory.timestamp*1000).toLocaleTimeString("zh-CN",{hour12:false});
  counts();
}
function load(data) {
  clearProfiles();
  directory=data.directory;
  policy=data.policy;
  policy.plugins.memory={groups:policy.memory_groups||[],friends:[]};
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
  if(changes().length) ask("放弃未保存的更改？","所有插件将恢复为上次保存的名单。","放弃更改",fn);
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
$("refresh").onclick=()=>discard(async()=>{load(await request("data",{refresh:true})); notify("通讯录已刷新");});
$("logout").onclick=()=>discard(async()=>{await request("logout"); reset();});
$("undo").onclick=()=>discard(()=>{draft=structuredClone(policy.plugins); render();});
$("save").onclick=()=>{
  const diff=changes();
  if(!diff.length) return;
  const rows=diff.map(x=>(x.add?"新增":"移除")+" · "+plugins[x.key][0]+" · "+scopes[x.scope]+" · "+x.who);
  const grants=[...new Set(diff.filter(x=>x.add && x.key!=="memory").map(x=>plugins[x.key][3]))];
  if(diff.some(x=>x.key==="memory")) rows.unshift("开启后本群所有成员都能贡献和查看群约定。关闭只暂停共享，不删除数据。\n");
  if(grants.length) rows.unshift("使用你的绑定。获授权的好友可以使用或查看"+grants.join("、")+"。结果只私发给触发人。\n");
  ask("确认 "+diff.length+" 项更改",rows.join("\n"),"确认保存",async()=>{
    const {memory,...grants}=draft;
    load(await request("save",{revision:policy.revision,bot:policy.bot,owner:policy.owner,plugins:grants,memory_groups:memory.groups}));
    notify("设置已保存");
  });
};
window.addEventListener("beforeunload",event=>{
  if(changes().length) {event.preventDefault();event.returnValue="";}
});
window.addEventListener("pageshow",event=>{if(event.persisted) location.reload();});
run(async()=>load(await request("data")));
