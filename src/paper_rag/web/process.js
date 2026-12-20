/* Time is entered by the researcher. No recording, file or upload date is inferred. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,post,stamp}=window.Qualitative.ui;
  const {newDialog,options,option,checks,checked,pickItems,quote,recordLink,linkClicks,writable}=window.ResearchComparison.ui;
  const roles=["待核","支持","反例","限定"];
  const decisions=["未判断","暂予保留","证据不足","暂不采纳"];
  const field=(k,title,value="",placeholder="",limit=500)=>`<label>${title}
    <input name="${k}" maxlength="${limit}" placeholder="${esc(placeholder)}" value="${esc(value)}"></label>`;
  const area=(k,title,value="",placeholder="",limit=4000)=>`<label>${title}
    <textarea name="${k}" rows="2" maxlength="${limit}" placeholder="${esc(placeholder)}">${esc(value)}</textarea></label>`;
  const dateFields=r=>`<div class="qp-dates">${field("when","时间原话",r.when,"如，去年雨季",400)}
    ${field("start","开始时间",r.start,"年、年月或年月日",10)}
    ${field("end","结束时间",r.end,"区间才需填写",10)}</div>`;
  const read=(root,keys)=>Object.fromEntries(keys.map(k=>[k,ctrl(root,k).value.trim()]));
  const timeText=r=>[r.start+(r.end?" 至 "+r.end:""),r.when].filter(Boolean).join(" · ")||"时间未定";
  const warning=r=>[
    r.missing?.length?r.missing.length+" 条原句已删除":"",
    r.changed?.length?"页码依据发生变化":"",
    r.stale_events?.length?"关联事件已修改或归档":"",
    r.inactive_cases?.length?"关联案例已归档":""
  ].filter(Boolean).join("，");
  const related=(rows,name,selected=[],except="")=>rows
    .filter(r=>r.id!==except&&(!r.archived||selected.includes(r.id)))
    .map(r=>`<label class="qa-check"><input type="checkbox" name="${name}" value="${r.id}"
       ${selected.includes(r.id)?"checked":""}>${esc(r.title)}${r.archived?"（请取消已归档项）":""}</label>`).join("");

  function sourceEditor(parent,cat,rows,isEvent){
    const root=document.createElement("section");
    root.className="qp-source-editor";
    parent.append(root);
    const stored=new Map();
    function insert(r){
      const x=cat.byItem.get(r.id);
      if(!x)return;
      const row=document.createElement("div");
      row.className="qp-claim";
      row.innerHTML=`<div class="ev-between"><b>${esc(x.title)} · ${esc(x.location)}</b>${btn("detach","移除关联")}</div>
        <p>${esc(x.quote)}</p>${isEvent?
        dateFields(r)+field("remark","这份材料的说法",r.remark,"保留不确定处和不同意见",2000):
        `<div class="qp-role"><label>对本解释的作用<select name="role">${options(roles,r.role)}</select></label>
        ${field("reason","判断理由",r.reason,"这句话能说明什么？",2000)}</div>`}`;
      one(row,"detach").onclick=()=>{row.remove();stored.delete(r.id);};
      stored.set(r.id,row);root.append(row);
    }
    rows.forEach(insert);
    const tools=document.createElement("div");
    tools.className="qa-row";
    tools.innerHTML=btn("sources",isEvent?"＋ 关联原句与时间说法":"＋ 选择解释依据","secondary");
    parent.append(tools);
    one(tools,"sources").onclick=()=>{
      const d=newDialog("选择研究摘录",'<div class="qc-source"></div>',btn("attach","应用选择","primary"),true);
      const pick=pickItems(d.querySelector(".qc-source"),cat,[...stored.keys()],false);
      one(d,"attach").disabled=!cat.items.length;
      one(d,"attach").onclick=()=>{
        const ids=new Set(pick());
        for(const [k,row] of stored)if(!ids.has(k)){row.remove();stored.delete(k);}
        for(const id of ids)if(!stored.has(id))insert({id});
        d.close();
      };
    };
    return ()=>[...stored.entries()].map(([id,row])=>({id,...read(row,isEvent?["when","start","end","remark"]:["role","reason"])}));
  }

  function edit(env,old,prior){
    const {scope,cat,mode,index}=env;
    const isEvent=mode==="event";
    const r=prior||old||{};
    const eventList=index.records.filter(x=>x.kind==="event");
    const before=related(eventList,"after",r.after,r.id);
    const cases=cat.cases.filter(c=>!c.archived||r.cases?.includes(c.id));
    const d=newDialog((old?"编辑":"新建")+(isEvent?"事件":"竞争性解释"),`
      ${warning(r)?`<div class="ev-warn">${esc(warning(r))}。缺失原句不能恢复，保存前请重新核对关联。</div>`:""}
      ${field("title",isEvent?"事件名称":"要解释的现象或问题",r.title,isEvent?"例如，村级代办点开始运行":"例如，村民为什么少去了镇里？",180)}
      ${cases.length?`<details ${cases.length<=5?"open":""}><summary>涉及案例</summary><div class="qa-row">${checks(cases,"cases",r.cases,c=>c.name+(c.archived?"（请取消已归档项）":""))}</div></details>`:""}
      ${isEvent?`<div class="qc-pair">${field("actors","参与者",r.actors,"可用代号")}${field("place","地点",r.place)}</div>
        <small class="ev-note">可填 2019、2019-05 或 2019-05-12。无法确定就留空，不使用访谈日期或录音时间。</small>
        ${dateFields(r)}
        <label class="qa-check"><input type="checkbox" name="disputed" ${r.disputed?"checked":""}>时间说法存在分歧</label>
        ${before?`<details><summary>已知发生在此之前的事件</summary><div class="qa-row">${before}</div></details>`:""}
        <div class="qp-claims"></div>`:
        `<div class="qp-alternatives"></div><div>${btn("add-alt","＋ 添加一种解释","secondary")}</div>`}
      ${area("judgment","研究者判断（可选）",r.judgment,isEvent?"为何采用这一时间？哪些地方仍需核对？":"哪些解释仍能成立？还需要找什么材料？",8000)}
      ${warning(old||{})?'<label class="qa-check"><input type="checkbox" name="reviewed">已核对当前原句及关联事件</label>':""}
      <small class="ev-note">内容只保存在当前项目。导出前会再次核对依据。</small>`,
      btn("save-process","保存","primary"),true);
    const claims=isEvent?sourceEditor(d.querySelector(".qp-claims"),cat,r.claims||[],true):null;
    const alts=new Map();
    function addAlt(a={}){
      const row=document.createElement("section");
      row.className="qp-alt";
      const links=related(eventList,"events",a.events);
      row.innerHTML=`<div class="ev-between"><b>候选解释</b>${btn("drop-alt","移除")}</div>
        <div class="qc-pair">${field("alt-title","解释名称",a.title,"例如，办事成本转移",180)}
          <label>当前判断<select name="decision">${options(decisions,a.decision)}</select></label></div>
        ${area("mechanism","作用过程",a.mechanism,"通过哪些环节产生结果？",5000)}
        <div class="qc-pair">${area("prediction","预期能观察到什么",a.prediction)}
          ${area("gap","仍需核查的材料",a.gap)}</div>
        ${links?`<details ${a.events?.length?"open":""}><summary>关联事件</summary><div class="qa-row">${links}</div></details>`:""}`;
      d.querySelector(".qp-alternatives").append(row);
      alts.set(row,sourceEditor(row,cat,a.evidence||[],false));
      one(row,"drop-alt").onclick=async()=>{
        if(await confirmAction("移除这项解释？","本次编辑中不再保留这项解释，原句不受影响。","移除")){
          alts.delete(row);row.remove();
        }
      };
      return row;
    }
    if(!isEvent){
      (r.alternatives||[{},{}]).forEach(addAlt);
      one(d,"add-alt").onclick=()=>ctrl(addAlt(),"alt-title").focus();
    }
    ctrl(d,"title").focus();
    action(d,"save-process",async()=>{
      const data={kind:mode,id:old?.id,rev:old?.rev,cases:checked(d,"cases"),
        reviewed:!!ctrl(d,"reviewed")?.checked,...read(d,["title","judgment"])};
      if(!data.title)throw new StudioProblem(isEvent?"请写下事件名称。":"请写下需要解释的问题。");
      if(isEvent){
        Object.assign(data,read(d,["actors","place","when","start","end"]),{
          after:checked(d,"after"),disputed:ctrl(d,"disputed").checked,claims:claims()});
        if(!data.claims.length)throw new StudioProblem("请点「关联原句与时间说法」选择至少一条摘录。");
      }else{
        data.alternatives=[...alts.entries()].map(([row,get])=>({
          ...read(row,["mechanism","prediction","gap","decision"]),title:ctrl(row,"alt-title").value.trim(),
          events:checked(row,"events"),evidence:get()}));
        if(data.alternatives.some(a=>!a.title))throw new StudioProblem("请为每种解释填写名称。");
      }
      const saved=await writable(scope,cat,"process-save",data);
      d.close();
      env.processFilters[mode]={};env.go(mode,saved.id);
    });
  }

  function linkedQuote(cat,id,label){
    const x=cat.byItem.get(id);
    return x?quote(x,label):'<div class="ev-warn">原句已删除，仅保留当时的判断。</div>';
  }
  function eventButton(index,k){
    const event=index.records.find(r=>r.id===k);
    return event?`<button class="ev-go" data-event="${k}">${esc(event.title)}${event.archived?"（已归档）":""}</button>`:"";
  }
  function eventBody(r,cat,index){
    const overlap=r.time.first?index.records.filter(x=>x.kind==="event"&&x.id!==r.id&&!x.archived&&
      x.time.first&&x.time.first<=r.time.last&&x.time.last>=r.time.first&&!x.time.conflict&&!r.time.conflict):[];
    return `<div class="qp-when">${esc(r.time.label)}${r.time.conflict?'　<span class="ev-warn">时间有分歧</span>':""}</div>
      ${r.when?`<p>时间原话　${esc(r.when)}</p>`:""}
      ${r.actors||r.place?`<p>${esc([r.actors,r.place].filter(Boolean).join(" · "))}</p>`:""}
      ${r.after.length?`<div class="qa-row">前置事件　${r.after.map(k=>eventButton(index,k)).join("")}</div>`:""}
      ${overlap.length?`<details><summary>时间范围重叠 · ${overlap.length} 项</summary>
          <div class="qa-row">${overlap.map(x=>eventButton(index,x.id)).join("")}</div></details>`:""}
      <h3>各方说法 · ${r.claims.length}</h3>
      ${r.claims.map(c=>`<section class="qp-account"><b>${esc(timeText(c))}</b>
        ${c.remark?`<p>${esc(c.remark)}</p>`:""}${linkedQuote(cat,c.id,"")}</section>`).join("")}`;
  }
  function contestBody(r,cat,index){
    return `<div class="qp-contrast">${r.alternatives.map(a=>`<article><h3>${esc(a.title)}</h3>
        <span class="qa-tag">${esc(a.decision)}</span>
        ${a.mechanism?`<p>${esc(a.mechanism)}</p>`:""}
        ${a.prediction?`<h4>预期迹象</h4><p>${esc(a.prediction)}</p>`:""}
        ${a.events.length?`<div class="qa-row">${a.events.map(k=>eventButton(index,k)).join("")}</div>`:""}
        ${roles.slice(1).concat(roles[0]).map(role=>{
          const rows=a.evidence.filter(x=>x.role===role);
          return rows.length?`<h4>${role} · ${rows.length}</h4>${rows.map(x=>linkedQuote(cat,x.id,x.reason)).join("")}`:"";
        }).join("")}
        ${!a.evidence.length&&!a.events.length?'<p class="ev-note">尚未关联证据</p>':""}
        ${a.gap?`<h4>待补证据</h4><p>${esc(a.gap)}</p>`:""}</article>`).join("")}</div>`;
  }

  async function history(env,r){
    const result=await post(env.scope,"process-history",{id:r.id});
    if(!env.root.isConnected)return;
    const d=newDialog("版本记录",result.versions.map((v,i)=>`<details ${i?"":"open"}>
      <summary>第 ${v.rev} 版 · ${esc(stamp(v.stamp))} · ${esc(v.title)}${v.archived?"（已归档）":""}</summary>
      ${v.kind==="event"?`<p>${esc([timeText(v),v.place,v.actors].filter(Boolean).join(" · "))}</p>
        ${v.claims.map(c=>`<p>${esc(timeText(c))} · ${esc(c.remark||"未另加说明")}</p>`).join("")}`:
        v.alternatives.map(a=>`<p>${esc([a.title,a.decision,a.mechanism,a.prediction,a.gap].filter(Boolean).join(" · "))}</p>`).join("")}
      <p>${esc(v.judgment)}</p>
      ${i&&!r.archived?btn("prior-"+i,"沿用这版重新编辑"):""}</details>`).join(""),"");
    result.versions.forEach((v,i)=>{
      const b=one(d,"prior-"+i);
      if(b)b.onclick=()=>{d.close();edit(env,r,v);};
    });
  }

  function mount(env,add){
    const {mode,cat,host,index,scope}=env;
    const isEvent=mode==="event",label=isEvent?"事件":"解释";
    env.processFilters??={event:{},contest:{}};
    const f=env.processFilters[mode],records=index.records.filter(r=>r.kind===mode);
    if(isEvent)records.sort((a,b)=>(a.time.first||Infinity)-(b.time.first||Infinity)||a.title.localeCompare(b.title));
    add.onclick=()=>edit(env);
    host.innerHTML=`<div class="qc-columns qp-layout">
      <section class="qc-index">
        <input class="qa-search" type="search" aria-label="搜索${label}" placeholder="搜索${isEvent?"事件、地点或参与者":"问题、解释或理由"}" name="q" value="${esc(f.q||"")}">
        <select class="qa-search" aria-label="按案例筛选" name="case"><option value="">全部案例</option>
        ${cat.cases.map(c=>option(c.id,c.name,f.case)).join("")}</select>
        <div class="qa-row">${isEvent?`<select class="qa-search" name="range" aria-label="时间状态">
          ${option("","全部时间")}${option("conflict","有分歧",f.range)}${option("unknown","时间未定",f.range)}</select>`:""}
          ${records.some(x=>x.archived)?`<label class="qa-check"><input type="checkbox" name="archived" ${f.archived?"checked":""}>已归档</label>`:""}</div>
        <div class="qc-list"></div>
      </section><section class="qc-main"></section></div>`;
    const list=host.querySelector(".qc-list"),main=host.querySelector(".qc-main");
    function show(){
      f.q=ctrl(host,"q").value;f.case=ctrl(host,"case").value;f.archived=!!ctrl(host,"archived")?.checked;
      f.range=ctrl(host,"range")?.value||"";
      const rows=records.filter(x=>x.archived===f.archived&&(!f.case||x.cases.includes(f.case))&&
        (!f.range||(f.range==="unknown"?!x.time.first:x.time.conflict))&&
        [x.title,x.actors,x.place,x.judgment,x.when,x.time?.label,...(x.alternatives||[]).flatMap(a=>[a.title,a.mechanism,a.gap,a.prediction,...a.evidence.map(e=>e.reason)])]
          .join(" ").toLocaleLowerCase().includes(f.q.trim().toLocaleLowerCase()));
      const r=rows.find(x=>x.id===env.chosen[mode])||rows[0];
      let undated=false;
      list.innerHTML=rows.map(x=>{
        let split="";
        if(isEvent&&!x.time.first&&!undated){undated=true;split='<h3>时间未定</h3>';}
        const info=isEvent?[x.time.first?x.time.label:x.when,x.time.conflict?"有分歧":""].filter(Boolean).join(" · "):x.alternatives.length+" 种解释";
        return split+`<button class="qa-entry" data-record-id="${x.id}" aria-pressed="${x===r}">
          ${info?`<span class="ev-note">${esc(info)}</span>`:""}<b>${esc(x.title)}</b></button>`;
      }).join("");
      if(!r){
        main.innerHTML=`<div class="empty-state">${records.length?"当前筛选范围内没有记录。":isEvent?
          "点「新建事件」，从保存的原句记录时间说法。无法确定的日期可留空。":"点「比较解释」，为同一问题写下两种可能的解释和各自的支持与反例。"}
          ${isEvent&&!cat.items.length?btn("to-coding","去原句编码","secondary"):""}</div>`;
        if(one(main,"to-coding"))one(main,"to-coding").onclick=()=>env.go("coding");
        return;
      }
      env.chosen[mode]=r.id;
      list.querySelectorAll("[data-record-id]").forEach(b=>b.onclick=()=>{
        env.chosen[mode]=b.dataset.recordId;show();list.querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
      });
      const heading=isEvent?"按最早的已知时间排列，先后不代表因果。":"并列核对不同解释，材料数量不决定哪种解释成立。";
      main.innerHTML=`<div class="ev-between"><h2>${esc(r.title)}</h2><div class="qa-row">
        ${!r.archived?btn("edit-process","编辑","secondary"):""}${btn("history","第 "+r.rev+" 版 ▾")}
        <details class="qc-tools"><summary aria-label="更多操作">•••</summary>${btn("archive",r.archived?"恢复使用":"归档")}</details>
        </div></div>
        <p class="ev-note">${heading}</p>
        ${warning(r)?`<p class="ev-warn">${esc(warning(r))}。请核对后编辑。</p>`:""}
        ${r.cases.length?`<div class="qa-row">${r.cases.map(k=>recordLink("case",cat.byCase.get(k))).join("")}</div>`:""}
        ${isEvent?eventBody(r,cat,index):contestBody(r,cat,index)}
        ${r.judgment?`<h3>研究者判断</h3><p class="qc-note-text">${esc(r.judgment)}</p>`:""}
        <div class="qa-row qp-links">${isEvent?index.records.filter(c=>c.kind==="contest"&&!c.archived&&
          c.alternatives.some(a=>a.events.includes(r.id))).map(c=>`<button class="ev-go" data-contest="${c.id}">比较解释 · ${esc(c.title)}</button>`).join(""):""}
          ${!isEvent&&!r.archived?btn("arg-contest","提出命题"):""}
          ${r.archived?"":btn("output-this","预览这项成果","secondary")}</div>`;
      main.scrollTop=0;
      linkClicks(main,env);
      main.querySelectorAll("[data-event],[data-contest]").forEach(b=>b.onclick=()=>{
        const target=b.dataset.event?"event":"contest",id=b.dataset.event||b.dataset.contest;
        env.processFilters[target]={archived:index.records.find(x=>x.id===id)?.archived};
        env.go(target,id);
      });
      action(main,"edit-process",()=>edit(env,r));
      action(main,"history",()=>history(env,r));
      action(main,"archive",async()=>{
        if(!await confirmAction((r.archived?"恢复":"归档")+label+"？","保留原句和历史。关联此记录的解释或快照需要重新核对。",r.archived?"恢复":"归档"))return;
        await writable(scope,cat,"process-archive",{id:r.id,rev:r.rev,archived:!r.archived,confirmed:true});
        env.processFilters[mode]={};env.go(mode,r.archived?r.id:null);
      });
      action(main,"arg-contest",()=>window.ArgumentUI.edit(env,null,{title:r.title,origin:{kind:"contest",id:r.id,rev:r.rev},
        points:r.alternatives.map(a=>({text:a.title,scope:a.prediction,gap:a.gap,refs:a.evidence.map(x=>({id:x.id,role:"待核",reason:x.reason}))}))}));
      action(main,"output-this",()=>window.AnalysisFindings.configure(env,{process:[r.id]}));
    }
    ctrl(host,"q").oninput=show;
    for(const k of ["case","range","archived"])if(ctrl(host,k))ctrl(host,k).onchange=show;
    show();
  }
  window.AnalysisProcess={mount};
})();
