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
function reset() {
  clearProfiles();
  active="skland";
  clearTimeout(expiry);
  $("confirm").close();
  for(const id of ["dialogText","lists","plugins","sync","notice","error","loginError"]) $(id).replaceChildren();
  directory=policy=draft=null;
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
  const profiles=active==="portraits";
  const tab=node("button"), glyph=node("span","icon portraits"), info=node("span");
  glyph.append(icon("person"));
  info.append(node("strong","","人物画像"),node("small","","按群管理"));
  tab.id="portraits";
  tab.append(glyph,info);
  tab.setAttribute("aria-pressed",profiles);
  tab.onclick=()=>{active="portraits"; render(); $("portraits").focus({preventScroll:true});};
  $("plugins").append(tab);
  $("portrait").hidden=!profiles;
  $("lists").hidden=profiles;
  $("save").hidden=profiles;
  $("notice").parentElement.hidden=profiles;
  if(!profiles && active!=="memory") $("example").textContent="群内可直接发送 "+plugins[active][2]+"，也可先 @琪露诺 再发指令。";
  const memory=active==="memory";
  $("example").parentElement.parentElement.hidden=memory||profiles;
  $("memoryInfo").hidden=!memory;
  if(profiles) { $("lists").replaceChildren(); profilePanel(); } else if(memory) {
    const help=node("section","panel guide");
    help.append(node("h2","","在群里使用"),node("p","","管理员可直接 @琪露诺 开启群共享记忆 或 关闭群共享记忆。刷新名单即可查看最新状态。"),
      node("strong","","成员贡献约定"),node("p","","@琪露诺 我们群约定每周五晚上八点读书。"),
      node("strong","","查看与删除"),node("p","","@琪露诺 查看群记忆"),node("p","","@琪露诺 删除群记忆 1（仅管理员）"),
      node("strong","","个人记忆"),node("p","","每个群里的每位成员都有自己的记忆。群内回复所有人可见，请勿发送隐私信息。"));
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
}
function ask(title,details,action,fn) {
  $("dialogTitle").textContent=title;
  $("dialogText").textContent=details;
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
