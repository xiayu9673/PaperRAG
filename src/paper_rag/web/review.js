/* Transcript review and local playback. Only the separate transcription dialog can send audio. */
(() => {
  "use strict";
  const layout = $("review-layout");
  const turns = $("review-segments");
  const queue = $("review-queue");
  const audio = $("review-audio");
  let comparisonAnchor=null;
  const kinds = {entity:"专名", speaker:"发言人", number:"数字与时间", format:"标点与断句",
    fold:"折叠片段", fact:"事实旁注", listen:"建议回听", text:"文字修正"};
  const names = {original:"原始转录稿", corrected:"忠实校对稿", readable:"易读整理稿", history:"修改记录"};
  const decisions = {pending:"待核对", approved:"已接受", rejected:"未采用",unverified:"已阅，未核实"};
  // Only format folders. Numbered filenames and all API paths must stay exact.
  const displayPath = raw => {
    const parts=String(raw||"").split("/"), file=parts.pop();
    return [formatSubKbName(parts.join("/")),file].filter(Boolean).join(" / ");
  };
  const policyPath = path => formatSubKbName(path).split("/").slice(0,-1).some(s=>s.trim()==="政策与档案");
  const supports = path => !policyPath(path) && /\.(txt|md|markdown|docx|srt|vtt|json)$/i.test(path) && !/\.(snapshot|ocr|oxr)\.md$/i.test(path);
  const compact = (s, n=110) => s?.length > n ? s.slice(0,n) + "…" : s || "";
  const post = (action, body, progress=null) => api("/api/review/" + action, {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body),
  }, progress);
  const error = msg => new StudioProblem(msg);
  const byId = id => doc?.segments.find(s => s.id === id);
  const PAGE_SIZE = 40;
  let project="", projectIdentity, rel="", files=[], doc=null, view="original", target="", selected="";
  let filter="pending", type="", queueHidden=false, turnFilter="all", generation=0, saving=false;
  let requested=null, search="", panels=null, compactFiles=false;
  let policyCount=0;
  let pendingListening=new Set();
  const isListenTurn = s => Boolean(
    s && (pendingListening.has(s.id) || (s.annotations || []).some(a => a.type === "listen") ||
      /\[待核\]/.test(`${s.corrected || ""} ${s.readable || ""} ${s.original || ""}`))
  );
  const moreBtn = $("review-more-btn");
  const moreMenu = $("review-more-menu");
  function closeTurnMenus() {
    turns.querySelectorAll(".rv-turn-menu:not(.hidden)").forEach(m => m.classList.add("hidden"));
    turns.querySelectorAll(".rv-turn.rv-menu-open").forEach(el => el.classList.remove("rv-menu-open"));
    turns.querySelectorAll('[data-turn-more][aria-expanded="true"]').forEach(b => b.setAttribute("aria-expanded", "false"));
  }
  function setMoreMenuOpen(open) {
    if (!moreMenu || !moreBtn) return;
    const next = Boolean(open);
    if (next) closeTurnMenus();
    moreMenu.classList.toggle("hidden", !next);
    moreBtn.setAttribute("aria-expanded", String(next));
  }
  function syncMoreMenuState() {
    const hasDoc = Boolean(doc);
    const canWrite = writable();
    hide("review-import", !canWrite);
    $("review-export").disabled = !hasDoc;
    $("review-publish").disabled = !project;
    const classifyBtn = $("review-classify");
    if (classifyBtn) {
      classifyBtn.classList.toggle("hidden", !hasDoc || !canWrite);
      classifyBtn.disabled = !hasDoc || !canWrite || saving;
      classifyBtn.textContent = rel.includes("/") ? "更改所属子库" : "选择子库";
    }
    const consBtn = $("review-consistency");
    if (consBtn) {
      const showCons = hasDoc && Boolean(window.ConsistencyUI);
      consBtn.classList.toggle("hidden", !showCons);
      consBtn.disabled = !showCons;
      if (showCons) consBtn.textContent = window.ConsistencyUI.label(project);
    }
    const privBtn = $("review-privacy");
    if (privBtn) {
      const showPriv = hasDoc && Boolean(window.PrivacyUI);
      privBtn.classList.toggle("hidden", !showPriv);
      privBtn.disabled = !showPriv;
    }
    const evalBtn = $("review-evaluate");
    if (evalBtn) {
      const showEval = hasDoc && !doc.stale && Boolean(window.ReviewEvaluation);
      evalBtn.classList.toggle("hidden", !showEval);
      evalBtn.disabled = !showEval;
      if (showEval) evalBtn.textContent = window.ReviewEvaluation.label(scope());
    }
    $("review-start").disabled = !hasDoc || Boolean(doc?.stale);
    $("review-history").disabled = !project;
    if (moreBtn) {
      const hasNotice = Boolean(
        job?.review_pending ||
        (evalBtn && !evalBtn.classList.contains("hidden") && evalBtn.textContent.startsWith("返回")) ||
        (consBtn && !consBtn.classList.contains("hidden") && consBtn.textContent.startsWith("返回"))
      );
      moreBtn.classList.toggle("has-badge", hasNotice);
    }
  }
  const projectInfo=()=>state.overview?.primary?.projects?.find(p=>p.project===project);
  const writable=()=>!!projectInfo() && !projectInfo().read_only;
  const scope = () => ({project, rel_path:rel, version:doc?.version});
  const current = n => generation===n && state.activeView==="cleaning" && state.selectedProject===project;
  const sameDraft = base => base.project===project && project===state.selectedProject &&
    base.rel_path===rel && !!doc && base.version===doc.version && state.activeView==="cleaning";
  const query = (root, selector) => root.querySelector(selector);
  const row = (title, value) => `<dt>${esc(title)}</dt><dd>${esc(value)}</dd>`;
  const closeBtn = `<button class="btn btn-ghost" type="button" onclick="closeModal()">关闭</button>`;
  const hide = (id, flag=true) => $(id).classList.toggle("hidden", flag);
  const shortBtn = (attr, label, disabled=false) =>
    `<button class="btn btn-xs btn-ghost" type="button" ${attr} ${disabled?"disabled":""}>${esc(label)}</button>`;
  function notice(message, retry) {
    const box = $("review-notice");
    hide("review-notice", !message);
    box.innerHTML = message ? `<span>${esc(message)}</span>
      ${retry ? shortBtn("data-retry", "重试") : ""}
      <button class="icon-btn" type="button" aria-label="关闭提示">✕</button>` : "";
    if (message) {
      query(box,".icon-btn").onclick = () => notice("");
      if (retry) query(box,"[data-retry]").onclick = retry;
    }
  }
  function report(err, container) {
    if (container) {
      if (container.isConnected) fieldIssue(container,err);
      return;
    }
    notice(issueMessage(err));
  }
  const modal = (title, body, setup, wide=false) =>
    openModal(title,`<form class="modal-form rv-form">${body}</form>`, root => {
      const form = query(root, ".rv-form");
      form.reviewScope = scope();
      form.onsubmit = e => e.preventDefault();
      setup(form);
    },{wide});

  async function guarded(btn, run, form=null) {
    if (btn.disabled) return;
    btn.disabled=true;
    const text=btn.textContent;
    btn.textContent="请稍候…";
    form?.querySelector(".field-issue")?.remove();
    try { await run(); }
    catch(err) { report(err,form); }
    finally { if(btn.isConnected) {btn.textContent=text; btn.disabled=false;} }
  }

  const smallReview=window.matchMedia("(max-width:780px)");
  const navToggle=$("review-nav-toggle");
  function navigation(open,returnFocus=false){
    const next=Boolean(open && smallReview.matches && state.activeView==="cleaning");
    document.querySelector(".app-shell").classList.toggle("rv-nav-open",next);
    navToggle.setAttribute("aria-expanded",String(next));
    $("view-cleaning").inert=next;
    if(next)$("review-nav-return").focus();
    else if(returnFocus)navToggle.focus();
  }
  navToggle.onclick=()=>navigation(true);
  $("review-nav-return").onclick=$("review-nav-shade").onclick=()=>navigation(false,true);
  $("nav-cleaning").addEventListener("click",()=>{
    if(navToggle.getAttribute("aria-expanded")==="true")navigation(false,true);
  });
  smallReview.addEventListener("change",()=>navigation(false));

  function leave() {
    navigation(false);
    if(document.querySelector("#modal-body .rv-decisions"))closeModal();
    comparisonAnchor=null;
    setMoreMenuOpen(false);
    closeTurnMenus();
    window.ReviewEvaluation?.leave();
    selectionButton.classList.add("hidden");
    generation++;
    watchSeq++;
    clearTimeout(pollTimer);
    stopPlayer();
    requested=null;
    compactFiles=false;
  }
  window.openReview = (projectName,path,segmentId,comparison=null) => {
    if (!projectName) return;
    if (state.overview && !getPrimaryProjectObj(projectName))
      return toast("这份访谈的项目已移走或改名，请重新选择。","error");
    closeDocDrawer();
    state.selectedProject = projectName;
    localStorage.setItem(SAVED_PROJECT_KEY, projectName);
    requested = {project:projectName,path,segmentId,comparison};
    switchView("cleaning");
  };

  async function refresh() {
    const gen=++generation;
    const desired=requested?.project===state.selectedProject ? requested : null;
    requested=null;
    if (project !== state.selectedProject || projectIdentity !== projectRef(state.selectedProject)) {
      project=state.selectedProject;
      projectIdentity=projectRef(project);
      rel="";
      search="";
      policyCount=0;
      recentEdit=null;
      watchSeq++;
      clearTimeout(pollTimer);
      resetDoc();
      empty("正在读取访谈稿列表…");
      files=[];
      $("review-files").innerHTML="";
      setJob(null);
    }
    $("review-breadcrumb").textContent = project ? formatProjectName(project) : "";
    $("review-breadcrumb").title = $("review-breadcrumb").textContent;
    $("review-glossary").disabled=!project;
    hide("review-transcribe",!writable());
    $("review-history").textContent="执行记录";
    setMoreMenuOpen(false);
    syncMoreMenuState();
    notice("");
    if (!project) {
      renderFiles();
      return empty("先在左侧一手资料库新建项目，或只读挂载已有的访谈资料目录。");
    }
    watchJob();
    try {
      const list=await post("list",{project});
      if (!current(gen)) return;
      policyCount=list.policy_count || 0;
      files=list.files.filter(f=>supports(f.rel_path));
      const path=desired?.path || rel;
      const chosen=files.find(f=>f.rel_path===path);
      if (!files.length) {
        resetDoc();
        renderFiles();
        return empty("这个项目还没有访谈稿。支持 Word（.docx）、TXT、Markdown、SRT、VTT 和转写 JSON。政策与档案仅作已核验参考。", true);
      }
      if (!chosen && desired?.path) notice("当前项目里找不到这份访谈稿，请核对文件位置。");
      await openFile(chosen || files[0], desired?.segmentId,chosen && desired?.comparison);
    } catch (err) {
      if (current(gen)) {
        resetDoc();
        empty("暂时无法读取访谈资料。");
        notice(issueMessage(err), refresh);
      }
    }
  }

  function resetDoc() {
    if(document.querySelector("#modal-body .rv-decisions"))closeModal();
    comparisonAnchor=null;
    setMoreMenuOpen(false);
    closeTurnMenus();
    window.ReviewEvaluation?.leave();
    stopPlayer();
    doc=null; target=""; selected="";
    pendingListening.clear();
    recentDecision=null;
    turns.replaceChildren();
    selectionButton.classList.add("hidden");
    view="original"; filter="pending"; type=""; queueHidden=false; turnFilter="all";
    queue.innerHTML="";
    hide("review-queue");
    hide("review-player");
    $("review-reader-head").innerHTML="";
    syncMoreMenuState();
  }
  function empty(message, link=false) {
    turns.innerHTML = `<div class="rv-empty"><strong>${esc(message)}</strong>
      ${link ? `<button class="btn btn-secondary" type="button" data-browse>打开本项目资料</button>` : ""}</div>`;
    if (link) query(turns,"[data-browse]").onclick=()=>openBrowserScope("primary",project,"");
  }
  function renderFiles() {
    const box=$("review-files");
    const counts=new Map();
    for (const file of files) counts.set(file.title,(counts.get(file.title)||0)+1);
    const fileTitle=f=>counts.get(f.title)>1 ? f.rel_path.split("/").pop() : f.title || displayPath(f.rel_path);
    const list=files.map(f=>`<button type="button" data-file="${esc(f.rel_path)}" ${[f.title,f.rel_path].join(" ").toLowerCase().includes(search.toLowerCase())?"":"hidden"} aria-pressed="${rel===f.rel_path}" title="${esc(displayPath(f.rel_path))}">
      <strong>${esc(fileTitle(f))}</strong><small>${esc(formatSubKbName(f.rel_path.split("/").slice(0,-1).join("/")) || "未归类")}</small>
      <small class="rv-indicator">${f.stale?"原件已变更":[f.confirmed?"已确认":"",
        f.pending?f.pending+" 条待核对":"",f.unverified?f.unverified+" 条已阅未核":"",
        f.retained_listen?f.retained_listen+" 条待回听":""].filter(Boolean).join(" · ") ||
        (f.total?`已检查 ${f.checked}/${f.total} 段`:"未开始")}</small></button>`).join("");
    box.innerHTML = `<div class="rv-line"><strong>访谈稿 · ${files.length}</strong><button type="button" class="icon-btn" aria-label="收起访谈稿" data-hide-files>✕</button></div>
      ${files.length>5?`<input type="search" placeholder="查找文件" aria-label="查找访谈稿" value="${esc(search)}" />`:""}
      <div class="rv-file-list">${list || '<small>未找到访谈稿</small>'}</div>`;
    const input=query(box,"input");
    if(input) input.oninput=()=> {
      search=input.value;
      for(const btn of box.querySelectorAll("[data-file]")) btn.hidden=!btn.textContent.concat(btn.dataset.file).toLowerCase().includes(search.toLowerCase());
    };
    query(box,"[data-hide-files]").onclick=()=>showFiles(false);
    box.querySelectorAll("[data-file]").forEach(btn=>btn.onclick=()=>{
      const f=files.find(item=>item.rel_path===btn.dataset.file);
      if (compactWidth.matches) showFiles(false);
      if (f) openFile(f);
    });
    query(box,'[aria-pressed="true"]')?.scrollIntoView({block:"nearest"});
    showFiles(compactWidth.matches ? compactFiles : panels!==false, false);
  }
  const compactWidth=window.matchMedia("(max-width:1220px)");
  compactWidth.addEventListener("change",()=>{
    compactFiles=false;
    if(state.activeView==="cleaning") showFiles(!compactWidth.matches && panels!==false,false);
  });
  function showFiles(show, remember=true) {
    if (remember) {
      if(compactWidth.matches) compactFiles=show;
      else panels=show;
    }
    layout.classList.toggle("with-files",show);
    const toggleBtn=$("review-files-toggle");
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", String(show));
      toggleBtn.title = show ? "收起访谈稿列表" : `切换访谈稿（共 ${files.length} 份）`;
    }
  }

  async function openFile(f, segmentId,comparison=null) {
    const gen=++generation;
    comparisonAnchor=null;
    const change=rel!==f.rel_path || !doc;
    if (change) {
      rel=f.rel_path;
      resetDoc();
      empty("正在读取访谈稿…");
    }
    renderFiles();
    try {
      const next=await post("open",{project,rel_path:rel});
      if (!current(gen)) return;
      const changedVersion=doc && doc.version!==next.version;
      if (changedVersion || next.stale) stopPlayer();
      doc=next;
      pendingListening=new Set(doc.proposals.filter(p=>p.lane==="listen").map(p=>p.segment_id));
      if (recentDecision && !doc.proposals.some(p=>p.undo_group===recentDecision.decision_group))recentDecision=null;
      if (change || changedVersion) {
        const hasApprovedClean = next.proposals.some(
          p => p.status === "approved" && p.type !== "fact" && p.type !== "listen"
        );
        view = next.confirmed || hasApprovedClean ? "corrected" : "original";
        target = next.segments[0]?.id;
        filter = "pending"; selected = ""; queueHidden = false; turnFilter = "all";
      }
      if(segmentId && byId(segmentId)) target=segmentId;
      if(!["pending","approved","rejected","all"].includes(filter) && !next.decision_counts?.[filter]) {
        filter=doc.pending?"pending":"all";
        type="";
        selected="";
      }
      const eligible=next.proposals.filter(matchesFilter);
      if (!eligible.some(p=>String(p.id)===selected)) {
        const first=(segmentId && eligible.filter(p=>p.segment_id===segmentId).at(-1)) || eligible[0];
        selected=first?String(first.id):"";
        if(first && !segmentId) target=first.segment_id;
      }
      if (!byId(target)) target=next.segments[0]?.id;
      Object.assign(f,{checked:doc.checked,total:doc.total,pending:doc.pending,stale:doc.stale,confirmed:doc.confirmed,
        unverified:doc.decision_counts.unverified,retained_listen:doc.decision_counts.retained_listen});
      syncMoreMenuState();
      hide("review-player",!!doc.stale);
      renderFiles();
      if(comparison && !doc.stale && byId(segmentId)){
        selected="";target=segmentId;
        const {source,end,unit}=comparison;
        const confirmed=source.edition==="confirmed";
        view=confirmed && doc.confirmed && !doc.dirty ? "corrected":"original";
        const sameVersion=confirmed ? doc.published_id===source.version && !doc.dirty : !doc.confirmed;
        if(sameVersion && byId(segmentId)[view]===unit.text &&
           Array.from(unit.text).slice(end.start,end.stop).join("")===end.exact){
          comparisonAnchor={document:doc,segmentId,view,end};
        }
      }
      renderDocument(true);
      if (!doc.stale && !audio.src) restoreAudio();
      if(comparison && !doc.stale){
        if(!comparisonAnchor){
          notice("当前文稿与核对版不同，未标记原句。请返回跨访谈核对查看冻结版本。");return;
        }
        turns.querySelector(".rv-active .rv-body mark")?.scrollIntoView({block:"nearest"});
        if(comparison.listen)playTurn(byId(segmentId));
      }
    } catch(err) {
      if (!current(gen)) return;
      resetDoc();
      empty("没有读到这份访谈稿。");
      notice(issueMessage(err),()=>openFile(f));
    }
  }

  async function mutate(action, values={}, focus={}, container=null) {
    if (container && (!container.isConnected || (container.reviewScope && !sameDraft(container.reviewScope)))) {
      return report(error("文稿已切换，请在原稿中重新核对。"),container);
    }
    if (!doc || saving) return;
    const gen=generation;
    const button=container?.querySelector('[type="submit"]');
    if (button) button.disabled=true;
    saving=true;
    if (action==="confirm") notice("正在更新本地检索，完成后显示确认版本。");
    try {
      const validate=["decide","decision_apply","decision_undo","confirm","unconfirm"].includes(action);
      const result=await post(action,{...scope(),...(validate?{decision_stamp:doc.decision_stamp}:{}),...values});
      if(!current(gen)) return;
      if(container?.isConnected) closeModal();
      notice("");
      if(action==="decision_apply" && result.decision_group) {
        recentDecision=result;
        recentEdit=null;
      }
      if(action==="decision_undo")recentDecision=null;
      if (focus.filter) { filter=focus.filter; type=""; queueHidden=false; }
      if ("selected" in focus) selected=focus.selected;
      if (focus.view) view=focus.view;
      await openFile(files.find(f=>f.rel_path===rel),focus.target);
      if (action==="propose" && !result.added) notice("这处建议已经记录过，请在核对记录中查看。");
      if (action==="rebase") notice(`重新定位 ${result.added} 条建议，${result.unmatched} 条无法确认位置。原有修改记录仍可导出。`);
      if (action==="confirm" || action==="unconfirm") {
        invalidateFrontendSearchCache();
        toast(action==="confirm" ? "已确认校对稿" : "研究检索已恢复使用原始转录稿","success");
      }
      return result;
    } catch(err) { if(current(gen)) report(err,container); }
    finally { saving=false; if(button) button.disabled=false; }
  }

  const layerNames={file:"当前访谈",project:"本项目",global:"全局通用"};
  const editTypes=["entity","text","number","speaker","format"];
  const learnable=(k,a,b)=>["text","entity","speaker"].includes(k) && a.trim() && b.trim() &&
    !/[\r\n]/.test(a+b) && Math.max(Array.from(a).length,Array.from(b).length)<=100;
  const saveLayers=kind=>`<fieldset class="rv-save-layers">
    <legend>同时加入词表（可选）</legend>
    ${Object.entries(layerNames).filter(([k])=>kind!=="speaker"||k==="file").map(([k,v])=>
      `<label class="inline-check"><input type="checkbox" data-save-term value="${k}"/>${v}</label>`).join("")}
    <small>${kind==="speaker"?"发言人对照仅适用于本稿。":"全局词条可在其他一手项目使用，请勿加入私人身份或敏感信息。"}</small>
  </fieldset>`;
  const layersIn=el=>Array.from(el.querySelectorAll("[data-save-term]:checked"),n=>n.value);
  let recentEdit=null, recentDecision=null;
  const reviewGroups=window.createReviewDecisions({
    post,scope,sameDraft,documentState:()=>doc,displayPath,mutate,guarded,jump:jumpLane,refresh,notice,
    byId,layerNames,closeBtn,kinds,
    canPlay:p=>Boolean(!doc?.stale && p.time && activeAudioSrc()),
    play:s=>{if(!audio.paused && target===s?.id)audio.pause();else if(s)playTurn(s);},
    pause:()=>audio.pause()
  });
  const matchesFilter=p=>reviewGroups.matches(p,filter) && (!type || p.type===type);
  function jumpLane(lane,id=null){
    if(!doc)return;
    filter=lane;
    type="";
    queueHidden=false;
    turnFilter="all";
    const p=doc.proposals.find(item=>matchesFilter(item)&&(id==null||item.id===id));
    selected=p?String(p.id):"";
    if(p)target=p.segment_id;
    view="original";
    renderDocument(true);
    $("review-status")?.focus({preventScroll:true});
  }
  function undoGroup(edit,count){
    const before=scope();
    confirmAction("撤销这次修改",`将一起撤销这次确认的 ${count} 处修改。已有建议恢复之前的状态，新增修正只保留在修改记录中。已加入的词条单独保留。已发布的校对稿需重新确认后才更新检索。`,"撤销修改")
      .then(async ok=>{
        if(!ok || before.project!==project || before.version!==doc?.version)return;
        const result=await mutate("edit_undo",{edit},{target,filter:"pending",selected:""});
        if(result){recentEdit=null;await refresh();toast("已撤销 "+result.changed+" 处修改。","success");}
      });
  }

  function selectedSpan(){
    const sel=window.getSelection();
    if(!sel || !sel.rangeCount || sel.isCollapsed)return null;
    const range=sel.getRangeAt(0);
    const body=range.startContainer.parentElement?.closest(".rv-body");
    if(!body || !turns.contains(body) || !body.contains(range.endContainer))return null;
    const before=range.cloneRange();
    before.selectNodeContents(body);
    before.setEnd(range.startContainer,range.startOffset);
    return {segment:body.closest("[data-segment]").dataset.segment, text:sel.toString(),
      pos:Array.from(before.toString()).length, rect:range.getBoundingClientRect()};
  }
  const selectionButton=document.createElement("button");
  selectionButton.type="button";
  selectionButton.className="btn btn-primary btn-sm rv-edit-selection hidden";
  selectionButton.textContent="编辑选中文字";
  layout.appendChild(selectionButton);
  selectionButton.onmousedown=e=>e.preventDefault();
  function updateSelection(){
    const span=selectedSpan();
    selectionButton.classList.add("hidden");
    if(!span || !doc || doc.stale || !span.text.trim() || state.activeView!=="cleaning" || isModalOpen())return;
    const box=layout.getBoundingClientRect();
    if(span.rect.bottom<box.top || span.rect.top>box.bottom)return;
    selectionButton.style.left=Math.max(6,Math.min(box.width-130,span.rect.left-box.left))+"px";
    selectionButton.style.top=Math.max(4,Math.min(box.height-38,span.rect.top-box.top<40?
      span.rect.bottom-box.top+3:span.rect.top-box.top-36))+"px";
    selectionButton.classList.remove("hidden");
  }
  document.addEventListener("selectionchange",updateSelection);
  turns.addEventListener("scroll",()=>selectionButton.classList.add("hidden"));
  turns.addEventListener("mousedown",e=>{if(e.target.closest("[data-direct]"))e.preventDefault();});
  selectionButton.onclick=()=>{
    const span=selectedSpan(),s=byId(span?.segment);
    if(s)directEdit(s,span);
  };

  // View coordinates differ from original offsets after accepted replacements.
  // Only allow ranges in unchanged text or a single existing correction.
  function toOriginal(s,pos,length){
    let delta=0;
    if(view!=="original"){
      const revisions=doc.proposals.filter(p=>p.segment_id===s.id && p.status==="approved" &&
        ["text","entity","number","format"].includes(p.type) &&
        (p.target==="corrected" || view==="readable" && !s.folded))
        .sort((a,b)=>(a.applied_span?.[0]??a.start)-(b.applied_span?.[0]??b.start));
      for(const p of revisions){
        const [from,to,replacement]=p.applied_span || [p.start,p.end,p.suggestion];
        const left=from+delta, right=left+Array.from(replacement).length;
        if(pos+length<=left)break;
        if(pos>=right){delta+=right-left-(to-from);continue;}
        if(!p.applied_span && pos>=left && pos+length<=right)return {existing:p,within:pos-left};
        throw error("选区跨过了已接受的修改。请分开编辑，或切回原始转录稿选择。");
      }
    }
    return {start:pos-delta};
  }
  function changedPart(before,after){
    const a=Array.from(before),b=Array.from(after);
    let start=0,end=a.length,stop=b.length;
    while(start<end && start<stop && a[start]===b[start])start++;
    while(start<end && start<stop && a[end-1]===b[stop-1]){end--;stop--;}
    if(start===end && start>0)start--;
    else if(start===end){end++;stop++;}
    return {start,length:end-start,suggestion:b.slice(start,stop).join("")};
  }
  function directEdit(s,span=null,p=null,reach="one"){
    if(!s || doc.stale || saving)return;
    selectionButton.classList.add("hidden");
    if(span && span.segment!==s.id)span=null;
    try{
      const range=span && toOriginal(s,span.pos,Array.from(span.text).length);
      if(range?.existing)p=range.existing;
      const whole=!span && !p;
      const initial=p?.type==="listen"?p.original:p?.suggestion??span?.text??
        (s.folded && view==="readable"?s.corrected:s[view]);
      const kind=p && p.type!=="listen"?p.type:"text";
      const draft={base:scope(),s,proposal_id:p?.id,approved:p?.status==="approved",whole,kind,reach,initial,
        original:p?.original??span?.text??initial,start:p?.start??range?.start??0,
        target:p?.target || (view==="readable"?"readable":"corrected"),value:initial,layers:p?.status==="pending" && p.id===Number(selected)?layersIn(queue):[]};
      if(p?.type==="listen")draft.target="corrected";
      editDialog(draft);
    }catch(err){notice(issueMessage(err));}
  }
  function editDialog(d){
    const {s,whole,kind,original,base}=d;
    const reusable=!whole && original.trim() && Array.from(original).length<=100 && !original.includes("\n");
    modal("直接编辑 · "+names[d.target],`
      <small>${esc(displayPath(base.rel_path))} · ${esc(s.location)} ${s.start==null?"":" · "+timestamp(s.start)}</small>
      ${whole?'<small>可以直接改这一段。要查找同类表述或加入词表，请在文稿里先选中对应词句。</small>':
        `<div class="rv-sample">原文　${esc(original)}</div>`}
      <label>修改为<textarea id="review-direct-text" rows="${whole?8:3}" maxlength="120000">${esc(d.value)}</textarea></label>
      ${!whole?`<label>应用范围<select id="review-reach">
        <option value="one">仅当前一处</option>
        <option value="file">本稿相同表述</option>
        ${kind==="speaker"?"":'<option value="project">本项目访谈稿中的相同表述</option>'}
      </select></label>`:""}
      ${reusable && ["speaker","entity","text"].includes(kind)?saveLayers(kind):""}
      <small>只更新工作台文稿，不改原件。${kind==="speaker"?"只匹配发言人标签。":"按原文逐字匹配，不按语义推断。"}</small>
      <div class="modal-footer">${closeBtn}<button type="submit" id="review-direct-next" class="btn btn-primary">保存修改</button></div>`,form=>{
      const field=query(form,"textarea"),range=query(form,"#review-reach"),submit=query(form,"#review-direct-next");
      if(range)range.value=d.reach;
      for(const el of form.querySelectorAll("[data-save-term]"))el.checked=d.layers.includes(el.value);
      const sync=()=>{
        d.value=field.value;d.reach=range?.value||"one";d.layers=layersIn(form);
        submit.textContent=d.reach==="one"?"保存修改":"预览匹配位置";
        submit.disabled=d.value===original || (d.reach==="one" && d.initial!==original && d.value===d.initial && d.approved);
      };
      form.onchange=field.oninput=sync;
      sync();
      field.focus();
      if(!whole)field.select();
      form.onsubmit=e=>{
        e.preventDefault();
        guarded(submit,async()=>{
          if(base.project!==project || doc?.version!==base.version)throw error("文稿已切换，请重新选择。");
          const patch={...base,segment_id:s.id,proposal_id:d.proposal_id,reach:d.reach,type:kind,
            original,start:d.start,suggestion:d.value,target:d.target};
          if(whole){
            const part=changedPart(d.initial,d.value);
            const mapped=toOriginal(s,part.start,part.length);
            if(mapped.existing){
              const p=mapped.existing;
              const where=mapped.within;
              const str=Array.from(p.suggestion);
              Object.assign(patch,{proposal_id:p.id,type:p.type,original:p.original,start:p.start,target:p.target,
                suggestion:str.slice(0,where).join("")+part.suggestion+str.slice(where+part.length).join("")});
            }else{
              patch.start=mapped.start;
              patch.original=Array.from(s.original).slice(patch.start,patch.start+part.length).join("");
              patch.suggestion=part.suggestion;
            }
          }
          if(d.layers.length && !learnable(kind,patch.original,patch.suggestion))
            throw error("词条需要不超过 100 字的单行写法。请调整内容或取消加入词表。");
          const preview=await post("edit_preview",patch);
          if(!form.isConnected)return;
          if(d.reach==="one")await commitEdit(d,preview,[0],form);
          else previewEdits(d,preview);
        },form);
      };
    });
  }
  async function commitEdit(d,preview,selectedRows,form){
    if(d.base.project!==project || doc?.version!==d.base.version)throw error("文稿已切换，请重新选择。");
    const result=await post("edit_apply",{...d.base,ticket:preview.ticket,confirmed:true,selected:selectedRows,save_to:d.layers});
    if(form.isConnected)closeModal();
    if(d.base.project!==project || state.activeView!=="cleaning")return;
    recentDecision=null;
    recentEdit={...result,project,version:d.base.version};
    view=d.target;target=d.s.id;selected="";type="";filter="pending";queueHidden=false;
    await refresh();
    if(project===d.base.project && doc?.version===d.base.version){
      view=d.target;target=d.s.id;renderDocument(true);
    }
  }
  function previewEdits(d,pre){
    const available=pre.items.filter(x=>!x.blocked);
    const picked=new Set(available.filter(x=>x.here && !pre.individual).map(x=>x.slot));
    modal("核对相同表述",`
      <div class="rv-diff"><span>${esc(d.original)}</span><div>${esc(d.value||"删除这段文字")}</div></div>
      <small>查找 ${pre.files} 份访谈，匹配 ${pre.items.length} 处，${pre.items.length-available.length} 处受保护。只改勾选位置，请核对专名、数字和上下文。</small>
      ${pre.excluded.length?`<details><summary>未纳入 ${pre.excluded.length} 份材料</summary>${pre.excluded.map(x=>`<small>${esc(displayPath(x.path))} · ${esc(x.reason)}</small><br>`).join("")}</details>`:""}
      ${d.layers.length?`<small>同时加入词表　${d.layers.map(k=>layerNames[k]).join("、")}</small>`:""}
      <div class="rv-line"><strong data-picked></strong><span>${pre.individual?'<small>请逐处核对并勾选</small>':shortBtn("data-check-all",pre.items.length>80?"全选已显示位置":"全选可用位置")}${shortBtn("data-check-none","清空")}</span></div>
      <div class="rv-edit-list"></div>
      <small>不会覆盖已有决定。确认校对稿后才更新研究检索，也可在「⋯」中批量确认发布。</small>
      <div class="modal-footer">${closeBtn}${shortBtn("data-return-edit","返回修改")}
        <button type="submit" id="review-bulk-apply" class="btn btn-primary">应用所选修改</button></div>`,form=>{
      const host=query(form,".rv-edit-list"),submit=query(form,"#review-bulk-apply");
      let shown=0;
      const stats=()=>{
        query(form,"[data-picked]").textContent=`已选 ${picked.size} 处 · ${new Set([...picked].map(i=>pre.items[i].path)).size} 份`;
        submit.disabled=!picked.size;
      };
      function append(){
        query(host,"[data-more]")?.remove();
        const rows=pre.items.slice(shown,shown+80);shown+=rows.length;
        host.insertAdjacentHTML("beforeend",rows.map(x=>`
          <label class="rv-edit-hit"><input type="checkbox" data-match="${x.slot}" ${picked.has(x.slot)?"checked":""} ${x.blocked?"disabled":""}/>
          <span><small>${[displayPath(x.path),x.location,x.time,x.speaker,x.here?"当前处":"",x.blocked].filter(Boolean).map(esc).join(" · ")}</small>
          ${esc(x.before)}<mark>${esc(d.original)}</mark>${esc(x.after)}</span></label>`).join(""));
        if(shown<pre.items.length){
          host.insertAdjacentHTML("beforeend",shortBtn("data-more","继续查看"));
          query(host,"[data-more]").onclick=append;
        }
      }
      append();stats();
      host.onchange=e=>{
        const n=Number(e.target.dataset.match);
        if(e.target.checked)picked.add(n);else picked.delete(n);
        stats();
      };
      const all=check=>{
        picked.clear();if(check)available.filter(x=>x.slot<shown).forEach(x=>picked.add(x.slot));
        host.querySelectorAll("[data-match]").forEach(el=>el.checked=!el.disabled && check);stats();
      };
      if(!pre.individual)query(form,"[data-check-all]").onclick=()=>all(true);
      query(form,"[data-check-none]").onclick=()=>all(false);
      query(form,"[data-return-edit]").onclick=()=>editDialog(d);
      form.onsubmit=e=>{
        e.preventDefault();
        guarded(submit,()=>commitEdit(d,pre,[...picked],form),form);
      };
    },true);
  }

  function renderDocument(focus=false) {
    if (!doc) return;
    closeTurnMenus();
    recomputeEstimates();
    syncMoreMenuState();
    const listenSegments = doc.segments.filter(isListenTurn);
    const listenCount = listenSegments.length;
    if (turnFilter === "listen" && !listenCount) turnFilter = "all";
    const visibleSegments = turnFilter === "listen" ? listenSegments : doc.segments;
    const rawIdx = visibleSegments.findIndex(s => s.id === target);
    const at = Math.max(0, Math.floor(Math.max(0, rawIdx) / PAGE_SIZE) * PAGE_SIZE);
    const title=files.find(f=>f.rel_path===rel)?.title || displayPath(rel);
    const heads=$("review-reader-head");
    const justSaved=recentEdit?.version===doc.version && doc.proposals.find(
      p=>p.id===recentEdit.current_id && p.status==="approved" && p.history.at(-1)?.edit===recentEdit.edit);
    const confirmPrimary = !doc.confirmed || doc.dirty;
    const filesOpen = layout.classList.contains("with-files");
    heads.innerHTML=`${recentDecision&&!doc.stale?`<div class="rv-edit-saved rv-line" role="status">
      <span>已处理 ${recentDecision.changed} 条 · 接受 ${recentDecision.approved} 条${recentDecision.rejected?" · 未采用 "+recentDecision.rejected+" 条":""}</span>
      <span>${shortBtn("data-undo-recent-decision","撤销这批决定")}${shortBtn("data-close-recent-decision","关闭")}</span>
    </div>`:""}${recentEdit?.project===project && recentEdit.version===doc.version?`<div class="rv-edit-saved rv-line">
      <span>已修改 ${recentEdit.files} 份访谈的 ${recentEdit.changed} 处${recentEdit.terms_added?" · 新增 "+recentEdit.terms_added+" 条词条":""}，原件未改动。</span>
      <span>${justSaved?shortBtn("data-repeat-saved","应用到同类表述"):""}${shortBtn("data-undo-group","撤销这次修改")}${shortBtn("data-close-edit","关闭")}</span>
    </div>`:""}<div class="rv-line rv-head-main">
      <div class="rv-head-title-group">
        <button type="button" class="rv-files-btn" id="review-files-toggle" aria-controls="review-files" aria-expanded="${filesOpen}" title="${filesOpen ? "收起访谈稿列表" : `切换访谈稿（共 ${files.length} 份）`}">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
            <circle cx="2.75" cy="4" r="0.85" fill="currentColor" stroke="none" />
            <line x1="5.5" y1="4" x2="13.5" y2="4" />
            <circle cx="2.75" cy="8" r="0.85" fill="currentColor" stroke="none" />
            <line x1="5.5" y1="8" x2="13.5" y2="8" />
            <circle cx="2.75" cy="12" r="0.85" fill="currentColor" stroke="none" />
            <line x1="5.5" y1="12" x2="11" y2="12" />
          </svg>
          <span>访谈稿</span>
        </button>
        <span class="rv-head-sep" aria-hidden="true"></span>
        <strong class="rv-ellipsis" title="${esc(displayPath(rel))}">${esc(title)}</strong>
      </div>
      <div class="rv-head-actions">
        ${doc.confirmed && doc.dirty ? `<button type="button" class="btn btn-xs btn-ghost" id="review-revert">退回原稿</button>`:""}
        ${doc.stale ? "" : `<button type="button" class="btn btn-xs ${confirmPrimary ? "btn-secondary rv-confirm-btn" : "btn-ghost"}" id="review-confirm">${doc.confirmed && !doc.dirty ? "退回原稿" : "确认校对稿"}</button>`}
      </div>
    </div>
    ${doc.stale ? `<div class="rv-callout">${doc.clock_repair?"旧版的发言人或时码识别有变化。请重新解析，再核对修改。原记录会保留。":"原件已变更，以下是旧记录。请先导出修改记录，再根据新原件核对。"}
      ${shortBtn('id="review-rebase"',doc.clock_repair?"重新解析时间":"重新核对旧建议")}</div>` : ""}
    <div class="rv-line rv-head-bar">
      <div class="rv-modes" role="group" aria-label="选择文稿版本">
      ${Object.entries(names).filter(([key])=>key!=="history").map(([key,n])=>`
        <button type="button" data-view-mode="${key}" aria-pressed="${key===view}">${n}</button>`).join("")}
      </div>
      <div class="rv-filters" role="group" aria-label="段落与建议筛选">
        ${listenCount > 0 ? `<button type="button" class="rv-filter-pill" data-turn-filter="all" aria-pressed="${turnFilter==="all"}">全部</button>
        <button type="button" class="rv-filter-pill rv-filter-listen" data-turn-filter="listen" aria-pressed="${turnFilter==="listen"}">建议回听 ${listenCount}</button>` : ""}
        ${doc.proposals.length ? `<button type="button" class="rv-filter-pill${doc.pending ? " rv-filter-pending" : ""}" id="review-toggle-queue" aria-pressed="${!queueHidden && (doc.pending > 0 || filter !== "pending")}">${doc.pending ? `待核对 ${doc.pending} 条` : doc.decision_counts?.unverified?`已阅未核 ${doc.decision_counts.unverified} 条`:"核对记录"}</button>` : ""}
      </div>
    </div>`;
    query(heads,"[data-undo-recent-decision]")?.addEventListener("click",()=>reviewGroups.undo(recentDecision.decision_group,recentDecision.changed));
    query(heads,"[data-close-recent-decision]")?.addEventListener("click",()=>{recentDecision=null;renderDocument();});
    query(heads,"[data-repeat-saved]")?.addEventListener("click",()=>directEdit(byId(justSaved.segment_id),null,justSaved,"file"));
    query(heads,"[data-undo-group]")?.addEventListener("click",()=>undoGroup(recentEdit.edit,recentEdit.changed));
    query(heads,"[data-close-edit]")?.addEventListener("click",()=>{recentEdit=null;renderDocument();});
    $("review-files-toggle")?.addEventListener("click",()=>{
      setMoreMenuOpen(false);
      showFiles(!layout.classList.contains("with-files"));
    });
    heads.querySelectorAll("[data-turn-filter]").forEach(b=>b.onclick=()=>{
      const nextFilter = b.dataset.turnFilter || "all";
      if (nextFilter === turnFilter) return;
      turnFilter = nextFilter;
      if (turnFilter === "listen" && listenSegments.length && !listenSegments.some(s => s.id === target)) {
        target = listenSegments[0].id;
      }
      renderDocument(true);
    });
    if ($("review-toggle-queue")) {
      const b=$("review-toggle-queue");
      b.onclick=()=> {
        if (!doc.pending && filter==="pending") { filter=doc.decision_counts?.unverified?"unverified":"all";type="";queueHidden=false;}
        else queueHidden=!queueHidden;
        renderDocument();
      };
    }
    heads.querySelectorAll("[data-view-mode]").forEach(b=>b.onclick=()=>{
      view=b.dataset.viewMode;
      renderDocument(true);
    });
    const publish=async undo=>{
      const base={...scope(),decision_stamp:doc.decision_stamp};
      const count=doc.decision_counts?.unresolved??doc.pending;
      const msg=undo?"工作台检索和后续分析将恢复使用原始转录稿，校对记录仍保留。":
        `已检查 ${doc.checked}/${doc.total} 段。仅将已接受的忠实校对内容用于工作台检索和后续分析。${count?reviewGroups.unresolved(doc.decision_counts)+"。未决修改不写入正文。":""}原件保持不变。`;
      const message=msg+" 已有 AI 摘要会移入修改记录，需要时请重新生成。";
      const ok=await confirmAction(undo?"退回原始转录稿":"确认忠实校对稿",message,undo?"退回原稿":"确认使用校对稿");
      if(ok && sameDraft(base))mutate(undo?"unconfirm":"confirm",{decision_stamp:base.decision_stamp,include_pending:!!count},{view:undo?"original":"corrected"});
    };
    $("review-confirm")?.addEventListener("click",()=>publish(doc.confirmed && !doc.dirty));
    $("review-revert")?.addEventListener("click",()=>publish(true));
    $("review-rebase")?.addEventListener("click",async()=>{
      const gen=generation;
      if(await confirmAction(doc.clock_repair?"按新版规则重新解析时间":"根据新原件重新核对","能准确定位的建议会回到待核对列表。其余内容保存在修改记录中。请重新确认校对稿。","重新核对") && current(gen))
        mutate("rebase",{},{filter:"pending",view:"original"});
    });
    const active=doc.proposals.find(p=>String(p.id)===selected);
    function pageButton(segId,label) {
      return shortBtn(`data-page-id="${esc(segId)}"`,label);
    }
    const previous=turns.scrollTop;
    const audioReady=!!activeAudioSrc() && Number.isFinite(audio.duration) && audio.duration>0;
    const pageSlice = visibleSegments.slice(at, at + PAGE_SIZE);
    const canEvidence = Boolean(window.EvidenceUI && (view==="original" || view==="corrected" && doc.confirmed && !doc.dirty));
    turns.innerHTML= (at>0?pageButton(visibleSegments[at-1].id,"向前阅读"):"")+pageSlice.map(s=>{
      const speaker=(view!=="original" && s[view+"_speaker"]) || s.speaker || "未标注发言人";
      const est=s.start==null ? estimatedTimes.get(s.id) : null;
      const canPlay=s.start!=null && !doc.stale;
      const canEst=!canPlay && !!est && !doc.stale;
      const expanded=view!=="readable" || !s.folded;
      let text=esc(s[view] ?? s.original);
      if(view==="original" && active && active.segment_id===s.id && active.type!=="speaker" && active.original){
        const chars=Array.from(s.original);
        const a=active.start,b=a+Array.from(active.original).length;
        if(Number.isInteger(a) && a>=0 && chars.slice(a,b).join("")===active.original)
          text=esc(chars.slice(0,a).join("")) + "<mark>" + esc(active.original) + "</mark>" + esc(chars.slice(b).join(""));
      }
      // Loading local audio recalculates timestamps and redraws the visible turns.
      if(comparisonAnchor?.document===doc && comparisonAnchor.view===view &&
         comparisonAnchor.segmentId===s.id && target===s.id && !selected && !doc.stale){
        const {start,stop,exact}=comparisonAnchor.end;
        const chars=Array.from(s[view]);
        if(chars.slice(start,stop).join("")===exact)
          text=esc(chars.slice(0,start).join(""))+"<mark>"+esc(exact)+"</mark>"+esc(chars.slice(stop).join(""));
      }
      const playBtn=canPlay
        ? shortBtn('data-play title="从发言段开头回听"', "▶ "+timestamp(s.start))
        : canEst
          ? `<button class="btn btn-xs btn-ghost rv-est-play" type="button" data-play title="按字数估算的回听位置，点击大致跳转，听准后点「打点校准」">▶ 约 ${esc(timestamp(est.start,false))}</button>`
          : "";
      const hasListen = isListenTurn(s);
      return `<article data-segment="${esc(s.id)}" class="rv-turn ${target===s.id?"rv-active":""}${hasListen?" rv-turn-listen":""}">
        <div class="rv-line rv-meta">
          <span class="rv-speaker">${esc(speaker)}</span>
          ${playBtn}
          ${s.source_timing==="clip" && !s.calibrated ? "<span>仅定位到片段开头，请回听校准</span>" : ""}
          ${s.source_timing==="unlocated" && !s.calibrated ? "<span>未返回可靠时间码，请回听核对</span>" : ""}
          <span>${esc(s.location)}</span>
          ${s.checked?'<span class="rv-verified">已检查</span>':""}
        </div>
        ${s.time_warning ? `<small class="rv-warning">${esc(s.time_warning)}</small>` : ""}
        ${expanded ? `<p class="rv-body">${text}</p>` :
          `<details><summary>已折叠，展开核对</summary><p class="rv-body">${esc(s.corrected)}</p></details>`}
        ${(s.annotations||[]).map(p=>`<div class="rv-footnote${p.type==="listen"?" rv-footnote-listen":""}"><strong>${p.type==="listen"?"建议回听":"研究旁注"}</strong>
          ${esc(p.suggestion || p.reason)} <small>${esc(p.evidence)}</small></div>`).join("")}
        ${view!=="original" && (s.original!==s[view] || (s.speaker||"")!==(s[view+"_speaker"]||s.speaker||"")) ?
            `<details><summary>对照原话</summary><p class="rv-compare">${esc(s.speaker)}　${esc(s.original)}</p></details>`:""}
        <div class="rv-tools">
          ${shortBtn("data-direct","直接编辑",doc.stale)}
          ${audioReady && !doc.stale && window.TranscriptionUI?.retranscribe ? shortBtn('data-retranscribe title="截取存疑时段单独重新识别，保留原稿对照"',"局部重转") : ""}
          ${shortBtn("data-check",s.checked?"撤销检查":"标记已检查",doc.stale)}
          <div class="rv-turn-menu-wrap">
            <button class="btn btn-xs btn-ghost rv-turn-more-btn" type="button" data-turn-more aria-haspopup="menu" aria-expanded="false" title="更多段落操作" aria-label="更多段落操作" ${doc.stale?"disabled":""}>⋯</button>
            <div class="sidebar-popover rv-turn-menu hidden" role="menu">
              <button type="button" class="popover-item" role="menuitem" data-edit ${doc.stale?"disabled":""}>提出修改建议</button>
              <button type="button" class="popover-item" role="menuitem" data-time ${doc.stale?"disabled":""}>核对时间码</button>
              ${audioReady && !doc.stale ? '<button type="button" class="popover-item" role="menuitem" data-mark-here>以当前播放位置打点</button>' : ""}
              <button type="button" class="popover-item" role="menuitem" data-evidence ${doc.stale?"disabled":""}>查找政策依据</button>
              ${canEvidence ? `<div class="popover-divider" role="separator"></div>
              <button type="button" class="popover-item" role="menuitem" data-excerpt ${doc.stale?"disabled":""}>保存摘录</button>
              ${window.Qualitative ? `<button type="button" class="popover-item" role="menuitem" data-qualify ${doc.stale?"disabled":""}>添加编码</button>` : ""}` : ""}
              <div class="popover-divider" role="separator"></div>
              <button type="button" class="popover-item" role="menuitem" data-copy ${doc.stale?"disabled":""}>复制本段与出处</button>
            </div>
          </div>
        </div>
      </article>`;
    }).join("")+(at+PAGE_SIZE<visibleSegments.length?pageButton(visibleSegments[at+PAGE_SIZE].id,"继续向后阅读"):"");
    if (!activeAudioSrc() && !doc.stale && linkBtn.textContent==="关联录音") {
      audioNote.textContent=doc.segments.some(s=>s.start==null)
        ? "关联录音后，无时间码段落将按字数估算回听位置，支持边听边打点校准。录音仅在本机播放。"
        : audioHint;
    }
    if (focus) {
      const node=turns.querySelector(".rv-active");
      if (node) {
        const prior=node.previousElementSibling;
        const at=prior?.classList.contains("rv-turn") &&
          node.offsetTop+Math.min(node.offsetHeight,140)-prior.offsetTop<=turns.clientHeight ?
          prior.offsetTop : node.offsetTop;
        turns.scrollTop=Math.max(0,at-10);
      } else turns.scrollTop=0;
    } else turns.scrollTop=previous;
    renderQueue();
  }
  function renderQueue() {
    const all=doc.proposals;
    if (queueHidden || !all.length || (!doc.pending && filter==="pending")) {
      queue.innerHTML="";
      hide("review-queue");
      return;
    }
    hide("review-queue",false);
    const rows=all.filter(matchesFilter);
    const at=Math.max(rows.findIndex(p=>String(p.id)===selected),0);
    const p=rows[at];
    const s=p && byId(p.segment_id);
    const statusMap=reviewGroups.filters(doc.decision_counts);
    const matching=all.filter(other=>other.segment_id===p?.segment_id && other.lane==="format");
    const locked=p && ["conflict","deferred"].includes(p.lane);
    const finalDecision=p?.history.at(-1);
    const chosenInstead=finalDecision?.displaced_by && all.find(o=>o.id===finalDecision.displaced_by)
      ?.history.find(step=>step.decision_group===finalDecision.decision_group);
    const source={rebase:"从旧稿重新定位",manual:"人工",human:"人工",ai:"模型",agent:"智能助手",api:"模型接口",local:"本机规则",rule:"本机规则",glossary:"项目词表"};
    const options=(vals,chosen)=>Object.entries(vals).map(([k,v])=>`<option value="${k}" ${chosen===k?"selected":""}>${v}</option>`).join("");
    queue.scrollTop=0;
    queue.innerHTML=`<div class="rv-line"><strong>核对建议</strong>
      ${doc.decision_counts.unresolved&&!doc.stale?shortBtn("data-decision-menu","集中核对"):""}
      <button type="button" class="icon-btn" data-hide-queue title="收起核对建议" aria-label="收起核对建议">✕</button></div>
      <div class="rv-line"><select id="review-status" aria-label="建议状态" class="select-sm">${options(statusMap,filter)}</select>
      <select id="review-kind" aria-label="建议类别" class="select-sm">${options({"":"全部类型",...kinds},type)}</select></div>
      ${rows.length ? `
      <div class="rv-line rv-nav">${shortBtn("data-step=-1","上一条",at===0)}
        <span>${at+1} / ${rows.length}</span>${shortBtn("data-step=1","下一条",at===rows.length-1)}</div>
      <div class="rv-proposal">
        <strong>${esc(kinds[p.type] || "修改")} · ${esc(p.status==="pending"||p.lane==="retained_listen"?reviewGroups.label(p.lane):decisions[p.status])}</strong>
        <div class="review-caption">${(p.history.at(-1)?.edit || p.history.at(-1)?.human_revision) && p.source!=="manual"?"人工修正 · ":""}${esc(source[p.source] || p.source)} · ${esc(p.type==="fact"?"仅作旁注":names[p.target])}</div>
        <div class="rv-diff${["fact","listen","fold"].includes(p.type)?" rv-annotation":""}">
          <span>${esc(reviewGroups.queueText(p.format_change?.[0]??p.original,p.repositioned?"此处插入":"未标注"))}</span>
          <div>${esc(p.type==="fold"?"仅在易读稿折叠":p.type==="listen"?"请先回听核实":p.type==="fact"?(p.suggestion||"待核对事实") : reviewGroups.queueText(p.format_change?.[1]??p.suggestion,"移除此处"))}</div>
        </div>
        ${locked?`<p class="rv-warning">${p.lane==="deferred"?
          p.protected?"已有确认修改覆盖这处标点。可不采用此条，或先撤销已有决定。":"同处文字仍待核对。先处理文字，再重新定位格式。":
          p.protected?"同一处已有人工决定，本次不会替换。":"同一处另有不同写法，请比较后决定。"}</p>`:""}
        ${p.sensitive_rule?'<p class="rv-warning">虽与词表匹配，原话或修改仍需单独核对。</p>':""}
        ${p.previously_kept?'<p class="rv-warning">这里曾选择保留原文。请单独核对，本次不会一起接受。</p>':""}
        ${p.unconfirmed_rule?'<p class="rv-warning">关联词条尚未人工确认，请单独核对。</p>':""}
        ${p.repositioned?'<p class="rv-callout">已保留确认的文字修改。请预览本段格式，核对当前写法。</p>':""}
        ${p.outdated_rule?'<p class="rv-warning">原词条已变化。请核对原句，此项不参与词表成组处理。</p>':""}
        ${chosenInstead?`<p class="review-caption">本次裁决采用了${chosenInstead.suggestion?"「"+esc(chosenInstead.suggestion)+"」":"另一条建议"}。可在修改记录中核对。</p>`:""}
        ${p.review_note?`<p class="rv-callout">${p.status==="approved"?"此前待查备注":"待查备注"}　${esc(p.review_note)}</p>`:""}
        <p>${esc(p.reason || "请结合上下文核实。")}</p>
        ${p.evidence?`<div class="rv-footnote" tabindex="0" aria-label="核对依据">${esc(p.evidence)}</div>`:""}
      </div>
      ${s && !doc.stale ? `
        <div class="rv-tools">${shortBtn("data-locate", "定位原句")}
        ${(s.start!=null || estimatedTimes.has(s.id))?shortBtn("data-listen",s.start!=null?"回听原音":"估算回听"):""}
        ${shortBtn("data-evidence","查找依据")}</div>
        ${p.status==="pending" && !locked && learnable(p.type,p.original,p.suggestion)?
          (p.lane==="exact" && compactWidth.matches?`<details class="rv-also-terms"><summary>另存到其他词表</summary>${saveLayers(p.type)}</details>`:saveLayers(p.type)):""}
        ${p.type==="listen" && p.status!=="rejected"?
          '<button class="btn btn-sm btn-primary" type="button" data-direct-proposal>回听后直接修正</button>':""}
        ${p.lane==="exact"?shortBtn("data-preview-exact","核对同一词条"):
          editTypes.includes(p.type) && p.status==="approved"?shortBtn("data-same","应用到同类表述"):""}
        ${p.undo_group?shortBtn("data-undo-decision","撤销这批决定（"+p.history.at(-1).count+" 条）"):""}
        ${p.status==="approved" && p.history.at(-1)?.edit?
          shortBtn("data-undo-edit","撤销这次修改（"+p.history.at(-1).count+" 处）"):""}
        <div class="rv-tools">
        ${p.status==="pending"? `
          ${p.lane==="conflict"?'<button type="button" class="btn btn-sm btn-primary" data-review-conflict>比较并裁决</button>':
            p.lane==="deferred"?shortBtn("data-show-blocker",p.protected?"查看已有决定":"先核对文字"):
            p.type==="fact" && !p.evidence.trim()?"":
            p.repositioned?'<button type="button" class="btn btn-sm btn-primary" data-preview-format>预览本段格式调整</button>':
            `<button type="button" class="btn btn-sm btn-primary" data-decision="approved">${p.type==="listen"?"仅保留回听提示":"接受"}</button>`}
          ${p.type==="fact"?shortBtn("data-mark-unverified","已阅，未核实"):""}
          ${!locked && !p.repositioned && !["fold","listen"].includes(p.type)?shortBtn("data-adjust","修改后接受"):""}
          ${shortBtn('data-decision="rejected"',locked||p.type==="fact"?"不采用此条":"保留原文")}
          ${matching.length && (!p.repositioned||locked)? shortBtn("data-preview-format","预览本段格式调整"):""}`:
          `${shortBtn('data-decision="pending"',p.status==="unverified"?"返回待核对":"撤销决定")}
          ${p.status==="unverified"?shortBtn("data-adjust","补充依据后接受"):""}
          ${p.status==="approved" && ["speaker","entity","text"].includes(p.type) && p.original && p.suggestion?
            shortBtn("data-add-term","加入词表"):""}`}
        </div>`:""}`:'<p class="review-caption">没有符合条件的建议。</p>'}`;
    query(queue,"[data-decision-menu]")?.addEventListener("click",reviewGroups.summary);
    query(queue,"[data-hide-queue]").onclick=()=> {queueHidden=true;renderDocument();};
    const focus=chosen=>{
      selected=chosen?String(chosen.id):"";
      target=chosen?.segment_id || target;
      view="original";
      turnFilter="all";
      renderDocument(true);
    };
    for (const id of ["review-kind","review-status"]) $(id).onchange=()=>{
      type=$("review-kind").value;
      filter=$("review-status").value;
      focus(all.find(matchesFilter));
    };
    queue.querySelectorAll("[data-step]").forEach(b=>b.onclick=()=>focus(rows[at+Number(b.dataset.step)]));
    if (!s || doc.stale) return;
    const bind=(selector,cb)=>query(queue,selector)?.addEventListener("click",cb);
    bind("[data-locate]",()=>focus(p));
    bind("[data-listen]",()=>{focus(p);playTurn(s);});
    bind("[data-evidence]",()=>findEvidence(s,p.suggestion || p.original));
    bind("[data-add-term]",()=>glossary(p));
    bind("[data-direct-proposal]",()=>directEdit(s,null,p));
    bind("[data-same]",()=>directEdit(s,null,p,"file"));
    bind("[data-undo-edit]",()=>undoGroup(p.history.at(-1).edit,p.history.at(-1).count));
    const next=rows[at+1] || rows[at-1];
    const advance={selected:next?String(next.id):"",target:next?.segment_id || s.id};
    const decisionStamp=doc.decision_stamp;
    bind("[data-mark-unverified]",()=>reviewGroups.note(p,advance));
    bind("[data-undo-decision]",()=>reviewGroups.undo(p.undo_group,p.history.at(-1).count));
    bind("[data-show-blocker]",()=>jumpLane("all",p.waiting_for));
    bind("[data-review-conflict]",e=>reviewGroups.request(e.currentTarget,{kind:"conflict",id:p.id}));
    bind("[data-preview-exact]",e=>reviewGroups.request(e.currentTarget,{kind:"exact",id:p.id}));
    bind("[data-preview-format]",e=>reviewGroups.request(e.currentTarget,{kind:"format",segment_id:s.id}));
    queue.querySelectorAll("[data-decision]").forEach(b=>b.onclick=async()=>{
      const layers=b.dataset.decision==="approved"?layersIn(queue):[];
      const result=await mutate("decide",{id:p.id,status:b.dataset.decision,save_to:layers,decision_stamp:decisionStamp},advance);
      if(result && layers.length)toast(result.terms_added?"已接受并加入词表。":"已接受，词条已存在。","success");
    });
    bind("[data-adjust]",()=>modal("修改后接受",`
        <div class="rv-sample">${esc(s.original)}</div>
        <label>${p.type==="fact"?"研究旁注":"确认写法"}<textarea rows="4" name="suggestion">${esc(p.suggestion)}</textarea></label>
        ${p.type==="fact"?`<label>核验依据<textarea rows="3" name="evidence" required>${esc(p.evidence)}</textarea></label>
          <small>请填写来源及可核对的位置。也可以关闭弹窗，点「查找依据」另加一条有来源的旁注。</small>`:""}
        ${learnable(p.type,p.original,p.suggestion)?saveLayers(p.type):""}
        <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary">修改后接受</button></div>`,
        form=>{
          for(const el of form.querySelectorAll("[data-save-term]"))el.checked=layersIn(queue).includes(el.value);
          form.onsubmit=e=>{e.preventDefault();mutate("decide",{id:p.id,status:"approved",decision_stamp:decisionStamp,suggestion:form.elements.suggestion.value,save_to:layersIn(form),
            ...(p.type==="fact"?{evidence:form.elements.evidence.value.trim()}:{})},advance,form);};}));
  }

  // Proposals refer to the original, with a code-point offset for repeated targets.
  function propose(s, initial="text", evidence="", annotation="", point=null) {
    const sel=window.getSelection();
    const part=point ? point.original : sel?.toString() || "";
    const range=sel?.rangeCount ? sel.getRangeAt(0) : null;
    const anchor=range?.startContainer.parentElement?.closest(".rv-body");
    const selectedPhrase=part && (point || anchor?.textContent===s.original && anchor.contains(range.endContainer));
    const selectedAt=point ? point.start : selectedPhrase ? (()=>{
      const r=range.cloneRange();
      r.selectNodeContents(anchor);r.setEnd(range.startContainer,range.startOffset);
      return Array.from(r.toString()).length;
    })() : null;
    modal("提出修改",`
      <div class="rv-sample">${esc(s.original)}</div>
      <div class="rv-pair">
        <label>类型<select name="type">${Object.entries(kinds).map(([k,n])=>
        `<option value="${k}" ${initial===k?"selected":""}>${n}</option>`).join("")}</select></label>
        <label>用于<select name="target"><option value="corrected">忠实校对稿</option><option value="readable">易读整理稿</option></select></label>
      </div>
      <label>原文片段<textarea name="original" rows="2"></textarea></label>
      <label class="hidden" id="review-which">这段文字出现多次，请选择位置<select name="which"></select></label>
      <label><span id="review-suggestion-label">建议写法</span><textarea name="suggestion" rows="3"></textarea></label>
      <label>修改说明（可选）<input name="reason" /></label>
      <label>核验依据<textarea name="evidence" rows="2">${esc(evidence)}</textarea></label>
      <small class="review-caption">保存后进入待核对列表，仅在你接受后显示修改。原件保持不变。</small>
      <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary">提交待核对</button></div>`,
      form=>{
        const {type:kind,target:dest,original,suggestion,which,reason,evidence:basis}=form.elements;
        const occurrences=()=>{
          const choices=[];
          const term=original.value;
          if(term && !original.disabled) {
            let pos=s.original.indexOf(term),cursor=0,idx=0;
            while(pos!==-1){
              idx+=Array.from(s.original.slice(cursor,pos)).length;
              cursor=pos;
              const preview=s.original.slice(Math.max(0,pos-10),pos+term.length+12);
              choices.push(`<option value="${idx}" ${idx===selectedAt && term===part?"selected":""}>第 ${choices.length+1} 处 · ${esc(preview)}</option>`);
              pos=s.original.indexOf(term,pos+1);
            }
          }
          which.innerHTML=(choices.length>1 && (selectedAt==null || term!==part) ? '<option value="">请选择原文位置</option>':"")+choices.join("");
          query(form,"#review-which").classList.toggle("hidden",choices.length<2);
        };
        const change=()=>{
          const speaker=kind.value==="speaker", fold=kind.value==="fold", note=kind.value==="fact", listen=kind.value==="listen";
          original.disabled=speaker || fold || note || listen;
          original.value=speaker ? s.speaker : !original.disabled && selectedPhrase ? part : s.original;
          suggestion.value=speaker ? s.speaker : fold || note || listen ? "" : original.value;
          suggestion.disabled=fold || listen;
          query(form,"#review-suggestion-label").textContent=note?"研究旁注（不改动原话）":fold?"在易读稿折叠本段":listen?"标记为建议回听":"建议写法";
          suggestion.classList.toggle("hidden",suggestion.disabled);
          basis.required=note;
          basis.placeholder=note?"请填写资料名称与出处，或通过查找依据选择来源。":"可选";
          dest.value=fold || kind.value==="format" || kind.value==="text" && view==="readable"?"readable":"corrected";
          dest.disabled=original.disabled;
          occurrences();
        };
        change();
        if(initial==="fact")suggestion.value=annotation;
        kind.onchange=change;
        original.oninput=occurrences;
        form.onsubmit=e=>{
          e.preventDefault();
          if (!original.disabled && !which.value) return fieldIssue(form,error("请核对原文片段，并选择要修改的位置。"));
          const item={segment_id:s.id,type:kind.value,original:original.value,target:dest.value,
            suggestion:suggestion.value,reason:reason.value,evidence:basis.value};
          if (!original.disabled) item.start=Number(which.value);
          mutate("propose",item,{target:s.id,filter:"pending",selected:"",view:"original"},form);
        };
      });
  }

  function findEvidence(s,term) {
    modal("在本地资料中查找依据",`
      <p class="review-caption">优先查找本项目已核验的「政策与档案」，再列出其他资料和理论文献。政策规定与口述有出入时，请保留原话并添加旁注。</p>
      ${shortBtn("data-public-notes","查看已完成的联网核验并引用")}
      <label>政策名称、年份或专名<input name="query" value="${esc(compact(term || s.original,60))}" required /></label>
      <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary">查找依据</button></div>
      <div class="rv-evidence"></div>`, form=>{
      query(form,"[data-public-notes]").onclick=()=>historyDialog(s);
      const content=query(form,".rv-evidence"),submit=query(form,'[type="submit"]');
      const base=scope();
      form.onsubmit=e=>{
        e.preventDefault();
        guarded(submit,async()=>{
          content.textContent="";
          const data=await post("evidence",{...base,segment_id:s.id,query:form.elements.query.value.trim()});
          content.innerHTML=data.hits.map((hit,i)=>`
            <article>${hit.authoritative?'<span class="badge badge-success">已核验 · 政策与档案</span> ':""}<strong>${esc(hit.title)}</strong>
              <div class="review-caption">${esc(hit.location)}</div>
              <div class="rv-sample">${esc(hit.content)}</div>
              <div class="rv-tools">
                ${shortBtn(`data-hit="${i}"`,"查看原文")}
                ${shortBtn(`data-term="${i}"`,"录入词表")}
                ${shortBtn(`data-note="${i}"`,"引用为旁注")}
              </div>
            </article>`).join("") || "没有找到相关资料。请换一个关键词或先同步资料。";
          content.querySelectorAll("button").forEach(btn=>btn.onclick=()=>{
            const hit=data.hits[Number(btn.dataset.hit ?? btn.dataset.term ?? btn.dataset.note)];
            const ref=[hit.authoritative?"政策与档案":"",hit.title,hit.location,compact(hit.content,130)].filter(Boolean).join(" · ");
            if (btn.dataset.note) propose(s,"fact",ref);
            else if (btn.dataset.term) glossary({original:term || "",evidence:ref});
            else {
              closeModal();
              openHit({...hit,relative_path:hit.rel_path || hit.relative_path,phrase:form.elements.query.value.trim()});
            }
          });
        },form);
      };
    },true);
  }

  turns.addEventListener("mousedown",event=>{
    if(event.target.closest("[data-qualify],[data-excerpt]"))event.preventDefault();
  });
  turns.addEventListener("click",async event=>{
    const node=event.target.closest("[data-segment]");
    const button=event.target.closest("button");
    if(button?.dataset.pageId){
      target=button.dataset.pageId;
      renderDocument(true);
      return;
    }
    if(button && "turnMore" in button.dataset && node){
      event.stopPropagation();
      const wrap=button.closest(".rv-turn-menu-wrap");
      const menu=wrap?.querySelector(".rv-turn-menu");
      if(!menu) return;
      const willOpen=menu.classList.contains("hidden");
      setMoreMenuOpen(false);
      closeTurnMenus();
      if(willOpen){
        const trRect=turns.getBoundingClientRect();
        const btnRect=button.getBoundingClientRect();
        const openUp=(trRect.bottom - btnRect.bottom) < 220 && (btnRect.top - trRect.top) > 200;
        menu.classList.toggle("open-up", openUp);
        menu.classList.remove("hidden");
        node.classList.add("rv-menu-open");
        button.setAttribute("aria-expanded","true");
      }
      return;
    }
    if(!node || !doc) return;
    const s=byId(node.dataset.segment);
    if(!s || doc.stale) return;
    const b=button?.dataset || {};
    if(button && button.closest(".rv-turn-menu")) closeTurnMenus();
    if("direct" in b)return directEdit(s,selectedSpan());
    if("edit" in b) return propose(s);
    if("time" in b) return editTime(s);
    if("markHere" in b) return markHere(s);
    if("retranscribe" in b) {
      const file=links.get(currentAudioKey);
      const source=scope();
      const proposeHere=(values,focus,form)=>sameDraft(source)
        ? mutate("propose",values,focus,form) : report(error("文稿已切换，请重新打开原稿核对。"),form);
      const useBoundAudio=!file && Boolean(boundAudioUrl);
      if(!file && !useBoundAudio) return notice("请先在上方重新关联本机录音。");
      const idx=doc.segments.findIndex(item=>item.id===s.id);
      const contextBefore=idx>0 ? (doc.segments[idx-1].original || "") : "";
      const contextAfter=idx>=0 && idx+1<doc.segments.length ? (doc.segments[idx+1].original || "") : "";
      return window.TranscriptionUI?.retranscribe?.({
        project,
        relPath: rel,
        segment: s,
        file,
        useBoundAudio,
        duration: audio.duration,
        contextBefore,
        contextAfter,
        onApplyProposal: (suggestion, rangeLabel, meta, formEl) =>
          proposeHere({
            segment_id: s.id,
            type: "text",
            target: "corrected",
            original: s.original,
            suggestion,
            reason: `${meta.crosscheck ? "多模型核验后人工确认" : "局部重转对照"}（${rangeLabel}）`,
            evidence: `${meta.model}${meta.hotwords?.length ? ` · 热词 ${meta.hotwords.length} 个` : ""}`,
          }, {target: s.id, filter: "pending"}, formEl),
        onAddListenNote: (text, rangeLabel, meta, formEl) =>
          proposeHere({
            segment_id: s.id,
            type: "listen",
            reason: `${meta.crosscheck ? "多模型核验" : "局部重转"}（${rangeLabel}）：${text}`,
            evidence: `${meta.model}${meta.hotwords?.length ? ` · 热词 ${meta.hotwords.length} 个` : ""}`,
          }, {target: s.id}, formEl),
      });
    }
    if("evidence" in b) return findEvidence(s);
    if("check" in b) return mutate("check",{segment_id:s.id,checked:!s.checked},{target:s.id});
    if("excerpt" in b || "qualify" in b) {
      const span=selectedSpan();
      return window.EvidenceUI.capture({kb:"primary",project,relative_path:rel,segment_id:s.id,
        selected:span?.segment===s.id?{pos:span.pos,body:s[view]}:null,
        edition:view==="original"?"original":"confirmed",review_version:view==="original"?"":doc.published_id},
        span?.segment===s.id?span.text:"","","","qualify" in b);
    }
    if("copy" in b) {
      const attrs=[rel,s.location,s.start==null?"":timestamp(s.start),names[view]].filter(Boolean);
      const speaker=(view!=="original" && s[view+"_speaker"]) || s.speaker;
      const text=s.folded && view==="readable" ? s.corrected : s[view];
      if(s.folded && view==="readable") attrs[attrs.length-1]=names.corrected;
      const gen=generation;
      return guarded(button,async()=>{
        const fresh=await post("open",scope());
        const seg=fresh.segments.find(item=>item.id===s.id);
        if(!current(gen)) return;
        if (fresh.stale || fresh.version!==doc.version || !seg || JSON.stringify(seg)!==JSON.stringify(s)) {
          throw error("原稿或校对内容已变化，请重新打开核对后复制。");
        }
        await copyPlainText((speaker?speaker+"：":"")+text+"\n\n出处　"+attrs.join(" · "),"已复制本段及出处");
      });
    }
    target=s.id;
    turns.querySelector(".rv-active")?.classList.remove("rv-active");
    node.classList.add("rv-active");
    if("play" in b || event.target.closest(".rv-body") && (s.start!=null || estimatedTimes.has(s.id)) && audio.src && window.getSelection()?.isCollapsed) playTurn(s);
  });

  function download(data,filename) {
    const a=document.createElement("a");
    const url=URL.createObjectURL(data);
    a.href=url;
    a.download=filename.replace(/[/\\:*?"<>|\x00-\x1f]/g,"_");
    a.click();
    // WKDownload releases the URL on completion or cancellation, even after a long save dialog.
    if (!window.paperRagNativeDownloads) setTimeout(()=>URL.revokeObjectURL(url),30000);
  }
  async function exportReview(action,body,fallback) {
    let resp;
    try {
      resp=await fetch("/api/review/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-PaperRAG-Library":document.documentElement.dataset.library},body:JSON.stringify(body)});
    } catch { throw error(offlineMessage); }
    if (!resp.ok) throw requestError(await resp.json().catch(()=>null),"POST");
    const filename=/filename\*=UTF-8''([^;]+)/i.exec(resp.headers.get("Content-Disposition") || "");
    download(await resp.blob(),filename?decodeURIComponent(filename[1]):fallback);
  }
  function exportDialog() {
    if (!doc) return;
    const base=scope();
    modal("导出访谈资料",`<label>导出内容<select name="target">
        ${["corrected","readable","history"].filter(k=>!doc.stale || k==="history").map(k=>
        `<option value="${k}" ${k===view?"selected":""}>${names[k]}</option>`).join("")}
      </select></label>
      <label>文件格式<select name="format"><option value="docx">Word（.docx）</option><option value="md">Markdown（.md）</option></select></label>
      <div class="review-caption">在保存窗口中选择知识库以外的位置。若浏览器直接下载，请到下载目录查看。Word 无法保存的控制字符会在副本中显示为「�」。修改记录可能包含原话和身份信息，分享前请核对。</div>
      <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary">下载副本</button></div>`,
      form=>form.onsubmit=e=>{
        e.preventDefault();
        guarded(query(form,"[type=submit]"),async()=>{
          const format=form.elements.format.value, target=form.elements.target.value;
          await exportReview("export",{...base,format,target},names[target]+"."+format);
          if (form.isConnected) closeModal();
        },form);
      });
  }
  async function prepareRemoval(root,proj) {
    const host=query(root,"#review-delete-info");
    const remove=query(root,"#btn-delete-project-submit");
    if (!host || !remove) return;
    remove.disabled=true;
    host.textContent="正在核对本机保存的记录…";
    try {
      const stats=await post("list",{project:proj});
      const c=stats.counts;
      const impact=await window.EvidenceUI?.impact(proj);
      host.innerHTML=`<p class="review-caption">本机另有 ${c.annotations} 条标注、${c.gaps} 条缺口、${c.reports} 份报告、${c.rules} 条词条及 ${c.proposals} 条校对记录。</p>
        ${impact?.notebooks?'<p class="review-caption">还会清除 '+impact.notebooks+' 个论文研究本及其决定与接续记录。请先在研究证据中导出或备份。</p>':""}
        ${impact?.total?'<p class="review-caption">另将清除 '+impact.total+' 条研究摘录、'+impact.topics+' 个问题或论点及 '+impact.uses+' 条用途。项目记录导出不含研究证据，需要保留时请先备份。</p>':""}
        ${impact?.codes?'<p class="review-caption">还会清除本项目的 '+impact.codes+' 个编码和 '+impact.marks+' 份赋码记录及其历史。项目记录导出不包含这些内容，请先备份。</p>':""}
        ${impact?.cases||impact?.notes?'<p class="review-caption">将清除 '+impact.cases+' 个案例及属性、'+impact.notes+' 篇研究备忘和格内概括，包括归档与历史。项目记录导出不包含这些内容，需保留时请先备份。</p>':""}
        ${impact?.process||impact?.snapshots?'<p class="review-caption">另含 '+impact.process+' 条事件与解释记录及 '+impact.snapshots+' 份分析快照。归档和版本也将清除，请先备份整个知识库。</p>':""}
        ${impact?.panels||impact?.refi_imports?'<p class="review-caption">还会清理 '+impact.panels+' 轮独立编码、'+impact.panel_votes+' 份回交及 '+impact.refi_imports+' 次导入记录。已下载的交换文件和离线编码页不会被删除。</p>':""}
        ${impact?.diagrams||impact?.queries||impact?.readings?'<p class="review-caption">还会清理 '+impact.diagrams+' 张概念关系或机制图、'+impact.queries+' 个保存的查询和 '+impact.readings+' 项通读记录。请先备份。</p>':""}
        ${impact?.arguments?'<p class="review-caption">本机的 '+impact.arguments+' 个研究命题、对应依据和判断历史也会删除，请先备份。</p>':""}
        ${impact?.arrangements||impact?.reconciliations?'<p class="review-caption">还会删除 '+impact.arrangements+' 次码本整理、'+impact.aliases+' 条候选名称对应和 '+impact.reconciliations+' 次一致性复核。请先备份。</p>':""}
        ${impact?.tasks?'<p class="review-caption">将停止本项目的 AI 分析授权并删除 '+impact.tasks+' 个分析任务及审批记录。请先备份。</p>':""}
        <button type="button" class="btn btn-secondary" id="review-project-export">先导出项目记录</button>`;
      const btn=query(host,"button");
      btn.onclick=()=>guarded(btn,async()=>{
        remove.disabled=true;
        try {await exportReview("project_export",{project:proj},"项目记录.zip");}
        finally {remove.disabled=false;}
      },query(root,"form"));
      remove.disabled=false;
    } catch(err) {
      host.innerHTML="暂时无法核对本机记录。"+shortBtn("data-retry","重新核对");
      query(host,"button").onclick=()=>prepareRemoval(root,proj);
    }
  }
  function glossary(prefill={}) {
    const proj=project, path=rel;
    modal("词表 · "+formatProjectName(proj),`
      <div class="rv-glossary-wrap">
        <div class="rv-pair">
          <label>标准写法<input id="review-canonical" name="canonical" required value="${esc(prefill.suggestion)}" placeholder="如 青河村" /></label>
          <label>已知错写或代号<input id="review-alias" name="alias" value="${esc(prefill.original)}" placeholder="如 青何村" /></label>
        </div>
        <div class="rv-pair">
          <label>类型<select name="kind" id="review-term-kind">
            <option>专名</option><option>地名</option><option>人名</option><option>机构</option><option>专业术语</option>
            ${path?`<option value="speaker" ${prefill.type==="speaker"?"selected":""}>发言人（仅本稿）</option>`:""}
          </select></label>
          <label>核验依据<input id="review-reason" name="reason" value="${esc(prefill.reason || prefill.evidence)}" /></label>
        </div>
        <div class="rv-glossary-save-block">
          <span class="rv-glossary-field-label">保存或导入到</span>
          <div class="rv-glossary-scope-line">
            <select name="term_scope" id="review-term-scope" aria-label="保存或导入到">
              ${path?'<option value="file">当前访谈</option>':""}
              <option selected value="project">本项目</option><option value="global">全局通用</option>
            </select>
            <button class="btn btn-primary" type="submit" id="review-term-save">加入词表</button>
          </div>
          <small id="review-layer-note"></small>
        </div>
        <div class="rv-glossary-import-row">
          <input id="review-import-file" type="file" accept=".csv,.xlsx" hidden />
          <button class="btn btn-xs btn-secondary" type="button" id="review-term-import">导入 Excel / CSV</button>
          <small class="review-caption">首行依次为标准写法、已知错写、类型、核验依据（XLSX/CSV，限 4 MB）</small>
        </div>
        <div class="rv-glossary-list-section">
          <div class="rv-glossary-list-head">
            <span class="rv-glossary-list-title">查看词表<small id="review-term-count" class="review-caption"></small></span>
            <select id="review-term-filter" class="select-sm" aria-label="查看词表范围"><option value="">全部适用词条</option>
              ${path?'<option value="file">当前访谈</option>':""}
              <option value="project">本项目</option><option value="global">全局通用</option>
            </select>
          </div>
          <div class="rv-terms"></div>
        </div>
      </div>
      <div class="modal-footer">${closeBtn}</div>`,form=>{
        const layer=form.elements.term_scope,kind=form.elements.kind,viewer=query(form,"#review-term-filter");
        const describe=()=>{
          if(kind.value==="speaker")layer.value="file";
          layer.disabled=kind.value==="speaker";
          query(form,"#review-layer-note").textContent=layer.value==="global"?
            "所有一手资料项目可使用。请勿加入私人身份或敏感信息，删除项目不会清除全局词条。":
            layer.value==="file"?"仅在本稿生效 · "+path:"同一项目内的访谈可复用。";
        };
        layer.onchange=kind.onchange=describe;describe();
        const refreshTerms=async()=>{
          const data=await post("terms",{project:proj,rel_path:path,include_global:true});
          if(!path)data.terms=data.terms.filter(t=>t.scope!=="file");
          if(viewer.value)data.terms=data.terms.filter(t=>t.scope===viewer.value);
          if(!form.isConnected)return;
          const countEl=query(form,"#review-term-count");
          if(countEl)countEl.textContent=data.terms.length?`（${data.terms.length} 条）`:"";
          const area=query(form,".rv-terms");
          area.innerHTML=data.terms.map((t,i)=>`<div class="rv-line">
            <span><strong>${esc(t.canonical)}</strong>${t.alias?" ← "+esc(t.alias):""}
            <small>${esc(layerNames[t.scope])} · ${t.kind==="speaker"? "发言人 · "+esc(displayPath(t.rel_path)):esc(t.kind)} ${esc(t.reason)}</small></span>
            ${t.kind==="speaker"?"":shortBtn(`data-reuse="${i}" title="回填到上方表单，可另存到其他词表（当前访谈 / 本项目 / 全局通用）"`,"跨表复用")}
            ${shortBtn(`data-delete="${i}"`,"移除")}</div>`).join("")||'<div class="review-caption">当前范围没有词条。</div>';
          area.querySelectorAll("[data-reuse]").forEach(btn=>btn.onclick=()=>{
            const t=data.terms[Number(btn.dataset.reuse)];
            form.elements.canonical.value=t.canonical;
            form.elements.alias.value=t.alias;
            form.elements.reason.value="";
            kind.value=t.kind;if(!kind.value)kind.value="专名";
            describe();layer.focus();
            query(form,"#review-layer-note").textContent="请选择目标词表，核对后点击「加入词表」。";
          });
          area.querySelectorAll("[data-delete]").forEach(btn=>btn.onclick=()=>guarded(btn,async()=>{
            const t=data.terms[Number(btn.dataset.delete)];
            if(!await confirmAction("移除词条",`将从「${layerNames[t.scope]}」词表移除「${t.canonical}」的对照，已接受的修改会保留。`,"移除词条"))return;
            await post("term_delete",{project:proj,id:t.id,term_scope:t.scope,rel_path:path});
            await refreshTerms();
          },form));
        };
        viewer.onchange=()=>refreshTerms().catch(err=>report(err,form));
        refreshTerms().catch(err=>report(err,form));
        form.onsubmit=e=>{
          e.preventDefault();
          guarded($("review-term-save"),async()=>{
            const fields=Object.fromEntries(new FormData(form));
            const dest=layer.value;
            await post("term_add",{project:proj,...fields,term_scope:dest,rel_path:path});
            form.reset();
            layer.value=dest;viewer.value=dest;describe();
            form.elements.canonical.value="";
            form.elements.alias.value="";
            form.elements.reason.value="";
            await refreshTerms();
          },form);
        };
        const picker=$("review-import-file");
        const btn=query(form,"#review-term-import");
        btn.onclick=()=>picker.click();
        picker.onchange=()=>guarded(btn,async()=>{
          const f=picker.files[0];
          picker.value="";
          if(!f)return;
          if(f.size>4194304) throw error("词表超过 4 MB，请拆分后导入。");
          const base64=await new Promise((resolve,reject)=>{
            const reader=new FileReader();
            reader.onload=()=>resolve(reader.result.split(",")[1]);
            reader.onerror=()=>reject(error("无法读取词表，请检查文件。"));
            reader.readAsDataURL(f);
          });
          const result=await post("term_import",{project:proj,filename:f.name,base64,rel_path:path,term_scope:layer.value});
          viewer.value=layer.value;
          await refreshTerms();
          toast(`已导入 ${result.added} 条词条`,"success");
        },form);
      },true);
  }

  function timestamp(value, fraction=true) {
    if(value==null || !Number.isFinite(value)) return "";
    const ms=Math.round(value*1000), secs=Math.floor(ms/1000);
    const time=[Math.floor(secs/3600),Math.floor(secs/60)%60,secs%60].map(n=>String(n).padStart(2,"0")).join(":");
    return time+(fraction && ms%1000?"."+String(ms%1000).padStart(3,"0"):"");
  }
  function parseTime(value) {
    const s=value.trim().replaceAll("：",":").replace(",",".");
    if (!s) return null;
    if (!/^(?:\d{1,3}:)?\d{1,2}:[0-5]\d(?:\.\d{1,3})?$/.test(s)) throw error("时间码请按 00:03:21 这样的格式填写。");
    const [sec,min,hour]=s.split(":").reverse().map(Number);
    if(min>59 && hour!==undefined) throw error("分钟请填写 00 至 59。");
    return (hour||0)*3600+min*60+sec;
  }
  function computeEstimatedTimes(segments, duration) {
    const out=new Map();
    if(!segments?.length || !Number.isFinite(duration) || duration<=0) return out;
    const weights=segments.map(seg=>Math.max(1, Array.from(String(seg.original||"").replace(/\s+/g,"")).length));
    const anchors=[];
    let lastTime=-1;
    for(let i=0;i<segments.length;i++){
      const seg=segments[i];
      if(seg.start==null || seg.time_warning || !Number.isFinite(seg.start) || seg.start<0 || seg.start>duration) continue;
      if(seg.start<lastTime) continue;
      anchors.push([i, seg.start, seg]);
      lastTime=seg.start;
    }
    const bounds=[[-1,0,null], ...anchors, [segments.length,duration,null]];
    for(let b=0;b<bounds.length-1;b++){
      const [prevIdx, prevStart, prevSeg]=bounds[b];
      const [nextIdx, nextStart]=bounds[b+1];
      const gap=[];
      for(let k=prevIdx+1;k<nextIdx;k++){
        if(segments[k].start==null) gap.push(k);
      }
      if(!gap.length) continue;
      const spanEnd=Math.max(prevStart, nextStart);
      const useExplicitEnd=!!(prevSeg && prevSeg.end!=null && !prevSeg.inferred_end &&
        Number.isFinite(prevSeg.end) && prevSeg.end>=prevStart && prevSeg.end<=spanEnd);
      let spanStart=0, elapsed=0, totalWeight=0;
      if(useExplicitEnd){
        spanStart=prevSeg.end;
        totalWeight=gap.reduce((acc,k)=>acc+weights[k],0);
      } else if(prevSeg){
        spanStart=prevStart;
        elapsed=weights[prevIdx];
        totalWeight=elapsed+gap.reduce((acc,k)=>acc+weights[k],0);
      } else {
        spanStart=0;
        totalWeight=gap.reduce((acc,k)=>acc+weights[k],0);
      }
      const span=Math.max(0, spanEnd-spanStart);
      for(const k of gap){
        const estStart=Math.round((spanStart+span*(elapsed/totalWeight))*10)/10;
        elapsed+=weights[k];
        const estEnd=Math.round((spanStart+span*(elapsed/totalWeight))*10)/10;
        out.set(segments[k].id,{start:estStart,end:Math.max(estStart,estEnd)});
      }
    }
    return out;
  }
  let estimatedTimes=new Map();
  let estimatedKey="";
  function recomputeEstimates(){
    if(!doc || doc.stale || !activeAudioSrc() || !Number.isFinite(audio.duration) || audio.duration<=0){
      estimatedTimes=new Map();
      estimatedKey="";
      return;
    }
    const nextKey=`${doc.version}|${doc.segments.length}|${Math.round(audio.duration*10)}`;
    if(nextKey===estimatedKey) return;
    estimatedKey=nextKey;
    if(!doc.segments.some(s=>s.start==null)){
      estimatedTimes=new Map();
      return;
    }
    estimatedTimes=computeEstimatedTimes(doc.segments, audio.duration);
  }
  async function markHere(s){
    if(!doc || doc.stale || !activeAudioSrc() || !Number.isFinite(audio.duration) || audio.duration<=0) return;
    const ceiling=audio.duration>0.2 ? Math.floor((audio.duration-0.1)*10)/10 : 0;
    const now=Math.min(Math.max(0, Math.round(audio.currentTime*10)/10), Math.max(0, ceiling));
    const end=(s.end!=null && !s.inferred_end && s.end>now) ? s.end : null;
    clearLoop();
    const res=await mutate("time",{segment_id:s.id,start:now,end},{target:s.id});
    if(res){
      const hasUntimed=doc?.segments?.some(seg=>seg.start==null);
      toast("已将 "+timestamp(now,false)+" 设为本段起点"+(hasUntimed?"，其余无时间码段落已重新估算":""),"success");
    }
  }
  function editTime(s) {
    const est=s.start==null ? estimatedTimes.get(s.id) : null;
    modal("核对发言段时间",`
      <div class="rv-sample">${esc(compact(s.original))}</div>
      <div class="rv-pair">
        <label>开始时间<input name="start" placeholder="${est?"约 "+timestamp(est.start,false):"00:03:21"}" value="${timestamp(s.start)}"/></label>
        <label>结束时间<input name="end" placeholder="下一段开始时" value="${s.inferred_end?"":timestamp(s.end)}"/></label>
      </div>
      <p class="review-caption">${est?`当前未记录真实时间码，已按录音时长与字数估算为约 ${timestamp(est.start,false)}。保存后将作为锚点重新估算前后段落；只改变本机回听位置，原件不变。`:"留空的结束时间可借用下一发言段的开始时间。只改变本机回听位置，原始时间码保留在原件中。"}</p>
      <div class="rv-tools">
        ${audio.src?shortBtn("data-now","使用当前播放位置作为开始时间"):""}
        ${s.calibrated?shortBtn("data-clear-time","清除校准"):""}
      </div>
      <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary">保存时间码</button></div>`,
      form=>{
        query(form,"[data-now]")?.addEventListener("click",()=>{form.elements.start.value=timestamp(audio.currentTime);});
        query(form,"[data-clear-time]")?.addEventListener("click",()=>{
          clearLoop();
          mutate("time",{segment_id:s.id,clear:true},{target:s.id},form);
        });
        form.onsubmit=e=>{
          e.preventDefault();
          try {
            const start=parseTime(form.elements.start.value),end=parseTime(form.elements.end.value);
            if (end!=null && (start==null || end<=start)) throw error("请填写开始时间，结束时间应晚于开始时间。");
            if(Number.isFinite(audio.duration) && (start>=audio.duration || end>audio.duration)) throw error("时间超出了录音长度，请重新核对。");
            clearLoop();
            mutate("time",{segment_id:s.id,start,end},{target:s.id},form);
          } catch(err){report(err,form);}
        };
      });
  }

  // Playback uses a local File immediately. Durable changes are scoped to the open transcript.
  const links=new Map();
  const audioChanges=new Map();
  const audioWriter=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
  let audioOrder=0, pickingOrder=0;
  const audioNote=$("review-audio-note");
  const audioHint=audioNote.textContent;
  const linkBtn=$("review-link-audio");
  const picker=$("review-audio-file");
  const bar=$("review-seek");
  const repeat=$("review-repeat");
  let loop=null, pendingTurn=null, currentAudioKey="", objectUrl="", boundAudioUrl="";
  const activeAudioSrc=()=>objectUrl || boundAudioUrl;
  const audioKey=()=>JSON.stringify([project,rel,doc?.version]);
  async function digest(s) {
    const bytes=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(s));
    return Array.from(new Uint8Array(bytes)).map(n=>n.toString(16).padStart(2,"0")).join("");
  }
  const storageKey=async key=>"paper-review-"+await digest(key+librarySuffix);
  const audioHash=file=>digest(JSON.stringify([file.name,file.lastModified,file.size]));
  function clearLoop(){
    loop=null;
    repeat.setAttribute("aria-pressed","false");
    repeat.textContent="段落循环";
  }
  function stopPlayer(){
    clearFollow();
    pendingTurn=null;
    estimatedTimes=new Map();
    estimatedKey="";
    lastClockText="";
    clearLoop();
    audio.pause();
    $("review-play").textContent="播放";
    if(objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl="";
    boundAudioUrl="";
    currentAudioKey="";
    audio.removeAttribute("src");
    audio.load();
    bar.value=0;
    hide("review-playback");
    hide("review-follow");
    hide("review-audio-note",false);
    audioNote.textContent=audioHint;
    linkBtn.textContent="关联录音";
    linkBtn.title="仅供本机回听，录音不上传";
  }
  async function restoreAudio() {
    const key=audioKey();
    renderBindingState();
    if(audioChanges.get(key)?.removing)return;
    if(links.has(key)) return attach(links.get(key),key);
    if(doc.bound_audio?.needs_rebind){
      linkBtn.textContent="重新关联录音";
      audioNote.textContent="无法核对原来的录音与这份稿件是否对应。请重新选择录音。";
      return;
    }
    if(doc.bound_audio?.unlinked)return;
    if(doc.bound_audio?.audio_sha256 && !doc.bound_audio.available){
      audioNote.textContent="本机未找到对应录音。点「关联录音」选择原文件，无需重新转写。";
      return;
    }
    const original=window.TranscriptionUI?.takeFile(project,rel,doc.source_digest);
    if(original){
      attach(original,key);
      try {localStorage.setItem(await storageKey(key),await audioHash(original));} catch {}
      return;
    }
    if(doc?.bound_audio?.available){
      return attachBoundAudio(doc.bound_audio,key);
    }
    try {
      const known=localStorage.getItem(await storageKey(key));
      if(known && audioKey()===key && !activeAudioSrc()) {
        linkBtn.textContent="重新关联录音";
        audioNote.textContent="请重新选择对应的本地录音。浏览器不会自动读取磁盘文件。";
      }
    } catch { /* Browser storage may be disabled. */ }
  }
  function attachBoundAudio(info,key){
    if(!doc || key!==audioKey() || state.activeView!=="cleaning")return;
    const pending=pendingTurn;
    stopPlayer();
    pendingTurn=pending;
    currentAudioKey=key;
    const qs=new URLSearchParams({
      project,
      rel_path: rel,
      lib: document.documentElement.dataset.library || "",
      v: info.audio_sha256 || doc.version || "",
    });
    const resolved=new URL("/api/transcription/bound-audio?"+qs.toString(), location.origin).href;
    boundAudioUrl=resolved;
    audio.src=resolved;
    linkBtn.title="当前录音："+(info.name || "已关联本机录音")+"（仅在本机播放）";
    linkBtn.textContent="更换录音";
    audioNote.textContent="正在读取已关联的本机录音…";
  }
  function attach(file,key){
    if(!doc || key!==audioKey() || state.activeView!=="cleaning")return;
    const pending=pendingTurn;
    stopPlayer();
    pendingTurn=pending;
    currentAudioKey=key;
    links.set(key,file);
    objectUrl=URL.createObjectURL(file);
    audio.src=objectUrl;
    linkBtn.title="当前录音："+file.name+"（仅在本机播放）";
    linkBtn.textContent="更换录音";
    audioNote.textContent="正在读取录音…";
  }
  function renderBindingState(){
    const change=doc && audioChanges.get(audioKey());
    const label=$("review-binding-status"),retry=$("review-binding-retry");
    const dismiss=$("review-binding-dismiss");
    label.textContent=change?.error || (change ? (change.removing?"正在解除关联…":"正在保存本机关联…") : "");
    hide(label.id,!label.textContent);
    hide(retry.id,!change?.error);
    hide(dismiss.id,!change?.error);
    dismiss.onclick=change?.error ? ()=>{
      if(doc && audioChanges.get(audioKey())===change){
        audioChanges.delete(audioKey());
        renderBindingState();
      }
    } : null;
    retry.textContent=change?.removing?"重试解除":"重试关联";
    retry.onclick=change?.error ? ()=>{
      if(doc && !doc.stale && writable() && audioChanges.get(audioKey())===change)
        saveAudioChoice(change.file);
    } : null;
  }
  async function saveAudioChoice(file){
    const key=audioKey(), removing=!file;
    const change={file,removing};
    audioChanges.set(key,change);
    const fields={...scope(), source_digest:doc.source_digest, audio_epoch:doc.audio_epoch,
      audio_writer:audioWriter, audio_order:++audioOrder};
    renderBindingState();
    try{
      let result;
      if(removing){
        result=await api("/api/transcription/unbind-audio",{method:"POST",keepalive:true,
          headers:{"Content-Type":"application/json"},body:JSON.stringify(fields)});
      }else{
        const body=new FormData();
        for(const [name,value] of Object.entries(fields))body.append(name,value);
        body.append("recording",file);
        result=await api("/api/transcription/bind-audio",{method:"POST",body});
      }
      if(audioChanges.get(key)!==change)return;
      if(removing && !result.ok)throw error("请稍后重试解除关联。");
      if(!removing && (!result.bound || !result.bound_audio?.available)){
        if(result.matched===false){
          links.delete(key);
          audioChanges.delete(key);
          if(doc && audioKey()===key){
            stopPlayer();
            restoreAudio();
            notice("这份录音与转写时使用的录音不一致。请重新选择原录音。");
          }
          return;
        }
        throw error("还无法保存关联，请核对文件后重试。");
      }
      audioChanges.delete(key);
      if(doc && audioKey()===key){
        doc.bound_audio=removing ? {available:false} : result.bound_audio;
        renderBindingState();
      }
    }catch(err){
      if(audioChanges.get(key)!==change)return;
      change.error=removing ? "还不能确认录音已解除关联。" : "录音关联未能保存。";
      change.error+=" "+issueMessage(err);
      if(doc && audioKey()===key && state.activeView==="cleaning")renderBindingState();
      else toast(change.error,"error");
    }
  }
  let pickingKey;
  linkBtn.onclick=()=>{pickingKey=audioKey();picker.click();};
  picker.oncancel=()=>{pendingTurn=null;pickingKey=null;};
  picker.onchange=async()=>{
    const key=pickingKey || audioKey(),file=picker.files[0];
    const choice=++pickingOrder;
    pickingKey=null;picker.value="";
    if (!file || key!==audioKey() || !doc) return;
    if (!/\.(mp3|wav|m4a)$/i.test(file.name)) return notice("请选择 MP3、WAV 或 M4A 录音。");
    try {
      const ident=await storageKey(key),name=await audioHash(file);
      const known=localStorage.getItem(ident);
      if (known && known!==name && !await confirmAction("录音与上次不同","这份访谈已有其他录音记录。请确认新录音和当前转录稿对应，原录音不会被改写。","更换录音")) return;
      if(choice!==pickingOrder || key!==audioKey() || state.activeView!=="cleaning")return;
      localStorage.setItem(ident,name);
    } catch { /* Still usable without persistent browser storage. */ }
    if(choice!==pickingOrder || !doc || doc.stale || key!==audioKey() || state.activeView!=="cleaning")return;
    attach(file,key);
    if(writable())saveAudioChoice(file);
  };
  function forgetProject(proj) {
    const run=publications.get(proj);
    if (run) {run.stopping=true;publications.delete(proj);clearClientTaskState(run.id);}
    for(const key of audioChanges.keys())if(JSON.parse(key)[0]===proj)audioChanges.delete(key);
    for (const [id, record] of state.tasks.reviewJobs) {
      if (record.project===proj) {
        state.tasks.reviewJobs.delete(id);
        state.tasks.dismissed.add(id);
      }
    }
    renderTaskDock();
    for (const [key] of links) {
      if (JSON.parse(key)[0]!==proj) continue;
      links.delete(key);
      storageKey(key).then(id=>localStorage.removeItem(id)).catch(()=>{});
    }
    window.TranscriptionUI?.forget(proj);
    if(project===proj) stopPlayer();
  }
  $("review-unlink").onclick=()=>{
    if(!doc || doc.stale || currentAudioKey!==audioKey())return;
    ++pickingOrder;
    const key=audioKey();
    links.delete(key);
    storageKey(key).then(id=>localStorage.removeItem(id)).catch(()=>{});
    stopPlayer();
    if(writable())saveAudioChoice(null);
  };
  audio.onloadedmetadata=()=>{
    const src=activeAudioSrc();
    if (!src || audio.src!==src) return;
    hide("review-playback",false);
    hide("review-audio-note");
    bar.max=Number.isFinite(audio.duration)?audio.duration:0;
    audio.playbackRate=Number($("review-rate").value);
    tick();
    notice("");
    recomputeEstimates();
    if(doc && !doc.stale) renderDocument(false);
    hide("review-follow", !doc?.segments.some(s=>s.source_timing && s.start!=null));
    if (pendingTurn) {
      const s=pendingTurn;
      pendingTurn=null;
      playTurn(s);
    }
  };
  audio.onerror=()=>{
    if(!activeAudioSrc())return;
    if(boundAudioUrl && doc?.bound_audio) doc.bound_audio.available=false;
    links.delete(currentAudioKey);
    stopPlayer();
    notice("无法播放这份录音。请核对本地文件是否可用，或另选 MP3、WAV。访谈稿和校对记录已保留。");
  };
  function playAudio(){
    const src=activeAudioSrc();
    audio.play().catch(err=>{
      // pause(), switching transcripts and detaching an object URL cancel pending play().
      if(err?.name==="AbortError" || src!==activeAudioSrc() || !src)return;
      notice("未能开始回听。请点击播放，或重新关联本地录音。");
    });
  }
  function playTurn(s){
    const pos=s.start!=null ? s.start : estimatedTimes.get(s.id)?.start;
    if(pos==null || doc.stale)return;
    if(!activeAudioSrc()) { pendingTurn=s;linkBtn.click();return; }
    if(audio.readyState===0) {pendingTurn=s;return;}
    if(pos>=audio.duration) return notice("本段超出了录音长度，请核对时间码或更换录音。");
    clearLoop();
    audio.currentTime=pos;
    target=s.id;
    playAudio();
  }
  const follow=$("review-follow");
  const clockEl=$("review-clock");
  let playing=null, sequence=[], priorSegments=null, priorFollowFilter="", lastClockText="", lastMissingFollowId="";
  function clearFollow(){
    playing?.removeAttribute("aria-current");
    playing=null;
    sequence=[];
    priorSegments=null;
    priorFollowFilter="";
    lastMissingFollowId="";
  }
  function followTurn(){
    if(!doc || doc.stale || follow.classList.contains("hidden") || follow.getAttribute("aria-pressed")!=="true"
       || !activeAudioSrc() || isModalOpen() || saving || window.getSelection()?.toString()) return;
    if(priorSegments!==doc.segments || priorFollowFilter!==turnFilter){
      priorSegments=doc.segments;
      priorFollowFilter=turnFilter;
      lastMissingFollowId="";
      const pool=turnFilter==="listen" ? doc.segments.filter(isListenTurn) : doc.segments;
      sequence=pool.filter(s=>s.start!=null && !s.time_warning).sort((a,b)=>a.start-b.start);
    }
    let left=0,right=sequence.length;
    while(left<right){
      const mid=(left+right)>>1;
      if(sequence[mid].start<=audio.currentTime) left=mid+1;
      else right=mid;
    }
    const s=sequence[left-1];
    if(!s || (s.end!=null && audio.currentTime>=s.end)){
      playing?.removeAttribute("aria-current");
      playing=null;
      return;
    }
    if(playing?.isConnected && playing.dataset.segment===s.id)return;
    playing?.removeAttribute("aria-current");
    const selector=`[data-segment="${s.id}"]`;
    let node=turns.querySelector(selector);
    if(!node){
      // Never loop renderDocument() repeatedly for a segment that cannot be displayed in the current filter.
      if(lastMissingFollowId===s.id) return;
      lastMissingFollowId=s.id;
      target=s.id;
      renderDocument(true);
      node=turns.querySelector(selector);
    }
    if(node){
      lastMissingFollowId="";
      playing=node;
      playing.setAttribute("aria-current","time");
      if(playing.offsetTop<turns.scrollTop || playing.offsetTop+playing.offsetHeight>turns.scrollTop+turns.clientHeight)
        turns.scrollTop=Math.max(0,playing.offsetTop-24);
    } else {
      playing=null;
    }
  }
  follow.onclick=()=>{
    const on=follow.getAttribute("aria-pressed")!=="true";
    follow.setAttribute("aria-pressed",String(on));
    if(on)followTurn();else clearFollow();
  };
  function tick(){
    if(loop && audio.currentTime>=loop.end) audio.currentTime=loop.start;
    const nextClock=timestamp(audio.currentTime,false)+" / "+timestamp(audio.duration,false);
    if(nextClock!==lastClockText){
      lastClockText=nextClock;
      clockEl.textContent=nextClock;
    }
    if(document.activeElement!==bar) bar.value=audio.currentTime;
    followTurn();
  }
  audio.ontimeupdate=tick;
  audio.onplay=()=>{$("review-play").textContent="暂停";};
  audio.onpause=()=>{$("review-play").textContent="播放";};
  audio.onended=()=>{if(loop){audio.currentTime=loop.start;playAudio();}};
  $("review-ahead").onclick=()=>{clearLoop();audio.currentTime=Math.min(audio.duration,audio.currentTime+5);};
  $("review-back").onclick=()=>{clearLoop();audio.currentTime=Math.max(0,audio.currentTime-5);};
  $("review-play").onclick=()=>audio.paused?playAudio():audio.pause();
  bar.oninput=()=>{clearLoop();audio.currentTime=Number(bar.value);};
  $("review-rate").onchange=e=>{audio.playbackRate=Number(e.target.value);};
  repeat.onclick=()=>{
    if (loop) return clearLoop();
    const s=byId(playing?.isConnected ? playing.dataset.segment : target);
    if(s?.start==null || s.end==null || s.start>=s.end || s.end>audio.duration || s.time_warning)
      return notice("请先选中一段发言，核对开始和结束时间后再循环。");
    playTurn(s);
    loop={start:s.start,end:s.end};
    repeat.setAttribute("aria-pressed","true");
    repeat.textContent="结束循环";
  };

  let job=null,pollTimer=null,watchSeq=0;
  const clients={
    codex:"Codex",
    claude:"Claude Code",
    antigravity:"Antigravity",
    workbuddy:"WorkBuddy",
    deepseek_harness:"DeepSeek Harness",
    trae:"Trae",
    qwen_code:"Qwen Code",
    kimi:"Kimi Code",
    cursor:"Cursor",
    other:"其他 MCP 智能助手",
  };
  const jobLabels={running:"进行中",error:"未完成",stopped:"已停止",done:"已完成",unknown:"执行状态待核对",
    partial:"部分完成",pending:"待处理",check:"费用待核对"};
  function setJob(j) {
    job=j;
    recordReviewJob(j);
  }

  // A reopened workbench initially has only the task stream. Retrieve the assistant
  // name and stop status on demand, without restarting a job or sending any text.
  async function refreshNotifications() {
    const {active,recent,reviewJobs,dismissed}=state.tasks;
    for (const t of [...active,...recent]) {
      if (t.kind!=="review" || !t.meta?.job_id || dismissed.has(t.task_id)) continue;
      const saved=reviewJobs.get(t.task_id);
      if (saved && saved.status!=="error") continue;
      try {
        const result=await post("job_status",{project:t.meta.project,id:t.meta.job_id});
        if (result.job?.task_id===t.task_id) recordReviewJob(result.job);
      } catch { /* The stream still supplies progress if details are unavailable. */ }
    }
  }

  function taskCard(t, dismiss="") {
    const j=t.job;
    const active=t.status==="running";
    const name=j?.mode==="api" ? "模型" : clients[j?.agent] || "一手资料";
    const usage=j?.usage || t.meta?.usage;
    const chars=j?.chars_sent ?? t.meta?.chars_sent;
    const total=j?.total ?? t.total;
    const done=j?.done ?? t.current;
    const added=j?.added ?? t.meta?.added;
    const controls=j?.status==="unknown" || (active && j?.stop_requested) ? "" : active ? shortBtn("data-stop",!j?"停止任务":j.mode==="api"?"停止后续请求":"撤销并停止"):
      t.status==="done"?"":shortBtn("data-resume","仅重试未完成步骤");
    const more=usage || chars || j?.mode==="agent";
    const detail=j?.detail || t.error || t.summary || t.detail;
    return `<div class="task-card review-job ${esc(t.status)}" data-task-id="${esc(t.task_id)}">
      <div class="task-card-head">
        <strong class="task-card-title">${esc(name)} 清洗 · ${esc(jobLabels[t.status] || "需检查")}</strong>
        <span class="task-card-pct">${esc(done || 0)}/${esc(total || 0)} 批</span>
      </div>
      <div class="review-stats">${esc(formatProjectName(t.meta?.project))} · 新增 ${esc(added || 0)} 条建议</div>
      ${detail && (!more || t.status!=="done")?`<div class="task-card-detail">${esc(detail)}</div>`:""}
      ${more?`<details><summary>用量明细</summary>
        <div class="review-caption">${detail && t.status==="done"?esc(detail)+"<br>":""}${j?.mode==="api"?"已发起初校请求":"已交给助手"} ${esc(chars || 0)} 字<br>
        ${usage?`${partialUsage(j)?"部分请求的用量（Token）":"已用 Token（模型处理文字的计量单位）"}<br>${esc(tokenText(usage," / "))}`:"Token 用量未提供"}<br>
        ${j?.mode==="api"?"实际用量和费用以服务商账单为准":"客户端未提供剩余额度"}</div></details>`:""}
      ${shortBtn("data-review-open","查看清洗任务")} ${controls} ${dismiss}
    </div>`;
  }

  async function taskAction(button, task) {
    const scope={project:task.meta.project,id:task.meta.job_id};
    if ("reviewOpen" in button.dataset) {
      showNotificationCenter(false);
      window.openReview(scope.project,task.job?.paths?.[0]);
      return;
    }
    button.disabled=true;
    try {
      if ("stop" in button.dataset) {
        const result=await post("job_stop",{...scope,task_id:task.task_id});
        recordReviewJob(result.job);
        if(result.job.status==="stopped") flashNotification("已停止","info",result.job.detail);
        if(project===scope.project && state.activeView==="cleaning") watchJob();
      } else if ("resume" in button.dataset) {
        const {job:retry}=await post("job_status",scope);
        if (!retry || retry.task_id!==task.task_id) throw error("任务进度已更新，请重新核对。");
        const pre=await post("job_preview",{project:scope.project,retry_id:retry.id});
        showNotificationCenter(false);
        showPreview(pre,retry.paths);
      }
    } catch(err) { toast(issueMessage(err),"error"); }
    finally { if(button.isConnected) button.disabled=false; }
  }
  async function watchJob(){
    clearTimeout(pollTimer);
    const seq=++watchSeq,proj=project;
    try {
      const data=await post("job_status",{project:proj});
      if(seq!==watchSeq || proj!==project || state.activeView!=="cleaning")return;
      const finished=job?.status==="running" && data.job?.status!=="running";
      setJob(data.job);
      $("review-history").textContent=job?.review_pending ? "执行记录 · 待确认" : "执行记录";
      syncMoreMenuState();
      if(job?.status==="running") pollTimer=setTimeout(watchJob,1500);
      else if (finished) {
        const list=await post("list",{project:proj});
        if (seq!==watchSeq || proj!==project || state.activeView!=="cleaning") return;
        files=list.files.filter(f=>supports(f.rel_path));
        renderFiles();
        if (job?.paths.includes(rel) && files.some(f=>f.rel_path===rel) && !saving) {
          filter="pending";type="";queueHidden=false;
          await openFile(files.find(f=>f.rel_path===rel));
        }
      }
    } catch(err){if(proj===project && state.activeView==="cleaning") notice(issueMessage(err),watchJob);}
  }

  function agentInstructions(data){
    modal("交给智能助手",`
      ${data.launch_error?`<p class="rv-warning">${esc(data.launch_error)}</p>`:""}
      <p>请在已接入清洗工具的助手中打开独立对话，粘贴以下指令。模型和思考强度由该对话决定，关闭网页搜索。只使用本次清洗工具，关闭其他资料库、终端和文件访问。</p>
      <textarea rows="8" id="review-instruction" readonly>${esc(data.prompt)}</textarea>
      <small class="review-caption">含短期任务凭据，仅交给选定的助手。关闭后无法再次查看。领取失败时请撤销任务后重试。</small>
      <div class="modal-footer">${closeBtn}<button class="btn btn-primary" type="button" id="review-copy-instruction">复制清洗任务指令</button></div>`,
      form=>query(form,"#review-copy-instruction").onclick=()=>copyPlainText(data.prompt));
  }
  const strengths={none:"关闭",minimal:"最少",low:"低",medium:"中等",high:"高",xhigh:"很高",max:"最大",ultra:"超高",persistent:"持续"};
  const strength=k=>strengths[k] || k;
  const selection=c=>c ? (c.model || "模型未回报")+" · "+(c.effort?strength(c.effort):"强度未回报") : "由客户端决定";
  async function startWithReceipt(pre,options={}) {
    const scope={project:pre.project,request_id:pre.request_id};
    try {
      return await post("job_start",{...scope,ticket:pre.ticket,confirmed:true,...options});
    } catch (err) {
      // The initial reply might have been lost. Never replay a write or
      // recover the one-time code from the journal.
      if (!pre.request_id || project!==pre.project) throw err;
      let saved;
      try { saved=(await post("job_status",scope)).job; } catch { /* original error below */ }
      if (!saved || saved.request_id!==pre.request_id) throw err;
      return {job:saved,recovered:true};
    }
  }
  function showPreview(pre, paths) {
    const isAgent=pre.mode==="agent", recipient=isAgent ? clients[pre.agent] : pre.model+" · "+pre.base_url;
    const money=n=>Number(n).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:5});
    const checking=pre.public_queries?.length>0 && !pre.batches && !pre.checks;
    if(checking)return confirmSearch(pre);
    modal("确认清洗范围",`
      <dl class="confirm-fields rv-preview">
        ${row("项目",formatProjectName(pre.project))}
        ${row("接收方",recipient)}
        ${isAgent?row("模型与思考强度",selection(pre.choice)):""}
        ${row("联网事实核验",pre.discover?"仅识别候选，待你另行确认后才搜索":pre.public_queries?.length ? pre.public_queries.join(" / ") : "关闭")}
        ${pre.discover && pre.draft_queries?.length?row("手动补充的候选",pre.draft_queries.join(" / ")):""}
        ${pre.public_queries?.length?row("另行发送","仅将以上公开关键词交给独立 Codex 会话。搜索可能改写关键词，会消耗额外额度。结果只供核对。"):""}
        ${row("转录文字",`${pre.files} 份 · ${Number(pre.chars).toLocaleString("zh-CN")} 字`)}
        ${row("处理批次",`正文 ${pre.batches} 批，一致性检查 ${pre.checks} 批`)}
        ${pre.parallelism>1?row("处理顺序",pre.effective_parallelism===1?"上次遇到服务限制，改为逐份处理":`最多同时 ${pre.parallelism} 份，逐稿按序。停止后已发出的请求仍可能计费。`):""}
        ${pre.done?row("保留进度",`已完成 ${pre.done} 批，仅重试剩余步骤`):""}
        ${pre.done&&pre.remaining_chars!=null?row("剩余初校正文",Number(pre.remaining_chars).toLocaleString("zh-CN")+" 字"):""}
        ${row("随稿词条",pre.terms+" 条"+(pre.include_global_terms?" · 允许匹配全局词条":" · 不发送全局词条"))}
        ${row("政策与档案",pre.include_policy?(pre.policy_references.length?"将发送 "+pre.policy_references.length+" 段摘录":"未匹配到可用摘录，不发送档案"):"仅在本机参考")}
        ${isAgent?row("启动方式",pre.launch?(pre.agent==="workbuddy"?"通过 WorkBuddy 开放平台转交指令和一次性领取码":"启动独立助手任务"):"复制清洗任务指令"):
          row("预计请求",pre.requests+" 次")+row("预计费用",`${money(pre.cost_min)} ～ ${money(pre.cost_max)} ${pre.currency==="CNY"?"人民币":"美元"}`)}
      </dl>
      ${pre.remaining_documents?.length?`<details><summary>待处理稿件 · ${pre.remaining_documents.length} 份</summary>
        ${pre.remaining_documents.map(d=>`<div class="rv-line"><span>${esc(displayPath(d.path))}</span><small>剩余 ${Number(d.pending)} 批</small></div>`).join("")}</details>`:""}
      ${pre.split_retry?'<p class="rv-callout">上次回复不完整。只拆小回复不完整的批次，之前已完成的内容不再安排初校。请核对本次批次和费用。</p>':""}
      ${pre.batch_version===2?`<details id="review-batch-details"><summary>分批依据</summary>
        <p>优先按完整发言安排。已计入说话人、说明、相邻语境、获准词条和档案摘录。疑点密集时会留出更多回复空间。</p>
        <p class="review-caption">${isAgent?"每批按清洗工具实际交付的文字估算。助手自行控制模型调用和额度，批次数不等于模型调用次数。":
          "单次总容量按 "+Number(pre.context_limit).toLocaleString("zh-CN")+" Token 估算。每次最多预留 "+Number(pre.max_output_tokens/Math.max(1,pre.requests)).toLocaleString("zh-CN")+" Token 用于回复，实际计量以服务商为准。"}
          本次最大一批约 ${Number(pre.largest_request_bytes).toLocaleString("zh-CN")} 字节。</p></details>`:
        pre.batch_version===1?'<p class="review-caption">旧任务沿用原来的分批方式，已完成范围保持不变。</p>':""}
      ${pre.policy_references?.length?`<details class="rv-policy-preview"><summary>核对将发给${isAgent?"助手":"模型"}的档案标题、位置和摘录</summary>
        ${pre.policy_references.map(r=>`<div class="rv-sample">第 ${r.batch} 批 · ${esc(r.title)} · ${esc(r.location)}<br>${esc(r.excerpt)}</div>`).join("")}</details>`:""}
      <details><summary>核对文件清单</summary><div class="rv-sample">${paths.map(p=>esc(displayPath(p))).join("\n")}</div></details>
      ${!pre.batches&&!pre.checks?'<div class="rv-callout">已完成校对，不再发送访谈文字。</div>':`
      <div class="rv-callout">所选访谈${pre.done?"的剩余任务所需原话、相邻语境":"全文"}及获准的词条和档案摘录将分批交给${isAgent?"助手，助手可能将文字发给云端模型":"上述模型服务"}。不会发送原始录音。请确认有权分享这些内容。</div>`}
      <small class="review-caption">${isAgent?"助手自行安排工具调用，可能消耗订阅额度或产生费用。请使用独立对话，仅开启清洗工具。":"费用按填写的模型单价估算，以服务商实际账单为准。停止后，已发出的请求仍可能计费。"}</small>
      ${pre.other_unsettled?'<p class="rv-callout">同一稿件还有费用待核对的任务。本次按以上范围发送，可能包含已处理的正文。可关闭并从「执行记录」继续原任务。</p>':""}
      ${pre.needs_cost_check?'<label class="inline-check rv-warning"><input type="checkbox" name="cost_checked" required />上次请求可能已经计费。我已向服务商核对，确认按本次范围发送。</label>':""}
      <div class="modal-footer">${closeBtn}<button class="btn btn-primary" id="review-send" type="submit">${isAgent?"授权本次清洗":"确认并开始"}</button></div>`,
      form=>form.onsubmit=e=>{
        e.preventDefault();
        // Older tasks can have both transcript batches and searches left. Require both screens.
        if(pre.public_queries?.length) return confirmSearch(pre,()=>showPreview(pre,paths));
        guarded(query(form,"#review-send"),async()=>{
          const result=await startWithReceipt(pre,{cost_checked:form.elements.cost_checked?.checked===true});
          if (project===pre.project && state.activeView==="cleaning") {setJob(result.job);watchJob();}
          else recordReviewJob(result.job);
          if (!form.isConnected) return;
          if(result.prompt && (!pre.launch || result.launch_error)) agentInstructions(result);
          else {
            closeModal();
            if(result.recovered) toast(result.job.execution==="manual" && !result.job.claimed && result.job.status==="running"
              ? "已查回任务。领取指令不能重新显示，请在执行记录停止后重新授权。" : "已查回原任务，未重复提交。","info");
            else if(!state.tasks.finished.has(result.job.task_id))
              flashNotification("清洗已提交","success","点通知中心查看进度或停止后续请求");
          }
        },form);
      });
  }
  function startDialog(retry=null) {
    const proj=project,group=files.slice(),orig=rel;
    if (!group.length) return;
    modal("启动工作台清洗 · "+formatProjectName(proj),`
      <div class="rv-options">
        <label><input type="radio" name="review-method" value="agent" />智能助手</label>
        <label><input type="radio" name="review-method" value="local" checked />本机检查</label>
        <label><input type="radio" name="review-method" value="api" />外部 API</label>
      </div>
      <div class="review-caption" id="review-method-help"></div>
      <div class="rv-line"><strong id="review-chosen"></strong>
        <span>${shortBtn('id="review-select-all"',"全选") + shortBtn('id="review-select-none"',"清空")}</span></div>
      <div class="batch-list">${group.map((f,i)=>`
        <label class="batch-item"><input type="checkbox" data-idx="${i}" ${orig===f.rel_path?"checked":""} ${f.stale?"disabled":""} />
        <span>${esc(f.title || displayPath(f.rel_path))}<small>${esc(displayPath(f.rel_path))} ${f.stale?"· 请先核对变更":""}</small></span></label>`).join("")}</div>
      <div class="review-caption">本项目「政策与档案」共 ${policyCount} 份，仅作权威参考，不参与清洗。请先同步新增档案。</div>
      <label class="inline-check hidden" id="review-include-policy"><input type="checkbox" name="include_policy"/>附上本项目相关档案摘录，预览后再发送</label>
      <label class="inline-check hidden" id="review-include-terms"><input type="checkbox" name="include_terms"/>同时发送适用的本稿和项目词条，可能含专名</label>
      <label class="inline-check hidden" id="review-include-global"><input type="checkbox" name="include_global_terms"/>同时发送匹配的全局通用词条</label>
      <div class="hidden rv-agent-options">
        <label>选择助手<select id="review-agent">${Object.entries(clients).map(([k,n])=>`<option value="${k}">${n}</option>`).join("")}</select></label>
        <div id="review-agent-detail" class="review-caption"></div>
        <label class="inline-check"><input type="checkbox" id="review-launch" />从工作台转交任务</label>
        <div id="review-codex" class="hidden">
          <div class="rv-pair">
            <label>模型<select id="review-model"></select></label>
            <label>思考强度<select id="review-effort"></select></label>
          </div>
          <p class="review-caption" id="review-catalog"></p>
          <label class="inline-check"><input type="checkbox" id="review-web" />自动识别待核验事实（确认后才联网）</label>
          <div id="review-public" class="hidden">
            <small>Codex 通读时提取政策、日期和公开数据等关键词，不搜索网页。校对后在「执行记录」逐条勾选和修改，再确认联网。</small>
            <details><summary>手动补充关键词（可留空）</summary>
              <label>每行一项，最多五项。请勿填写姓名、住址或访谈原话。
              <textarea id="review-queries" rows="2" placeholder="例如　中华人民共和国民法典 施行日期" autocomplete="off"></textarea></label>
            </details>
          </div>
        </div>
        <small id="review-manual-model">复制指令时，请在助手中选择模型和思考强度。请关闭该对话的网页搜索。</small>
        ${shortBtn('id="review-connect"',"查看助手接入说明")}
      </div>
      <div id="review-price-info" class="hidden"></div>
      <div id="review-parallel" class="hidden">
        <label>同时清洗上限
          <select name="parallelism">
            <option value="1">逐份处理（默认）</option>
            <option value="2">最多 2 份</option>
            <option value="3">最多 3 份</option>
          </select>
        </label>
        <p class="review-caption">同一份稿件仍按顺序处理。查资料或本机繁忙时自动放慢，助手能否同时处理多份取决于客户端。</p>
      </div>
      <details id="review-capacity" class="hidden"><summary>模型容量（选填）</summary>
        <p class="review-caption">默认按保守容量安排。如服务商给出的上限更小，请相应调低。长发言和疑点密集的段落会拆成小批。</p>
        <div class="rv-pair">
          <label>总容量（Token）<select name="context_limit">
            ${[8192,16384,32768,65536,131072].map(n=>`<option value="${n}" ${n===32768?"selected":""}>${n.toLocaleString("zh-CN")}</option>`).join("")}
          </select></label>
          <label>每次预留回复（Token）<select name="output_limit">
            ${[1024,2048,4096,8192].map(n=>`<option value="${n}" ${n===4096?"selected":""}>${n.toLocaleString("zh-CN")}</option>`).join("")}
          </select></label>
        </div>
      </details>
      <div class="modal-footer">${closeBtn}<button class="btn btn-primary" type="submit" id="review-preview">开始检查</button></div>`, form=>{
        const submit=query(form,"#review-preview");
        const inputs=Array.from(form.querySelectorAll("[data-idx]"));
        const method=form.elements["review-method"];
        const agent=query(form,"#review-agent");
        const launch=query(form,"#review-launch");
        const info=query(form,"#review-price-info");
        const model=query(form,"#review-model"), effort=query(form,"#review-effort");
        const web=query(form,"#review-web"), keywords=query(form,"#review-queries");
        const direct=()=>method.value==="agent" && agent.value==="codex" && launch.checked;
        const catalog=()=>{
          const list=config.codex_models || [];
          model.innerHTML=list.map(v=>`<option value="${esc(v.model)}">${esc(v.model)}</option>`).join("") || "<option value=''>客户端默认</option>";
          model.disabled=effort.disabled=!list.length;
          query(form,"#review-catalog").textContent=list.length?
            "选项来自本机 Codex。独立任务在后台运行，可在「执行记录」查看进度。":
            "未读到本机模型列表，将使用 Codex 默认设置。可更新客户端并登录后重试。";
          model.onchange=()=>{
            const entry=list.find(v=>v.model===model.value);
            effort.innerHTML=entry?.efforts.map(k=>`<option value="${esc(k)}">${esc(strength(k))}</option>`).join("") || "<option value=''>客户端默认</option>";
            if(entry)effort.value=entry.default;
          };
          model.onchange();
        };
        const picked=()=>inputs.filter(b=>b.checked && !b.disabled).map(b=>group[b.dataset.idx]);
        let config=null;
        const change=()=>{
          const m=method.value;
          const selected= picked().length;
          query(form,"#review-chosen").textContent=`已选 ${selected} 份`;
          const workers=form.elements.parallelism;
          query(form,"#review-parallel").classList.toggle("hidden",m==="local" || selected<2);
          workers.disabled=m==="local" || selected<2;
          workers.options[2].disabled=selected<3;
          if(Number(workers.value)>selected)workers.value="1";
          query(form,"#review-method-help").textContent={
            local:"根据词表和文本规则生成待审建议。全程在本机进行，原件不会改动。",
            api:"所选访谈全文会分批发给已配置的模型。请先预览请求次数和预计费用。",
            agent:"由助手使用自己的模型分批处理所选全文。无需另填接口密钥，录音留在本机。",
          }[m];
          query(form,".rv-agent-options").classList.toggle("hidden",m!=="agent");
          query(form,"#review-include-terms").classList.toggle("hidden",m==="local");
          query(form,"#review-include-global").classList.toggle("hidden",m==="local");
          query(form,"#review-include-policy").classList.toggle("hidden",m==="local" || !policyCount);
          info.classList.toggle("hidden",m!=="api");
          query(form,"#review-capacity").classList.toggle("hidden",m!=="api");
          if(m==="api"){
            const reply=form.elements.output_limit;
            const room=Number(form.elements.context_limit.value)-4096;
            for(const option of reply.options)option.disabled=Number(option.value)>room;
            if(Number(reply.value)>room)reply.value="4096";
            const ready=config?.price && config.configured;
            info.innerHTML=`<div class="rv-line"><span class="review-caption">${!config?"正在核对设置…":ready?
              esc(config.model)+" · 费用按已保存单价估算":"请先保存模型设置和访谈清洗单价。"}</span>${shortBtn("data-config","模型与单价设置")}</div>`;
            query(info,"button").onclick=()=>openSettingsModal("llm");
          }
          const entry=config?.agents.find(c=>c.id===agent.value);
          query(form,"#review-agent-detail").textContent=entry?.detail || "可通过专用接入复制任务指令。";
          launch.disabled=!entry?.available;
          if(launch.disabled)launch.checked=false;
          query(form,"#review-codex").classList.toggle("hidden",!direct());
          query(form,"#review-manual-model").classList.toggle("hidden",direct());
          if(!direct())web.checked=false;
          query(form,"#review-public").classList.toggle("hidden",!web.checked);
          submit.textContent=m==="local"?"开始检查":"预览清洗范围";
          submit.disabled=!selected || m==="api" && (!config?.configured || !config?.price);
        };
        form.onchange=change;
        query(form,"#review-connect").onclick=()=>openSettingsModal("mcp");
        for (const mode of ["all","none"]) query(form,"#review-select-"+mode).onclick=()=>{
          inputs.forEach(b=>{b.checked=!b.disabled && mode==="all";});change();
        };
        change();
        if(!retry)post("job_settings",{}).then(c=>{config=c;if(form.isConnected){catalog();change();}}).catch(err=>report(err,form));
        const handle=async()=>{
          const m=method.value,chosen=picked();
          if (!retry && !chosen.length)throw error("请先勾选访谈稿。");
          if (!retry && m==="local") {
            let count=0;
            for (const f of chosen){
              if(!form.isConnected || project!==proj)break;
              submit.textContent=`正在检查 ${count+1}/${chosen.length} 份`;
              const base={project:proj,rel_path:f.rel_path};
              const opened=await post("open",base);
              await post("scan",{...base,version:opened.version});
              count++;
            }
            if (form.isConnected) closeModal();
            if (project===proj) {
              filter="pending";type="";selected="";queueHidden=false;
              await refresh();
              toast(`已检查 ${count} 份。请核对建议。`,"success");
            }
            return;
          }
          const payload=retry?{project:proj,retry_id:retry.id}:
            {project:proj,mode:m,paths:chosen.map(f=>f.rel_path),include_terms:form.elements.include_terms.checked,include_global_terms:form.elements.include_global_terms.checked,
              include_policy:!!policyCount && form.elements.include_policy.checked,
              agent:agent.value,launch:m==="agent" && launch.checked};
          if(!retry && chosen.length>1 && Number(form.elements.parallelism.value)>1){
            payload.parallelism=Number(form.elements.parallelism.value);
          }
          if(!retry && m==="api"){
            payload.context_limit=Number(form.elements.context_limit.value);
            payload.output_limit=Number(form.elements.output_limit.value);
          }
          if(!retry && direct()){
            if(model.value)payload.choice={model:model.value,effort:effort.value};
            if(web.checked){
              payload.discover=true;
              payload.draft_queries=keywords.value.split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
            }
          }
          const pre=await post("job_preview",payload);
          if(form.isConnected)showPreview(pre,retry?retry.paths:payload.paths);
        };
        form.onsubmit=e=>{e.preventDefault();guarded(submit,handle,form);};
        if (retry) {
          form.innerHTML=`<p>正在核对上次的发送范围和未完成的批次…</p><div class="modal-footer">${closeBtn}</div>`;
          handle().catch(err=>report(err,form));
        }
      },true);
  }

  const reviewTools={claim_review_task:"领取任务",get_review_batch:"读取批次",get_review_context:"查阅上下文",
    lookup_review_terms:"查阅词表",submit_review_proposals:"回交建议",get_review_progress:"核对进度",finish_review_task:"提交完成"};
  const recordDate=v=>v?new Date(v).toLocaleString("zh-CN",{hour12:false}):"旧任务未记录";
  const recordName=j=>j.mode==="local"?"本机检查":j.mode==="api"?"外部 API":clients[j.agent] || "智能助手";
  const tokenText=(u,sep=" · ")=>u?[
    "输入 "+(u.input_tokens??"未回报"),"输出 "+(u.output_tokens??"未回报"),
    ...(u.cache_tokens==null?[]:["缓存 "+u.cache_tokens]),
    ...(u.total_tokens==null?[]:["合计 "+u.total_tokens]),
  ].join(sep):"未回报";
  const partialUsage=j=>j?.mode==="api" && j.usage && (j.usage_fields?
    Object.values(j.usage_fields).some(n=>n<j.api_calls) : j.usage_receipts<j.api_calls);
  function runFields(j){
    const tools=Object.entries(j.tools||{}).map(([key,n])=>(reviewTools[key]||key)+" "+n+" 次");
    const way={cli:"独立命令行任务",manual:"复制指令，参数由助手决定",api:"外部 API",handoff:"开放平台转交",web:"独立联网核验"};
    return `<dl class="confirm-fields rv-preview">
      ${row("开始",recordDate(j.started_at))}
      ${j.worker_label?row("执行后台",(j.external_worker?"其他工作台 · ":"")+"v"+j.runtime_version+" · "+j.worker_label):""}
      ${j.progress_at?row("最近进展",recordDate(j.progress_at)):""}
      ${j.status==="running" && j.heartbeat_at?row("最近连接",recordDate(j.heartbeat_at)):""}
      ${j.request_id?row("请求编号",j.request_id):""}
      ${row("结束",j.ended_at?recordDate(j.ended_at):j.status==="running"?"进行中":"未记录")}
      ${j.mode==="local"?"":row("执行方式",way[j.execution]||"未记录")}
      ${j.choice?row(j.execution==="manual"?"原计划参数":"启动参数",selection(j.choice)):""}
      ${j.api_model?row("请求模型",j.api_model):""}
      ${j.mode==="agent"?row("助手回报的模型与强度",j.reported?selection(j.reported):"未回报"):""}
      ${j.mode==="local"?"":row(partialUsage(j)?"校对用量（部分回报）":"校对用量",tokenText(j.usage)+"（以 Token 为单位，表示模型处理的文字量）")}
      ${j.usage_at?row("用量回报时间",recordDate(j.usage_at)):""}
      ${j.reported_at?row("模型回报时间",recordDate(j.reported_at)):""}
      ${j.api_calls?row("模型请求",j.api_calls+" 次"+(j.usage_receipts?"，其中 "+j.usage_receipts+" 次回报用量":"，服务商未回报用量")):""}
      ${j.include_policy?row("已授权档案摘录",(j.policy_excerpt_count||0)+" 段"):""}
      ${tools.length?row("清洗工具调用",tools.join("，")):""}
      ${j.mode==="agent"?row("网页工具调用",j.web_calls==null?"旧任务未记录":j.web_calls+" 次"):""}
      ${(j.web_usage||[]).map((u,i)=>row("核验 Token "+(i+1),tokenText(u))).join("")}
    </dl>`;
  }
  function reviewCandidates(proj,id,rows){
    modal("审核核验候选 · "+formatProjectName(proj),`
      <p class="review-caption">以下原话只供对照。请逐条勾选并编辑公开关键词，每次最多五项。去掉个人姓名、地址及其他身份线索。预览不会发起网页搜索。</p>
      <div class="rv-candidates"></div>
      <div class="rv-line">${shortBtn("data-extra","＋ 手动补充")}<small data-selected-count></small></div>
      <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary" data-web-preview disabled>预览联网关键词</button></div>`,form=>{
      const host=query(form,".rv-candidates"), submit=query(form,"[data-web-preview]");
      const chosen=()=>rows.filter(r=>r.selected && !r.removed);
      const update=()=>{
        const n=chosen().length;
        query(form,"[data-selected-count]").textContent="已选 "+n+" / 5 项";
        submit.disabled=!n || n>5;
      };
      function add(r){
        const el=document.createElement("article");
        const refText=ref=>`<small>${esc(displayPath(ref.path))} · ${esc(ref.segment)}</small><div class="rv-sample">${esc(ref.excerpt)}</div>`;
        el.innerHTML=`<div class="rv-line">
          <label class="inline-check"><input type="checkbox" data-pick ${r.selected?"checked":""} />${esc(r.category)}</label>
          ${shortBtn("data-remove-candidate","移出本次选择")}</div>
          ${r.refs.length?refText(r.refs[0]):""}
          ${r.refs.length>1?`<details><summary>另有 ${r.refs.length-1} 处提及</summary>${r.refs.slice(1).map(refText).join("")}</details>`:""}
          ${r.policy?.length?`<details class="rv-policy-preview"><summary>本项目已核验档案 · ${r.policy.length} 条本地参考</summary>
            ${r.policy.map(p=>`<div class="rv-sample">${esc(p.title)} · ${esc(p.location)}<br>${esc(p.excerpt)}</div>`).join("")}</details>`:""}
          <label>拟发送的公开关键词<input type="text" autocomplete="off" maxlength="64" data-keywords value="${esc(r.query)}" /></label>`;
        host.append(el);
        query(el,"[data-pick]").onchange=e=>{r.selected=e.target.checked;update();};
        query(el,"[data-keywords]").oninput=e=>{r.query=e.target.value;};
        query(el,"[data-remove-candidate]").onclick=()=>{r.removed=true;el.remove();update();};
        return el;
      }
      if(!rows.length)host.textContent="未发现可自动提取的公开事项，可手动补充或直接关闭。";
      rows.filter(r=>!r.removed).forEach(add);
      query(form,"[data-extra]").onclick=()=>{
        const r={index:null,query:"",category:"手动补充",refs:[],selected:true};
        rows.push(r);
        query(add(r),"[data-keywords]").focus();
        update();
      };
      update();
      form.onsubmit=e=>{
        e.preventDefault();
        guarded(submit,async()=>{
          const items=chosen().map(r=>({index:r.index,query:r.query.trim()}));
          const pre=await post("job_web_preview",{project:proj,id,items});
          if(form.isConnected)confirmSearch(pre,()=>reviewCandidates(proj,id,rows));
        },form);
      };
    },true);
  }
  function confirmSearch(pre,back){
    modal("确认联网核验",`
      <div class="review-caption">${esc(formatProjectName(pre.project))} · 独立 Codex 会话 · ${esc(selection(pre.choice))}</div>
      ${pre.batches||pre.checks?'<p>确认后先按刚才核对的范围清洗剩余文稿，完成后再单独联网。</p>':""}
      <strong>联网时只发送以下 ${pre.public_queries.length} 项公开关键词</strong>
      <ol class="rv-web-terms">${pre.public_queries.map(q=>`<li>${esc(q)}</li>`).join("")}</ol>
      <p class="rv-callout">搜索时助手可能改写关键词。不会附上访谈、文件名、词表或录音。请核对是否含有个人信息。联网会消耗额外额度。</p>
      <div class="modal-footer">${closeBtn}${back?shortBtn("data-edit-queries","返回修改"):""}
        <button class="btn btn-primary" id="review-search-send" type="submit">确认并联网核验</button></div>`,form=>{
      if(back)query(form,"[data-edit-queries]").onclick=back;
      form.onsubmit=e=>{
        e.preventDefault();
        guarded(query(form,"#review-search-send"),async()=>{
          const data=await startWithReceipt(pre,{confirm_web:true});
          if(project===pre.project && state.activeView==="cleaning"){setJob(data.job);watchJob();}
          if(form.isConnected)closeModal();
          toast(pre.batches||pre.checks?"已开始清洗，完成后将单独联网核验。":"已开始独立联网核验，可在执行记录查看进度或停止。","success");
        },form);
      };
    });
  }

  function historyDialog(segment=null){
    const proj=project, origin=scope();
    modal("清洗执行记录 · "+formatProjectName(proj),`
      <div class="rv-line"><small>仅显示当前项目。工具次数不代表模型请求次数或剩余额度。</small>
        ${shortBtn("data-refresh-record","刷新")}</div>
      <div class="rv-records">正在读取…</div>
      <div class="modal-footer">${closeBtn}</div>`,form=>{
      const host=query(form,".rv-records");
      let offset=0, id="", sequence=0;
      const load=async()=>{
        const seq=++sequence;
        if(!id){
          const data=await post("job_history",{project:proj,offset});
          if(!form.isConnected||seq!==sequence)return;
          host.innerHTML=(data.jobs.map(j=>`
            <button type="button" data-record="${esc(j.id)}">
              <strong>${esc(recordName(j))} · ${esc(jobLabels[j.status])}</strong>
              <small>${esc(recordDate(j.started_at))} · ${j.done}/${j.total} 批 · 新增 ${j.added} 条建议${j.public_count?" · 联网核验 "+j.public_count+" 项":""}${j.review_pending?" · 待确认 "+j.candidate_count+" 项":""}</small>
              <span>${esc(j.paths.map(displayPath).join("、"))}</span>
            </button>`).join("") || "本项目还没有清洗任务。")+
            `<div class="rv-line">${offset?shortBtn("data-prev-page","上一页"):""}${data.more?shortBtn("data-next-page","下一页"):""}</div>`;
          return;
        }
        const {job:j}=await post("job_record",{project:proj,id});
        if(!form.isConnected||seq!==sequence)return;
        const controls=j.status==="unknown" && !j.worker_label && j.task_id
          ?shortBtn(`data-check-inactive data-attempt="${esc(j.task_id)}"`,"我已核实旧任务停止")
          :j.status==="running"?(j.stop_requested?"":shortBtn(`data-end-record data-attempt="${esc(j.task_id)}"`,"停止任务")):
          ["stopped","error"].includes(j.status)?shortBtn("data-retry-record","仅重试未完成步骤"):"";
        const canCite=segment && j.paths.includes(origin.rel_path) && origin.version===doc?.version && !doc?.stale;
        host.innerHTML=`<div class="rv-line">${shortBtn("data-back-record","‹ 全部记录")}
            <strong>${esc(recordName(j))} · ${esc(jobLabels[j.status])}</strong>${controls}</div>
          ${j.parallelism>1?`<p class="review-caption">最多同时 ${Number(j.parallelism)} 份${j.status==="running"?` · 当前 ${j.active_paths?.length||0} 份`:""}${j.slow_reason?" · "+esc(j.slow_reason)+"，暂按单份处理":""}</p>`:""}
          <p>${esc(j.detail)} · 已完成 ${j.done}/${j.total} 批 · 新增 ${j.added} 条建议</p>
          ${j.documents?.length?`<details ${["error","stopped"].includes(j.status)?"open":""}><summary>各稿进度 · ${j.documents.length} 份</summary>
            ${j.documents.map(x=>`<div class="rv-line"><span>${esc(displayPath(x.path))}</span>
              <small>${esc(jobLabels[x.status]||"待核对")} · ${x.done}/${x.total} 批</small></div>`).join("")}
            <small>仅统计已回交的批次。待审建议经你确认并发布后才用于正式检索。</small></details>` :
            `<div class="review-caption">${esc(j.paths.map(displayPath).join("、"))}</div>`}
          ${j.batch_ranges?.length?`<details data-coverage><summary>核对批次范围 · 初校已完成 ${Number(j.completed_chars||0).toLocaleString("zh-CN")} / ${Number(j.planned_chars).toLocaleString("zh-CN")} 字</summary>
            <small>以下为当次原稿的发言位置。相邻语境和一致性复查不重复计入正文进度。完成表示已回交建议，不代表已人工批准。</small>
            <div data-batch-rows></div></details>`:""}
          ${j.review_pending?`<div class="rv-callout">
            <strong>待确认的公开事项</strong>
            <p>待选事项尚未发送给网页搜索。可以修改、补充或跳过，关闭窗口后保留。</p>
            <button class="btn btn-primary" type="button" data-check-items>审核核验候选</button>
            ${shortBtn("data-skip-items","跳过本次待选事项")}</div>`:""}
          ${runFields(j)}
          ${(j.attempts||[]).map((a,i)=>`<details><summary>第 ${i+1} 次执行 · ${esc(jobLabels[a.status])} · 已完成 ${a.done} 批</summary>${runFields({...a,mode:j.mode})}</details>`).join("")}
          ${j.public_queries?.length?`<h4>联网事实核验 · ${j.results.length}/${j.public_queries.length} 项</h4>
            <small>以下为助手整理的核验线索，请打开原文核对。附加旁注需在相应发言点「查找依据」。</small>
            ${j.public_queries.map((q,i)=>{
              const r=j.results[i];
              const refs=j.candidates?.[j.verified_indices?.[i]]?.refs || [];
              const linked=!refs.length || refs.some(ref=>ref.path===origin.rel_path &&
                ref.version===origin.version && ref.segment_id===segment?.id);
              return `<article><strong>${esc(q)}</strong>
                ${refs.length?`<small>${refs.map(ref=>esc(displayPath(ref.path)+" · "+ref.segment_id)).join("、")}</small>`:""}
                <p>${esc(r?.conclusion||"尚未完成")}</p>
                ${r?.status==="source"?`<div class="rv-sample">${esc(r.quote)}</div>
                <a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${esc(r.title)} ↗</a>
                <small>${esc(r.url)}</small>
                ${canCite && linked?shortBtn(`data-cite="${i}"`,"引用为待审旁注"):""}`:""}</article>`;
            }).join("")}`:""}
          ${j.events?.length?`<details open><summary>执行过程${j.shortened?"（保留开始及最近 499 条）":""}</summary>
            ${[...j.events].reverse().map(e=>`<div class="rv-line"><small>${esc(recordDate(e.at))} · ${e.done}/${j.total}</small>
            <span>${esc(reviewTools[e.label]||e.label)}</span></div>`).join("")}</details>`:"<small>旧任务没有详细过程记录。</small>"}`;
        const coverage=host.querySelector("[data-coverage]");
        if(coverage){
          const pending=j.batch_states?.findIndex(s=>s!=="done") ?? j.done;
          let offset=12*Math.floor((pending>=0&&pending<j.total?pending:0)/12);
          const showBatchRange=()=>{
            const rows=j.batch_ranges.slice(offset,offset+12);
            const body=coverage.querySelector("[data-batch-rows]");
            body.innerHTML=rows.map(([docNo,check,chars,ranges],index)=>{
              const n=offset+index+1;
              const states={done:"已完成",pending:"未开始",requested:"已发起请求，待核对",delivered:"已交付，未完整回交",
                failed:"本批未完成",uncertain:"需核对计费",incomplete:"回交不完整"};
              const stage=j.batch_states?(states[j.batch_states[n-1]]||"待核对"):
                n<=j.done?"已完成":n<=j.delivered_through?"已交付，未完整回交":
                n<=j.requested_through?"已发起请求，待核对":"未开始";
              const where=check?"一致性检查 · "+ranges.length+" 处":
                "初校 · 第 "+ranges[0]+" 段第 "+(ranges[1]+1)+" 字至第 "+ranges[2]+" 段第 "+ranges[3]+" 字";
              const time=timestamp(j.batch_clocks?.[n-1]);
              return `<p>第 ${n} 批 · ${esc(displayPath(j.paths[docNo-1]))}<br><small>${esc(where)} · ${Number(chars)} 字 · ${stage}${time?" · 首段发言起点 "+time:""}</small></p>`;
            }).join("")+`<div class="rv-line">${offset?shortBtn("data-batch-prev","上一页"):""}${offset+rows.length<j.batch_ranges.length?shortBtn("data-batch-next","下一页"):""}</div>`;
          };
          coverage.ontoggle=()=>{if(coverage.open)showBatchRange();};
          coverage.onclick=e=>{
            const step=e.target.closest("[data-batch-prev],[data-batch-next]");
            if(!step)return;
            e.stopPropagation();
            offset+=step.hasAttribute("data-batch-next")?12:-12;
            showBatchRange();
          };
        }
        if(canCite)host.querySelectorAll("[data-cite]").forEach(btn=>btn.onclick=()=>{
          if(project!==proj || origin.rel_path!==rel || origin.version!==doc?.version)return;
          const r=j.results[Number(btn.dataset.cite)];
          propose(segment,"fact",r.title+" · "+r.url+" · "+r.quote,r.conclusion);
        });
      };
      const reload=()=>load().catch(err=>report(err,form));
      query(form,"[data-refresh-record]").onclick=reload;
      host.onclick=e=>{
        const btn=e.target.closest("button");
        if(!btn||btn.hasAttribute("data-cite"))return;
        guarded(btn,async()=>{
          const d=btn.dataset;
          if(d.record)id=d.record;
          else if("backRecord" in d)id="";
          else if("prevPage" in d)offset=Math.max(0,offset-20);
          else if("nextPage" in d)offset+=20;
          else if("checkItems" in d){
            const rows=await post("job_candidates",{project:proj,id});
            if(form.isConnected)reviewCandidates(proj,id,rows.candidates);
            return;
          }else if("skipItems" in d){
            await post("job_skip",{project:proj,id});
            if(project===proj)watchJob();
          }else if("checkInactive" in d){
            if(!await confirmAction("记录旧任务已停止？","请先在原工作台或脚本中确认任务已结束。这里只更新本机记录，不会终止外部进程，也不会重发。","已核实停止"))return;
            await post("job_confirm_inactive",{project:proj,id,task_id:d.attempt,confirmed:true});
            if(project===proj)watchJob();
          }else if("endRecord" in d){
            await post("job_stop",{project:proj,id,task_id:d.attempt});
            if(project===proj)watchJob();
          }else if("retryRecord" in d){
            const {job:previous}=await post("job_status",{project:proj,id});
            const preview=await post("job_preview",{project:proj,retry_id:id});
            if(form.isConnected)showPreview(preview,previous.paths);
            return;
          }
          await load();
        },form);
      };
      reload();
    },true);
  }
  $("review-history").onclick=()=>{setMoreMenuOpen(false);historyDialog();};

  function settings(root,cur) {
    const pricing=query(root,"#review-price-settings"), connect=query(root,"#review-agent-settings");
    if (!pricing || !connect) return;
    const setting=(title,body)=>`<details class="settings-card rv-settings">
      <summary class="settings-card-title">${title}</summary>${body}<span class="review-caption rv-settings-feedback" role="status"></span></details>`;
    pricing.innerHTML=setting("访谈清洗单价",`
      <p class="settings-note">Token 是模型处理文字的计量单位。按每百万 Token 填写单价，仅用于估算清洗费用。可点「保存单价」，或随底部「保存配置」一并保存。</p>
      <span class="review-caption" data-model></span>
      <div class="rv-price">
        <label>输入单价<input type="text" inputmode="decimal" id="review-input-price"/></label>
        <label>输出单价<input type="text" inputmode="decimal" id="review-output-price"/></label>
        <label>币种<select id="review-currency"><option value="CNY">人民币</option><option value="USD">美元</option></select></label>
      </div>
      <div class="rv-line"><small data-saved></small>
        <button type="button" class="btn btn-sm btn-secondary" id="review-save-price" disabled>保存单价</button></div>`);
    connect.innerHTML=setting("一手资料清洗专用接入",`
      <p class="settings-note">在助手独立工作区只启用 paper-rag-review，关闭通用知识库、文件和终端等额外权限。此服务仅能读取授权内容和提交待审建议。返回的文字可能进入助手的云端对话。</p>
      <label>选择客户端<select class="select-sm" id="review-client">${Object.entries(clients).map(([k,n])=>`<option value="${k}">${n}</option>`).join("")}</select></label>
      <p class="settings-note" data-client></p>
      <textarea readonly rows="6" aria-label="清洗专用连接配置"></textarea>
      <div class="rv-tools"><button type="button" class="btn btn-sm btn-secondary" data-copy disabled>复制专用配置</button>
        <button type="button" class="btn btn-sm btn-ghost" data-skill disabled>下载清洗 Skill</button></div>
      <p class="settings-note">合并配置并重启助手。需要时将 SKILL.md 放入 paper-rag-review 技能目录。返回「一手资料清洗 → ⋯ → 启动工作台清洗 → 智能助手」领取任务。专用配置含本机安装路径，请勿公开。工作台直接启动 Codex 时可选模型、思考强度和自动识别待核验事实。识别完成后，在「执行记录」选定公开关键词并确认才会联网核验。进度及来源见「执行记录」。</p>`);
    const pricePanel=query(pricing,"details");
    const priceStatus=query(pricing,"[role=status]");
    const priceInput=query(pricing,"#review-input-price");
    const priceOutput=query(pricing,"#review-output-price");
    const priceCurrency=query(pricing,"#review-currency");
    const priceSaveBtn=query(pricing,"#review-save-price");
    let priceDirty=false, loadedPrice=null, currentModelData=null;
    const isValidRate=v=>/^(?:\d+(?:\.\d{0,6})?|\.\d{1,6})$/.test(v) && Number(v)<=1e9;
    const rateError="请填写输入、输出单价，范围为 0 至 10 亿，最多六位小数。";
    const matchesModel=target=>target && $("llm-provider-select").value===target.provider &&
      $("llm-base-url").value.trim()===target.base_url && $("llm-model-input").value.trim()===target.model;
    const stampPrice=p=>{
      loadedPrice=p || null;
      const savedEl=query(pricing,"[data-saved]");
      if(savedEl) savedEl.textContent=p?.updated_at ?
        "更新于 "+new Date(p.updated_at).toLocaleDateString() : "未设置单价";
    };
    const markDirty=()=>{ priceDirty=true; };
    priceInput?.addEventListener("input",markDirty);
    priceOutput?.addEventListener("input",markDirty);
    priceCurrency?.addEventListener("change",markDirty);
    pricing._setPriceStatus=msg=>{ if(priceStatus) priceStatus.textContent=msg || ""; };
    pricing._syncSavedModel=savedLlm=>{
      if(!savedLlm) return;
      if(["provider","base_url","model"].some(k=>currentModelData?.[k]!==savedLlm[k])) stampPrice(null);
      currentModelData=savedLlm;
      const modelEl=query(pricing,"[data-model]");
      if(modelEl && currentModelData.model) modelEl.textContent=currentModelData.model+" · "+currentModelData.base_url;
      if(priceSaveBtn) priceSaveBtn.disabled=!currentModelData.configured;
    };
    pricing._prepareUnifiedPriceSave=async()=>{
      if(!priceDirty) return {shouldSave:false};
      const inRaw=(priceInput?.value || "").trim();
      const outRaw=(priceOutput?.value || "").trim();
      if(!inRaw && !outRaw) return {shouldSave:false};
      if(!isValidRate(inRaw) || !isValidRate(outRaw)){
        if(pricePanel) pricePanel.open=true;
        if(priceStatus) priceStatus.textContent=rateError;
        return {abort:true};
      }
      const inNum=Number(inRaw), outNum=Number(outRaw), curr=priceCurrency?.value || "CNY";
      const sameAsSaved=loadedPrice && Number(loadedPrice.input)===inNum && Number(loadedPrice.output)===outNum && (loadedPrice.currency||"CNY")===curr;
      if(sameAsSaved && matchesModel(currentModelData)) return {shouldSave:false};
      if((inNum===0 || outNum===0) &&
          !await confirmAction("核对免费项目","有单价填为 0，请确认相应项目确实免费，以免低估费用。","确认免费")){
        return {abort:true};
      }
      return {shouldSave:true, input:inNum, output:outNum, currency:curr};
    };
    pricing._commitUnifiedPriceSave=async(savedLlm, plan)=>{
      try{
        const saved=await post("job_price",{provider:savedLlm.provider,base_url:savedLlm.base_url,model:savedLlm.model,
          input:plan.input,output:plan.output,currency:plan.currency});
        priceDirty=false;
        stampPrice(saved.price);
        if(priceStatus) priceStatus.textContent="已保存当前服务和模型的清洗单价。";
        return {ok:true, price:saved.price};
      }catch(err){
        if(pricePanel) pricePanel.open=true;
        if(priceStatus) priceStatus.textContent=issueMessage(err);
        return {ok:false, error:err};
      }
    };
    for(const host of [pricing,connect]){
      const panel=query(host,"details");
      const status=query(host,"[role=status]");
      panel.ontoggle=async()=>{
        if (!panel.open) return;
        if(host===pricing && priceDirty && currentModelData) return;
        status.textContent="正在读取设置…";
        try {
          const data=await post("job_settings",{});
          if (!panel.isConnected)return;
          status.textContent="";
          if(host===pricing){
            currentModelData=data;
            const input=priceInput,output=priceOutput,currency=priceCurrency,save=priceSaveBtn;
            query(host,"[data-model]").textContent=data.model+" · "+data.base_url;
            stampPrice(data.price);
            if(!priceDirty){
              input.value=data.price?.input ?? "";
              output.value=data.price?.output ?? "";
              currency.value=data.price?.currency || "CNY";
            }
            save.disabled=!data.configured;
            if(!data.configured) status.textContent="填好上方模型接口与单价后，可直接点底部「保存配置」一并保存。";
            save.onclick=async()=>{
              save.disabled=true;
              try {
                const target=currentModelData || data;
                if (!matchesModel(target)) throw error("上方模型配置有改动，请点底部「保存配置」一并保存接口和单价。");
                const inRaw=input.value.trim(), outRaw=output.value.trim();
                if (!isValidRate(inRaw) || !isValidRate(outRaw))
                  throw error(rateError);
                if((Number(inRaw)===0 || Number(outRaw)===0) &&
                    !await confirmAction("核对免费项目","有单价填为 0，请确认相应项目确实免费，以免低估费用。","确认免费")) return;
                const saved=await post("job_price",{provider:target.provider,base_url:target.base_url,model:target.model,
                  input:Number(inRaw),output:Number(outRaw),currency:currency.value});
                priceDirty=false;
                stampPrice(saved.price);
                status.textContent="已保存当前服务和模型的清洗单价。";
              } catch(err) {status.textContent=issueMessage(err);}
              finally {save.disabled=!(currentModelData||data).configured;}
            };
          }else{
            const client=query(host,"select"),config=query(host,"textarea");
            const update=()=>{
              const entry=data.agents.find(a=>a.id===client.value);
              query(host,"[data-client]").textContent=entry?.detail || "";
              config.value=client.value==="codex" ? data.toml : client.value==="deepseek_harness" ? (data.dsh_yaml || data.json) : data.json;
            };
            client.onchange=update;
            update();
            const copy=query(host,"[data-copy]"),skill=query(host,"[data-skill]");
            copy.disabled=skill.disabled=false;
            copy.onclick=()=>copyPlainText(config.value);
            skill.onclick=()=>download(new Blob([data.skill],{type:"text/markdown"}),"SKILL.md");
          }
        } catch(err) {status.textContent=issueMessage(err)+" 收起后可重试。";}
      };
    }
  }

  if (moreBtn && moreMenu) {
    moreBtn.onclick = e => {
      e.stopPropagation();
      setMoreMenuOpen(moreMenu.classList.contains("hidden"));
    };
  }
  document.addEventListener("click", e => {
    if (moreMenu && !moreMenu.classList.contains("hidden") && !e.target.closest?.(".rv-menu-wrap")) {
      setMoreMenuOpen(false);
    }
    if (!e.target.closest?.(".rv-turn-menu-wrap")) {
      closeTurnMenus();
    }
    if (state.activeView === "cleaning" && compactWidth.matches && layout.classList.contains("with-files")
        && !isModalOpen() && !e.target.closest?.("#review-files") && !e.target.closest?.("#review-files-toggle")) {
      showFiles(false);
    }
  });
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape" || state.activeView !== "cleaning") return;
    if(navToggle.getAttribute("aria-expanded")==="true" && !isModalOpen()){
      navigation(false,true);
      return;
    }
    if (moreMenu && !moreMenu.classList.contains("hidden")) {
      e.stopPropagation();
      setMoreMenuOpen(false);
      moreBtn?.focus();
      return;
    }
    const openTurnMenu = turns.querySelector(".rv-turn-menu:not(.hidden)");
    if (openTurnMenu) {
      e.stopPropagation();
      const trigger = openTurnMenu.closest(".rv-turn-menu-wrap")?.querySelector("[data-turn-more]");
      closeTurnMenus();
      trigger?.focus();
      return;
    }
    if (compactWidth.matches && layout.classList.contains("with-files") && !isModalOpen()) {
      e.stopPropagation();
      showFiles(false);
      $("review-files-toggle")?.focus();
    }
  });

  $("review-import").onclick=()=>{
    setMoreMenuOpen(false);
    if(!writable())return;
    const proj=project;
    openMaterialImport({kb:"primary",project:proj,sub_kb:"",autoSync:true,onSaved:path=>{
      if(project===proj && state.activeView==="cleaning")requested={project:proj,path};
    }});
  };
  $("review-classify")?.addEventListener("click",()=>{
    setMoreMenuOpen(false);
    if(!doc || !writable()) return;
    const before=scope();
    openMoveFileModal("primary",before.project,before.rel_path,(next,kind)=>{
      if(project!==before.project || rel!==before.rel_path || doc?.version!==before.version)return;
      const oldKey=audioKey();
      if(!supports(next) || (kind && kind!=="interview")){resetDoc();rel="";return;}
      rel=next;
      const newKey=audioKey();
      if(links.has(oldKey)){links.set(newKey,links.get(oldKey));links.delete(oldKey);}
      if(currentAudioKey===oldKey)currentAudioKey=newKey;
      Promise.all([storageKey(oldKey),storageKey(newKey)]).then(([a,b])=>{
        const hash=localStorage.getItem(a);
        if(hash){localStorage.setItem(b,hash);localStorage.removeItem(a);}
      }).catch(()=>{});
      syncMoreMenuState();
    });
  });
  function closeToolMenu(){
    setMoreMenuOpen(false);
    // A dialog can only restore focus to a visible launcher, including in WebKit.
    moreBtn?.focus({preventScroll:true});
  }
  $("review-privacy")?.addEventListener("click",()=>{
    closeToolMenu();
    if(doc) window.PrivacyUI?.open(project,rel);
  });
  $("review-consistency")?.addEventListener("click",()=>{
    closeToolMenu();
    if(doc) window.ConsistencyUI?.open(project,rel);
  });
  $("review-evaluate")?.addEventListener("click",()=>{
    closeToolMenu();
    if(!doc || doc.stale) return;
    window.ReviewEvaluation?.open({
      scope:scope(), doc, download, locate(p,action) {
        const s=byId(p.segment_id);
        if(!s || doc.stale) return;
        target=s.id; selected=""; view="original"; turnFilter="all";
        renderDocument(true);
        const node=turns.querySelector(".rv-active");
        const speaker=p.field==="speaker";
        const field=node?.querySelector(speaker?".rv-speaker":".rv-body");
        const chars=Array.from(speaker?s.speaker:s.original);
        if(field && chars.slice(p.start,p.end).join("")===p.original) {
          field.innerHTML=esc(chars.slice(0,p.start).join(""))+"<mark>"+esc(p.original)+"</mark>"+esc(chars.slice(p.end).join(""));
          field.querySelector("mark")?.scrollIntoView({block:"nearest"});
          node.tabIndex=-1;node.focus({preventScroll:true});
        }
        if(action==="listen") playTurn(s);
        if(action==="revise") propose(s,speaker?"speaker":"text","","",p);
        if(action==="evidence") findEvidence(s);
      }
    });
  });
  $("review-start").onclick=()=>{setMoreMenuOpen(false);startDialog();};
  $("review-glossary").onclick=()=>{setMoreMenuOpen(false);glossary();};
  $("review-export").onclick=()=>{setMoreMenuOpen(false);exportDialog();};
  // Keep the queue in this window. Each item goes through the library gate, so
  // hiding the dialog is safe and an interrupted run can be re-planned from disk.
  const publications = new Map();
  const publishButton = $("review-publish");
  const publishLabel = "批量确认发布校对稿";
  const outputRow = (item, text, unresolved="") => `<div class="rv-publish-result">
    <span>${esc(displayPath(item.rel_path))}${unresolved?`<span class="rv-publish-hold">${esc(unresolved)}</span>`:""}</span>
    <small>${esc(text)}</small></div>`;

  function publicationDialog(proj, run=null) {
    const previous = document.activeElement;
    openModal(publishLabel+" · "+formatProjectName(proj),
      `<form class="modal-form rv-form rv-publish" aria-label="${publishLabel}"></form>`, root=>{
        const form = query(root,".rv-publish");
        form.onsubmit=e=>e.preventDefault();
        if (run) {
          run.form=form;
          if (run.active) showPublishing(run);
          else showPublished(run);
        } else previewPublication(form,proj);
      }, {wide:true, onClose:()=>{
        if (previous?.isConnected && previous.offsetWidth) previous.focus({preventScroll:true});
        else if (state.activeView==="cleaning") moreBtn?.focus({preventScroll:true});
      }});
  }

  async function previewPublication(form,proj) {
    form.innerHTML=`<div role="status">正在核对原件、校对记录和检索状态…</div>
      <div class="modal-footer">${closeBtn}</div>`;
    query(form,"button").focus();
    let items;
    try {
      ({items}=await post("publish_preview",{project:proj}));
    } catch(err) {
      if (!form.isConnected) return;
      form.innerHTML=`<div role="alert">${esc(issueMessage(err))}</div>
        <div class="modal-footer">${closeBtn}${shortBtn("data-recheck","重新检查")}</div>`;
      query(form,"[data-recheck]").onclick=()=>previewPublication(form,proj);
      query(form,"[data-recheck]").focus();
      return;
    }
    if (!form.isConnected) return;
    const selectable=items.filter(i=>i.stamp || i.repair_id);
    const skipped=items.filter(i=>i.reason);
    const mounted=getPrimaryProjectObj(proj)?.read_only;
    const unresolved=i=>i.decision_counts?.unresolved??i.pending;
    const description = i => i.repair_id ? "仅补建检索" :
      [i.published?"更新确认稿":"首次发布",unresolved(i)?reviewGroups.unresolved(i.decision_counts):`已检查 ${i.checked}/${i.total} 段`].join(" · ");
    form.innerHTML=`
      ${mounted?"<small>外部只读挂载 · 只更新工作台中的校对记录和检索，原件受保护。</small>":""}
      ${selectable.length?`
        <div class="rv-line"><label class="inline-check"><input type="checkbox" id="rv-publish-all">全选可处理稿件</label>
          <strong class="rv-publish-summary" role="status"></strong></div>
        <small>有未决事项的草稿默认不选。只发布已接受的忠实校对内容，保留待核对项和待查备注。原件不变，旧版 AI 摘要移入修改记录。</small>`:
        `<strong>${items.length?"没有需要批量发布或补建检索的稿件。":"还没有校对记录。请先打开访谈稿核对内容。"}</strong>`}
      <div class="rv-publish-list">
        ${selectable.map((item,i)=>`<label class="rv-publish-row">
          <input type="checkbox" data-pick="${i}" ${!unresolved(item)||item.repair_id?"checked":""}>
          <span>${esc(displayPath(item.rel_path))}</span><small>${esc(description(item))}</small>
        </label>`).join("")}
        ${skipped.length?`<details ${selectable.length?"":"open"}><summary>已跳过 ${skipped.length} 份</summary>
          ${skipped.map(i=>outputRow(i,i.reason,reviewGroups.unresolved(i.decision_counts))).join("")}</details>`:""}
      </div>
      <div class="modal-footer">${closeBtn}${selectable.length?`<button type="button" class="btn btn-primary" id="rv-publish-go"></button>`:""}</div>`;
    if (!selectable.length) { query(form,"button").focus(); return; }
    const all=query(form,"#rv-publish-all"), go=query(form,"#rv-publish-go");
    const checks=Array.from(form.querySelectorAll("[data-pick]"));
    const chosen=()=>checks.filter(c=>c.checked).map(c=>selectable[Number(c.dataset.pick)]);
    const update=()=>{
      const rows=chosen(), repairs=rows.filter(i=>i.repair_id).length;
      const pending=rows.reduce((sum,i)=>sum+(i.stamp?i.pending:0),0);
      const outstanding=rows.reduce((sum,i)=>sum+(i.stamp?unresolved(i):0),0);
      all.checked=rows.length===checks.length;
      all.indeterminate=!!rows.length && !all.checked;
      query(form,".rv-publish-summary").textContent=`已选 ${rows.length}/${checks.length} 份`+
        (pending?` · 保留 ${pending} 条待核对`:"")+
        (outstanding>pending?` · 另有 ${outstanding-pending} 条待查或回听`:"")+(repairs?` · 仅补检索 ${repairs} 份`:"");
      go.disabled=!rows.length;
      go.textContent=repairs===rows.length && repairs ? `补建检索 ${repairs} 份` :
        `确认发布 ${rows.length-repairs} 份`+(repairs?"并补建检索":"");
    };
    all.onchange=()=>{ for (const c of checks) c.checked=all.checked; };
    form.onchange=update;
    update();
    all.focus();
    go.onclick=()=>{
      if (go.disabled || publications.get(proj)?.active) return;
      const rows=chosen();
      if (!rows.length) return;
      form.onchange=null;
      const run={proj,form,rows,skipped:items.length-rows.length,id:"publish-"+proj};
      publications.set(proj,run);
      publishQueue(run,rows);
    };
  }

  function showPublishing(run) {
    const form=run.form;
    if (!form?.isConnected) return;
    form.innerHTML=`<strong role="status"></strong><progress aria-label="批量发布进度"></progress>
      <div data-current></div><small>可收起后继续使用工作台。请保持窗口打开。停止后会完成当前稿件，已保存的结果保留。</small>
      <div class="modal-footer">${shortBtn("data-stop","停止后续处理")}
        <button type="button" class="btn btn-secondary" onclick="closeModal()">收起</button></div>`;
    const stop=query(form,"[data-stop]");
    stop.disabled=run.stopping;
    stop.onclick=()=>{run.stopping=true;stop.disabled=true;updatePublication(run);};
    query(form,".btn-secondary").focus();
    updatePublication(run);
  }

  function updatePublication(run) {
    const {form,current,total,proj}=run;
    const label=run.stopping?"完成当前稿件后停止":"正在更新工作台检索";
    const detail=run.parts ? `本稿已处理 ${run.parts.done}/${run.parts.total} 个片段` : "";
    const value=current+(run.parts?run.parts.done/run.parts.total:0);
    if (form?.isConnected) {
      query(form,"strong").textContent=`${label} · 已处理 ${current}/${total} 份`;
      const bar=query(form,"progress");
      bar.max=total; bar.value=value;
      query(form,"[data-current]").textContent=[displayPath(run.path),detail].filter(Boolean).join(" · ");
    }
    setClientTaskState(run.id,{kind:"review_publish",title:publishLabel+" · "+proj,stage_label:label,
      status:"running",current,total,percent:100*value/total,detail:detail||"可在此查看进度或停止",meta:{project:proj}});
  }

  async function publishQueue(run,rows) {
    if (run.active || !rows.length) return;
    Object.assign(run,{active:true,stopping:false,total:rows.length,current:0,path:rows[0].rel_path,parts:null});
    showPublishing(run);
    for (const item of rows) {
      if (run.stopping) break;
      run.path=item.rel_path;
      run.parts=null;
      updatePublication(run);
      const body={project:run.proj,rel_path:item.rel_path,confirmed:true,progressive:true};
      if (item.repair_id) body.repair_id=item.repair_id;
      else Object.assign(body,{stamp:item.stamp,include_pending:!!(item.decision_counts?.unresolved??item.pending)});
      try {
        const result=await post("publish_item",body,frame=>{
          if (frame.total && publications.get(run.proj)===run) {
            run.parts=frame;
            updatePublication(run);
          }
        });
        item.repair_id=result.published_id;
        item.status=result.indexed?"ready":"repair";
        item.message=result.indexed?"已发布，可检索":"已保存，检索待更新";
        if (project===run.proj) {
          const file=files.find(f=>f.rel_path===item.rel_path);
          if (file) file.confirmed=true;
        }
      } catch(err) {
        item.status="error";
        item.message=issueMessage(err);
        // A dropped response may follow a commit. Recheck on disk before sending anything else.
        if (item.message===uncertainMessage) run.stopping=true;
      }
      invalidateFrontendSearchCache();
      run.current++;
    }
    run.active=false;
    if (publications.get(run.proj)!==run) return;
    showPublished(run);
    if (project===run.proj && state.activeView==="cleaning") {
      const file=files.find(f=>f.rel_path===rel);
      if (file && !saving && rows.some(i=>i.rel_path===rel && i.status)) await openFile(file,target);
      else renderFiles();
    }
  }

  function showPublished(run) {
    const {form,rows,proj}=run;
    const ready=rows.filter(i=>i.status==="ready").length;
    const repairs=rows.filter(i=>i.status==="repair");
    const errors=rows.filter(i=>i.status==="error").length;
    const remaining=rows.length-ready-repairs.length-errors;
    const summary=[`已发布且可检索 ${ready} 份`, repairs.length && `已保存待补检索 ${repairs.length} 份`,
      errors && `需检查 ${errors} 份`, remaining && `未开始 ${remaining} 份`, run.skipped && `跳过或未选 ${run.skipped} 份`].filter(Boolean).join(" · ");
    const done=ready===rows.length;
    setClientTaskState(run.id,{kind:"review_publish",title:publishLabel+" · "+proj,
      status:done?"done":"attention",stage_label:done?"工作台检索已更新":"请核对批量发布结果",
      detail:summary,summary,current:ready,total:rows.length,percent:100*ready/rows.length,meta:{project:proj}});
    if (!form?.isConnected) return;
    form.innerHTML=`<strong class="rv-publish-summary" role="status">${esc(summary)}</strong>
      ${repairs.length?"<small>检查原件和本机检索模型后重试。只补建已保存版本的检索，不会重复发布。</small>":""}
      ${errors||remaining?"<small>请重新检查范围，核对未完成的稿件后再发布。</small>":""}
      <div class="rv-publish-list">${rows.map(i=>outputRow(i,i.message||"未开始")).join("")}</div>
      <div class="modal-footer">${closeBtn}${shortBtn("data-recheck","重新检查范围")}
      ${repairs.length?`<button type="button" class="btn btn-primary" data-repair>重试检索更新 ${repairs.length} 份</button>`:""}</div>`;
    query(form,"[data-recheck]").onclick=()=>previewPublication(form,proj);
    const retry=query(form,"[data-repair]");
    if (retry) retry.onclick=()=>publishQueue(run,repairs);
    (retry||query(form,"button")).focus();
  }

  publishButton.onclick=()=>{
    closeToolMenu();
    const run=publications.get(project);
    publicationDialog(project,run?.active?run:null);
  };
  function showPublicationTask(proj) {
    const run=publications.get(proj);
    if (run) publicationDialog(proj,run);
  }

  window.ReviewUI={position:()=>({path:rel,segmentId:target}),refresh,leave,settings,forgetProject,prepareRemoval,supports,taskCard,taskAction,refreshNotifications,computeEstimatedTimes,showPublicationTask};
})();
