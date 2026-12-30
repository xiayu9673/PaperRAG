/* Studio research evidence. No text is stored by the browser. */
(() => {
  "use strict";
  const natures = ["待分","理论依据","经验事实","受访者陈述","政策依据","其他"];
  const roles = ["待判","支持","反例","限定","背景"];
  const editions = {text:"原文",pdf:"电子 PDF",scan:"识别稿",original:"原始转录",confirmed:"忠实校对稿",snapshot:"网页快照"};
  const endpoint = "/api/evidence/";
  const request = (action, data, signal) => api(endpoint + action, {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data), signal
  });
  const scopeOf = ({project,space_id,generation}) => ({project,space_id,generation});
  const projectName = p => p ? formatProjectName(p) : "仅文献";
  const opt = (key,label,chosen) => `<option value="${esc(key)}" ${chosen===key?"selected":""}>${esc(label)}</option>`;
  const options = (values,v) => values.map(x=>opt(x,x,v)).join("");
  const topicsMenu = (entries,v) => entries.filter(t=>!t.parent_id).map(t=>
    opt(t.id,t.title,v)+entries.filter(c=>c.parent_id===t.id).map(c=>opt(c.id,"　↳ "+c.title,v)).join("")).join("");
  const btn = (id,text,kind="ghost") => `<button type="button" id="ev-${id}" class="btn btn-sm btn-${kind}">${text}</button>`;
  const by = id => $("ev-"+id);
  const errorText = e => issueMessage(e) || "未能完成这项操作，请重试。";
  const header = (title,body,footer) => `<header class="ev-between"><h2>${esc(title)}</h2>
    <button type="button" class="icon-btn" aria-label="关闭" title="关闭" data-dismiss>✕</button></header>
    <div class="ev-dialog-body modal-form">${body}</div><div role="alert" class="ev-error"></div>
    <footer class="ev-controls">${footer}</footer>`;

  function dialog(title,body,footer="") {
    const d = document.createElement("dialog");
    d.className = "ev-dialog";
    d.setAttribute("aria-label",title);
    d.innerHTML = header(title,body,footer);
    const focus = document.activeElement;
    d.querySelector("[data-dismiss]").onclick = () => d.close();
    d.onclose = () => {d.remove(); if (focus?.isConnected) focus.focus({preventScroll:true});};
    document.body.appendChild(d);
    d.showModal();
    return d;
  }

  function handle(button, fn) {
    button.onclick = async event => {
      const d = button.closest("dialog");
      const status = d?.querySelector(".ev-error");
      if (status) status.textContent="";
      button.disabled=true;
      try { await fn(event); }
      catch(e) {
        if (status && d.open) status.textContent=errorText(e);
        else toast(errorText(e),"error");
      } finally { if (button.isConnected) button.disabled=false; }
    };
  }

  function fields(item={}) {
    return `<div class="ev-fields">
      <label>材料性质<select id="ev-nature">${options(natures,item.nature)}</select></label>
      <label>主题<input id="ev-themes" value="${esc((item.themes||[]).join("，"))}" placeholder="多个主题用逗号分隔"></label></div>
      <label>研究备忘<textarea id="ev-memo" rows="3" maxlength="8000">${esc(item.memo)}</textarea></label>`;
  }
  function values() {
    return {nature:by("nature").value,themes:by("themes").value.split(/[,，]/).map(s=>s.trim()).filter(Boolean),memo:by("memo").value};
  }
  function selection(node) {
    const sel=window.getSelection();
    if (!node || !sel?.rangeCount || sel.isCollapsed) return "";
    const range=sel.getRangeAt(0);
    if (!node.contains(range.startContainer) || !node.contains(range.endContainer)) return "";
    return sel.toString();
  }

  async function capture(ref, hint="", proof="", supersedes_id="", coding=false, onSaved=null) {
    const project=ref.kb==="primary" ? ref.project : active()?currentProject():state.selectedProject || "";
    const source={kb:ref.kb,source_project:ref.kb==="primary"?project:"",rel_path:ref.relative_path,
      edition:ref.edition || "",review_version:ref.review_version || "",segment_id:ref.segment_id || "",
      page:ref.page || 1, expected:ref.expected||"", hint:Array.from(hint).length<=16000?hint:""};
    const d=dialog(coding?"选取原句并编码":"保存摘录",`
      <div id="ev-target">${esc(projectName(project))} · ${esc(ref.relative_path.split("/").pop())}</div>
      <div class="ev-between"><strong id="ev-at">正在核对来源…</strong>
        <div class="ev-controls">${btn("prev","上一处")}<input aria-label="页或段序号" id="ev-index" type="number" min="1">
        <span id="ev-total"></span>${btn("next","下一处")}</div></div>
      <label>选择连续原句<textarea id="ev-text" rows="7" readonly spellcheck="false"></textarea></label>
      <div class="ev-between"><span class="ev-note" id="ev-range"></span>${btn("all","选中整段")}</div>
      ${window.Qualitative?'<details class="qa-capture"><summary>编码</summary><div class="qa-picker"></div></details>':""}
      <label>归入问题或论点<select id="ev-place"></select></label>
      <details><summary>材料性质、主题和备忘</summary>${fields()}</details>`,
      btn("this-doc","本篇摘录")+btn("save",coding?"保存并编码":"保存摘录","primary"));
    let current, opened, token=0;
    const area=by("text"), save=by("save");
    save.disabled=true;
    const disabled = busy => {
      for(const key of ["prev","index","next","all"]) by(key).disabled=busy;
      save.disabled=busy;
    };
    disabled(true);
    const update=()=>{
      if (!d.open || !current) return;
      const selected=area.value.slice(area.selectionStart,area.selectionEnd);
      by("range").textContent=selected.trim() ? "已选 "+Array.from(selected).length+" 字" :
        current.ambiguous ? "原句出现多次，请按位置重选。" :
        current.unmatched ? "选区未对应到单一原文段。请核对位置并分段选择。" :
        current.edition==="pdf"&&!area.value.trim()?"本页没有可选文字，请到识别全文中摘录。":"拖选文字或使用 Shift 和方向键";
      save.disabled=!selected.trim();
    };
    async function load(unit) {
      const seq=++token;
      disabled(true);
      by("at").textContent="正在核对来源…";
      const r=await request("prepare",{...scopeOf(opened),...source,...(unit===undefined?{}:
        {unit,hint:"",expected:current.source_rev})});
      if (!d.open || seq!==token) return;
      current=r;
      disabled(false);
      by("at").textContent=[r.label,r.speaker,r.location].filter(Boolean).join(" · ");
      by("index").max=r.total;
      by("index").value=r.unit+1;
      by("total").textContent="/ "+r.total;
      by("prev").disabled=r.unit===0;
      by("next").disabled=r.unit+1>=r.total;
      if(unit===undefined) by("nature").value=r.nature;
      area.value=r.text;
      by("all").disabled=!area.value.trim();
      area.focus();
      const points=Array.from(r.text);
      // A second occurrence is safe to preselect only on the unchanged, identified turn.
      if(unit===undefined && ref.selected && source.hint){
        const {pos,body}=ref.selected;
        const end=pos+Array.from(source.hint).length;
        if(body===r.text && points.slice(pos,end).join("")===source.hint){
          r.start=pos;r.stop=end;r.ambiguous=false;
        }else{
          r.start=r.stop=0;r.unmatched=true;
        }
      }
      area.setSelectionRange(points.slice(0,r.start).join("").length,points.slice(0,r.stop).join("").length);
      if (r.start) area.scrollTop=Math.max(0,area.scrollHeight*r.start/points.length-area.clientHeight/2);
      update();
    }
    try {
      opened=await request("open",{project});
      if (!d.open) return;
      if (project && getPrimaryProjectObj(project)?.is_external_mount) by("target").textContent+=" · 挂载只读，摘录保存在本机";
      if(project && project!==state.selectedProject) by("target").textContent+=" · 将保存到来源项目";
      by("place").innerHTML=opt("","暂不归类")+topicsMenu(opened.topics,"");
      if(onSaved)by("this-doc").hidden=true;
      handle(by("this-doc"),()=>{
        d.close();
        closeDocDrawer();
        if (project && project!==state.selectedProject) selectPrimaryProject(project);
        showSource(ref.kb,ref.relative_path);
      });
      const codingData=window.Qualitative?.linkCapture(d,scopeOf(opened),area,coding);
      await load();
      if(!d.open)return;
      by("prev").onclick=()=>load(current.unit-1).catch(report);
      by("next").onclick=()=>load(current.unit+1).catch(report);
      by("index").onchange=()=>load(by("index").valueAsNumber-1).catch(report);
      by("index").onkeydown=e=>{if(e.key==="Enter")e.target.blur();};
      by("all").onclick=()=>{area.focus();area.select();update();};
      area.onselect=area.onkeyup=area.onmouseup=update;
      handle(save,async()=>{
        const start=Array.from(area.value.slice(0,area.selectionStart)).length;
        const exact=area.value.slice(area.selectionStart,area.selectionEnd);
        if(!exact.trim()) throw new StudioProblem("请先选择要保存的原句。");
        const topic=opened.topics.find(t=>t.id===by("place").value);
        const assignments=codingData?.();
        const result=await request("items",{...scopeOf(opened),...values(),coding:assignments,ticket:current.ticket,
          start,stop:start+Array.from(exact).length, exact,proof,supersedes_id,
          topic_id:topic?.id,statement_rev:topic?.statement_rev});
        if(!d.open)return;
        d.close();
        if(onSaved){
          await onSaved({id:result.id,valid:true,title:ref.relative_path,location:current.location,quote:exact});
          return;
        }
        if(assignments){
          toast(result.added.length?"已保存原句，新增 "+result.added.length+" 个编码。":"该句已使用所选编码，原判断保留。","success");
          if(active()&&workspace)workspace.refresh();
          else if(active())refresh(false,result.id);
          return;
        }
        toast(result.reused?"这处原句已保存，原用途和备忘保留。":"已保存到研究证据 · "+projectName(project),"success");
        if(result.reused || supersedes_id) {
          closeDocDrawer();
          if (project && project!==state.selectedProject) selectPrimaryProject(project);
          jump({id:result.id});
        } else if (active()) { if(workspace) workspace.refresh(); else refresh(); }
      });
    } catch(e) { report(e); }
    function report(e) {
      if(!d.open)return;
      d.querySelector(".ev-error").textContent=errorText(e);
      by("at").textContent="未能读取这一处";
      if(current) { by("index").disabled=false; by("index").value=current.unit+1; }
    }
  }

  // Keep controls out of the legacy backend until it serves this module.
  $("nav-search").insertAdjacentHTML("afterend",`<button class="nav-pill" id="nav-evidence" data-view="evidence">
    <svg class="nav-icon" aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5">
    <path d="M5 3h10v14l-5-3-5 3zM8 7h4M8 10h3"/></svg><span>研究证据</span></button>`);
  $("nav-evidence").onclick=()=>{analysis=false;switchView("evidence");};
  $("view-search").insertAdjacentHTML("afterend",`<section id="view-evidence" class="view hidden" aria-label="研究证据"></section>`);
  const view=$("view-evidence");
  const active=()=>state.activeView==="evidence";
  const post=(action,body={},signal)=>request(action,{...scope,...body},signal);
  let scope=null, topics=[], filters={}, selected="", entries=[], compare=[], sequence=0, controller, next;
  let analysis=false, workspace=null, drawerCapture=null;
  let returnToList=false, jumpTo=null, literatureOnly=false, lastProject="";
  let researchReturn=null;
  const currentProject=()=>literatureOnly?"":state.selectedProject||"";
  function jump(opts){
    analysis=false;
    jumpTo=opts;
    switchView("evidence");
  }
  // Use the same verified coordinates for the evidence list and the coding dialog.
  function canReviewPrivacy(context,item,proof){
    return !!(window.PrivacyUI && context.project && item.kb==="primary" &&
      proof.valid && item.selector.segment_id && ["original","confirmed"].includes(item.edition));
  }
  function reviewPrivacy(context,item,proof){
    if(!canReviewPrivacy(context,item,proof)||context.project!==state.selectedProject)return;
    const sel=item.selector;
    return window.PrivacyUI.open(context.project,item.relative_path,
      {edition:item.edition,segment:sel.segment_id,start:sel.start,stop:sel.stop,exact:item.exact,rev:item.source_rev});
  }
  function showSource(kb,rel){
    jump({filters:{kb,relative_path:rel.replace(/\.(?:ocr|oxr)\.md$/,".pdf")}});
  }

  function attach(doc,hit,options) {
    const tools=document.createElement("div");
    tools.id="ev-drawer";
    tools.className="ev-controls";
    tools.innerHTML=btn("excerpt","保存摘录","secondary")+
      (window.Qualitative?btn("code","编码","secondary"):"")+btn("back",analysis?(workspace?.returnLabel?.()||"← 返回编码"):"← 返回证据");
    const tabs=document.querySelector(".drawer-tabs");
    const fsBtn=$("btn-drawer-fullscreen");
    if (fsBtn && fsBtn.parentElement === tabs) tabs.insertBefore(tools, fsBtn);
    else tabs.appendChild(tools);
    by("back").hidden=!active();
    by("back").onclick=closeDocDrawer;
    by("excerpt").hidden=!!options?.record;
    by("excerpt").onmousedown=e=>e.preventDefault();
    if(by("code")){
      by("code").hidden=by("excerpt").hidden;
      by("code").onmousedown=e=>e.preventDefault();
      by("code").onclick=()=>startCapture(true);
    }
    by("excerpt").onclick=()=>startCapture(false);
    function startCapture(coding){
      const tab=document.querySelector(".drawer-tab.active")?.dataset.tab;
      const ocr=tab==="ocr";
      const pane=$("drawer-tab-"+tab);
      const pdfSel=(tab==="preview" && window.PaperReader?.getSelectionText?.()) || "";
      const hint=pdfSel || selection(pane.querySelector(".matched-passage") || pane.querySelector(".text-preview") || pane);
      const f=(tab==="preview" && doc.focus) || {};
      const readerPage=(tab==="preview" && window.PaperReader?.getCurrentPage?.()) || 0;
      const ref={kb:doc.kb,project:doc.project,relative_path:ocr?doc.derived_text_rel_path:doc.relative_path,
        page:readerPage || f.page || Number(doc.raw_url.split("#page=")[1]) || 1, segment_id:f.segment_id,
        edition:f.review_version?"confirmed":"",review_version:f.review_version};
      const match=pane.querySelector(".matched-passage mark")?.textContent;
      capture(ref,hint || match || "","","",coding);
    };
    drawerCapture=options?.record ? null : startCapture;
    if(options?.evidence){
      const {item,proof}=options.evidence;
      const reading=document.createElement("div");
      reading.className="ev-reading";
      reading.innerHTML=`<strong>${esc(proof.label)} · ${esc(proof.location)}</strong><p>${esc(proof.before)}<mark>${esc(item.exact)}</mark>${esc(proof.after)}</p>`;
      $("drawer-tab-preview").prepend(reading);
      requestAnimationFrame(()=>reading.querySelector("mark")?.scrollIntoView({block:"center"}));
    }
  }

  function leave(){
    workspace?.destroy?.();
    workspace=null;
    sequence++;
    controller?.abort();
    view.replaceChildren();
    entries=[];
    compare=[];
  }
  async function enter(){
    const target=jumpTo;
    jumpTo=null;
    const resume=researchReturn;
    researchReturn=null;
    if(lastProject!==state.selectedProject)literatureOnly=false;
    lastProject=state.selectedProject;
    const project=currentProject();
    const reset=project!==scope?.project || target;
    if(reset){filters=target?.filters || {}; selected=target?.id || "";}
    leave();
    const seq=sequence;
    const hasMore = Boolean(project && (window.ResearchUI || window.PrivacyUI || window.ConsistencyUI));
    const consLabel = project && window.ConsistencyUI ? window.ConsistencyUI.label(project) : "";
    view.innerHTML=`<header class="view-header"><div class="view-header-lead"><div class="view-title-line"><span class="breadcrumb">${esc(projectName(project))}</span><h1>研究证据</h1></div></div><div class="header-actions">
      ${btn("new","新建问题","ghost")}
      ${btn("write","写作预览","primary")}
      ${hasMore ? `<div class="rv-menu-wrap" id="ev-more-wrap">
        <button type="button" class="icon-btn rv-more-btn${consLabel.startsWith("返回") ? " has-badge" : ""}" id="ev-more-btn" aria-haspopup="menu" aria-expanded="false" aria-label="更多研究工具" title="更多研究工具（论文研究、跨访谈核对、脱敏副本）">
          <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
            <circle cx="3" cy="8" r="1.4" /><circle cx="8" cy="8" r="1.4" /><circle cx="13" cy="8" r="1.4" />
          </svg>
        </button>
        <div class="sidebar-popover rv-more-menu hidden" id="ev-more-menu" role="menu" aria-label="更多研究工具">
          ${project && window.ResearchUI ? '<button type="button" class="popover-item" role="menuitem" id="ev-research" disabled>论文研究</button>' : ""}
          ${project && window.ConsistencyUI ? `<button type="button" class="popover-item" role="menuitem" id="ev-consistency">${esc(consLabel)}</button>` : ""}
          ${project && window.PrivacyUI ? `<button type="button" class="popover-item" role="menuitem" id="ev-privacy">生成脱敏副本</button>` : ""}
        </div>
      </div>` : ""}</div></header>
      <div class="ev-toolbar"><select id="ev-topic" aria-label="研究问题和论点"></select>
      <input type="search" id="ev-search" aria-label="搜索摘录" placeholder="搜原句、主题或备忘" maxlength="256">
      ${btn("filter","筛选","secondary")}${btn("check","复核出处")}</div>
      <div id="ev-tools" class="ev-controls"></div><div role="status" id="ev-message"></div>
      <div id="ev-layout"><section id="ev-list" aria-label="摘录列表"></section>
      <section aria-label="摘录详情" id="ev-detail"></section></div>`;
    if(window.Qualitative){
      by("write").insertAdjacentHTML("beforebegin",btn("qa","质性分析","secondary"));
      by("qa").disabled=true;
    }
    const setEvMoreOpen = open => {
      const m = by("more-menu"), b = by("more-btn");
      if (!m || !b) return;
      const next = Boolean(open);
      m.classList.toggle("hidden", !next);
      b.setAttribute("aria-expanded", String(next));
    };
    if (by("more-btn")) {
      by("more-btn").onclick = e => {
        e.stopPropagation();
        setEvMoreOpen(by("more-menu")?.classList.contains("hidden"));
      };
    }
    by("write").disabled=by("new").disabled=true;
    by("message").textContent="正在打开研究记录…";
    try{
      const opened=await request("open",{project});
      if(seq!==sequence||!active())return;
      if(!reset && opened.space_id!==scope.space_id){filters={};selected="";}
      scope=scopeOf(opened);
      if(by("research")){
        by("research").disabled=false;
        by("research").onclick=()=>{
          setEvMoreOpen(false); by("more-btn")?.focus();
          window.ResearchUI.open({...scope},projectName(project),()=>refresh());
        };
        if(resume && !target && resume.context.project===scope.project &&
           resume.context.space_id===scope.space_id && resume.context.generation===scope.generation)resume.show();
      }
      if(by("privacy"))by("privacy").onclick=()=>{setEvMoreOpen(false);by("more-btn")?.focus();window.PrivacyUI.open(project);};
      if(by("consistency"))by("consistency").onclick=()=>{setEvMoreOpen(false);by("more-btn")?.focus();window.ConsistencyUI.open(project);};
      topics=opened.topics;
      if(analysis&&window.Qualitative){
        workspace=window.Qualitative.mount(view,scope,projectName(project),
          ()=>{analysis=false;enter();},id=>jump({filters:{id},id}));
        return;
      }
      if(by("qa")){
        by("qa").disabled=false;
        by("qa").onclick=()=>{analysis=true;enter();};
      }
      by("search").value=filters.q || "";
      by("new").disabled=by("write").disabled=false;
      by("new").onclick=()=>topicDialog();
      by("write").onclick=writing;
      by("filter").onclick=filterDialog;
      by("check").onclick=checkAll;
      by("topic").onchange=()=>{
        const v=by("topic").value;
        filters.topic_id=v==="unfiled"?"":v;
        filters.unfiled=v==="unfiled";
        compare=[];
        refresh();
      };
      let timer;
      by("search").oninput=event=>{
        clearTimeout(timer);
        const node=event.target;
        timer=setTimeout(()=>{if(node.isConnected){filters.q=node.value.trim();refresh();}},200);
      };
      await refresh(false,selected);
    }catch(e){if(active()&&seq===sequence)message(e);}
  }

  function message(e) {
    by("message").innerHTML=`<span class="ev-warn">${esc(errorText(e))}</span> ${btn("retry","重新打开") }`;
    by("retry").onclick=enter;
  }
  function controls(){
    by("topic").innerHTML=opt("","全部摘录")+opt("unfiled","未整理")+topicsMenu(topics,filters.topic_id);
    by("topic").value=filters.unfiled?"unfiled":filters.topic_id||"";
    const t=topics.find(t=>t.id===filters.topic_id);
    const filtersOn=[filters.since,filters.nature,filters.role,editions[filters.edition],filters.theme,filters.relative_path?.split("/").pop(),filters.id?"单条摘录":""].filter(Boolean);
    by("tools").innerHTML=(t?btn("manage",t.parent_id?"编辑论点":"编辑问题")+
      (t.parent_id?"":btn("claim","＋ 添加论点"))+btn("gap","记录缺口")+
      (t.memo?`<details><summary>研究备忘</summary><p>${esc(t.memo)}</p></details>`:""):"")+
      (filtersOn.length?`<span class="ev-note">${esc(filtersOn.join(" · "))}</span>${btn("reset","清除筛选")}`:"")+
      (compare.length?btn("compare","对照 "+compare.length+"/2","secondary")+btn("clear","取消选择"):"");
    if(t){
      by("manage").onclick=()=>topicDialog(t);
      if(by("claim"))by("claim").onclick=()=>topicDialog(null,t);
      by("gap").onclick=openAddGlobalGapModal;
    }
    if(by("reset"))by("reset").onclick=reset;
    if(compare.length){
      by("compare").disabled=compare.length!==2;
      handle(by("compare"),compareDialog);
      by("clear").onclick=()=>{compare=[];controls();renderEntries();};
    }
  }
  function reset(){
    filters={};compare=[];by("search").value="";refresh();
  }
  async function refresh(append=false, wanted=""){
    if (!active() || !scope || scope.project!==currentProject())return;
    const seq=++sequence;
    controller?.abort();
    controller=new AbortController();
    const list=by("list");
    const top=list.scrollTop;
    if(!append){
      entries=[];
      list.innerHTML="";
      by("detail").replaceChildren();
      by("layout").classList.remove("ev-show");
    }
    by("message").textContent="正在读取摘录…";
    try{
      const res=await post("query",{filters,cursor:append?next:null},controller.signal);
      if(seq!==sequence||!active())return;
      entries=entries.concat(res.items);
      next=res.cursor;
      topics=res.topics;
      controls();
      by("message").textContent=`${res.sources} 份资料 · ${res.total} 条摘录`;
      by("layout").classList.toggle("ev-empty",!entries.length);
      if(!entries.length){
        list.innerHTML=`<div class="empty-state">${Object.values(filters).some(Boolean)?"没有匹配的摘录。":"在原文或访谈中选好一句话，点「保存摘录」。"}
        ${btn("start",Object.values(filters).some(Boolean)?"清除筛选":"去检索原文","secondary")}</div>`;
        by("start").onclick=Object.values(filters).some(Boolean)?reset:()=>switchView("search");
        return;
      }
      selected=entries.some(i=>i.id===(wanted||selected))?wanted||selected:entries[0].id;
      renderEntries();
      list.scrollTop=append?top:0;
      await detail(selected,!!wanted);
    }catch(e){if(seq===sequence&&active())message(e);}
  }

  function renderEntries(){
    const list=by("list");
    list.innerHTML=entries.map((i,n)=>{
      const use=i.uses.find(u=>u.topic_id===filters.topic_id);
      return `<div class="ev-entry" data-selected="${i.id===selected}">
        <input aria-label="选取第 ${n+1} 条对读" type="checkbox" ${compare.includes(i.id)?"checked":""}>
        <button type="button" data-index="${n}" aria-pressed="${i.id===selected}">
        <span class="ev-between"><strong>${esc(i.title_snapshot)}</strong>
        ${use?roleText(use):""}</span><span class="ev-snippet">${esc(i.exact)}</span>
        <span class="ev-note">${esc(editions[i.edition])} · ${esc(i.selector.location)}</span>
        ${i.paper_uses?.length?`<span class="ev-note">论文判断 ${i.paper_uses.length} 条 · ${esc(i.paper_uses[0].title)}</span>`:""}
        ${i.status&&!i.status.valid?'<span class="ev-warn">待核对</span>':""}</button></div>`;
    }).join("")+(next?btn("more","再看 50 条"):"");
    list.querySelectorAll(".ev-entry").forEach((el,n)=>{
      const item=entries[n];
      el.querySelector("button").onclick=()=>detail(item.id,true);
      el.querySelector("input").onchange=e=>{
        if(e.target.checked && compare.length>=2){e.target.checked=false;toast("每次选两条进行对照。");return;}
        compare=e.target.checked?[...compare,item.id]:compare.filter(x=>x!==item.id);
        controls();
      };
    });
    if(next)by("more").onclick=()=>refresh(true);
  }
  const roleText=u=>`<b class="ev-role" data-use="${esc(u.role)}">${esc(u.role)}${u.pending?" · 待复核":""}</b>`;


  let detailSeq=0;
  async function detail(id,show=false){
    const slot=by("detail"), num=++detailSeq, seq=sequence;
    selected=id;
    by("list").querySelectorAll(".ev-entry").forEach((el,n)=>{
      const chosen=entries[n]?.id===id;
      el.dataset.selected=String(chosen);
      el.querySelector("button").setAttribute("aria-pressed",String(chosen));
    });
    slot.textContent="正在核对原句与出处…";
    if(show)by("layout").classList.add("ev-show");
    try{
      const {item:i,proof:p}=await post("resolve",{id});
      if(!slot.isConnected||num!==detailSeq||seq!==sequence)return;
      slot.scrollTop=0;
      const sel=i.selector;
      const paperUses=i.paper_uses||entries.find(row=>row.id===id)?.paper_uses||[];
      const ref={kb:i.kb,project:i.kb==="primary"?scope.project:"",relative_path:i.relative_path};
      slot.innerHTML=`<div class="ev-between">${btn("list-back","← 摘录列表")}
        <strong>${esc(i.title_snapshot)}</strong>${btn("source","回到原文")}</div>
        <div class="ev-note">${esc(editions[i.edition])} · ${esc(p.location||sel.location)} · E-${esc(id.slice(0,10).toUpperCase())}</div>
        ${p.snapshot_url?`<details><summary>采集来源</summary><p>${esc(p.snapshot_url)}</p></details>`:""}
        ${!p.valid?`<p class="ev-warn">待核对 · ${esc(p.reason)}</p>`:""}
        <blockquote>${esc(i.exact)}</blockquote>
        <div id="ev-comparisons" hidden></div>
        <div class="ev-controls">
        ${p.valid?btn("copy","复制摘录及出处","secondary"):""}
        ${canReviewPrivacy(scope,i,p)?btn("privacy-here","在脱敏稿中核对"):""}
        ${sel.segment_id?btn("listen","对照与回听"):""}
        ${window.Qualitative?btn("item-code","编码","secondary"):""}
        ${p.scan_hit&&!p.valid?btn("scan","核对影印页"):""}
        ${p.available_proof&&!p.valid?btn("recheck","关联新核验","secondary"):""}
        ${!p.valid&&!p.scan_hit?btn("again","重新选句"):""}
        </div>
        ${p.before!==undefined?`<details class="ev-context"><summary>查看上下文</summary>
        <p>${esc(p.before)}<mark>${esc(i.exact)}</mark>${esc(p.after)}</p></details>`:""}
        ${p.corrected?`<details><summary>对照原始转录</summary><p>${esc(p.original_speaker)}　${esc(p.original)}</p>
        <p>忠实校对稿　${esc(p.speaker)}　${esc(p.corrected)}</p></details>`:""}
        ${paperUses.length?`<section class="ev-section" id="ev-paper-uses"><strong>已确认的论文判断</strong>
          ${paperUses.map(u=>`<div class="ev-link">${roleText(u)}　${esc(u.title)}
            <p>${esc(u.statement)}</p><div class="ev-note">${esc([u.book,u.topic,u.work,u.paragraph&&"段落 "+u.paragraph,u.note_id&&"注 "+u.note_id].filter(Boolean).join(" · "))}</div>
          </div>`).join("")}</section>`:""}
        <div class="ev-between ev-section"><strong>用于哪些问题或论点</strong>${btn("use","＋ 添加用途","secondary")}</div>
        ${i.uses.map((u,n)=>`<div class="ev-link"><div class="ev-between">
          <button type="button" class="ev-go" data-topic="${n}">${esc(u.title)} ↗</button>
          <button type="button" class="ev-go" data-edit="${n}">${roleText(u)} · 编辑</button></div>
          ${u.reason?`<p>${esc(u.reason)}</p>`:""}</div>`).join("")||'<span class="ev-note">还未归入问题。</span>'}
        ${i.conflicts.map((c,n)=>`<div class="ev-section"><strong>矛盾证据</strong>
          <p>${esc(c.note)}</p><div class="ev-controls"><button class="btn btn-sm" data-pair="${n}">对读两条</button>
          <button class="btn btn-sm btn-ghost" data-unlink="${n}">解除标记</button></div></div>`).join("")}
        <div class="ev-section ev-between"><span>${esc([i.nature,...i.themes].join(" · "))}</span>
          ${btn("edit","分类与备忘")}</div>${i.memo?`<p>${esc(i.memo)}</p>`:""}
        <details><summary>更多操作</summary><div class="ev-note">版本 ${esc(i.source_rev.slice(0,10))} · 保存于 ${esc(new Date(i.created_at).toLocaleString())}</div>
        ${btn("delete","删除摘录")}</details>`;
      if(by("item-code"))by("item-code").onclick=()=>window.Qualitative.itemDialog(
        scope,id,()=>refresh(false,id),()=>detail(id,true));
      by("list-back").onclick=()=>{
        by("layout").classList.remove("ev-show");
        by("list").querySelector('[aria-pressed=true]')?.focus();
      };
      if(window.ConsistencyUI && scope.project && i.kb==="primary"){
        const context=scopeOf(scope),host=by("comparisons");
        api("/api/consistency/origins",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({...context,item_id:id})}).then(({links})=>{
          if(!host?.isConnected||seq!==sequence||num!==detailSeq||!links.length)return;
          host.hidden=false;
          for(const link of links){
            const b=document.createElement("button");b.className="btn btn-sm btn-ghost";b.type="button";
            b.textContent="查看原话对 · "+link.label;
            b.onclick=()=>window.ConsistencyUI.open(context.project,"",{...link,space:context.space_id});
            host.append(b);
          }
        }).catch(()=>{if(host?.isConnected){host.hidden=false;host.textContent="未能回查关联记录，请重新打开摘录。"}});
      }
      if(by("privacy-here"))by("privacy-here").onclick=()=>reviewPrivacy(scope,i,p);
      by("source").onclick=()=>openDocDrawer(i.kb,ref.project,ref.relative_path,"preview",
            p.valid?p.page:0,null,p.valid?{evidence:{item:i,proof:p}}:null);
      if(by("listen"))by("listen").onclick=()=>{
        returnToList=true;
        window.openReview(ref.project,ref.relative_path,p.valid?sel.segment_id:"");
      };
      if(by("copy"))handle(by("copy"),async()=>{
        const data=await post("copy",{id,rev:i.rev});
        if(slot.isConnected&&selected===id) await copyPlainText(data.text,"已复制摘录及出处");
      });
      if(by("again"))by("again").onclick=()=>{
        if(i.edition==="confirmed"){by("listen").click();return;}
        if(sel.suffix)ref.relative_path=ref.relative_path.slice(0,-4)+sel.suffix;
        capture(ref,i.exact,"",i.id);
      };
      if(by("scan"))handle(by("scan"),async()=>{
        const hit=p.scan_hit, record=await scanRequest(hit,"get");
        if(slot.isConnected&&selected===id) await openDocDrawer(i.kb,ref.project,ref.relative_path,"preview",
          p.available_proof?.page||record.first,null,{returnHit:hit,record,editing:p.available_proof,initialQuote:i.exact});
      });
      if(by("recheck"))handle(by("recheck"),async()=>{
        if(await confirmAction("关联这条已核实引文？",i.exact+"\n"+p.available_proof.label,"确认关联")){
          await post("recheck",{id,rev:i.rev,proof:p.available_proof.token,confirmed:true});
          await refresh(false,id);
        }
      });
      by("edit").onclick=()=>editDialog(i);
      by("use").onclick=()=>useDialog(i);
      handle(by("delete"),()=>remove({kind:"item",id,rev:i.rev}));
      slot.querySelectorAll("[data-edit]").forEach(b=>b.onclick=()=>useDialog(i,i.uses[b.dataset.edit]));
      slot.querySelectorAll("[data-topic]").forEach(b=>b.onclick=()=>{
        filters={topic_id:i.uses[b.dataset.topic].topic_id};by("search").value="";refresh(false,id);
      });
      slot.querySelectorAll("[data-pair]").forEach(b=>handle(b,()=>{
        const c=i.conflicts[b.dataset.pair];
        return compareDialog(null,[c.left_id,c.right_id]);
      }));
      slot.querySelectorAll("[data-unlink]").forEach(b=>handle(b,()=>remove({kind:"conflict",...i.conflicts[b.dataset.unlink]})));
      if(show && by("list-back").offsetWidth)by("list-back").focus({preventScroll:true});
    }catch(e){if(slot.isConnected&&num===detailSeq&&seq===sequence){
      slot.innerHTML=`<p class="ev-warn">${esc(errorText(e))}</p>${btn("reload","返回并刷新") }`;
      by("reload").onclick=enter;
    }}
  }

  async function remove(body,d){
    const seq=sequence;
    const r=await post("removal/preview",body);
    if(seq!==sequence||!active())return;
    const titles={use:"从此问题或论点移除？",item:"删除整条摘录？",topic:"删除问题或论点？",conflict:"解除矛盾标记？"};
    const note=body.kind==="item"?"原件保持不变。摘录和备忘将被删除。":"原文摘录将保留。";
    if(!await confirmAction(titles[body.kind],`${note}涉及 ${r.uses} 条用途和 ${r.conflicts} 处分歧。${r.paper_uses?"另有 "+r.paper_uses+" 条论文记录关联此摘录。记录保留，相关出处需重新核对。":""}${r.coding?"还会删除 "+r.coding+" 份赋码记录及其历史。":""}${r.cases||r.notes?"将解除 "+r.cases+" 个案例和 "+r.notes+" 篇研究备忘的原句关联，已写的备忘保留。":""}${r.process||r.snapshots?"另有 "+r.process+" 条事件或解释、"+r.snapshots+" 份快照使用这句话。历史判断保留，此句不能再回查或导出。":""}${r.panels?"还有 "+r.panels+" 轮独立编码引用本条，删除后不能再交付或采纳。已下载的编码页无法收回。":""}${r.diagrams?"另有 "+r.diagrams+" 张关系图引用此句，需重新核对。":""}${r.arguments?"另有 "+r.arguments+" 个研究命题引用该句，相关判断将标为待复核。":""}${r.tasks?"涉及 "+r.tasks+" 个 AI 分析任务。任务中已交回的建议和摘引仍保留，需要时请一并删除任务。":""}`,"确认"))return;
    await post("removal/confirm",{ticket:r.ticket});
    d?.close();
    if(body.kind==="topic"){filters.topic_id="";compare=[];}
    if(body.kind==="item"){compare=compare.filter(k=>k!==body.id);selected="";}
    await refresh(false,selected);
  }
  function topicDialog(t,parent,forItem){
    const label=parent||t?.parent_id?"论点":"研究问题";
    const d=dialog(t?"编辑"+label:"新建"+label,`
      ${parent?`<span class="ev-note">${esc(parent.title)}</span>`:""}
      <label>${label}<input id="ev-title" maxlength="200" value="${esc(t?.title)}"></label>
      <label>研究备忘<textarea id="ev-description" maxlength="8000" rows="4">${esc(t?.memo)}</textarea></label>
      ${t?'<span class="ev-note">修改标题后，需要重新核对这项判断下的原有用途。</span>':""}`,
      (t?btn("drop","删除"):"")+btn("commit","保存","primary"));
    by("title").focus();
    if(t)handle(by("drop"),()=>remove({kind:"topic",id:t.id,rev:t.rev},d));
    handle(by("commit"),async()=>{
      const r=await post("topics",{id:t?.id,rev:t?.rev,parent_id:parent?.id,
        title:by("title").value,memo:by("description").value});
      const title=by("title").value;
      d.close();
      if (forItem) {
        topics.push({id:r.id,title,parent_id:null,statement_rev:1,rev:1});
        controls();
        d.addEventListener("close",()=>{if(active())useDialog(forItem);},{once:true});
        return;
      }
      if (!t && !filters.topic_id && entries.length) {
        filters={};by("search").value="";
        toast("已新建"+label+"。在摘录详情中添加用途。","success");
      } else filters={topic_id:r.id};
      compare=[];
      by("search").value="";
      await refresh();
    });
  }
  function editDialog(i){
    const d=dialog("分类与备忘",fields(i),btn("commit","保存","primary"));
    handle(by("commit"),async()=>{
      await post("edit",{id:i.id,rev:i.rev,...values()});
      d.close();
      await refresh(false,i.id);
    });
  }
  function useDialog(i,u){
    const available=topics.filter(t=>u?t.id===u.topic_id:!i.uses.some(link=>link.topic_id===t.id));
    if(!available.length){
      topicDialog(null,null,i);
      return;
    }
    const d=dialog(u?"编辑用途":"添加用途",`<label>研究问题或论点
      <select id="ev-destination" ${u?"disabled":""}>${available.map(t=>opt(t.id,(t.parent_id?"论点 · ":"")+t.title,
       u?.topic_id||filters.topic_id)).join("")}</select></label>
      <label>这条摘录的用途<select id="ev-role">${options(roles,u?.role)}</select></label>
      <label>判断理由<textarea id="ev-reason" rows="4" maxlength="8000">${esc(u?.reason)}</textarea></label>`,
      (u?btn("drop","移除这处用途"):"")+btn("commit",u?.pending?"已复核，保存":"保存","primary"));
    if(u)handle(by("drop"),()=>remove({kind:"use",item_id:i.id,topic_id:u.topic_id,rev:u.rev},d));
    handle(by("commit"),async()=>{
      const t=topics.find(t=>t.id===by("destination").value);
      await post("uses",{topic_id:t.id,item_id:i.id,rev:u?.rev,statement_rev:t.statement_rev,
        role:by("role").value,reason:by("reason").value});
      d.close();
      await refresh(false,i.id);
    });
  }

  function filterDialog(){
    const d=dialog("筛选摘录",`<label>材料性质<select id="ev-kind">${opt("","不限")+options(natures,filters.nature)}</select></label>
      <label>用途<select id="ev-role">${opt("","不限")+options(roles,filters.role)}</select></label>
      <label>主题<input id="ev-theme" value="${esc(filters.theme)}" placeholder="输入一个主题"></label>
      <label>自此日期起保存<input type="date" id="ev-since" value="${esc(filters.since)}"></label>
      <label>来源版本<select id="ev-version">${opt("","不限")+Object.entries(editions).map(([k,v])=>opt(k,v,filters.edition)).join("")}</select></label>`,
      (state.selectedProject?btn("literature",literatureOnly?"回到当前项目":"查看仅文献空间"):"")+
      btn("clear-filters","清除全部")+btn("apply","应用筛选","primary"));
    if(by("literature"))by("literature").onclick=()=>{d.close();literatureOnly=!literatureOnly;enter();};
    by("clear-filters").onclick=()=>{d.close();reset();};
    by("apply").onclick=()=>{
      Object.assign(filters,{since:by("since").value,role:by("role").value,nature:by("kind").value,theme:by("theme").value.trim(),edition:by("version").value});
      d.close();compare=[];refresh();
    };
  }

  async function compareDialog(event,ids=compare.slice()){
    const seq=sequence;
    const rows=await Promise.all(ids.map(id=>post("resolve",{id})));
    if(seq!==sequence||!active())return;
    const [a,b]=rows.map(x=>x.item);
    const shared=a.uses.filter(u=>b.uses.some(v=>v.topic_id===u.topic_id)&&!a.conflicts.some(
       c=>c.topic_id===u.topic_id && [c.left_id,c.right_id].includes(b.id)));
    const d=dialog("对照两条摘录",`<div class="ev-pair">${rows.map(({item,proof})=>`<section>
      <strong>${esc(item.title_snapshot)}</strong>
      <p class="ev-note">${esc(proof.valid?proof.location:proof.reason)}</p>
      <p>${esc(proof.before)}<mark>${esc(item.exact)}</mark>${esc(proof.after)}</p></section>`).join("")}</div>
      ${shared.length?`<label>共同问题或论点<select id="ev-shared">${shared.map(u=>opt(u.topic_id,u.title,filters.topic_id)).join("")}</select></label>
      <label>争议事实、时间与对象<textarea rows="3" id="ev-difference"></textarea></label>`:
      '<span class="ev-note">两条摘录归入同一问题或论点后，可标记尚未记录的矛盾。</span>'}`,
      shared.length?btn("mark","标记为矛盾证据","primary"):"");
    d.classList.add("ev-wide");
    if(shared.length)handle(by("mark"),async()=>{
      await post("conflicts",{topic_id:by("shared").value,left_id:a.id,right_id:b.id,note:by("difference").value});
      d.close();compare=[];refresh(false,a.id);
    });
  }

  async function checkAll(){
    const d=dialog("复核出处",`<div role="status" id="ev-done">正在复核…</div><div id="ev-invalid"></div>`,btn("stop","停止"));
    const current={...filters};
    const abort=new AbortController();
    d.addEventListener("close",()=>abort.abort());
    let done=0, total=0, invalid=0, cursor=null;
    by("stop").onclick=()=>abort.abort();
    try{
      do{
        const result=await post("query",{filters:current,cursor,verify:true},abort.signal);
        if(!d.open)return;
        total=result.total;
        for(const item of result.items){
          done++;
          if(item.status.valid)continue;
          invalid++;
          const link=document.createElement("button");
          link.className="ev-go";
          link.textContent=item.title_snapshot+" · "+item.exact.slice(0,34)+"　"+item.status.reason;
          link.onclick=()=>{d.close();jump({filters:{id:item.id},id:item.id});};
          by("invalid").appendChild(link);
        }
        by("done").textContent=`已复核 ${done}/${total} 条 · 待核对 ${invalid} 条`;
        cursor=result.cursor;
      }while(cursor && d.open);
    }catch(e){
      if(d.open) by("done").textContent=`${abort.signal.aborted?"已停止":errorText(e)} · 已复核 ${done} 条${total?"，剩余 "+(total-done)+" 条":""}`;
    }
    if(d.open){by("stop").textContent="关闭";by("stop").onclick=()=>d.close();}
  }

  function writing(){
    const topic=topics.find(t=>t.id===filters.topic_id);
    const subset=compare.filter(id=>entries.some(i=>i.id===id));
    const restricted=Object.entries(filters).some(([k,v])=>k!=="topic_id" && v);
    const d=dialog("写作预览",`
      <div class="ev-between"><strong>${esc(projectName(scope.project))} · ${esc(topic?.title||"项目内全部摘录")}</strong>
      <label class="ev-toggle"><input id="ev-reasons" type="checkbox">附判断理由</label></div>
      <label>输出范围<select id="ev-output-scope">
        <option value="full">${topic?"当前问题或论点":"整个项目"} · 包含全部用途和反例</option>
        ${restricted?'<option value="filtered">仅当前筛选结果</option>':""}
        ${subset.length?`<option value="selected">仅勾选的 ${subset.length} 条</option>`:""}
      </select></label>
      <div class="ev-warn" id="ev-caution"></div>
      <p class="ev-note">一手资料显示来源代号，原句仍可能含身份信息。私人备忘不导出。</p>
      <details id="ev-access"><summary>授权只读 MCP 查询</summary>
        <p>在助手的 MCP 设置中使用下方命令，首次调用 list_evidence 后输入助手显示的连接码。只读连接仅返回下列摘录的编号、性质、用途和出处。助手对话可能保留查询结果。已有通用连接的权限不会改变。</p>
        <code>paper-rag-evidence --port ${esc(location.port||"8765")}</code>
        <p>授权空闲 30 分钟后失效。备忘、判断理由、相邻段落和录音均不提供。</p>
        <label>本次连接码<input id="ev-code" autocomplete="off" maxlength="10"></label>
        <label class="ev-toggle"><input type="checkbox" id="ev-allow">同时允许读取下列原句</label>
        <div class="ev-controls">${btn("grant","确认授权此范围","secondary")}${btn("revoke","撤销本项目全部授权")}</div>
        <div id="ev-access-status" role="status"></div>
      </details>
      <div id="ev-summary" role="status"></div><div id="ev-preview"></div>`,
      btn("retry-preview","重新核对")+btn("text","复制清单")+btn("md","Markdown","secondary")+btn("docx","导出 Word","primary"));
    let seq=0,ticket;
    const refreshPreview=async()=>{
      const requestNo=++seq;
      ticket=null;
      by("summary").textContent="正在逐份复核来源和版本…";
      by("preview").replaceChildren();
      d.querySelector(".ev-error").textContent="";
      for(const key of ["grant","text","md","docx"]) by(key).disabled=true;
      try{
        const mode=by("output-scope").value;
        by("caution").textContent=mode==="full"?(restricted||subset.length?"当前预览包含列表筛选或勾选范围之外的摘录。":""):
          "本次只列所选范围，可能漏掉反例。纳入的摘录仍会列出该范围内的各项用途。";
        const data=await post("output/preview",{topic_id:topic?.id,reasons:by("reasons").checked,
          filters:mode==="filtered"?filters:undefined, ids:mode==="selected"?subset:undefined});
        if(!d.open || requestNo!==seq)return;
        by("summary").textContent=`可输出 ${data.rows.length} 条摘录 · 跳过 ${data.skipped.length} 项`;
        by("preview").innerHTML=data.skipped.map(r=>`<div class="ev-warn">${esc(r.code)} · ${esc(r.reason)}</div>`).join("")+
          data.rows.map(r=>`<article><strong>${esc(r.code)} · ${esc(r.nature)}</strong>
            <blockquote>${esc(r.quote)}</blockquote>
            <span class="ev-note">${esc([r.title,r.edition,r.location,"版本 "+r.version].join(" · "))}</span>
            ${r.uses.map(u=>`<p>${roleText(u)}　${esc(u.title)}${u.reason?"<br>研究者判断　"+esc(u.reason):""}</p>`).join("")}
            </article>`).join("");
        ticket=data.ticket;
        for(const key of ["grant","text","md","docx"]) by(key).disabled=!data.rows.length;
      }catch(e){if(d.open&&requestNo===seq)by("summary").textContent=errorText(e);}
    };
    by("output-scope").onchange=()=>{
      by("allow").checked=false;
      by("code").value="";
      refreshPreview();
    };
    by("reasons").onchange=refreshPreview;
    by("retry-preview").onclick=refreshPreview;
    by("access").ontoggle=async()=>{
      if(!by("access")?.open)return;
      try{
        const {active}=await post("sessions");
        if(d.open)by("access-status").textContent="已授权连接 "+active+" 个";
      }catch(e){if(d.open)by("access-status").textContent=errorText(e);}
    };
    handle(by("grant"),async()=>{
      const result=await post("grant",{ticket,code:by("code").value,confirmed:true,quotes:by("allow").checked});
      if(!d.open)return;
      by("code").value="";
      by("access-status").textContent="已授权 "+result.count+" 条"+(by("allow").checked?"，含原句。":"，不含原句。");
      by("allow").checked=false;
    });
    handle(by("revoke"),async()=>{
      await post("revoke");
      if(d.open)by("access-status").textContent="已撤销本项目所有证据连接。";
    });
    for(const fmt of ["md","docx","text"])handle(by(fmt),async()=>{
      if(!ticket)return;
      if(fmt==="text"){
        const data=await post("output/render",{ticket,fmt});
        if(d.open)await copyPlainText(data.text,"写作清单已复制");
        return;
      }
      const resp=await fetch(endpoint+"output/render",{method:"POST",headers:{"Content-Type":"application/json",
        "X-PaperRAG-Library":document.documentElement.dataset.library},body:JSON.stringify({...scope,ticket,fmt})});
      if(!resp.ok)throw requestError(await resp.json().catch(()=>null),"POST");
      const blob=await resp.blob();
      if(!d.open)return;
      const a=document.createElement("a");
      const url=URL.createObjectURL(blob);
      a.href=url;
      a.download="研究摘录."+fmt;
      a.click();
      if(!window.paperRagNativeDownloads)setTimeout(()=>URL.revokeObjectURL(url),30000);
    });
    refreshPreview();
  }

  const back=document.createElement("button");
  back.type="button";
  back.className="btn btn-sm btn-ghost hidden";
  back.textContent="← 返回证据";
  back.onclick=()=>switchView("evidence");
  $("view-cleaning").prepend(back);

  document.addEventListener("click", e => {
    const m = by("more-menu"), b = by("more-btn");
    if (m && !m.classList.contains("hidden") && !e.target?.closest?.("#ev-more-wrap")) {
      m.classList.add("hidden");
      b?.setAttribute("aria-expanded", "false");
    }
  });
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape" || !active()) return;
    const m = by("more-menu"), b = by("more-btn");
    if (m && !m.classList.contains("hidden")) {
      e.stopPropagation();
      m.classList.add("hidden");
      b?.setAttribute("aria-expanded", "false");
      b?.focus();
    }
  });

  window.EvidenceUI={
    fromComparison(topic,id){literatureOnly=false;jump({filters:{topic_id:topic},id});},
    attach,capture,enter,leave,
    captureCurrent(coding){ drawerCapture?.(Boolean(coding)); },
    updateNav(){ $("nav-evidence").classList.toggle("active",active()); },
    detach(){ drawerCapture=null; by("drawer")?.remove(); },
    dialog,editions,canReviewPrivacy,reviewPrivacy,
    listenFromResearch(context,source,show){
      if(!active() || context.project!==currentProject() || context.space_id!==scope?.space_id ||
         context.generation!==scope.generation || !getPrimaryProjectObj(context.project))
        throw new StudioProblem("资料项目已变化，请重新打开研究本。");
      researchReturn={context,show};
      returnToList=true;
      window.openReview(context.project,source.relative_path,source.segment_id);
    },
    impact: project=>request("impact",{project}),
    switchTo(name){
      if(name!=="evidence"){analysis=false;leave();literatureOnly=false;}
      if(!["cleaning","evidence"].includes(name)||state.selectedProject!==scope?.project)researchReturn=null;
      if(name!=="cleaning" || state.selectedProject!==scope?.project)returnToList=false;
      back.textContent=researchReturn?"← 返回论文研究":"← 返回证据";
      back.classList.toggle("hidden",!returnToList);
    },
    onClose(){
      drawerCapture=null;
      by("drawer")?.remove();
      if(active()&&workspace)workspace.resume();
      else if(active()&&selected&&by("detail"))detail(selected,true);
    }
  };
})();
