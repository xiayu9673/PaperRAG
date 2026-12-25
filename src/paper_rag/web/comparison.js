/* Project-local cases and memos. Never put draft text or excerpts in browser storage. */
(() => {
  "use strict";
  const {action,dialog,btn,one,ctrl,post,locationLabel,paths,stamp}=window.Qualitative.ui;
  const relationNames=["待判断","亲历","被提及","对照材料"];
  const noteTypes=["分析","方法","反思"];
  const option=(v,t,selected)=>`<option value="${esc(v)}" ${v===selected?"selected":""}>${esc(t)}</option>`;
  const options=(values,current)=>values.map(v=>option(v,v,current)).join("");
  const unique=xs=>[...new Set(xs.filter(Boolean))];
  const lookup=rows=>new Map(rows.map(r=>[r.id,r]));
  const itemLabel=x=>[x.title,window.EvidenceUI.editions[x.edition],locationLabel(x.location)].filter(Boolean).join(" · ");
  const draft=(name,caption,initial="",limit=80)=>`<label>${caption}<input name="${name}" value="${esc(initial)}" maxlength="${limit}"></label>`;
  const writable=(scope,cat,k,data)=>post(scope,k,{...data,serial:cat.serial});
  const checked=(root,k)=>[...root.querySelectorAll('input[name="'+k+'"]:checked')].map(c=>c.value);
  const checks=(rows,name,selected=[],label=x=>x.name)=>rows.map(x=>`<label class="qa-check">
    <input type="checkbox" name="${name}" value="${esc(x.id)}" ${selected.includes(x.id)?"checked":""}>${esc(label(x))}</label>`).join("");
  const missing=r=>r.missing?`<p class="ev-warn">${r.missing} 条关联摘录已经删除。请核对剩余依据。</p>`:"";
  const caseChoices=(cat,selected=[])=>cat.cases.filter(c=>!c.archived||selected.includes(c.id));
  function newDialog(title,html,footer,wide=false){
    const d=dialog(title,html,footer);
    d.classList.add("qc-dialog");
    if(wide)d.classList.add("ev-wide");
    return d;
  }
  function catalogMaps(cat){
    cat.byCase=lookup(cat.cases);cat.byNote=lookup(cat.notes);cat.byItem=lookup(cat.items);
    // The catalogue is ordered by document, passage and offset. Link IDs are not reading order.
    const rank=new Map(cat.items.map((item,i)=>[item.id,i]));
    cat.ordered=items=>[...items].sort((a,b)=>rank.get(a.id||a)-rank.get(b.id||b));
    cat.paths=paths(cat.codes);
    return cat;
  }

  // Picking a whole document materializes just the checked excerpts; future
  // captures are never assigned implicitly. Keep choices across search pages.
  function pickItems(root,cat,initial,relations){
    const selected=new Map(initial.map(x=>relations?[x.id,x.relation]:[x,true]));
    if(!cat.items.length){
      root.innerHTML='<p class="ev-note">还没有摘录，保存第一句原话后可以再关联。</p>';
      return ()=>[];
    }
    const sources=new Map(cat.items.map(x=>[x.source_id,x.title]));
    const used=new Set(cat.cases.filter(c=>!c.archived).flatMap(c=>c.items.map(x=>x.id)));
    root.innerHTML=`<div class="qc-source-bar">
      <select name="source" aria-label="按资料筛选"><option value="">全部资料</option>
        ${[...sources].map(([id,t])=>option(id,t)).join("")}</select>
      <input name="needle" type="search" aria-label="查找摘录" placeholder="搜题名或原句开头"></div>
      ${relations?`<div class="qa-row qc-pick-options">
        <label class="qa-check"><input type="checkbox" name="unassigned">仅看未归案例的摘录</label>
        <label class="qc-default">新勾选的关系<select name="relation-default">${options(relationNames)}</select></label>
        </div>`:""}
      <div class="qa-row"><small class="ev-note" role="status"></small>
      ${btn("select-items","勾选当前结果")}${btn("clear-items","取消当前勾选")}</div>
      <div class="qc-pick"></div>`;
    let matching=[],limit=40;
    const src=ctrl(root,"source"),q=ctrl(root,"needle"),list=root.querySelector(".qc-pick");
    const count=()=>root.querySelector("small").textContent="已选 "+selected.size+" 条 · 当前结果 "+matching.length+" 条";
    function render(){
      const needle=q.value.trim().toLocaleLowerCase();
      matching=cat.items.filter(x=>(!src.value||x.source_id===src.value)&&
        (!ctrl(root,"unassigned")?.checked||!used.has(x.id))&&
        (x.title+x.quote).toLocaleLowerCase().includes(needle));
      list.innerHTML=matching.slice(0,limit).map(x=>`<div class="qc-pick-row">
        <label class="qa-check"><input type="checkbox" value="${x.id}" ${selected.has(x.id)?"checked":""}>
        <span><small>${esc(itemLabel(x))}</small>${esc(x.quote)}</span></label>
        ${relations?`<select aria-label="此句与案例的关系" ${selected.has(x.id)?"":"disabled"}>${options(relationNames,selected.get(x.id)||ctrl(root,"relation-default").value)}</select>`:""}</div>`).join("")+
        (matching.length>limit?btn("more-items","再看 40 条"):"");
      list.querySelectorAll(".qc-pick-row").forEach(row=>{
        const box=row.querySelector("input"),sel=row.querySelector("select");
        row.onchange=()=>{
          if(sel)sel.disabled=!box.checked;
          if(box.checked)selected.set(box.value,sel?sel.value:true);
          else selected.delete(box.value);
          count();
        };
      });
      if(one(root,"more-items"))one(root,"more-items").onclick=()=>{limit+=40;render();};
      count();
    }
    q.oninput=src.onchange=()=>{limit=40;render();};
    if(relations){ctrl(root,"unassigned").onchange=q.oninput;ctrl(root,"relation-default").onchange=render;}
    one(root,"select-items").onclick=()=>{
      for(const x of matching)if(!selected.has(x.id))selected.set(x.id,relations?ctrl(root,"relation-default").value:true);
      render();
    };
    one(root,"clear-items").onclick=()=>{for(const x of matching)selected.delete(x.id);render();};
    render();
    return ()=>relations?[...selected].map(([id,relation])=>({id,relation})):[...selected.keys()];
  }

  function attributeEditor(d,attrs){
    const root=d.querySelector(".qc-attrs");
    function add(a={}){
      const row=document.createElement("div");
      row.className="qc-attr";
      row.innerHTML=`<div class="qc-pair">
        ${draft("attr-name","属性名称",a.name)}${draft("attr-value","取值（留空表示未知）",a.value,500)}
        ${draft("attr-period","适用时段",a.period,100)}${draft("basis","核实依据",a.basis,1000)}
        </div>${btn("drop-attr","移除属性")}`;
      one(row,"drop-attr").onclick=()=>row.remove();
      root.append(row);
      return row;
    }
    for(const a of attrs)add(a);
    one(d,"add-attr").onclick=()=>ctrl(add(),"attr-name").focus();
    return ()=>[...root.children].map(row=>({
      name:ctrl(row,"attr-name").value.trim(),value:ctrl(row,"attr-value").value.trim(),
      period:ctrl(row,"attr-period").value.trim(),basis:ctrl(row,"basis").value.trim()
    })).filter(a=>Object.values(a).some(Boolean));
  }

  function edit(scope,cat,target,old,done,preset={},revision=null){
    const isCase=target==="case",r=revision||old||preset;
    const selected=old?.cases||preset.cases||[],choices=caseChoices(cat,selected);
    const d=newDialog((old?"编辑":"新建")+(isCase?"案例":"研究备忘"),`
      ${old?missing(old):""}
      ${isCase?`<div class="qc-pair">${draft("name","案例名称或代号",r.name)}
        <label>案例类型<input name="kind" list="qc-kinds" maxlength="80" value="${esc(r.kind||"个案")}"></label>
        <datalist id="qc-kinds">${options(unique(["个案","村庄","个人","组织","事件","家庭",...cat.cases.map(c=>c.kind)]))}</datalist>
        </div>${draft("period","观察期（可选）",r.period,100)}
        <div class="qc-attrs"></div><div class="qa-row">${btn("add-attr","＋ 添加属性","secondary")}
        <small class="ev-note">同一属性可按时段分开记录。</small></div>`:
        `<div class="qc-pair">${draft("title","标题",r.title,150)}
          <label>备忘类型<select name="kind">${options(noteTypes,r.kind)}</select></label></div>
          <label>研究备忘<textarea name="body" maxlength="40000" rows="6" placeholder="写下观察、解释、疑问或反例…">${esc(r.body||"")}</textarea></label>
          <small class="ev-note">只保存在本机，随知识库备份。不会自动加入引文或发给助手。</small>
          ${choices.length?`<details ${selected.length?"open":""}><summary>关联案例</summary>
          <div class="qa-row">${checks(choices,"linked-case",selected,c=>c.name+(c.archived?"（已归档）":""))}</div></details>`:""}`}
      <details class="qc-associate" ${isCase||preset.items?"open":""}><summary>关联摘录</summary>
        ${isCase?'<small class="ev-note">只关联本次勾选的原句。关系默认「待判断」，可先选好关系再勾选。</small>':""}
        <div class="qc-source"></div></details>`,btn("save-record","保存","primary"),true);
    const read=pickItems(d.querySelector(".qc-source"),cat,old?.items||preset.items||[],isCase);
    const attrs=isCase?attributeEditor(d,r.attributes||[]):null;
    ctrl(d,isCase?"name":"title").focus();
    action(d,"save-record",async()=>{
      const val=k=>ctrl(d,k).value.trim();
      const payload=isCase?{name:val("name"),period:val("period"),attributes:attrs()}:
        {title:val("title"),body:val("body"),cases:checked(d,"linked-case")};
      if(!payload.name&&!payload.title)throw new StudioProblem(isCase?"请填写案例名称或代号。":"请填写备忘标题。");
      if(!isCase&&!payload.body)throw new StudioProblem("请填写备忘正文。");
      if(isCase&&payload.attributes.some(x=>!x.name))throw new StudioProblem("请补齐属性名称，或移除该行。");
      const result=await writable(scope,cat,target,{...payload,kind:val("kind"),id:old?.id,rev:old?.rev,items:read()});
      d.close();done(result.id);
    });
  }

  function itemActions(item){
    const n=item.notes.length;
    return `<div class="qa-row qc-near">${btn("link-cases",item.cases.length?"案例归属（"+item.cases.length+"）":"关联案例")}
        ${btn("new-note","写研究备忘")}${n?btn("read-notes","关联备忘（"+n+"）"):""}</div>
        ${item.cases.length?`<small class="ev-note">${item.cases.map(c=>esc(c.name)+" · "+esc(c.relation)).join("　")}</small>`:""}`;
  }
  function connectItem(d,scope,x,done){
    for(const task of ["link-cases","new-note","read-notes"])action(d,task,async()=>{
      const cat=catalogMaps(await post(scope,"catalog"));
      if(!d.open)return;
      if(task==="read-notes"){
        newDialog("关联研究备忘",cat.notes.filter(n=>!n.archived&&n.items.includes(x.id)).map(n=>
          `<h3>${esc(n.title)}</h3><small class="ev-note">${esc(n.kind)} · 第 ${n.rev} 版</small><p>${esc(n.body)}</p>`).join("")||
          "当前没有关联备忘。","");
        return;
      }
      const cases=cat.cases.filter(c=>!c.archived);
      const current=cases.filter(c=>c.items.some(t=>t.id===x.id));
      if(task==="new-note")return edit(scope,cat,"note",null,done,{items:[x.id],cases:current.map(c=>c.id)});
      const links=cases.map(c=>({id:c.id,name:c.name,relation:c.items.find(l=>l.id===x.id)?.relation}));
      const panel=newDialog("这句涉及哪些案例？",links.map(c=>`<label class="qc-membership">
          <span>${esc(c.name)}</span><select data-member="${c.id}">${option("","未关联",c.relation)}${options(relationNames,c.relation)}</select></label>`).join("")||
          '<p class="ev-note">当前项目还没有案例。新建后可直接关联这句。</p>',
          btn("create-linked","新建案例",links.length?"secondary":"primary")+(links.length?btn("save-links","保存归属","primary"):""));
      one(panel,"create-linked").onclick=()=>{
        panel.close();edit(scope,cat,"case",null,done,{items:[{id:x.id,relation:"待判断"}]});
      };
      action(panel,"save-links",async()=>{
        const cases=[...panel.querySelectorAll("[data-member]")].filter(s=>s.value)
          .map(s=>({id:s.dataset.member,relation:s.value}));
        await writable(scope,cat,"relate",{id:x.id,cases});
        panel.close();done();
      });
    });
  }

  const quote=(x,caption="")=>`<button class="qa-entry qc-quote" data-quote="${x.id}">
      <span class="ev-note">${esc(itemLabel(x))}</span><span class="qa-text">${esc(x.quote)}</span>
      ${caption?`<span>${esc(caption)}</span>`:""}</button>`;
  const recordLink=(target,x)=>`<button class="ev-go" data-record="${target}" data-id="${x.id}">${esc(x.name||x.title)}${x.archived?"（已归档）":""}</button>`;
  const attrTable=rows=>rows?.length?`<dl class="qc-properties">${rows.map(a=>`
    <dt>${esc(a.name)}${a.period?" · "+esc(a.period):""}</dt><dd>${esc(a.value||"未知")}
    ${a.basis?`<small class="ev-note">依据　${esc(a.basis)}</small>`:""}</dd>`).join("")}</dl>`:"";
  function linkClicks(root,env){
    root.querySelectorAll("[data-quote]").forEach(b=>b.onclick=()=>
      window.Qualitative.itemDialog(env.scope,b.dataset.quote,()=>env.refresh(),env.showEvidence));
    root.querySelectorAll("[data-record]").forEach(b=>b.onclick=()=>env.go(b.dataset.record,b.dataset.id));
  }

  async function history(env,r){
    const {cat,scope,mode}=env;
    const resp=await post(scope,"journal",{target:mode,id:r.id});
    if(!env.root.isConnected||cat!==env.cat||mode!==env.mode)return;
    const d=newDialog("版本记录",resp.versions.map(({data:v,stamp:t},idx)=>`<details ${idx?"":"open"}>
        <summary>第 ${v.rev} 版 · ${esc(v.name||v.title)} · ${esc(stamp(t))}${v.archived?" · 已归档":""}</summary>
        <div class="ev-note">${esc(v.kind)} ${esc(v.period||"")} · 关联 ${v.items.length} 条摘录</div>
        ${attrTable(v.attributes)}${v.body?`<p>${esc(v.body)}</p>`:""}
        ${v.cases?.length?`<div class="ev-note">案例　${v.cases.map(id=>esc(cat.byCase.get(id)?.name||"原案例不可用")).join("、")}</div>`:""}
        ${v.items.map(ref=>{
          const id=ref.id||ref,item=cat.byItem.get(id);
          return `<div class="ev-note">${ref.relation?esc(ref.relation)+" · ":""}${item?esc(itemLabel(item))+"　"+esc(item.quote):"摘录已删除"}</div>`;
        }).join("")}
        ${idx&&!r.archived&&!r.cell?btn("reuse-"+idx,mode==="case"?"沿用这版属性重新编辑":"沿用这版文字重新编辑"):""}
        </details>`).join(""),"");
    resp.versions.forEach(({data},i)=>{
      const b=one(d,"reuse-"+i);
      if(b)b.onclick=()=>{d.close();edit(scope,cat,mode,r,id=>env.go(mode,id),{},data);};
    });
  }

  function recordsView(env){
    const {host,mode,cat,scope}=env;
    const isCase=mode==="case",rows=cat[mode+"s"],label=isCase?"案例":"研究备忘";
    host.innerHTML=`<div class="qc-columns"><section class="qc-index">
      <input class="qa-search" type="search" name="search-record" placeholder="${isCase?"搜案例、属性和依据":"搜标题和备忘正文"}" aria-label="查找${label}">
      <div class="qa-row"><select class="qa-search" name="record-type" aria-label="筛选类型">
        <option value="">全部类型</option>${options(unique(rows.map(x=>x.kind)))}</select>
        ${rows.some(x=>x.archived)?'<label class="qa-check"><input type="checkbox" name="archived">已归档</label>':""}</div>
      <div class="qc-list"></div></section><section class="qc-main"></section></div>`;
    const list=host.querySelector(".qc-list"),main=host.querySelector(".qc-main");
    const search=ctrl(host,"search-record"),kind=ctrl(host,"record-type"),archived=ctrl(host,"archived");
    const filters=env.listFilters[mode];
    search.value=filters.q||"";
    kind.value=filters.kind||"";
    if(archived)archived.checked=!!filters.archived;
    function show(){
      const term=search.value.trim().toLocaleLowerCase();
      Object.assign(filters,{q:search.value,kind:kind.value,archived:!!archived?.checked});
      const filtered=rows.filter(r=>!!r.archived===filters.archived&&(!kind.value||r.kind===kind.value)&&
        [r.name,r.title,r.kind,r.period,r.body,...(r.attributes||[]).flatMap(Object.values)].join(" ").toLocaleLowerCase().includes(term));
      const r=filtered.find(x=>x.id===env.chosen[mode])||filtered[0];
      if(!r){
        list.textContent=rows.length?"没有匹配的记录。":"";
        main.innerHTML=`<div class="empty-state">${rows.length?"请更换关键词或筛选条件。":isCase?
          "新建案例后，可将同一人物、村庄或组织在不同资料中的原话关联起来。":"在这里记录观察、解释或研究反思，也能从一条原话开始写。"}</div>`;
        return;
      }
      env.chosen[mode]=r.id;
      window.MatrixFlow.position(scope,mode,r.id);
      window.MatrixFlow.more(list,filtered,x=>`<button class="qa-entry" data-pick="${x.id}" aria-pressed="${x===r}">
          <b>${esc(x.name||x.title)}</b>
          <span class="ev-note">${esc(x.kind)}${x.period?" · "+esc(x.period):""} · ${x.items.length} 条摘录</span></button>`,
        part=>part.querySelectorAll("[data-pick]").forEach(b=>b.onclick=()=>{
          env.chosen[mode]=b.dataset.pick;show();list.querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
        }),50,filtered.indexOf(r));
      const related=isCase?cat.notes.filter(n=>!n.archived&&n.cases.includes(r.id)):r.cases.map(id=>cat.byCase.get(id)).filter(Boolean);
      const cell=!!r.cell;
      main.innerHTML=`<div class="ev-between"><h2>${esc(r.name||r.title)}</h2>
          <div class="qa-row">${r.archived?"":cell?btn("cell-view","回到矩阵核对","secondary"):
            btn("record-edit",isCase?"编辑与关联":"编辑备忘","secondary")}
          ${!isCase&&!cell&&!r.archived?btn("arg-note","提出命题"):""}
          ${btn("history","第 "+r.rev+" 版 ▾")}
          <details class="qc-tools"><summary aria-label="更多操作">•••</summary>
          ${btn("archive",r.archived?"恢复使用":"归档")}</details></div></div>
        <p class="ev-note">${esc(r.kind)}${r.period?" · "+esc(r.period):""} · ${esc(stamp(r.stamp))}${r.archived?" · 已归档":""}</p>
        ${missing(r)}${isCase?attrTable(r.attributes):`${cell?'<div class="ev-note">这是当时的研究判断。引用前请回矩阵复核依据。</div>':""}<p class="qc-note-text">${esc(r.body)}</p>`}
        ${related.length||isCase&&!r.archived?`<div class="qa-row qc-related"><b>${isCase?"关联备忘":"关联案例"}</b>
          ${related.map(x=>recordLink(isCase?"note":"case",x)).join("")}
          ${isCase&&!r.archived?btn("attach-note","＋ 写备忘"):""}</div>`:""}
        <h3>关联摘录 · ${r.items.length}</h3>
        <div class="qw-links"><p class="ev-note">尚未关联。可在编辑时勾选原句。</p></div>`;
      main.scrollTop=0;
      linkClicks(main,env);
      if(r.items.length)window.MatrixFlow.more(main.querySelector(".qw-links"),cat.ordered(r.items),
        x=>quote(cat.byItem.get(x.id||x),x.relation),part=>linkClicks(part,env));
      action(main,"arg-note",()=>window.ArgumentUI.edit(env,null,{title:r.title,text:r.body,items:r.items,origin:{kind:"note",id:r.id,rev:r.rev}}));
      action(main,"record-edit",()=>edit(scope,cat,mode,r,id=>env.go(mode,id)));
      action(main,"attach-note",()=>edit(scope,cat,"note",null,id=>env.go("note",id),{cases:[r.id]}));
      action(main,"history",()=>history(env,r));
      action(main,"archive",async()=>{
        const hide=!r.archived;
        if(!await confirmAction((hide?"归档":"恢复")+label+"？",hide?
          "保留历次版本和关联原句。归档后移出当前列表及比较，仍可从「已归档」恢复。":
          "恢复后会重新出现在列表中，保留原来的关联。",hide?"归档":"恢复"))return;
        await writable(scope,cat,"archive",{target:mode,id:r.id,rev:r.rev,archived:hide,confirmed:true});
        if(!hide)r.archived=0;
        env.go(mode,hide?null:r.id);
      });
      action(main,"cell-view",()=>{
        const a=r.cell;
        if(cat.byCase.get(a.case_id)?.archived||!cat.paths.has(a.code_id)){
          throw new StudioProblem("对应案例或编码已归档、停用或合并。请先恢复，再核对概括。");
        }
        env.query={cases:[a.case_id],columns:[a.code_id],filters:a.filters};
        env.page=0;env.detail=[{case_id:a.case_id,code_id:a.code_id}];
        env.go("matrix");
      });
    }
    search.oninput=kind.onchange=show;
    if(archived)archived.onchange=show;
    show();
  }

  // Keep direct observation, mentions and comparative use distinct from argument roles.
  const ranges={item:"同一摘录",overlap:"选区重叠",segment:"同一发言段或正文块",source:"同一文档",case:"同一案例"};
  function queryDialog(env,draft=null,parent=null){
    const {cat}=env,query=draft?.query||env.query,ex=window.ExploreUI;
    const f=query.filters||{},cases=caseChoices(cat);
    const select=(k,t,arr,empty)=>`<label>${t}<select name="${k}">${option("",empty)}${options(arr,f[k])}</select></label>`;
    const d=newDialog(draft?"核对查询条件":"比较条件",`
      ${ex.draftIntro(draft)}
      <b>行 · 案例</b><div class="qa-row">${checks(cases,"case",query.cases)}</div>
      <small class="ev-note">不勾选时纳入全部可用案例。下列条件同时满足才纳入。</small>
      <div class="qc-pair">${select("kind","案例类型",unique(cases.map(c=>c.kind)),"全部类型")}
        ${select("period","观察期",unique(cases.map(c=>c.period)),"全部观察期")}</div>
      <div class="qc-conditions"></div><div>${btn("add-filter","＋ 属性条件","secondary")}</div>
      <b>列 · 编码</b>
      <div class="qa-row">${checks(cat.codes,"column",query.columns,c=>cat.paths.get(c.id))}</div>
      <small class="ev-note">${draft?"所选编码并列展示，合计去重。":"默认展示顶层编码，包含子码。"}只计已核对的有效赋码。</small>
      <div class="qa-row"><label class="qa-check"><input type="checkbox" name="direct" ${f.direct?"checked":""}>只看直接赋码</label>
        <label class="qa-check"><input type="checkbox" name="formal" ${f.formal?"checked":""}>只计正式码的赋码</label></div>
      <div class="qc-pair"><label>还需具有<select name="intersect"><option value="">不限其他编码</option>
        ${cat.codes.map(c=>option(c.id,cat.paths.get(c.id),f.intersect)).join("")}</select></label>
        <label>交集范围<select name="range">${Object.entries(ranges).map(([k,t])=>option(k,t,f.range||"item")).join("")}</select></label>
        </div><details class="qv-more" ${f.also?.length?"open":""}><summary>再加其他必要编码</summary>
        <div class="qa-row">${checks(cat.codes,"also",f.also||[],v=>cat.paths.get(v.id))}</div></details>
        <small class="ev-note qv-explain"></small><div class="qc-pair">
        ${select("relation","与案例的关系",relationNames,"全部关系")}
        <label>研究问题或论点<select name="topic"><option value="">全部问题</option>${cat.topics.map(t=>
        option(t.id,(t.parent_id?(cat.topics.find(y=>y.id===t.parent_id)?.title||"")+" / ":"")+t.title,f.topic)).join("")}</select></label>
        ${select("role","论点用途",["支持","反例","限定","背景","待判"],"不限用途")}</div>
      <label>访谈版本（其他材料不受影响）<select name="edition">
        ${option("prefer","同一资料优先采用有效的确认稿摘录",f.edition)}
        ${option("original","只用原始转录",f.edition)}${option("confirmed","只用已确认的校对稿",f.edition)}</select></label>
        ${ex.extraFields(env,draft,f)}`,
        btn("reset-query",draft?"返回修改":"重置条件")+btn("apply-query",draft?"核对范围":"应用条件","primary"),true);
    ex.bindFields(d);
    const span=ctrl(d,"range"),extra=ctrl(d,"intersect");
    function explain(){
      span.disabled=!extra.value;
      const controls=d.querySelector(".qv-more");
      controls.hidden=!extra.value;
      controls.querySelectorAll("input").forEach(x=>{x.disabled=x.value===extra.value;if(x.disabled)x.checked=false;});
      d.querySelector(".qv-explain").textContent=!extra.value?"选择必要编码后可比较选区、段落、文档或案例。":
        (span.value==="overlap"?"所有编码须共享一段文字，首尾相接不算重叠。":"")+ "仅计列编码命中的摘录，条件侧另列。共同出现不代表因果关系。";
    }
    span.onchange=extra.onchange=explain;explain();
    const attrs=cases.flatMap(c=>c.attributes),box=d.querySelector(".qc-conditions");
    function add(a={}){
      const row=document.createElement("div");
      row.className="qc-condition";
      row.innerHTML=`<label>属性<select name="attribute">${options(unique([...attrs.map(x=>x.name),a.name]),a.name)}</select></label>
        <label>时段<select name="attr-when"></select></label>
        <label>取值<select name="attr-is"></select></label>${btn("remove-filter","移除")}`;
      const name=ctrl(row,"attribute"),period=ctrl(row,"attr-when"),value=ctrl(row,"attr-is");
      const group=()=>attrs.filter(x=>x.name===name.value);
      function fillValues(){
        const values=group().filter(x=>!period.value||x.period===period.value).map(x=>x.value);
        value.innerHTML=options(unique([...values,a.value]),a.value)+option("","未知或未填",a.value);
      }
      function update(){
        period.innerHTML=option("","全部时段")+options(unique([...group().map(x=>x.period),a.period]),a.period);
        fillValues();
      }
      name.onchange=()=>{a={};update();};
      period.onchange=()=>{a={};fillValues();};
      one(row,"remove-filter").onclick=()=>row.remove();
      box.append(row);update();
    }
    one(d,"add-filter").hidden=!attrs.length;
    one(d,"add-filter").onclick=()=>add();
    (f.attributes||[]).forEach(x=>add({...x}));
    function apply(spec){
      d.close();env.query=spec;env.chart="matrix";env.detail=[];env.pin=null;env.page=0;env.refresh();
    }
    one(d,"reset-query").onclick=()=>draft?d.close():apply({});
    action(d,"apply-query",async()=>{
      const filters={};
      for(const k of ["kind","period","role","relation","topic","edition","intersect"])filters[k]=ctrl(d,k).value;
      if(extra.value){filters.range=span.value;filters.also=checked(d,"also");}
      for(const k of ["direct","formal"])filters[k]=ctrl(d,k).checked;
      filters.attributes=[...box.children].map(row=>({name:ctrl(row,"attribute").value,
        period:ctrl(row,"attr-when").value,value:ctrl(row,"attr-is").value}));
      const spec={cases:checked(d,"case"),columns:checked(d,"column"),filters};
      ex.readFields(d,spec,draft);
      if(draft)return ex.submit(env,d,parent,spec);
      apply(spec);
    });
  }

  function describeQuery(env){
    const {cat,matrix:m,query}=env,f=m.filters;
    const topic=cat.topics.find(t=>t.id===f.topic);
    return [window.ExploreUI.describe(f,cat),query.cases?.length?"已选 "+query.cases.length+" 个案例":"",f.kind,f.period,
      ...f.attributes.map(a=>a.name+(a.period?"（"+a.period+"）":"")+"为"+(a.value||"未知或未填")),
      f.relation,topic?.title,f.role,f.formal?"仅正式码":"",f.direct?"仅直接赋码":"含子码",
      f.intersect?ranges[f.range||"item"]+"还含“"+[f.intersect,...(f.also||[])].map(k=>cat.paths.get(k)).join("、")+"”":"",
      ({prefer:"确认稿优先",original:"原始转录",confirmed:"只用确认稿"})[f.edition]].filter(Boolean).join(" · ");
  }

  const units={items:"摘录数",sources:"资料数",marks:"赋码次数",presence:"有无",summary:"格内概括"};
  const counts=n=>n.items+" 条摘录 · "+n.sources+" 份资料 · "+n.marks+" 次赋码";
  const same=(x,y)=>x?.case_id===y?.case_id&&x?.code_id===y?.code_id;

  function writeSummary(env,ref,cell,note){
    const {cat,matrix:m,scope}=env;
    const title=cat.byCase.get(ref.case_id).name+" · "+cat.paths.get(ref.code_id);
    const d=newDialog("格内概括",`<h3>${esc(title)}</h3><div class="ev-note">${counts(cell.counts)} · ${esc(describeQuery(env))}</div>
      ${cell.outdated?'<div class="ev-warn">依据已经变化。请逐句检查后重新保存。</div>':""}
      <label>概括与解释<textarea name="body" rows="6" maxlength="40000" placeholder="哪些现象反复出现？反例如何限制这个判断？">${esc(note?.body||"")}</textarea></label>
      <small class="ev-note">作为私人研究备忘保存，绑定本格的比较条件和原句。保存时会再核对一次。</small>`,
      btn("save-summary","保存概括","primary"));
    ctrl(d,"body").focus();
    action(d,"save-summary",async()=>{
      const body=ctrl(d,"body").value.trim();
      if(!body)throw new StudioProblem("请先填写概括。");
      await writable(scope,cat,"summary",{...ref,id:note?.id,rev:note?.rev,body,
        title:Array.from(title).slice(0,150).join(""),ticket:m.ticket,basis:cell.basis});
      d.close();env.refresh();
    });
  }

  function detail(env,loaded=null){
    const {host,matrix:m}=env,cat=loaded?.cat||env.cat;
    if(m.compact&&!loaded)return window.MatrixFlow.cells(env);
    const panels=env.detail.map(ref=>{
      const row=m.rows.find(r=>r.case_id===ref.case_id);
      const cell=loaded?loaded.cells.find(x=>same(ref,x)):row?.cells.find(c=>c.code_id===ref.code_id);
      if(!cell)return null;
      return {ref,cell,note:cat.byNote.get(cell.summary)};
    }).filter(Boolean);
    if(!panels.length){env.detail=[];matrixView(env);return;}
    const back=()=>{env.detail=[];env.pin=null;matrixView(env);};
    host.innerHTML=`<div class="ev-between"><div class="qa-row">${btn("to-grid",env.chart&&env.chart!=="matrix"?"← 返回查询结果":"← 返回矩阵","secondary")}
        <b>${panels.length===2?"并排对读":"本格依据"}</b></div>
        ${panels.length===1?btn("compare","选择另一格对照"):""}</div>
      <div class="ev-note">${esc(describeQuery(env))}</div>
      <div class="qc-drill ${panels.length===2?"qc-dual":""}">${panels.map(({ref,cell,note},index)=>`
      <article class="qc-evidence">
        <h2>${esc(cat.byCase.get(ref.case_id).name)} · ${esc(cat.paths.get(ref.code_id))}</h2>
        <div class="ev-between"><span class="ev-note">${counts(cell.counts)}</span>
        ${cell.counts.items?btn("summarize-"+index,note?"更新概括":"写格内概括","secondary"):""}</div>
        ${window.MatrixFlow.pager(cell,index)}
        ${cell.outdated?'<p class="ev-warn">依据已变，原概括待复核。</p>':""}
        ${note?`<p class="qc-note-text">${esc(note.body)}</p>`:""}
        ${cell.empty?`<p class="ev-note">${esc(cell.empty)}。当前资料无法据此断定现象不存在。</p>`:""}
        ${cat.ordered(cell.evidence).map(v=>{
          const label=[v.relation,...v.codes.map(k=>cat.paths.get(k)),...v.roles.map(u=>
            (cat.topics.find(t=>t.id===u.topic_id)?.title||"")+" · "+u.role),
            v.pending.length?v.pending.length+" 项待复核赋码未计入":""].filter(Boolean).join("　");
          return quote(cat.byItem.get(v.id),label);
        }).join("")}
        ${cell.witnesses?.length?`<details><summary>交集依据 · ${cell.lengths?.witnesses??cell.witnesses.length} 条</summary>
          <small class="ev-note">共同出现的依据，未另加到列合计。</small>
          ${cat.ordered(cell.witnesses).map(v=>quote(cat.byItem.get(v.id),v.codes.map(k=>cat.paths.get(k)).join("、"))).join("")}</details>`:""}
        <div class="qa-row">${cell.evidence.length?btn("arg-cell-"+index,"从本格提出命题"):""}
        ${cell.evidence.length&&env.matrix.filters.intersect&&env.matrix.filters.intersect!==cell.code_id?btn("map-cell-"+index,"对照概念关系"):""}</div>
        ${cell.blocked.length?`<details><summary>未计入 · ${cell.lengths?.blocked??cell.blocked.length} 条</summary>
          ${cat.ordered(cell.blocked).map(b=>quote(cat.byItem.get(b.id),b.reason)).join("")}</details>`:""}
      </article>`).join("")}</div>`;
    window.MatrixFlow.bindPages(env,panels);
    one(host,"to-grid").onclick=back;
    if(one(host,"compare"))one(host,"compare").onclick=()=>{
      env.pin=panels[0].ref;env.detail=[];matrixView(env);
    };
    panels.forEach(({ref,cell},i)=>action(host,"map-cell-"+i,()=>window.MatrixFlow.material(env,ref,cell,complete=>{
      const second=env.matrix.filters.intersect;
      return window.DiagramUI.start(env,{kind:"concept",title:cat.paths.get(ref.code_id)+"与"+cat.paths.get(second),
        edges:[{left:"code:"+ref.code_id,right:"code:"+second,relation:"相关",scope:describeQuery(env),
          refs:unique([...complete.evidence,...complete.witnesses].map(x=>x.id)).map(id=>({id,role:"待核"}))}]});
    })));
    panels.forEach(({ref,cell,note},i)=>action(host,"arg-cell-"+i,()=>window.MatrixFlow.material(env,ref,cell,complete=>window.ArgumentUI.edit(env,null,{
      title:cat.paths.get(ref.code_id),text:note&&!cell.outdated?note.body:"",
      origin:{kind:"cell",...ref,basis:cell.basis,filters:env.matrix.filters},
      items:unique([...complete.evidence,...complete.witnesses].map(x=>x.id))
    }))));
    panels.forEach(({ref,cell,note},i)=>action(host,"summarize-"+i,()=>writeSummary(env,ref,cell,note)));
    linkClicks(host,env);
    one(host,"to-grid").focus({preventScroll:true});
  }

  function matrixView(env){
    const {host,cat,matrix:m}=env;
    if(env.detail.length)return detail(env);
    if(m.compact&&!env.pin&&["timeline","pairs","list"].includes(env.chart))return window.MatrixFlow.full(env);
    if(!env.pin&&env.chart&&env.chart!=="matrix")return window.ExploreUI.show(env);
    const n=m.columns.length;
    const limit=Math.max(1,Math.floor((host.clientWidth-188)/(env.unit==="summary"?176:132)));
    const pages=Math.ceil(n/limit);
    env.page=Math.max(0,Math.min(env.page,pages-1));
    const cols=m.columns.slice(env.page*limit,(env.page+1)*limit);
    const number=count=>env.unit==="presence"?(count.items?"有":"未见"):count[env.unit==="summary"?"items":env.unit];
    const buttons=[];
    function draw(row,c){
      const note=cat.byNote.get(c.summary);
      const ref={case_id:row.case_id,code_id:c.code_id};
      const label=cat.byCase.get(row.case_id).name+" · "+cat.paths.get(c.code_id);
      const display=env.unit==="summary"?(c.outdated?"待复核":note?.body||"未写概括"):number(c.counts);
      const value=c.empty?(c.empty==="未见该编码"?"未见":c.empty==="尚未关联摘录"?"无摘录":"未计入"):display;
      return `<td><button type="button" data-cell="${buttons.push(ref)-1}" class="qc-value"
        aria-label="${esc(label+" · "+(c.empty||units[env.unit]+" "+value))}"
        aria-pressed="${same(ref,env.pin)}" title="${esc(c.empty||counts(c.counts))}">
        <span class="${c.empty?"qc-blank":env.unit==="summary"?"qc-synopsis":""}">${esc(value)}</span>
        ${c.outdated&&(env.unit!=="summary"||c.empty)?'<small class="ev-warn">概括待核</small>':
          c.summary&&env.unit!=="summary"?"<small>有概括</small>":""}</button></td>`;
    }
    host.innerHTML=`<div class="ev-between qc-matrix-head">
        <div class="qa-row"><select class="qa-search" name="unit" aria-label="统计口径">
        ${Object.entries(units).map(([k,t])=>option(k,t,env.unit)).join("")}</select>
        ${btn("ask","组合查询","secondary")}${btn("filters","比较条件")}${window.ExploreUI.viewMenu(env)}${btn("recalc","重新核对")}${m.read_pending?.length?"":btn("reads","通读记录")}</div>
        ${pages>1?`<div class="qa-row">${btn("prev","上一组")}<small>${env.page+1} / ${pages}</small>${btn("next","下一组")}</div>`:""}</div>
      <div class="qc-totals"><b>${m.matched} / ${m.rows.length} 个案例有命中</b>
        <span>${counts(m.counts)}</span></div>
      <div class="ev-note">${esc(describeQuery(env))} · 已核对 ${m.examined} 条${m.excluded?"，版本或出处排除 "+m.excluded+" 条":""}
        ${m.unassigned?" · 项目内 "+m.unassigned+" 条未归案例":""}</div>
      ${window.ExploreUI.readingLine(m)}
      ${env.pin?`<div class="qa-row qc-pin">已选 ${esc(cat.byCase.get(env.pin.case_id)?.name)} · ${esc(cat.paths.get(env.pin.code_id))}，再选一格对读。${btn("cancel-pin","取消")}</div>`:""}
      ${m.rows.length&&n?`<div class="qc-scroll">
      <table class="qc-matrix"><thead><tr><th scope="col">案例</th>
        ${cols.map(id=>`<th scope="col">${esc(cat.paths.get(id))}</th>`).join("")}<th scope="col">合计</th></tr></thead>
        <tbody>${m.rows.map(row=>`<tr><th scope="row">${recordLink("case",cat.byCase.get(row.case_id))}</th>
          ${row.cells.slice(env.page*limit,env.page*limit+limit).map(c=>draw(row,c)).join("")}
          <td>${number(row.counts)}</td></tr>`).join("")}</tbody>
        <tfoot><tr><th scope="row">去重合计</th>${cols.map(id=>`<td>${number(m.totals[id])}</td>`).join("")}
          <td>${number(m.counts)}</td></tr></tfoot></table></div>
        <div class="ev-note">点格子核对原句与反例。合计跨全部选中列去重${env.unit==="summary"?"，概括视图合计为摘录数":""}。</div>`:
        `<div class="empty-state">${n?"没有符合条件的案例，请调整比较条件。":"先在「原句编码」为材料赋码。"}</div>`}`;
    ctrl(host,"unit").onchange=e=>{env.unit=e.target.value;env.page=0;matrixView(env);ctrl(host,"unit").focus();};
    window.ExploreUI.bind(env);
    one(host,"filters").onclick=()=>queryDialog(env);
    one(host,"recalc").onclick=()=>env.refresh();
    if(env.pin)one(host,"cancel-pin").onclick=()=>{env.pin=null;matrixView(env);};
    if(pages>1)for(const [key,delta] of [["prev",-1],["next",1]]){
      const b=one(host,key);b.disabled=env.page+delta<0||env.page+delta>=pages;
      b.onclick=()=>{env.page+=delta;matrixView(env);};
    }
    const scroller=host.querySelector(".qc-scroll");
    if(scroller)scroller.scrollTop=env.scroll||0;
    host.querySelectorAll("[data-cell]").forEach(b=>{
      const ref=buttons[Number(b.dataset.cell)];
      if(same(ref,env.last))b.focus({preventScroll:true});
      b.onclick=()=>{
        env.last=ref;env.scroll=scroller.scrollTop;
        env.detail=env.pin&&!same(env.pin,ref)?[env.pin,ref]:[ref];
        env.pin=null;detail(env);
      };
    });
    linkClicks(host,env);
  }

  function mount(root,scope,showEvidence,coding){
    const codingView=root.querySelector(".qa-panels"),header=root.querySelector("header");
    const create=one(header,"create");
    const tabs=document.createElement("nav"),host=document.createElement("section");
    header.after(tabs);root.append(host);
    tabs.className="qc-nav";tabs.setAttribute("aria-label","质性分析功能");
    host.className="qc-host";host.hidden=true;
    const primaryPanels=["coding","case","note","matrix","output"];
    const advancedGroups=[
      {label:"深度建构与论证", keys:["event","contest","argument","diagram"]},
      {label:"协同与数据交换", keys:["ai","exchange"]},
    ];
    const labels={coding:"原句编码",case:"案例与属性",note:"研究备忘",matrix:"证据矩阵",
      event:"事件时间线",contest:"竞争性解释",argument:"研究论证",diagram:"概念与机制",output:"快照与导出",ai:"AI 辅助分析",exchange:"交换与协作"};
    const advancedSet=new Set(advancedGroups.flatMap(g=>g.keys));
    tabs.innerHTML=primaryPanels.map(k=>`<button type="button" data-panel="${k}" aria-pressed="${k==="coding"}">${labels[k]}</button>`).join("")+
      `<div class="qc-more-wrap">
        <button type="button" class="qc-more-btn" id="qc-more-btn" aria-haspopup="menu" aria-expanded="false" aria-pressed="false">进阶分析 ▾</button>
        <div class="sidebar-popover rv-more-menu qc-more-menu hidden" id="qc-more-menu" role="menu" aria-label="进阶质性分析功能">
          ${advancedGroups.map((g,gi)=>`${gi>0?'<div class="popover-divider" role="separator"></div>':""}<div class="rv-menu-group-label">${g.label}</div>${g.keys.map(k=>`<button type="button" class="popover-item" role="menuitem" data-panel="${k}" aria-pressed="false">${labels[k]}</button>`).join("")}`).join("")}
        </div>
      </div>`;
    const moreBtn=tabs.querySelector("#qc-more-btn"), moreMenu=tabs.querySelector("#qc-more-menu");
    const setMoreOpen=open=>{
      if(!moreBtn||!moreMenu)return;
      const next=Boolean(open);
      moreMenu.classList.toggle("hidden",!next);
      moreBtn.setAttribute("aria-expanded",String(next));
    };
    moreBtn.onclick=e=>{e.stopPropagation();setMoreOpen(moreMenu.classList.contains("hidden"));};
    const onDocClick=e=>{if(!moreMenu.classList.contains("hidden")&&!e.target.closest?.(".qc-more-wrap"))setMoreOpen(false);};
    const onDocKey=e=>{if(e.key==="Escape"&&!moreMenu.classList.contains("hidden")){e.stopPropagation();setMoreOpen(false);moreBtn.focus();}};
    document.addEventListener("click",onDocClick);
    document.addEventListener("keydown",onDocKey);
    create.insertAdjacentHTML("afterend",btn("new-record","＋ 新建案例","primary"));
    const add=one(header,"new-record");add.hidden=true;
    add.insertAdjacentHTML("afterend",btn("exit","← 返回编码"));
    const exit=one(header,"exit");exit.hidden=true;
    let seq=0,controller;
    one(root,"tidy").onclick=()=>{env.tidy={mode:"book",origin:"coding"};go("tidy");};
    const env={scope,showEvidence,root,host,mode:"coding",chosen:{},listFilters:{case:{},note:{}},
      query:{},unit:"items",page:0,detail:[],pin:null,go,refresh};
    window.MatrixFlow.navigation(env,tabs,labels);
    function go(mode,id){
      if(!root.isConnected)return;
      setMoreOpen(false);
      if(mode!==env.mode&&mode!=="matrix"){env.detail=[];env.pin=null;env.last=null;}
      if(id){
        env.chosen[mode]=id;
        const row=mode==="case"?env.cat?.byCase.get(id):mode==="note"?env.cat?.byNote.get(id):null;
        env.listFilters[mode]={archived:!!row?.archived};
      }
      if(mode!==env.mode)env.nextReview=null;
      one(header,"continue")?.remove();
      if(labels[mode]&&mode!=="coding")window.MatrixFlow.position(scope,mode,id||env.chosen[mode]);
      else if(mode==="coding"&&env.mode!=="coding")window.MatrixFlow.position(scope,"coding");
      env.mode=mode;
      tabs.hidden=mode==="tidy";
      one(header,"back").hidden=tabs.hidden;
      exit.hidden=!tabs.hidden;
      exit.onclick=()=>go(env.tidy?.origin||"coding");
      tabs.querySelectorAll("button[data-panel]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.panel===mode)));
      const inAdv=advancedSet.has(mode);
      moreBtn.setAttribute("aria-pressed",String(inAdv));
      moreBtn.textContent=inAdv?`进阶 · ${labels[mode]} ▾`:"进阶分析 ▾";
      codingView.hidden=mode!=="coding";create.hidden=codingView.hidden;
      host.hidden=!codingView.hidden;
      const names={case:"＋ 新建案例",note:"＋ 新建备忘",event:"＋ 新建事件",contest:"＋ 比较解释",argument:"＋ 新建命题",diagram:"＋ 新建图",output:"预览成果",matrix:"快照与导出",ai:"＋ 新建任务"};
      add.hidden=!names[mode];add.textContent=names[mode]||"";
      refresh();
    }
    tabs.querySelectorAll("button[data-panel]").forEach(b=>b.onclick=()=>{
      setMoreOpen(false);
      if(b.dataset.panel==="matrix")env.detail=[];
      go(b.dataset.panel);
    });
    async function refresh(){
      window.MatrixFlow.stop(env);
      controller?.abort();
      env.closeAnalysis?.();env.closeAnalysis=null;
      const task=++seq,mode=env.mode;
      if(mode==="coding")return coding.refresh();
      controller=new AbortController();
      const valid=()=>root.isConnected&&seq===task;
      add.disabled=true;
      host.innerHTML='<div class="ev-note" role="status">正在读取本项目的研究记录…</div>';
      try{
        if(mode==="matrix"){
          return window.MatrixFlow.screen(env,({catalog,matrix})=>{
            if(!valid())return;
            const cat=env.cat=catalogMaps(catalog);
            add.disabled=false;
            add.onclick=()=>go("output");
            if(!caseChoices(cat).length||!cat.codes.length){
              const needCase=!caseChoices(cat).length;
              host.innerHTML=`<div class="empty-state">${needCase?"先新建案例，关联需要比较的摘录。":"先给一条原句赋码，再比较案例。"}
              ${btn("start",needCase?"去案例与属性":"去原句编码","secondary")}</div>`;
              one(host,"start").onclick=()=>go(needCase?"case":"coding");
              return;
            }
            env.matrix=matrix;matrixView(env);
          });
        }
        const cat=catalogMaps(await post(scope,"catalog",{},controller.signal));
        if(!valid())return;
        env.cat=cat;
        if(mode==="exchange"){
          window.ExchangeUI.mount(env,controller.signal);
        }else if(mode==="tidy"){
          const data=await post(scope,"tidy/catalog",{},controller.signal);
          if(!valid())return;
          if(data.serial!==cat.serial)throw new StudioProblem("码本有变化，请重新读取。");
          window.CodeTidy.mount(env,data,controller.signal);
        }else if(mode==="ai"){
          const info=await post(scope,"ai/list",{},controller.signal);
          if(!valid())return;
          if(info.serial!==cat.serial)throw new StudioProblem("研究记录已变化，请重新读取。");
          add.disabled=false;
          env.closeAnalysis=window.QualitativeAI.mount(env,add,info);
        }else if(mode==="diagram"){
          const data=await post(scope,"diagram/list",{serial:cat.serial},controller.signal);
          if(!valid())return;
          add.disabled=false;
          window.DiagramUI.mount(env,data,add,controller.signal);
        }else if(["event","contest","argument","output"].includes(mode)){
          const index=await post(scope,"process",{},controller.signal);
          if(!valid())return;
          if(index.serial!==cat.serial)throw new StudioProblem("研究记录已变化，请重新读取。");
          env.index=index;
          add.disabled=false;
          if(mode==="output")window.AnalysisFindings.mount(env,add);
          else if(mode==="argument")window.ArgumentUI.mount(env,add,controller.signal);
          else window.AnalysisProcess.mount(env,add);
        }else{
          add.disabled=false;
          add.onclick=()=>edit(scope,cat,mode,null,id=>go(mode,id));
          recordsView(env);
        }
      }catch(e){
        if(!valid())return;
        host.innerHTML=`<div role="alert">${esc(issueMessage(e))}</div><div class="qa-row">
        ${btn("again","重新读取","secondary")}${mode==="matrix"?btn("clear","重置比较条件"):""}</div>`;
        one(host,"again").onclick=refresh;
        if(one(host,"clear"))one(host,"clear").onclick=()=>{env.detail=[];env.pin=null;env.query={};env.chart="matrix";refresh();};
      }
    }
    const observer=new ResizeObserver(()=>{
      if(!root.isConnected){observer.disconnect();return;}
      if(env.mode==="matrix"&&!env.detail.length&&host.querySelector(".qc-matrix"))matrixView(env);
    });
    observer.observe(host);
    return {refresh,resume:()=>env.mode==="coding"?coding.resume():refresh(),
      returnLabel:()=>env.mode==="coding"?null:env.mode==="tidy"?"← 返回码本整理":env.mode==="matrix"&&env.detail.length?"← 返回矩阵明细":"← 返回"+labels[env.mode],
      destroy(){document.removeEventListener("click",onDocClick);document.removeEventListener("keydown",onDocKey);window.MatrixFlow.stop(env);env.closeAnalysis?.();observer.disconnect();controller?.abort();seq++;}};
  }
  window.ResearchComparison={mount,itemActions,connectItem,
    ui:{catalogMaps,queryDialog,matrixView,detail,newDialog,option,options,checks,checked,pickItems,quote,linkClicks,recordLink,writable,counts,units,describeQuery}};
})();
