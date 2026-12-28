"use strict";

// UI text lives here. Ranges, defaults and scope restrictions come from the API.
const ControlDesk = (() => {
  const sections = [
    ["聊天互动", ["chat", "voiceTab", "history", "portraits", "diary", "search", "repeat"]],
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
    search: ["联网检索", "globe", "配置聊天时对公开网页的访问。"],
    repeat: ["群聊复读", "again", "设置跟读条件和冷却时间，同一轮只跟读一次。"],
    drawing: ["绘图与改图", "artwork", "管理新订单和排队规则。每人同时最多一单。"],
    stickersTab: ["表情包", "smile", "管理表情图库和标签，设置 QQ 手动收录与自动发送。", "表情图库"],
    vision: ["识图与转发", "photo", "管理图片、动图和合并转发的读取。"],
    media: ["音频与视频", "film", "选择可读取的媒体来源，限制每轮处理量。"],
    skland: ["森空岛", "leaf", "配置签到指令、定时签到与私聊报告。", "白名单"],
    netease: ["网易云", "music", "配置签到指令、每日签到与私聊报告。", "白名单"],
    power: ["重庆大学电费", "bolt", "配置电费查询、定时采集与低余额提醒。", "白名单"],
    usage: ["模型用量", "chart", "查看用量和缓存命中率，管理聊天额度、绘图额度与重置卡。", "用量与额度"],
    admin: ["管理入口", "shield", "管理 QQ 入口和工房自动手记。网页维护、管理员身份校验和部署确认始终保留。"]
  };
  const tasks = {
    skland: [["每日签到", "按原时间执行，关闭后仍可按权限手动签到。"], ["签到报告", "自动签到后私发结果给管理员。"]],
    netease: [["每日签到", "仅切换已绑定的 NCMM 每日签到计划，时间和参数保持不变。"], ["签到报告", "沿用现有订阅，重新开启时跳过停用期间的旧报告。"]],
    power: [["自动采集", "按原时段刷新。关闭后可手动刷新，已有数据保留。"], ["低余额提醒", "按原订阅和阈值发送。关闭自动采集后，仅根据已有或手动刷新的数据判断。"]]
  };
  const reasons = {
    readonly:"当前计划由环境配置管理，只能查看。",
    changed:"绑定或任务参数发生变化，已停止写入。",
    ambiguous:"未找到唯一的每日签到计划，已停止写入。",
    busy:"签到任务正在运行或排队，请稍后刷新。",
    unavailable:"暂时读不到计划，请稍后刷新。"
  };
  const scopeNames = {global:"全局默认",groups:"按群聊",friends:"按好友"};
  let settings, catalog, scope="global", target="", search="", overrides={}, previous={};
  let detail=false, ticket=0;

  function button(text, action, cls="") {
    const btn=node("button",cls,text);
    btn.type="button";
    btn.onclick=action;
    return btn;
  }
  function clear(){
    ++ticket;
    detail=false;
    scope="global";
    target=search="";
    previous={}; overrides={};
    settings=catalog=null;
    $("featurePanel").replaceChildren();
    $("periodicPanel").replaceChildren();
    $("featureTabs").replaceChildren();
    $("findFeature").value="";
    toggleMenu(false);
  }
  function dirty(){
    return Object.keys({...previous,...overrides}).some(k=>overrides[k]!==previous[k]);
  }
  function guard(next){
    if(DiaryDesk.dirty()) ask("放弃正在改的日记？","这次编辑还没有存进本子里。","放弃并切换",next);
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
      detail=advanced || (!byField && !!pages[active][3] && !tasks[active]);
      scope="global"; target=search="";
      $("findFeature").value="";
      toggleMenu(false);
      render();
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
        btn.dataset.keywords=[title,name,desc,sub,...Object.values(catalog?.[key] || {}).map(v=>v.title),...((tasks[key]||[]).flat())].join(" ").toLowerCase();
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
      if(e.key==="Enter") rail.querySelector("button:not([hidden])")?.click();
      if(e.key==="Escape") toggleMenu(false);
    };
    $("showCatalog").onclick=()=>toggleMenu(!$("catalog").classList.contains("open"));
  }
  function tabs(){
    const list=$("featureTabs");
    const caption=pages[active][3];
    list.replaceChildren();
    list.hidden=!caption;
    if(!caption) return;
    for(const which of (tasks[active]?[false,true]:[true,false])){
      const tab=button(which?caption:"功能设置",()=>{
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
  function panel(){
    const host=$("featurePanel");
    const schedules=$("periodicPanel");
    const seq=++ticket;
    host.hidden=detail;
    host.replaceChildren();
    schedules.hidden=true;
    schedules.replaceChildren();
    previous={}; overrides={};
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
    const apply=button("保存设置",()=>{
      if(active==="admin" && overrides.maintenance===false && old.maintenance!==false)
        ask("关闭 QQ 维护入口？","关闭后，可在网页维护工作台继续操作。正在运行的任务不受影响。","确认关闭",()=>persist(overrides));
      else run(()=>persist(overrides));
    },"primary");
    const status=node("span","featureStatus");
    const undo=button("撤销修改",panel,"clear");
    const actions=node("div","controlsActions");
    actions.append(status,undo,apply);
    const redraw=()=>{
      const invalid=block.querySelector("input[type=number]:invalid");
      status.textContent=expired?"对象已经失效，仅可恢复继承":invalid?(invalid.max?"请填写 "+invalid.min+" 至 "+invalid.max+" 之间的整数":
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
      const inheritedValue=inherited[key]??item.default;
      const title=node("div","settingName");
      title.append(node("strong","",item.title));
      if(global && item.scope!=="both") title.append(node("span","settingScope",item.scope==="groups"?"仅群聊":item.scope==="friends"?"仅好友":"仅全局"));
      const info=node("div","settingInfo");
      info.append(title);
      if(item.hint) info.append(node("p","",item.hint));
      const right=node("div","settingValue");
      const setting=node("div","settingRow");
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
          control.type="number";
          control.inputMode="numeric";
          control.step=1;
          control.required=true;
          control.min=item.min;
          if(item.max!=null) control.max=item.max;
          control.value=value;
          control.setAttribute("aria-label",item.title);
          control.oninput=()=>{
            const val=control.valueAsNumber;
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
            const current=isBool?(inheritedValue?"开":"关"):inheritedValue+item.unit;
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
            meta.textContent=item.max==null?"默认 "+item.default:item.min+" – "+item.max;
            meta.id="meta-"+key;
            control.setAttribute("aria-describedby",meta.id);
          }
        }
        origin();
        right.append(meta,slot);
      };
      drawValue();
      setting.append(info,right);
      block.append(setting);
    }
    block.append(actions);
    redraw();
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
    else if(tasks[active]) host.append(node("p","featureFootnote","自动任务与报告按绑定账号运行，请在全局默认中设置。"));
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
    render(){menu();tabs();panel();return detail;}
  };
})();
