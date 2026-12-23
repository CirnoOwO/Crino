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
function reset() {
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
  if(active!=="memory") $("example").textContent="群内可直接发送 "+plugins[active][2]+"，也可先 @琪露诺 再发指令。";
  const memory=active==="memory";
  $("example").parentElement.parentElement.hidden=memory;
  $("memoryInfo").hidden=!memory;
  if(memory) {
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
  directory=data.directory;
  policy=data.policy;
  policy.plugins.memory={groups:policy.memory_groups||[],friends:[]};
  draft=structuredClone(policy.plugins);
  $("login").hidden=true;
  $("console").hidden=false;
  clearTimeout(expiry);
  expiry=setTimeout(reset,Math.max(1,data.remaining || 3600)*1000);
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
    await request("login",{user:$("user").value,password:$("password").value});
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
