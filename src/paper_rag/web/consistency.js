/* One project-bound reading surface shared by cleaning and research evidence. */
(() => {
  "use strict";
  const kinds={V:"人名地名异写",A:"机构称谓",T:"事件时间",C:"叙述分歧",R:"规定与执行",U:"依据不足"};
  const choices={same:"同一对象的不同写法",distinct:"不同对象",compatible:"可以同时成立",conflict:"保留分歧",
    listen:"待回听",verify:"待查档",ask:"待补访",defer:"暂不处理",undo:"撤销上次判断"};
  const purposes={question:"提问与答句",identity:"身份与履历",event:"同一事项",stage:"动作与阶段",measure:"口径与单位",scope:"适用范围",date:"生效与时间",exception:"例外与附则",custody:"保管和控制"};
  const findings={...kinds,N:"可并存或已排除"};
  const states={supported:"有可比依据",missing:"尚缺证据",excluded:"可分别成立",contradicted:"证据有分歧",unrecognized:"本机未独立核实",na:"未见直接线索"};
  const condNames={identity:"人物",appointment:"任次",stage:"事件阶段与时间",policy:"政策条款"};
  const activeRefs=p=>(p?.supports||[]).filter(r=>!r.withdrawn&&!r.stale);
  const opinionLabels=p=>[...new Set(p.opinions.filter(o=>!o.invalid).map(o=>findings[o.kind]))].join("、")||"历史意见";
  const roles=["待判","支持","反例","限定","背景"];
  const models={codex:"gpt-6.3-astra",antigravity:"gemini-4-neon-high",claude:"claude-opus-5-5",api:""};
  const clients={codex:"Codex CLI",antigravity:"Antigravity（反重力）",claude:"Claude Code",api:"已配置的 API"};
  const modes={agent:"自主配对，再逐对复核",local:"只复核本机候选",union:"自主配对并补入本机候选"};
  const button=(cmd,label,style="ghost",props="")=>`<button type="button" class="btn btn-sm btn-${style}" data-cross="${cmd}" ${props}>${esc(label)}</button>`;
  const options=(values,selected)=>Object.entries(values).map(([k,v])=>`<option value="${esc(k)}" ${k===selected?"selected":""}>${esc(v)}</option>`).join("");
  const brief=(v,n=28)=>Array.from(v).slice(0,n).join("")+(v.length>n?"…":"");
  const when=v=>new Date(v).toLocaleString("zh-CN",{hour12:false});
  const mark=(text,start,stop)=>{
    const letters=Array.from(text);
    return esc(letters.slice(0,start).join(""))+"<mark>"+esc(letters.slice(start,stop).join(""))+"</mark>"+esc(letters.slice(stop).join(""));
  };
  let current=null,back=null,recent=null;
  async function open(project,from="",origin=null){
    if(!project || current?.open)return;
    const d=current=document.createElement("dialog");
    d.className="cx";d.setAttribute("aria-labelledby","cx-title");
    const launcher=document.activeElement;
    const find=key=>d.querySelector("#cx-"+key);
    const live=()=>current===d && d.open && state.selectedProject===project;
    let ctx={project}, catalog=null, report=null,pairId="",filter="all",screen="select",timer,busy=false;
    let grant=null, chosenSources=[],editor=null,targeted=false;
    d.innerHTML=`<header><div><h2 id="cx-title">跨访谈核对</h2><small>${esc(formatProjectName(project))}</small></div>
      <div class="cx-tools" id="cx-nav"></div>${button("close","关闭")}</header>
      <div role="alert" id="cx-error" hidden></div><div role="status" id="cx-status" hidden></div>
      <div id="cx-main" aria-busy="true"></div>`;
    document.body.append(d);
    const main=find("main");
    d.addEventListener("close",()=>{
      clearTimeout(timer);
      if(editor?.open)editor.close();
      if(current===d){
        if(report&&ctx.space_id&&pairId)recent={project,space:ctx.space_id,run:report.run_id,id:pairId,filter};
        current=null;
      }
      d.remove();
      if(launcher?.isConnected)launcher.focus({preventScroll:true});
    },{once:true});
    d.showModal();
    function info(t=""){find("status").textContent=t;find("status").hidden=!t;}
    function error(t=""){find("error").textContent=t;find("error").hidden=!t;}
    const send=async(action,extra={})=>{
      if(!live())throw new Error();
      const data=await api("/api/consistency/"+action,{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({...ctx,...extra})});
      if(!live())throw new Error();
      return data;
    };
    async function guard(fn,label=""){
      if(busy)return;busy=true;error();info(label);main.setAttribute("aria-busy","true");
      try{await fn();}
      catch(e){if(live())error(e instanceof StudioProblem?e.message:issueMessage(e));}
      finally{busy=false;info();main.setAttribute("aria-busy","false")}
    }
    function enter(name){
      screen=name;clearTimeout(timer);grant=null;authorization++;
      if(name!=="agent"&&!report?.job?.running)lockVault();
      d.classList.toggle("cx-wide",["pairs","manual"].includes(name));
      find("nav").innerHTML=`${catalog.runs.length?`<select id="cx-history" aria-label="核对记录">
        <option value="" disabled ${!report?"selected":""}>查看历史记录</option>${options(Object.fromEntries(
          catalog.runs.map(r=>[r.id,when(r.created)+"　"+r.label])),report?.run_id)}</select>`:""}
        ${name==="pairs"?button("new","新建核对","secondary"):report?button("pairs","返回对读","secondary"):""}`;
      main.scrollTop=0;
    }
    async function init(reset=false){
      catalog=await send("open");
      ctx={project,space_id:catalog.space_id,generation:catalog.generation};
      if(origin&&origin.space!==ctx.space_id)throw new StudioProblem("项目已变化，请重新打开摘录。");
      const saved=origin||(!reset&&[back,recent].find(s=>s?.project===project&&s.space===ctx.space_id&&catalog.runs.some(r=>r.id===s.run)));
      origin=null;
      back=null;
      if(reset&&report)ctx.run_id=report.run_id;
      const id=saved?.run || (!reset && catalog.runs[0]?.id);
      if(id){
        pairId=saved?.id||"";filter=saved?.filter||"all";
        load(await send("get",{run_id:id}));
      }else setup();
    }
    function setup(){
      enter("select");
      chosenSources=[...catalog.files,...catalog.policies].map(item=>({...item}));
      if(!catalog.files.length){
        main.innerHTML=`<div class="cx-empty">当前项目还没有可核对的访谈稿。请先导入或关联资料。</div>`;
        return;
      }
      function file(f,i){
        const policy=f.edition==="policy";
        const stateText=f.clock_repair?"时码识别已更新，请先在清洗页重新解析":f.stale?"原件已变化，请先重新核对":f.confirmed?"确认稿"+(f.dirty?" · 有更新的草稿，本次不用":""):"仅原始转录 · 需手动选取";
        return `<div class="cx-file" data-row="${i}"><div class="cx-file-line"><label class="cx-check">
          <input type="checkbox" data-source="${i}" ${f.stale?"disabled":""} ${f.confirmed&&from===f.rel_path?"checked":""}>
          <span>${esc(f.rel_path)}<small>${policy?"仅用指定片段或页面":stateText}</small>${f.similar?`<small>可能与「${esc(f.similar)}」同源，请核对来源组。</small>`:""}</span></label>
          ${f.stale?"":button("units",policy?"选择片段":"全部发言段","secondary",`data-index="${i}"`)}</div>
          ${policy?"":`<div data-config="${i}" class="cx-config" hidden>
            <label>访谈日期（可选）<input type="date" data-date="${i}"></label>
            <label>来源组（可选）<input maxlength="80" data-group="${i}" placeholder="同一次访谈的分卷填写相同代号"></label></div>`}</div>`;
      }
      main.innerHTML=`<div class="cx-form"><div class="cx-bar"><h3>选择访谈稿</h3><span id="cx-selected"></span></div>
        <p>至少两份不同来源。同一录音的分卷、重复转录和不同脱敏版请归为同一组。原件不会被改动。</p>
        ${catalog.read_only?"<p>当前项目只读，核对记录仅写入本机。</p>":""}
        ${catalog.files.length<2?"<p class='cx-note'>当前项目不足两份访谈，补充材料后再核对。</p>":""}
        <input type="search" id="cx-search" placeholder="按访谈文件名筛选" aria-label="筛选访谈稿">
        <div id="cx-docs">${catalog.files.map(file).join("")}</div>
        <details><summary>政策与档案（${catalog.policies.length}）</summary>
          ${catalog.policies.map((f,i)=>file(f,i+catalog.files.length)).join("")||"<p>请先同步本项目的「政策与档案」。</p>"}</details>
        <label class="cx-check"><input type="checkbox" id="cx-terms" checked>本机核对时使用项目和稿内词条</label>
        <label class="cx-check"><input type="checkbox" id="cx-vector">用本机向量模型补查语义近似段（长稿耗时较久）</label>
        <label class="cx-field">记录名称（可选）<input id="cx-label" maxlength="100" placeholder="默认使用所选稿件名称"></label></div>
        <footer><small>本步只在本机运行，使用 Agent 需要另行授权。</small>${button("create","开始本机核对","primary")}</footer>`;
      updateCount();
      find("search").focus();
    }
    function selection(){
      return [...d.querySelectorAll("[data-source]:checked")].map(input=>{
        const i=input.dataset.source,v=chosenSources[i];
        return {rel_path:v.rel_path,edition:v.edition,version:v.version,digest:v.digest,
          group:d.querySelector(`[data-group="${i}"]`)?.value||"",date:d.querySelector(`[data-date="${i}"]`)?.value||"",
          rev:v.rev,units:v.units};
      });
    }
    function updateCount(){
      const picked=selection(),docs=picked.filter(t=>t.edition!=="policy");
      find("selected").textContent=`已选 ${docs.length} 份访谈 · ${picked.length-docs.length} 份档案`;
      d.querySelectorAll("[data-config]").forEach(node=>node.hidden=!d.querySelector(`[data-source="${node.dataset.config}"]`).checked);
      const bad=picked.some(t=>t.edition==="policy"&&!t.units?.length);
      const count=new Set(docs.map(t=>t.digest)).size;
      d.querySelector('[data-cross="create"]').disabled=count<2||bad;
      if(count<docs.length) find("selected").textContent+=" · 有相同原件";
    }
    async function units(i){
      const f=chosenSources[i],policy=f.edition==="policy";
      const picked=new Set(f.units||[]);
      const sub=editor=document.createElement("dialog");
      sub.className="cx cx-picker";sub.setAttribute("aria-label","选择核对范围");
      let rev,next=0,loading=false;
      sub.innerHTML=`<header><h3>${esc(f.rel_path)}</h3></header><div class="cx-form" id="cx-picklist"></div>
        <footer><small role="status"></small>${button("cancel","取消") + (policy?"":button("full","用整稿"))+button("use","使用已选片段","primary")}</footer>`;
      const list=sub.querySelector("#cx-picklist"),status=sub.querySelector("small");
      const use=sub.querySelector('[data-cross="use"]');
      function count(){status.textContent="已选 "+picked.size+" 段";use.disabled=!picked.size||loading}
      async function page(){
        loading=true;count();status.textContent="正在读取…";
        try{
          const r=await send("units",{...f,offset:next});
          if(rev && rev!==r.rev)throw new StudioProblem("版本已变化，请重新选稿。");
          rev=r.rev;
          if(f.rev && f.rev!==rev)picked.clear();
          sub.querySelector('[data-cross="more"]')?.remove();
          list.insertAdjacentHTML("beforeend",r.units.map(u=>`<label class="cx-check cx-block"><input type="checkbox" data-unit="${u.unit}" ${picked.has(u.unit)?"checked":""} ${!u.text.trim()?"disabled":""}>
            <span><small>${esc(u.location)}　${esc(u.speaker)}</small>${esc(u.text||"本页无可读文字")}</span></label>`).join(""));
          next+=r.units.length;if(next<r.total)list.insertAdjacentHTML("beforeend",button("more","继续读取","secondary"));
          loading=false;count();
        }catch(e){status.textContent=issueMessage(e);use.disabled=true;}
      }
      sub.onchange=e=>{const k=Number(e.target.dataset.unit);if(e.target.checked)picked.add(k);else picked.delete(k);count()};
      sub.onclick=e=>{
        const cmd=e.target.closest("button")?.dataset.cross;
        if(!cmd)return;
        if(cmd==="more")return page();
        if(cmd==="use"||cmd==="full"){
          f.units=cmd==="use"?[...picked].sort((a,b)=>a-b):undefined;
          f.rev=rev;
          d.querySelector(`[data-source="${i}"]`).checked=true;
          d.querySelector(`[data-cross="units"][data-index="${i}"]`).textContent=f.units?"已选 "+picked.size+" 段":"全部发言段";
          updateCount();
        }
        sub.close();
      };
      sub.addEventListener("close",()=>sub.remove(),{once:true});
      document.body.append(sub);sub.showModal();await page();
    }
    function load(value){
      report=value;ctx.run_id=value.run_id;catalog.runs=value.runs;catalog.topics=value.topics;
      showPairs();
    }
    const scoped=()=>report?.retrieval_protocol==="focus-2";
    const withFacts=()=>scoped()&&report?.facts_version==="facts-1";
    let factView=null;
    const chosen=()=>report.pairs.find(p=>p.id===pairId);
    const unit=e=>report.snapshot.units[e.id];
    const doc=e=>report.snapshot.sources[unit(e).source];
    const location=e=>`${doc(e).label} · ${unit(e).location}`;
    function showPairs(){
      enter("pairs");
      const s=report.summary,job=report.job||{},last=report.log.at(-1);
      const stale=Object.keys(report.stale).length;
      const pending=last && !["local","end"].includes(last.type);
      const progress=job.running?"正在准备…":pending?"上次核对中断，已提交的结果仍保留。请重新预览后续核。":last?.detail;
      main.innerHTML=`<div class="cx-bar cx-summary"><div><h3>${esc(report.label)}</h3>
        <small>${s.units} 段材料 · 本机初筛 ${s.local} 对 · 待判断 ${s.unresolved} 对 · 判断不同 ${s.disagreement} 对</small></div>
        <div class="cx-tools">${button("manual","手工对读")+button("log","执行记录")+button("export","离线回放")}
        ${job.running?button("stop","停止发送","secondary"):stale?"":button("agent","语义核对","primary")}</div></div>
        ${stale?`<p class="cx-note">${stale} 份来源或词条已变化，关联的原话对仅供历史回看。请重新选稿后再发起整组核对。</p>`:""}
        <p id="cx-progress" class="cx-note" ${progress?"":"hidden"}>${esc(progress||"")}</p>
        <div class="cx-grid"><aside><select id="cx-filter" aria-label="筛选原话对">${options({all:"全部原话对",open:"待判断",different:"判断不同",stale:"已失效",missing:"尚缺证据",linked:"已关联补证",review:"需重新判断",...findings},filter)}</select><div id="cx-list"></div></aside>
        <article id="cx-detail" tabindex="-1"></article></div>`;
      list();
      if(job.running)watch();
    }
    function matches(p){
      if(filter==="all")return true;
      if(filter==="open")return !p.stale&&!p.decision;
      if(filter==="different")return p.disagreement;
      if(filter==="stale")return p.stale;
      if(filter==="missing")return p.gaps?.some(g=>["open","stale"].includes(g.status))||p.opinions.some(o=>!o.invalid&&o.gap)||p.assessment?.status==="missing"||p.opinions.some(o=>!o.invalid&&o.kind==="U");
      if(filter==="linked")return !!activeRefs(p).length;
      if(filter==="review")return !!p.must_review;
      return p.opinions.some(o=>!o.invalid&&o.kind===filter);
    }
    function list(){
      const pairs=report.pairs.filter(matches);
      if(!pairs.some(p=>p.id===pairId))pairId=pairs[0]?.id||"";
      const box=find("list");
      box.innerHTML=pairs.map(p=>`<button type="button" data-pair="${p.id}" aria-pressed="${pairId===p.id}">
        <small>${esc(opinionLabels(p))}${p.disagreement?" · 判断不同":""}</small>
        <strong>${esc(brief(p.ends[0].exact,22))}</strong><span>${esc(brief(p.ends[1].exact,22))}</span>
        <small>${p.stale?"历史记录":p.must_review?"依据已失效":p.gap_blocked?"还缺必要条件":p.decision?choices[p.decision.choice]:"待判断"}</small></button>`).join("")||"<p>暂无匹配记录</p>";
      box.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest"});
      detail(chosen());
    }
    function side(e,i,stale){
      const s=doc(e),u=unit(e);
      return `<section data-quote-side="${i?"R":"L"}" tabindex="-1"><strong>${esc(s.title)}</strong>
        <small>${esc(location(e))}</small>
        <small>${esc([u.speaker,s.date,"版本 "+(s.version||s.rev).slice(0,10)].filter(Boolean).join(" · "))}</small>
        <p>${mark(u.text,e.start,e.stop)}</p>
        ${stale?"":`<div class="cx-tools">${button("locate","定位来源","secondary",`data-side="${i}"`)}
          ${u.segment&&u.location.includes("段起")?button("listen","回听","ghost",`data-side="${i}"`):""}
          ${button("context","上下文","ghost",`data-side="${i}"`)}</div>
          <div class="cx-context" id="cx-context${i}" hidden></div>`}</section>`;
    }
    const sideName=(p,r)=>p.ends[0].id===r.target?"左侧":"右侧";
    const basisText=(p,e)=>(e.depends||[]).map(id=>"补证 "+(p.supports.findIndex(r=>r.id===id)+1)).join("、");
    const hasV3=()=>Array.isArray(report?.protocols)&&report.protocols.includes("focus-3");
    const isFocusProtocol=proto=>proto==="focus-2"||proto==="focus-3";
    function evidenceLinks(items,p){
      if(!items?.length)return "";
      return `<div class="cx-jumps">${items.map(ev=>{
        const isMain=ev.source_role==="main"||!ev.ref_id;
        const supIdx=ev.ref_id?p.supports.findIndex(r=>r.id===ev.ref_id):-1;
        const label=supIdx>=0?`补证 ${supIdx+1}`:`${sides[ev.side]||"原话"}主引`;
        const attrs=`data-jump-side="${esc(ev.side||"L")}"${supIdx>=0?` data-jump-ref="${esc(ev.ref_id)}"`:""}`;
        return button("jump-evidence",`${label} · ${brief(ev.exact||ev.fact||"",20)}`,"ghost",attrs);
      }).join("")}</div>`;
    }
    function linkedEvidence(p){
      if(p.stale)return "";
      const a=p.assessment;
      const fields={roles:"职务",units:"单位或数量",identifiers:"编号",phase:"阶段",batch:"批次",time:"事件时间",
        recipient:"收款方",basis:"统计口径",issuer:"条款地点",locations:"业务地点",duration:"条款时间",trigger:"业务时间",exceptions:"例外",subject:"对象",limits:"界限",actions:"动作"};
      const present=v=>Array.isArray(v)?v.map(present).filter(Boolean).join("、"):v?.word?v.word+"（"+v.start+" 至 "+v.end+"）":typeof v==="string"?v:"";
      const basis={person:"每人",house:"每户",pre:"税前",post:"税后",month:"按月",week:"按周",year:"按年",quarter:"按季",day:"按日",total:"累计"};
      const values=c=>Object.entries(c.values||{}).map(([k,v])=>{
        if(!fields[k]||!present(v))return "";
        const cell=t=>k==="basis"?t.map(x=>basis[x]||x).join("、"):present(t);
        const text=c.name!=="政策"&&v.length===2?["左侧","右侧"].map((title,i)=>title+" "+(cell(v[i])||"未识别")).join("　"):present(v);
        return `<small>${fields[k]}　${esc(text)}</small>`;
      }).join("");
      const conds=Array.isArray(a.conditions)?a.conditions:null;
      const idCond=conds?.find(c=>c.key==="identity");
      const unknownIdentityNote=a.status==="excluded"&&idCond?.details?.person_relation==="unknown"
        ?'<small>人物身份尚未确定，当前仅按任次或事项分别成立，未合并人物。</small>':"";
      const conditionRows=conds
        ?conds.map(c=>`<div class="cx-record"><b>${esc(condNames[c.key]||c.name)} · ${states[c.status]||c.status}</b>　${esc(c.reason)}${evidenceLinks(c.evidence,p)}</div>`).join("")
        :a.criteria.map(c=>`<div class="cx-record"><b>${esc(c.name)} · ${states[c.status]||c.status}</b>　${esc(c.reason)}${values(c)}</div>`).join("");
      const conflictItems=[
        ...(conds?conds.filter(c=>c.status==="contradicted"||c.counter_evidence?.length):[]),
      ];
      const dissentingOps=p.opinions.filter(o=>!o.invalid&&(o.semantic_disagreement||o.focus3?.conflict?.length));
      const conflictBlock=(conflictItems.length||dissentingOps.length)?`<details><summary>有分歧的依据</summary>
        ${conflictItems.map(c=>`<div class="cx-record"><b>${esc(condNames[c.key]||c.name)} · 证据有分歧</b>　${esc(c.reason)}${evidenceLinks([...(c.evidence||[]),...(c.counter_evidence||[])],p)}</div>`).join("")}
        ${dissentingOps.map(o=>`<div class="cx-record"><b>${esc(o.actor)} · ${findings[o.reported_kind]||findings[o.kind]}</b>　${esc(o.adjudication?.outcome?.override_reason||o.local_reason||o.reason)}
          ${(o.focus3?.conflict||[]).map(cf=>`<small>反证（${sides[cf.side]||""}）　${esc(cf.anchor?.exact||"")}　${esc(cf.note||"")}</small>`).join("")}</div>`).join("")}
        </details>`:"";
      const missingConds=(conds||[]).filter(c=>c.status==="missing"&&c.gap);
      const todoBlock=(missingConds.length||(p.hints||[]).length)?`<details><summary>还要查什么</summary>
        ${missingConds.map(c=>`<div class="cx-record"><div class="cx-bar"><b>${esc(condNames[c.key]||c.name)} · 优先核查${sides[c.gap.priority_side]||"两侧"}</b>
          <div class="cx-tools">${button("seek-side","补查这一侧","secondary",`data-side="${esc(c.gap.priority_side==="B"?"L":c.gap.priority_side)}" data-purpose="${esc(c.gap.purpose)}"`)}
          ${button("note-local-gap","记为缺证","ghost",`data-side="${esc(c.gap.priority_side==="B"?"L":c.gap.priority_side)}" data-purpose="${esc(c.gap.purpose)}" data-cause="${esc(c.gap.cause)}"`)}</div></div>
          <small>${esc(c.gap.detail||c.reason)}</small></div>`).join("")}
        ${(p.hints||[]).map(g=>`<small>${sides[g.side]} · ${purposes[g.purpose]}　${esc(g.reason)}</small>`).join("")}</details>`:"";
      return `<div class="cx-basis">
        <div class="cx-bar"><strong>${esc(a.reason)}</strong><div class="cx-tools">
        ${scoped()?button("new-gap","记录缺证"):""}${button("attach","关联补证","secondary")}${report.job?.running?"":button("target","仅复核这一对","secondary")}</div></div>
        ${unknownIdentityNote}
        ${gapBox(p)}
        <details><summary>查看可比条件</summary>
        ${conditionRows}
        <small>这些是本机核对线索，需核对身份与适用范围。未识别出字段不代表明确否定。</small></details>
        ${conflictBlock}
        ${todoBlock}
        ${p.supports.map((r,i)=>`<section class="cx-record" data-support-id="${esc(r.id)}" tabindex="-1"><div class="cx-bar"><b>补证 ${i+1} · ${sideName(p,r)} · ${purposes[r.purpose]}${r.required?" · 必要":""}${r.origin==="agent"?" · 助手回引":""}</b>
          <div class="cx-tools">${r.withdrawn?"已撤回":(r.stale?"来源已变化":button("ref-locate","定位补证","ghost",`data-ref="${i}"`)) + button("unlink","撤回","ghost",`data-ref="${i}"`)}</div></div>
          <small>${esc(doc(r.anchor).title)} · ${esc(doc(r.anchor).label)} · ${esc(r.citation.location)} · 第 ${r.anchor.start+1} 至 ${r.anchor.stop} 字</small>
          <p>${esc(r.anchor.exact)}</p></section>`).join("")}
        ${p.must_review?'<p class="cx-note">原判断使用的补证已失效。请根据仍有效的原话重新判断，再存入研究证据。</p>':""}
        </div>`;
    }
    const speech={rule:"条款",statement:"陈述",negative:"否定陈述",question:"提问",answer:"回答",uncertain:"不确定",hearsay:"转述",hypothesis:"假设",mixed:"语气待辨"};
    const conditions={matched:"可比",distinct:"可分别成立",missing:"待补",supported:"有可比依据",excluded:"有排除依据",conflict:"有反证",unparsed:"规则未能判读",unavailable:"本轮不可用",stale:"依据失效",unverified:"待核实",settled:"已核实"};
    function stepSummary(p,c){
      return `<b>${sides[c.side]} · ${purposes[c.purpose]} · ${conditions[c.state]}</b>
        <p>${esc(c.reason)}</p>${c.formula?`<p class="cx-formula">${esc(c.formula)}</p>`:""}
        ${c.depends?.length?`<small>采用　${esc(basisText(p,c))}</small>`:""}`;
    }
    const factNames={...purposes,basis:"统计口径",modality:"约束强度",negative:"否定",batch:"批次",measure:"量值",date:"时间"};
    function pastFacts(p,t){
      const r=t.fact_record;
      if(!r)return "";
      return `<details><summary>当时的逐项核对 · ${findings[r.kind]}${t.invalid?" · 已失效":""}</summary>
       ${r.checks.map(x=>`<div class="cx-fact-step">${stepSummary(p,x)}</div>`).join("")}</details>`;
    }
    function pastReview(p,o){
      const r=o.fact_review;
      if(!r)return "";
      const reading=(p.readings||[]).find(v=>v.id===o.reading_id);
      const outcome=r.outcome||(o.semantic_disagreement||r.different?"counterevidence":o.incomplete?"missing":"");
      const tag=o.invalid?"依据已失效":
        outcome==="counterevidence"?"有反证":
        outcome==="missing"||outcome==="blocked"?"缺少前提":
        outcome==="unparsed"?"规则未核实":
        outcome==="confirmed"?"逐项核实一致":"逐项复核";
      function slot(c){
        if(c==="L"||c==="R")return sides[c]+"主引";
        const pos=reading?.provided?.find(x=>x.code===c);
        return pos?`${sides[pos.side]} · ${location(pos)} · 第 ${pos.start+1}–${pos.stop} 字`:"历史补证";
      }
      const localLine=outcome==="counterevidence"
        ?`<p>明确反证　${esc(r.override_reason||r.reason)}</p>`
          +(r.counterevidence||[]).map(x=>`<small>${sides[x.side]} · ${purposes[x.purpose]}　${esc(x.reason)}${x.formula?" · "+esc(x.formula):""}</small>`).join("")
        :outcome==="missing"||outcome==="blocked"
        ?`<p>真实缺证　${esc(r.override_reason||r.reason)}${r.priority_side&&sides[r.priority_side]?" · 优先查"+sides[r.priority_side]:""}</p>`
          +(r.missing||[]).map(x=>`<small>${sides[x.side]} · ${purposes[x.purpose]}　${esc(x.reason)}${x.formula?" · "+esc(x.formula):""}</small>`).join("")
        :outcome==="unparsed"
        ?`<p>规则未识别　本机规则未独立核实（非反证），已保留带出处的助手建议。${r.reason?"　"+esc(r.reason):""}</p>`
        :`<p>本机逐项　${findings[r.local]}　${esc(r.reason)}</p>`;
      const keptNote=outcome==="counterevidence"?" · 有反证":outcome==="unparsed"?" · 未独立核实":o.incomplete?" · 依据未齐":"";
      const nextHint={peer_review:"建议先核对双方原话，必要时另行授权独立复核或人工裁决。",gather_evidence:"关键前提缺件，请先补查或补选对应端材料，不要仅靠换助手定论。",human_verify:"请结合助手引文人工核对，或按需另行授权独立复核。",human_confirm:"仍须研究者人工确认后再记录判断。"}[r.next_action]||"";
      return `<details class="cx-trace"><summary>判断回放 · ${tag}</summary>
        <p>助手原判　${findings[o.reported_kind]}　${esc(o.reported_reason)}</p>
        ${localLine}
        <p>本轮保留　${findings[o.kind]}${keptNote}</p>
        ${nextHint?`<small>下一步　${nextHint}</small>`:""}
        ${r.conditions.map(c=>`<small>${purposes[c.purpose]} · ${conditions[c.state]}　${esc(c.codes.map(slot).join(" ／ "))}</small>`).join("")}</details>`;
    }
    async function inspectFacts(){
      const host=find("fact-body"),p=chosen();
      if(!host||!p||p.stale||host.dataset.loading)return;
      host.dataset.loading="true";host.textContent="正在核对原话、版本和补证…";
      try{
        const view=await send("facts",revision(p));
        if(!host.isConnected||chosen()!==p||screen!=="pairs"||view.pair_id!==p.id)return;
        factView=view;
        const state=view.blocked?"必要条件未核实":view.checks.some(c=>c.state==="conflict")?"检出相反依据":view.kind==="U"&&view.checks.every(c=>c.state==="unparsed")?"规则未能判读":view.kind==="U"?"缺少关键前提":findings[view.kind];
        const position=new Map(view.clauses.map((c,i)=>[c.key,i+1]));
        host.innerHTML=`<p><strong>本机建议 · ${state}</strong>${view.checks.some(c=>c.reason===view.reason)?"":"　"+esc(view.reason)}</p>
          <small>只检查当前原话和有效补证。建议不改变研究者判断。</small>
          ${view.explicit.map(g=>`<small>${sides[g.side]} · ${purposes[g.purpose]} · ${conditions[g.state]}${g.state==="settled"?"":" · "+missingCauses[g.cause]}</small>`).join("")}
          ${view.retired.map(g=>`<small>${sides[g.side]} · ${purposes[g.purpose]}已${g.state==="withdrawn"?"撤回":"失效"}，未纳入计算。</small>`).join("")}
          ${view.checks.map((c,i)=>{
            const tools=c.kind==="U"&&c.state!=="supported";
            return `<div class="cx-fact-step">${stepSummary(p,c)}
              <small>对应原话　${c.facts.map(key=>position.get(key)).join("、")||"尚无"}</small>
              ${tools?`<div class="cx-tools">${(c.side==="B"?["L","R"]:[c.side]).map(s=>button("fact-seek","补查"+sides[s],"secondary",`data-i="${i}" data-side="${s}"`)).join("")}
                ${button("fact-gap","记为缺证","ghost",`data-i="${i}"`)}
                ${report.job?.running?"":button("fact-agent","定向复核","ghost",`data-i="${i}"`)}</div>`:""}</div>`;
          }).join("")}
          ${view.clauses.map((r,i)=>{
            const a=r.anchor,u=unit(a),s=doc(a);
            const source=r.ref?"补证 "+(p.supports.findIndex(x=>x.id===r.ref)+1):"主引";
            return `<div class="cx-record"><div class="cx-bar"><b>${i+1}　${sides[r.side]} · ${source} · ${speech[r.act]}</b>
             ${button("fact-locate","定位这句","ghost",`data-i="${i}"`)}</div>
             <small>${esc([s.title,u.speaker||(!s.group?"":"发言人未标明"),u.location,"版本 "+r.rev.slice(0,10)].filter(Boolean).join(" · "))} · 第 ${a.start+1}–${a.stop} 字</small>
             <p>${esc(a.exact)}</p>${r.fields.length?`<small>线索　${esc([...new Set(r.fields.map(x=>factNames[x.field]+" "+x.word))].join("　"))}</small>`:""}</div>`;
          }).join("")}`;
        host.dataset.ready="true";
      }catch(e){
        if(host.isConnected)host.innerHTML=`<p>${esc(e instanceof StudioProblem?e.message:issueMessage(e))}</p>${button("pairs","重新核对版本","secondary")}`;
      }finally{delete host.dataset.loading}
    }
    async function factAction(cmd,el){
      const p=chosen();
      if(!p||!factView||factView.pair_id!==p.id||p.stale)return;
      const i=Number(el.dataset.i);
      if(cmd==="fact-locate"){
        const row=factView.clauses[i],v=await send("facts",{...revision(p),fact_id:row.key});
        if(!live()||chosen()!==p)return;
        return openLocated(v.anchor,unit(v.anchor),doc(v.anchor),v.proof,false);
      }
      const c=factView.checks[i],hint={side:el.dataset.side||c.side,purpose:c.purpose,cause:"insufficient"};
      if(cmd==="fact-gap")return gapEditor(null,false,{...hint,side:c.side==="B"?"L":c.side});
      if(cmd==="fact-seek")return attach(hint);
      if(cmd==="fact-agent")return focused(null,hint);
    }
    function detail(p){
      factView=null;
      const box=find("detail");
      box.scrollTop=0;
      if(!p){
        box.innerHTML=report.pairs.length?"<p>没有符合筛选的原话对，请切换筛选条件。</p>":
          "<h3>当前还没有原话对</h3><p>本机规则可能遗漏不同表述。可手工选两段，或另行授权模型核对。</p>";
        return;
      }
      const names=opinionLabels(p);
      box.innerHTML=`<div class="cx-bar"><h3>${esc(names)}</h3><span>${p.stale?"来源已变化 · 只读":p.must_review?"需重新判断":p.decision?choices[p.decision.choice]:"待判断"}</span></div>
        <div class="cx-quotes">${p.ends.map((e,i)=>side(e,i,p.stale)).join("")}</div>
        ${linkedEvidence(p)}
        ${!p.stale&&withFacts()?'<details id="cx-fact-open"><summary>逐项事实与依据</summary><div id="cx-fact-body" aria-live="polite"></div></details>':""}
        <h4>核对依据</h4>
        ${p.opinions.map((o,n)=>`<div class="cx-record"><b>${esc(({manual:"手工对读",local:"本机线索",basis:"补证核对"})[o.actor]||o.actor)} · ${findings[o.kind]}${o.invalid?" · 依据已失效，仅供回看":""}</b>　${esc(o.reason)}
          ${pastFacts(p,o)}${pastReview(p,o)}${proposed(p,o,n)}${o.semantic_disagreement&&!isFocusProtocol(o.protocol)?`<small>判断有分歧 · 助手给出${findings[o.reported_kind]}，本机提示${esc(o.local_reason)}</small>`:""}${o.local_unverified?`<small>规则未识别 · 本机未独立核实（非反证），请结合引文判断。</small>`:""}${o.incomplete?`<small>复核返回「${findings[o.reported_kind]}」，缺少可核实的条件，本机保留待核。</small>`:""}
          ${o.adjudication?.status==="unrecorded"&&!isFocusProtocol(o.protocol)?`<small>历史记录，未留存逐条件判别明细。</small>`:""}
          ${o.witness?`<small>主引　${o.witness.map(e=>esc(e.exact)).join(" ／ ")}</small>`:""}
          ${o.depends?.length?`<small>依据　${basisText(p,o)}</small>`:""}</div>`).join("")}
        ${readingLog(p)}
        ${p.checks.filter(o=>o.kind==="N").map(o=>`<div class="cx-record">${esc(o.actor)} · 已核对涉及这两处的片段，未提示问题。</div>`).join("")}
        ${p.related.map(id=>{
          const other=report.pairs.find(q=>q.id===id);
          const labels=opinionLabels(other);
          return `<button type="button" class="btn btn-sm btn-ghost" data-related="${id}">查看重叠引文 · ${esc(labels)}</button>`;
        }).join("")}
        ${p.decisions.length?`<details><summary>判断记录 · ${p.decisions.length} 次</summary>${p.decisions.map(t=>`<p>${when(t.at)}　${choices[t.choice]}　${esc(t.note)}　${basisText(p,t)}${t.invalid?"（已失效）":""}</p>${pastFacts(p,t)}`).join("")}</details>`:""}
        ${p.saved.map((t,i)=>`<div class="cx-record">存入研究问题　${esc(t.title)} ${button("evidence","查看摘录","ghost",`data-saved="${i}"`)}</div>`).join("")}
        ${p.stale?"":`<form id="cx-decision">
          ${activeRefs(p).length?`<fieldset class="cx-deps"><legend>本次判断采用的补证</legend>
           ${activeRefs(p).map(r=>`<label class="cx-check"><input type="checkbox" data-dep="${r.id}" checked>补证 ${p.supports.indexOf(r)+1} · ${purposes[r.purpose]}</label>`).join("")}</fieldset>`:""}
          <label class="cx-field">研究者判断<select id="cx-choice">${options(choices,p.decision?.choice||"verify")}</select></label>
          <label class="cx-field">核对理由<input id="cx-note" maxlength="1000" placeholder="简记依据或需要追问的内容"></label>
          <button type="submit" class="btn btn-sm btn-secondary">记录判断</button>
          ${p.decision?button("promote","存入研究证据","secondary"):""}</form>
          <small>判断只保存在这里，不会改动原话。选「撤销上次判断」可追加撤销记录。</small>`}`;
      const inspect=find("fact-open");
      if(inspect)inspect.ontoggle=()=>{if(inspect.open&&!find("fact-body")?.dataset.ready)inspectFacts()};
    }


    const missingStates={open:"待补",resolved:"已核实",withdrawn:"已撤回",stale:"依据失效"};
    const missingCauses={not_found:"已查范围内未找到",unselected:"尚未选入",permission:"未获准读取",limit:"两条额度不足",
      page:"原件明确缺页",insufficient:"已读但不足",unverified:"位置或版本失效",incomplete:"复核未完成"};
    const sides={L:"左侧",R:"右侧",B:"两侧"};
    const revision=p=>({pair_id:p.id,basis_revision:p.basis_revision,gap_revision:p.gap_revision||0});
    function gapText(g){
      return `${sides[g.side]} · ${purposes[g.purpose]} · ${missingCauses[g.cause]}`;
    }
    function gapBox(p){
      const issues=(p.gaps||[]).filter(g=>g.status==="open"||g.status==="stale");
      const done=(p.gaps||[]).filter(g=>!issues.includes(g));
      const controls=(g,i)=>`<div class="cx-record"><div class="cx-bar"><strong>${esc(gapText(g))} · ${missingStates[g.status]}${g.required?" · 必要":""}</strong>
        <div class="cx-tools">${g.status==="resolved"?"":button("seek","补查这一侧","secondary",`data-gap="${i}"`)}
        ${button("resolve-gap","核实条件","ghost",`data-gap="${i}"`)}${button("drop-gap","撤回要求","ghost",`data-gap="${i}"`)}</div></div>
        ${g.note?`<p>${esc(g.note)}</p>`:""}
        ${g.resolved_at?`<small>依据　${g.primary?"本侧主句":basisText(p,{depends:[g.support_id]})}　${esc(g.resolution)}</small>`:""}</div>`;
      return `${issues.map(g=>controls(g,p.gaps.indexOf(g))).join("")}
        ${done.length?`<details><summary>已核实或撤回的条件 · ${done.length} 项</summary>${done.map(g=>g.withdrawn?
          `<p>已撤回 · ${esc(gapText(g))}　${esc(g.note)}</p>`:controls(g,p.gaps.indexOf(g))).join("")}</details>`:""}`;
    }
    function gapEditor(g=null,remove=false,seed=null){
      enter("gap");const p=chosen();

      const num=g?p.gaps.indexOf(g):null;
      const attrs=g?`data-gap="${num}"`:"";
      const refs=g?activeRefs(p).filter(r=>r.target===g.target):[];
      main.innerHTML=`<div class="cx-form"><h3>${g?(remove?"撤回缺证要求":"核实这个条件"):"记录还缺的依据"}</h3>
        ${g?`<p>${esc(gapText(g))}</p><p>${esc(g.note)}</p>`:""}
        ${g?(remove?"<p>旧记录会保留。依赖原要求的判断需要重新核对，不会自动恢复。</p>":`
          <p>${esc(p.ends[g.side==="R"?1:0].exact)}</p>
          <label class="cx-field">采用哪一处<select id="cx-resolution">${options(Object.fromEntries([
            ["main","本侧主句已经说明"],...refs.map(r=>[r.id,"补证 "+(p.supports.indexOf(r)+1)+" · "+brief(r.anchor.exact,45)])]),refs[0]?.id||"main")}</select></label>
          <label class="cx-field">判断依据<input id="cx-ground" maxlength="360" placeholder="若仅据主句，说明哪句话已经回答了问题"></label>`):`
          <div class="cx-config"><label class="cx-field">缺在哪一端<select id="cx-gap-side">${options({L:"左侧",R:"右侧"},seed?.side||"L")}</select></label>
          <label class="cx-field">条件<select id="cx-gap-kind">${options(purposes,seed?.purpose||"stage")}</select></label></div>
          <label class="cx-field">缺证原因<select id="cx-gap-cause">${options(missingCauses,seed?.cause||"insufficient")}</select></label>
          <label class="cx-field">需要补什么<input id="cx-gap-note" maxlength="360" placeholder="例如，第一次开通是试车还是载客？"></label>
          <label class="cx-check"><input type="checkbox" checked id="cx-gap-required">确认前必须核实，暂缓确定判断</label>
          <small>只在本机保存，不附上备注给助手。尚未找到材料时，请勿直接认定原件缺页。</small>`}</div>
          <footer>${button("pairs","取消")}${button(g?(remove?"retract":"satisfy"):"gap",g?(remove?"确认撤回":"确认核实"):"保存缺证","primary",attrs)}</footer>`;
    }
    function readingLog(p){
      if(!p.readings?.length)return "";
      return `<details><summary>复核范围与回执 · ${p.readings.length} 次</summary>
        ${p.readings.map(r=>`<section class="cx-record"><b>${esc(r.actor)}</b>
          <small>${when(r.at)} · ${r.projected?"代号稿":"选定原文"} · ${r.segments} 个片段 / ${r.chars} 字 · ${r.verified?"已核验回执，引用 "+r.cited+" 条":"已提交，未核验完成"}${r.invalid?" · 已失效":r.changed?" · 条件有变化":""}</small>
          ${r.verified?`<small>${r.reported?"客户端回报型号 "+esc(r.reported):"仅记录请求型号，客户端未另回报"}${r.usage?.input_tokens!=null?" · 输入 "+esc(r.usage.input_tokens)+"，输出 "+esc(r.usage.output_tokens)+" 词元":""}</small>`:""}
          <details><summary>核对提交位置</summary><small>回执只能证明提交范围与引用情况，不能证明助手通读了所有段落。</small>
          ${(r.provided||[]).map(x=>`<p>${sides[x.side]} · ${esc(location(x))} · 第 ${x.start+1}–${x.stop} 字　${x.purpose==="main"?"主引":r.used?.includes(x.code)?"明确引用":r.verified?"已提交，未引用":"未核验"}</p>`).join("")}
          </details></section>`).join("")}</details>`;
    }
    function proposed(p,o,n){
      const reading=(p.readings||[]).find(r=>r.id===o.reading_id);
      const needed=o.gap;
      if(o.invalid||!reading||reading.invalid)return "";
      const more=!reading.more&&!reading.changed&&reading.mode==="excerpt"&&needed?.request&&
        !p.readings.some(v=>v.verified&&v.previous===reading.id);
      const adj=o.adjudication;
      const out=adj?.version===1?adj.outcome:null;
      const alreadyRechecked=p.readings.some(v=>v.verified&&v.recheck_of===reading.id);
      const canRecheck=hasV3()&&out?.recheck_recommended&&!reading.recheck_of&&!alreadyRechecked&&!reading.changed&&!report.job?.running;
      const f3Conds=(o.focus3?.conditions||[]).map(c=>`<small>${esc(condNames[c.facet]||c.facet)} · ${esc(c.note)}${evidenceLinks(c.locations,p)}</small>`).join("");
      return `${o.semantic_disagreement?`<p>判断有分歧 · 助手认为“${findings[o.reported_kind]}”。本机提示“${esc(o.local_reason)}”</p>`:""}
        ${out?.changed&&out.override_reason?`<small>末步说明：${esc(out.override_reason)}</small>`:""}
        ${out&&out.local_verified===false?`<small>本机未独立核实，保留带出处的助手建议，请对照原话确认。</small>`:""}
        ${out?.peer_agreement===true?`<small>独立复核与首次意见一致，仍须人工确认。</small>`:""}
        ${out?.peer_agreement===false?`<small>独立复核与首次意见不一致，已保留待人工裁决。</small>`:""}
        ${adj?.status==="unrecorded"?`<small>历史记录，未留存逐条件判别明细。</small>`:""}
        ${f3Conds}
        ${needed?`<div class="cx-bar"><strong>${esc(gapText(needed))}</strong><div class="cx-tools">${button("note-gap","记为缺证","ghost",`data-op="${n}"`)}
        ${more?(needed.side==="B"?["L","R"]: [needed.side]).map(side=>button("follow",needed.side==="B"?"补查"+sides[side]:"查看补查申请","secondary",`data-op="${n}" data-side="${side}"`)).join(""):""}</div></div>`:""}
        ${(o.proposals||[]).map((ref,index)=>`<p>${sideName(p,ref)} · ${purposes[ref.purpose]} · ${esc(ref.citation.location)}<br>${esc(ref.anchor.exact)}
          ${ref.adopted?"已关联":button("adopt","核对后关联","secondary",`data-op="${n}" data-proposal="${index}"`)}</p>`).join("")}
        <small>${reading.projected?"核准代号稿":"选定原文"} · ${reading.mode==="full"?"两端完整选段":reading.more?"定向补查":"限定节选"}${reading.recheck_of?" · 独立定向复核":""} · 已核验回执 · 引用 ${reading.cited} 条</small>
        <div class="cx-tools">${canRecheck?button("recheck","发起独立定向复核","secondary",`data-op="${n}"`):""}${!reading.changed&&!report.job?.running?button("peer","另请助手独立复核","ghost",`data-op="${n}"`):""}</div>`;
    }
    async function gapAction(action,b){
      const p=chosen(),g=p.gaps[+b.dataset.gap],o=p.opinions[+b.dataset.op];
      if(action==="new-gap")return gapEditor();
      if(action==="note-gap")return gapEditor(null,false,o.gap);
      if(action==="note-local-gap")return gapEditor(null,false,{side:b.dataset.side||"L",purpose:b.dataset.purpose||"stage",cause:b.dataset.cause||"insufficient"});
      if(action==="seek-side")return attach({side:b.dataset.side||"L",purpose:b.dataset.purpose||"stage"});
      if(action==="resolve-gap"||action==="drop-gap")return gapEditor(g,action==="drop-gap");
      if(action==="seek")return attach(g);
      if(action==="adopt")return attach(null,o.proposals[+b.dataset.proposal]);
      if(action==="recheck"){
        const r=p.readings.find(q=>q.id===o.reading_id);
        await focused(null,null,!!report.vector,r);
        if(!live()||screen!=="agent")return;
        find("client").value=r.client==="codex"?"antigravity":"codex";
        find("model").value=models[find("client").value];
        find("projected").checked=r.projected;
        find("supplement").value=r.mode;
        for(const node of main.querySelectorAll("[data-share-ref]"))node.checked=r.support_ids.includes(node.dataset.shareRef);
        for(const node of main.querySelectorAll("[data-candidate]")){
          const candidate=fullList.options[+node.dataset.candidate];
          node.checked=r.ranges.some(x=>x.id===candidate.id&&x.start===candidate.start&&x.stop===candidate.stop);
        }
        refreshMode();
        return;
      }
      if(action==="peer"){
        const r=p.readings.find(q=>q.id===o.reading_id);
        await focused();
        if(!live()||screen!=="agent")return;
        find("client").value=r.client==="codex"?"antigravity":"codex";
        find("model").value=models[find("client").value];
        find("projected").checked=r.projected;
        if(find("semantic-review"))find("semantic-review").checked=!!r.fact_protocol;
        find("supplement").value=r.mode;
        for(const node of main.querySelectorAll("[data-share-ref]"))node.checked=r.support_ids.includes(node.dataset.shareRef);
        for(const node of main.querySelectorAll("[data-candidate]")){
          const candidate=fullList.options[+node.dataset.candidate];
          node.checked=r.ranges.some(x=>x.id===candidate.id&&x.start===candidate.start&&x.stop===candidate.stop);
        }
        refreshMode();
        const retained=main.querySelectorAll("[data-candidate]:checked").length;
        if(r.mode==="excerpt"&&retained!==r.ranges.length)error("本轮可选范围与原复核不同。请逐条核对勾选范围并重新授权。");
        return;
      }
      if(action==="follow"){
        const r=p.readings.find(q=>q.id===o.reading_id);
        return focused(r,{...o.gap,side:b.dataset.side||o.gap.side});
      }
      const params=revision(p);
      if(action==="gap"){
        Object.assign(params,{purpose:find("gap-kind").value,side:find("gap-side").value,cause:find("gap-cause").value,
          required:find("gap-required").checked,note:find("gap-note").value});
      }else{
        params.gap_id=g.gap_id;
        if(action==="satisfy"){
          const value=find("resolution").value;
          Object.assign(params,{primary:value==="main",support_id:value==="main"?null:value,resolution:find("ground").value});
        }
      }
      filter="all";return load((await send(action,params)).report);
    }
    function candidateLabel(r){
      return `${sides[r.side]} · ${purposes[r.purpose]} · ${r.distance<0?"前":"后"}${Math.abs(r.distance)}段${r.partial?" · 部分原文":""}`;
    }
    function methodText(data){
      const rows=data.summary.map(v=>`${sides[v.side]}查过 ${v.examined} 段，候选 ${v.selected} 条${v.duplicates?"，去重 "+v.duplicates+" 条":""}${v.semantic?" · 本机向量":""}${v.rerank?"和重排":""}`);
      return rows.join("　")+(data.semantic_requested&&data.summary.some(x=>x.examined&&!x.semantic)?"。部分模型不可用，仅按本机可用线索查找。":"");
    }
    function setRange(input,a,b){
      input.setSelectionRange(Array.from(input.value).slice(0,a).join("").length,Array.from(input.value).slice(0,b).join("").length);
    }


    async function attach(gap=null,proposal=null,semantic=!!report.vector){
      const p=chosen(),data=await send("suggest",{...revision(p),semantic,...(gap?{side:gap.side,purpose:gap.purpose}:{})});
      if(data.basis_revision!==p.basis_revision||data.gap_revision!==p.gap_revision)return load(await send("get"));
      enter("attach");
      if(!scoped()){
        data.summary=[];
        data.options=data.options.map(o=>({...o,side:p.ends[0].id===o.target?"L":"R",start:0,stop:Array.from(unit(o).text).length,
          exact:unit(o).text,distance:unit(o).unit-unit({id:o.target}).unit,why:[]}));
      }
      const sources=Object.entries(report.snapshot.sources).filter(([k])=>!report.stale[k]);
      const pick=proposal?{...proposal.anchor,purpose:proposal.purpose,target:proposal.target}:data.options[0];
      main.innerHTML=`<div class="cx-form"><h3>关联补证</h3>
        <p>只使用本次已选的材料。选中文字可精确到某一句，未选时采用整段。</p>
        <div class="cx-config"><label class="cx-field">补充哪一端<select id="cx-side">${options(Object.fromEntries(p.ends.map((e,i)=>[e.id,(i?"右侧":"左侧")+" · "+brief(e.exact,23)])),pick?.target||p.ends[gap?.side==="R"?1:0].id)}</select></label>
        <label class="cx-field">用途<select id="cx-purpose">${options(purposes,gap?.purpose||pick?.purpose||"event")}</select></label></div>
        <div class="cx-bar"><small>${esc(methodText(data))}</small>${scoped()&&!semantic?button("deeper","本机语义补查","secondary"):""}</div>
        <div class="cx-options">${data.options.map((r,i)=>button("hint",candidateLabel(r)+"　"+brief(r.exact,26),"ghost",`data-option="${i}" title="${esc(r.why.join("、"))}"`)).join("")||"<small>所选范围内未找到新增候选，可在下面手动选句。</small>"}</div>
        <label class="cx-field">补证来源<select id="cx-doc2">${options(Object.fromEntries(sources.map(([k,v])=>[k,v.rel_path])),pick?unit(pick).source:unit(p.ends[gap?.side==="R"?1:0]).source)}</select></label>
        <label class="cx-field">原文位置<select id="cx-unit2"></select></label>
        <textarea id="cx-text2" rows="6" aria-label="选取补证原文" readonly></textarea>
        <small id="cx-range2"></small>
        <label class="cx-check"><input type="checkbox" checked id="cx-required">作出确定判断前需要核对这条补证</label></div>
        <footer>${button("pairs","取消")+button("link","确认关联","primary")}</footer>`;
      const box=find("text2"),u=find("unit2"),src=find("doc2");
      const range=()=>{const e=endpoint(2);find("range2").textContent=`第 ${e.start+1} 至 ${e.stop} 字 · ${e.stop-e.start} 字${e.stop-e.start>420?"，超过 420 字，仅供本机使用":""}`};
      const read=()=>{box.value=unit({id:u.value}).text;box.setSelectionRange(0,0);range()};
      const fill=opt=>{
        u.replaceChildren(...report.snapshot.sources[src.value].units.map(k=>new Option(unit({id:k}).location+"　"+brief(unit({id:k}).text),k)));
        if(opt)u.value=opt.id;read();
        if(opt){setRange(box,opt.start,opt.stop);range()}
      };
      box.onselect=box.onkeyup=box.onclick=range;u.onchange=read;src.onchange=()=>fill();
      main.querySelectorAll("[data-option]").forEach(b=>b.onclick=()=>{
        const r=data.options[+b.dataset.option];src.value=unit(r).source;
        find("side").value=r.target;find("purpose").value=gap?.purpose||r.purpose;fill(r);box.focus();
      });
      const more=main.querySelector('[data-cross="deeper"]');
      if(more)more.onclick=()=>guard(()=>attach(gap,proposal,true),"正在本机检索相近语义…");
      fill(pick);box.focus();
    }

    function manual(){
      enter("manual");
      const active=Object.entries(report.snapshot.sources).filter(([k])=>!report.stale[k]);
      const menus=Object.fromEntries(active.map(([k,s])=>[k,s.rel_path]));
      const one=active.find(([,s])=>s.group),other=active.find(([,s])=>s.group && s.group!==one?.[1].group);
      if(!one||!other){main.innerHTML='<div class="cx-empty">没有两份可用的不同来源。请返回新建核对。</div>';return}
      main.innerHTML=`<div class="cx-form">
        <h3>选两段原话</h3><p>在每侧选择一份材料和一个段落。选中文字可缩小引文，未选文字时使用整段。</p>
        <div class="cx-compare">${[one[0],other[0]].map((sid,i)=>`<section>
        <label class="cx-field">${i?"右":"左"}侧材料<select id="cx-doc${i}">${options(menus,sid)}</select></label>
        <label class="cx-field">位置<select id="cx-unit${i}"></select></label>
        <textarea readonly rows="6" aria-label="${i?"右":"左"}侧原话" id="cx-text${i}"></textarea>
        <small id="cx-range${i}"></small></section>`).join("")}</div>
        <div class="cx-config"><label class="cx-field">待核类型<select id="cx-kind">${options(kinds,"C")}</select></label>
        <label class="cx-field">核对说明（选填）<input id="cx-pair-note" maxlength="1000"></label></div></div>
        <footer><small>只添加到本次核对，不影响文稿。</small>${button("add","添加原话对","primary")}</footer>`;
      for(const i of [0,1]){
        const docInput=find("doc"+i),unitInput=find("unit"+i),text=find("text"+i);
        const read=()=>{text.value=report.snapshot.units[unitInput.value].text;text.setSelectionRange(0,0);text.onselect()};
        const fill=()=>{
          unitInput.replaceChildren(...report.snapshot.sources[docInput.value].units.map(k=>{
            const t=report.snapshot.units[k];
            return new Option(t.location+"　"+brief(t.text),k);
          }));read();
        };
        text.onselect=text.onkeyup=text.onclick=()=>{
          const q=endpoint(i);
          find("range"+i).textContent=`第 ${q.start+1} 至 ${q.stop} 字 · ${brief(q.exact,35)}`;
        };
        unitInput.onchange=read;docInput.onchange=fill;fill();
      }
    }
    function endpoint(i){
      const text=find("text"+i);
      const full=text.selectionStart===text.selectionEnd;
      const before=full?"":text.value.slice(0,text.selectionStart);
      const exact=full?text.value:text.value.slice(text.selectionStart,text.selectionEnd);
      const start=Array.from(before).length;
      return {id:find("unit"+i).value,exact,start,stop:start+Array.from(exact).length};
    }
    function transfer(){
      const p=chosen();
      enter("promote");
      const topics=Object.fromEntries(report.topics.map(t=>[t.id,t.title]));
      main.innerHTML=`<div class="cx-form"><h3>确认两条摘录的用途</h3>
        <p>${p.decision.choice==="conflict"?"将保留两条原话，并在同一问题下登记分歧。":"将保存两条原话，不登记为矛盾。"}</p>
        <label class="cx-field">研究问题或论点<select id="cx-topic">${options({"":"新建研究问题",...topics},"")}</select></label>
        <label class="cx-field" id="cx-topic-row">新问题名称<input id="cx-name" maxlength="200"></label>
        ${p.ends.map((e,i)=>`<div class="cx-record"><small>${esc(doc(e).title)} · ${esc(location(e))}</small>
          <p>${esc(e.exact)}</p><label>用途 <select id="cx-role${i}">${options(Object.fromEntries(roles.map(v=>[v,v])),"待判")}</select></label></div>`).join("")}
        <label class="cx-field">判断理由<textarea id="cx-reason" maxlength="1000" rows="2">${esc(p.decision.note)}</textarea></label>
        ${p.decision.depends?.length?`<p>本次依据含${basisText(p,p.decision)}。只转存两条主引，补证留在核对记录。</p>`:""}
        <small>同一版本、同一位置的摘录将复用。已登记的用途和已有的分歧说明保持不变。</small></div>
        <footer>${button("pairs","取消")+button("confirm","确认存入研究证据","primary")}</footer>`;
      find("topic").onchange=()=>find("topic-row").hidden=!!find("topic").value;
      find("topic").focus();
    }
    function log(){
      enter("log");
      const names={find:"取证",select:"目录选读",judge:"复核"};
      function locations(keys,label){
        if(!keys.length)return "";
        return `<details><summary>${label} · ${keys.length} 段</summary>${keys.map(id=>{
          const e={id};
          return `<p>${esc(doc(e).title)} · ${esc(unit(e).location)}　${esc(brief(unit(e).text))}</p>`;
        }).join("")}</details>`;
      }
      const stages=report.log.map(t=>{
        const usage=t.usage?` · 客户端输入 ${t.usage.input_tokens??"未知"}、输出 ${t.usage.output_tokens??"未知"} 词元`:"";
        const text={local:`本机初筛 ${t.candidates} 对 · 提示 ${t.accepted} 条 · 无效 ${t.rejected} 条`,
          start:`授权 ${t.recipient} · ${t.model} · ${t.targeted?"定向复核":modes[t.mode]} · ${t.units} 段材料 · 最多 ${t.requests} 次请求`,
          request:`${names[t.stage]} · 第 ${t.index} 次请求 · ${t.parts} 个主片段${t.read_chars!=null?" · 正文 "+t.read_chars+" 字":""}`,
          batch:`${names[t.stage]} · ${t.elapsed} 秒 · ${t.stage==="find"?"请求回读 "+t.fetched+" 对":t.stage==="select"?"已选 "+t.picked+" 条补证":"已核 "+t.checked+" 对 · 引文无效 "+t.rejected+" 条"} · 型号回报 ${t.reported||"未知"}${usage}`,
          failure:`本批失败 · ${t.detail}${usage}`,
          end:`${t.detail} · 收到 ${t.delivered} 个片段的回执，纳入复核 ${t.requested_count} 对，已复核 ${t.judged} 对${t.read_chars?" · 本轮请求正文 "+t.read_chars+" 字":""}`};
        return `<div class="cx-record"><small>${when(t.at)}　${esc(t.actor)}</small>${esc(text[t.type])}</div>`;
      }).join("");
      main.innerHTML=`<div class="cx-form"><h3>执行记录</h3>
      <p>选段和核对按本次范围统计。未配对的段落、缺失回执和未提示问题的判断分别留存。没有报警也可能有漏项。</p>
      ${Object.entries(report.snapshot.sources).map(([k,s])=>`<p>${esc(s.rel_path)} · 选入 ${s.units.length} / ${s.total} 段 · ${esc(s.label)} · ${report.stale[k]?"已失效":"可回查"}</p>`).join("")}
      ${report.coverage.map(row=>`<div class="cx-record"><b>${esc(row.actor)}</b>
        <p>收到 ${row.seen} 段的回执，其中 ${row.compared} 段参与逐对复核。判读 ${row.judged} 对，其中 ${row.negative} 对未提示问题。</p>
        ${locations(row.unpaired,"有片段回执，尚未逐对判读")}${locations(row.unseen,"不在本轮范围或未取得有效回执")}
        <small>一段可分为多个片段。这里按至少一个片段有回执统计，不能据此推断整段均已核对。</small></div>`).join("")}
      ${report.exclusions?.length?`<details><summary>本机排除的候选 · ${report.exclusions.length} 对</summary>${report.exclusions.map(q=>`<div class="cx-record"><b>${esc(q.reason)}</b>${q.ids.map(id=>`<p>${esc(doc({id}).title)} · ${esc(unit({id}).location)}　${esc(brief(unit({id}).text,72))}</p>`).join("")}</div>`).join("")}</details>`:""}
      ${stages}</div>`;
    }

    let fullList=null,prior=null,recheckTarget=null,session=null,authorization=0;
    const privateCall=(action,extra={})=>api("/api/privacy/"+action,{method:"POST",cache:"no-store",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({...ctx,...extra})});
    function lockVault(){
      if(session)privateCall("lock",{session}).catch(()=>{});
      session=null;
    }
    d.addEventListener("close",lockVault,{once:true});
    function versionTwo(){
      return scoped()&&targeted&&["excerpt","full"].includes(find("supplement")?.value);
    }
    async function focused(previous=null,hint=null,semantic=!!report.vector,recheckOf=null){
      const p=chosen();
      if(!p||p.stale)return;
      const supplement=previous?{side:hint.side==="B"?"L":hint.side,purpose:hint.purpose,more:true,previous:previous.id}:
        hint?{side:hint.side==="B"?null:hint.side,purpose:hint.purpose}:{};
      const data=await send("suggest",{...revision(p),semantic,...supplement});
      if(data.basis_revision!==p.basis_revision||data.gap_revision!==p.gap_revision)return load(await send("get"));
      prior=previous;recheckTarget=recheckOf;fullList=data;
      agent(true);
      const method=find("supplement");
      method.value="excerpt";
      if(previous){
        const receiver=Object.keys(clients).find(k=>previous.actor.includes(clients[k])||k==="antigravity"&&previous.actor.includes("Antigravity"));
        find("client").value=previous.client||receiver||"api";
        find("model").value=previous.model;
        find("model-row").hidden=find("client").value==="api";
        for(const id of ["client","model","supplement"])find(id).disabled=true;
        for(const field of main.querySelectorAll("[data-share-ref]")){
          field.checked=previous.support_ids.includes(field.dataset.shareRef);
          field.disabled=true;
        }
      }
      const host=find("focus");
      const v3Checked=Boolean(recheckOf||(previous?.protocol==="focus-3"));
      const v3Disabled=Boolean(recheckOf||previous);
      const semChecked=Boolean(!v3Checked&&(previous?previous.fact_protocol:hint));
      const semDisabled=Boolean(recheckOf||previous);
      host.innerHTML=`${recheckOf?'<p class="cx-note">本次为独立定向复核：使用新编号发送获准范围，不附带首次复核结论。仍有分歧或未返回时转交人工。</p>':""}
        ${hasV3()?`<label class="cx-check"><input type="checkbox" id="cx-structured" ${v3Checked?"checked":""} ${v3Disabled?"disabled":""}>采用逐条件结构化复核（focus-3）</label>`:""}
        ${withFacts()?`<label class="cx-check"><input type="checkbox" id="cx-semantic-review" ${semChecked?"checked":""} ${semDisabled?"disabled":""}>逐项语义复核</label>
        <small>要求助手逐项标明条件和所用引文，保留判断分歧。只提交下方预览中的内容。</small>`:""}
        ${hint?`<p>本次补查　${sides[hint.side]} · ${purposes[hint.purpose]}</p>`:""}
        <label class="cx-check"><input type="checkbox" id="cx-projected" ${previous?.projected||recheckOf?.projected?"checked":""} ${previous||recheckOf?"disabled":""}>仅提交已核准的代号稿</label>
        <div id="cx-unlock" hidden><p>使用已核准的访谈副本，不能混入原稿、未核准段落或政策档案。口令仅在本机解锁。</p>
        <label class="cx-field">口令保护时填写，系统凭据可留空<input type="password" id="cx-password" autocomplete="off"></label></div>
        <div id="cx-shortlist">
        ${previous?`<p>助手申请补查 · ${esc(gapText(hint))}。只补查${sides[supplement.side]}，会再次提交上轮材料及本次勾选的新增段落。没有新依据时停止。</p>`:""}
        <div class="cx-bar"><b>${previous?"新增补证":"本机候选"}</b>${semantic?"":button("deep-focus","本机语义补查","secondary")}</div>
        <small>${esc(methodText(data))}。只发送勾选项。最终可在同一侧引用两条。</small>
        ${data.options.map((v,i)=>`<label class="cx-check cx-option"><input type="checkbox" data-candidate="${i}">
          <span><b>${esc(candidateLabel(v))}</b>　${esc(v.why.join("、"))}<small>${esc(location(v))}</small>${esc(v.exact)}</span></label>`).join("")||"<p>没有可新增的候选。可手工关联，或回到原文检查是否还缺选段。</p>"}</div>
        <p id="cx-entire" hidden>本次将交给接收方两端稿件在本轮选定的全部正文，包含主句上下文。未选段落、其他稿件和录音不发送。超过容量时请缩小范围。</p>`;
      const more=host.querySelector('[data-cross="deep-focus"]');
      if(more)more.onclick=()=>guard(()=>focused(previous,hint,true,recheckOf),"正在本机语义补查…");
      const v3Box=find("structured"),semBox=find("semantic-review");
      if(v3Box&&semBox){
        v3Box.addEventListener("change",()=>{if(v3Box.checked)semBox.checked=false;});
        semBox.addEventListener("change",()=>{if(semBox.checked)v3Box.checked=false;});
      }
      refreshMode();
    }
    function refreshMode(){
      if(!find("focus"))return;
      const v2=versionTwo(),full=find("supplement").value==="full";
      for(const option of find("supplement").options)
        option.disabled=find("projected").checked&&!["excerpt","full"].includes(option.value);
      if(!v2&&find("projected").checked){find("supplement").value="excerpt";return error("请先取消代号稿范围，再切换阅读方式。")}
      find("focus").hidden=!v2;
      find("shortlist").hidden=full;find("entire").hidden=!full;
      find("unlock").hidden=!find("projected").checked;
      if(find("dates")){find("dates").checked=false;find("dates").parentElement.hidden=v2}
      if(find("old-supplement"))find("old-supplement").hidden=v2;
      find("send").innerHTML=button("preview","预览发送范围","primary",prior&&!fullList.options.length?"disabled":"");
    }
    async function focusConfig(){
      const p=chosen();
      const mode=find("supplement").value,masked=find("projected").checked;
      const protocol=hasV3()&&find("structured")?.checked?"focus-3":"focus-2";
      const cfg={...revision(p),protocol,mode:"local",reading:mode,projected:masked,
        policy:!!find("policy")?.checked,client:find("client").value,model:find("model").value.trim(),
        support_ids:[...main.querySelectorAll("[data-share-ref]:checked")].map(i=>i.dataset.shareRef),
        request_limit:find("limit").value?Number(find("limit").value):null};
      if(recheckTarget&&protocol==="focus-3")cfg.recheck_of=recheckTarget.id;
      if(protocol!=="focus-3"&&find("semantic-review")?.checked)cfg.fact_protocol="facts-1";
      if(!cfg.model&&cfg.client!=="api")throw new StudioProblem("请填写本轮模型名称。");
      if(mode==="excerpt"){
        cfg.catalog_id=fullList.id;
        cfg.candidate_ids=[...main.querySelectorAll("[data-candidate]:checked")].map(x=>Number(x.dataset.candidate));
        if(prior)cfg.previous=prior.id;
      }
      if(masked){
        if(!session){
          const meta=await privateCall("open");
          if(!live()||screen!=="agent")throw new StudioProblem("请重新打开原话对。");
          if(!meta.exists||meta.scope.space_id!==ctx.space_id||meta.scope.generation!==ctx.generation)
            throw new StudioProblem("当前项目还没有可用副本，请先在「生成脱敏副本」逐段核准。");
          const secret=find("password").value;find("password").value="";
          const result=await privateCall("unlock",{mode:meta.mode,secret,create:false});
          session=result.session;
          if(!live()||screen!=="agent"){lockVault();throw new StudioProblem("请重新打开原话对。")}
        }
        cfg.privacy_session=session;
      }
      return cfg;
    }
    async function focusPreview(){
      const version=++authorization;
      grant=null;
      const cfg=await focusConfig();
      if(version!==authorization||!live()||screen!=="agent")return;
      const a=await send("preview",cfg);
      if(version!==authorization||!live()||screen!=="agent")return;
      grant={...cfg,ticket:a.ticket,version:a.version,confirmed:true};
      const payload=JSON.parse(a.messages[1].content), at=Object.fromEntries(a.positions.map(t=>[t.code,t]));
      const lines=[["L","L",...payload.main.L],["R","R",...payload.main.R],...payload.rows];
      find("permission").innerHTML=`<div class="cx-note"><b>${esc(a.recipient)} · ${esc(a.model)}</b>
        <p>${a.projected?"仅核准代号稿":"选定原文"} · ${a.reading==="full"?"两端完整选段":a.more?"定向补查":"限定节选"}${a.recheck?" · 独立定向复核":""} · ${a.units} 段 · 正文累计 ${a.chars} 字 · 1 次请求</p>
        ${a.fact_protocol?`<p>逐项语义复核 · ${a.focus?sides[a.focus.side]+"的"+purposes[a.focus.purpose]:"逐条核对助手引用与本机判断"}</p>`:""}
        ${a.omitted?`<p>已排除副本中跳过的 ${a.omitted} 段。</p>`:""}
        ${a.blocked.length?`<p>本轮保留待核。${a.blocked.map(g=>esc(gapText(g))).join("。")} 建议先补查所缺材料，不要仅靠更换助手给定论。</p>`:""}
        ${a.unknown?`<p>上次提交未取得可用结果，重发可能再次计费。</p>`:""}
        <p>${a.currency?`按已保存的单价预计 ${esc(a.currency)} ${a.estimate}。`:"使用所选账户的额度。"}正文不含录音、文件名、映射表、历史决定。请检查仍可识别的线索。</p></div>
        <details open><summary>逐段核对本次提交的文字</summary>
        ${lines.map(([code,side,kind,text])=>`<div class="cx-record"><small>${sides[side]} · ${esc(code)} · ${esc(kind)} · 本机位置 ${esc(at[code].location)}</small><p>${esc(text)}</p></div>`).join("")}</details>
        <details><summary>查看发送给模型的完整消息</summary>${a.messages.map(m=>`<pre>${esc(m.content)}</pre>`).join("")}</details>`;
      find("send").innerHTML=button("start","授权并提交本轮","primary");
      find("permission").scrollIntoView({block:"start"});
    }

    function agent(single=false){
      targeted=single;enter("agent");
      const pair=single?chosen():null;
      const refs=activeRefs(pair);
      const sources=single?[...pair.ends.map(doc),...refs.map(r=>doc(r.anchor))]:Object.values(report.snapshot.sources);
      const methods={...(single&&scoped()?{excerpt:"限定节选 · 主句与勾选项",full:"完整阅读 · 仅两端已选范围"}:{}),none:"只判读主句",bounded:"直接读入至多两条补证",directory:"先从目录申请，再回读至多两条"};
      main.innerHTML=`<div class="cx-form"><h3>${single?"定向复核这一对原话":"选择本轮语义核对范围"}</h3>
        ${single?`<p>先选本轮阅读范围。未获准提供完整材料时请用限定节选。切换接收方须分别预览和授权。</p>
          ${pair.ends.map((e,i)=>`<div class="cx-record"><small>${i?"右侧":"左侧"} · ${esc(doc(e).title)}</small><p>${esc(e.exact)}</p></div>`).join("")}`:
          `<label class="cx-field">取证方式<select id="cx-mode">${options(modes,"agent")}</select></label>
          <small>自主配对会通读全部获准的访谈选段。长稿分批，使用本机近邻补充跨批语境。仅复核本机候选也可能涉及全部选段。</small>`}
        <div class="cx-config"><label class="cx-field">接收方<select id="cx-client">${options(clients,"codex")}</select></label>
        <label class="cx-field" id="cx-model-row">模型<input id="cx-model" value="${models.codex}"></label></div>
        <label class="cx-field">${single?"阅读范围":"补证方式"}<select id="cx-supplement">${options(methods,single&&scoped()?"excerpt":"bounded")}</select></label>
          <small id="cx-old-supplement">${single?"只选判断所需的材料。缺少必要补证时会保留待核。目录方式只先展示用途。":"补证只从已获准的选段中挑选，包括问答、范围、例外和时间等线索。不会自动加入未选的上下文。"} 每条不超过 420 字。</small>${single&&scoped()?'<div id="cx-focus"></div>':""}
        ${refs.map(r=>`<label class="cx-check"><input type="checkbox" data-share-ref="${r.id}" ${r.anchor.stop-r.anchor.start>420?"disabled":""}>
        <span>${sideName(pair,r)} · ${purposes[r.purpose]}${r.required?" · 必要":""}${r.anchor.stop-r.anchor.start>420?" · 仅本机":""}<small>${esc(r.anchor.exact)}</small></span></label>`).join("")}
        ${sources.some(s=>s.edition==="policy")?'<label class="cx-check"><input type="checkbox" id="cx-policy">允许使用本次选定的政策与档案</label>':""}
        ${!single&&sources.some(s=>s.terms.length)?'<label class="cx-check"><input type="checkbox" id="cx-share">附上选稿适用的词表映射</label>':""}
        ${sources.some(s=>s.date)?'<label class="cx-check"><input type="checkbox" id="cx-dates">附上所填访谈日期</label>':""}
        <label class="cx-field">请求次数上限（可选）<input type="number" min="1" step="1" id="cx-limit" placeholder="按预览范围计算"></label>
        <p>${single?"只提交预览中的正文。":"发言人标签替换为临时代号。"}正文可能含身份信息，请先完成脱敏并取得授权。不会发送录音、路径、审批历史和其他意见。</p>
        <div id="cx-permission"></div></div><footer id="cx-send">${button("preview","预览发送范围","primary")}</footer>`;
    }
    function config(){
      const mode=targeted?"local":find("mode").value;
      const pair=targeted?chosen():null;
      return {protocol:"cited-1",mode,client:find("client").value,model:find("model").value.trim(),
        supplement:find("supplement")?.value||"none",policy:!!find("policy")?.checked,share_terms:!!find("share")?.checked,dates:!!find("dates")?.checked,
        request_limit:find("limit").value?Number(find("limit").value):null,
        ...(targeted?{...revision(pair),
         support_ids:[...d.querySelectorAll("[data-share-ref]:checked")].map(n=>n.dataset.shareRef)}:{})};
    }
    async function preview(){
      if(versionTwo())return focusPreview();
      if(find("projected")?.checked)throw new StudioProblem("代号稿只支持限定节选和完整阅读。");
      const opt=config();
      const a=await send("preview",opt);
      if(!live()||screen!=="agent"||JSON.stringify(opt)!==JSON.stringify(config()))return;
      grant={...opt,ticket:a.ticket,confirmed:true};
      const lines=Object.entries(a.fragments).map(([id,length])=>{
        const [key,offset]=id.split("@"), row=report.snapshot.units[key];
        return `<p><small>${esc(report.snapshot.sources[row.source].title)}　${esc(row.location)}</small>${esc(Array.from(row.text).slice(+offset,+offset+length).join(""))}</p>`;
      });
      const cited=(a.links||[]).map(r=>`<p><small>补证 · ${purposes[r.purpose]} · ${esc(doc(r.anchor).title)}　${esc(location(r.anchor))}</small>${esc(r.anchor.exact)}</p>`);
      find("permission").innerHTML=`<div class="cx-note"><b>${esc(a.recipient)} · ${esc(a.model)}</b>
        <p>可用 ${a.units} 段材料，去重后 ${a.chars} 字。${a.discovery?"首阶段取证 "+a.discovery+" 批，复核由取证结果决定。":""}正文累计最多 ${a.chars_max} 字、${a.requests} 次请求。${a.repeated_max?"可能重读至多 "+a.repeated_max+" 字。":""}${a.directory?"目录选择会再次读取主句。":""}</p>
        <p>${a.targeted?"仅复核当前对。":""}${a.discovery&&a.supplement!=="none"?"补证取自以下范围，具体段落由配对结果决定。":""}${cited.length?"可用补证 "+cited.length+" 条。":""}统计不含协议、词条和目录题头。</p>
        ${a.unknown?`<p>前次有 ${a.unknown} 个请求未取得回执。重新发送可能再次计费。</p>`:""}
        ${a.done||a.verified_pairs?`<p>已完成 ${a.done} 批、判读 ${a.verified_pairs} 对，将续核未完成的部分。</p>`:""}
        <p>${a.currency?`按保存的单价预估约 ${esc(a.currency)} ${a.estimate}，以实际账单为准。`:"使用所选客户端已登录的账户和额度。"}停止后不再发送后续批次，已发内容无法收回。</p>
        ${a.sources.map(x=>{
          const doc=report.snapshot.sources[x.id];
          return `<p>${esc(doc.rel_path)} · ${x.count} 段材料${a.dates&&doc.date?" · "+esc(doc.date):""}</p>
            ${a.terms&&doc.terms.length?`<p>${doc.terms.map(t=>esc(t.alias+" → "+t.canonical)).join("、")}</p>`:""}`;
        }).join("")}</div>
        <details><summary>逐段检查本次授权文字</summary>${lines.join("")}${cited.join("")}</details>`;
      find("send").innerHTML=button("start","授权并开始本轮核对","primary");
      find("send").querySelector("button").focus();
    }
    function watch(){
      clearTimeout(timer);
      timer=setTimeout(async()=>{
        if(!live()||screen!=="pairs")return;
        if(busy)return watch();
        try{
          const state=await send("status");
          if(!live()||screen!=="pairs")return;
          if(busy)return watch();
          if(!state.running)return guard(async()=>load(await send("get")));
          find("progress").textContent=state.stopping?"正在停止后续发送…":`${state.stage} · 已判读 ${state.completed} 对 · 本轮最多 ${state.limit} 次请求`;
          watch();
        }catch(e){error(issueMessage(e))}
      },1100);
    }
    function remember(){
      back={project,space:ctx.space_id,run:ctx.run_id,id:pairId,filter};
      d.close();
    }
    async function returnToSource(index,cmd,ref=null){
      const p=chosen(),e=ref?ref.anchor:p.ends[index];
      const target=await send("locate",{pair_id:p.id,support_id:ref?.id});
      const {unit:u,source:s,proof}=target.sides[index];
      if(cmd==="context"){
        const box=find("context"+index);
        box.innerHTML=esc(proof.before)+"<mark>"+esc(e.exact)+"</mark>"+esc(proof.after);
        box.hidden=!box.hidden;
        return;
      }
      return openLocated(e,u,s,proof,cmd==="listen");
    }
    function openLocated(e,u,s,proof,listen){
      remember();
      if(s.edition==="policy"){
        const name=s.rel_path.replace(/\.(?:ocr|oxr)\.md$/i,".pdf");
        openDocDrawer("primary",project,name,"preview",proof.page||0,null,{evidence:{item:e,proof}});
      }else window.openReview(project,s.rel_path,u.segment,{unit:u,end:e,source:s,listen});
    }
    async function download(format){
      const response=await fetch("/api/consistency/export",{method:"POST",
        headers:{"Content-Type":"application/json","X-PaperRAG-Library":document.documentElement.dataset.library},
        body:JSON.stringify({...ctx,format,confirmed:true,include_supports:!!find("with-support")?.checked})});
      if(!response.ok)throw requestError(await response.json().catch(()=>null),"POST");
      const blob=await response.blob();
      if(!live())return;
      const link=document.createElement("a");link.href=URL.createObjectURL(blob);
      link.download="跨访谈核对-"+report.run_id.slice(0,8)+"."+format;link.click();
      if(!window.paperRagNativeDownloads)setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    }
    async function execute(cmd,el){
      if(cmd==="new")return init(true);
      if(cmd==="pairs")return load(await send("get"));
      if(cmd==="units")return units(Number(el.dataset.index));
      if(cmd==="create"){
        const selected=selection();
        if(selected.some(i=>i.edition==="policy"&&!i.units?.length))throw new StudioProblem("请选择允许核对的档案片段。");
        const r=await send("create",{sources:selected,terms:find("terms").checked,vector:find("vector").checked,label:find("label").value});
        pairId="";filter="all";return load(r);
      }
      if(["new-gap","note-gap","note-local-gap","seek-side","resolve-gap","drop-gap","seek","gap","satisfy","retract","adopt","follow","peer","recheck"].includes(cmd))return gapAction(cmd,el);
      if(cmd==="jump-evidence"){
        const target=el.dataset.jumpRef
          ?main.querySelector(`[data-support-id="${CSS.escape(el.dataset.jumpRef)}"]`)
          :main.querySelector(`[data-quote-side="${CSS.escape(el.dataset.jumpSide||"L")}"]`);
        if(target){
          target.scrollIntoView({block:"nearest"});
          target.focus({preventScroll:true});
          target.classList.remove("cx-flash");
          void target.offsetWidth;
          target.classList.add("cx-flash");
        }
        return;
      }
      if(cmd.startsWith("fact-"))return factAction(cmd,el);
      if(cmd==="manual")return manual();
      if(cmd==="attach")return attach();
      if(cmd==="link"){
        const p=chosen();
        const r=await send("attach",{...revision(p),anchor:endpoint(2),target:find("side").value,
          purpose:find("purpose").value,required:find("required").checked});
        filter="all";return load(r.report);
      }
      if(cmd==="ref-locate")return returnToSource(0,"locate",chosen().supports[+el.dataset.ref]);
      if(cmd==="unlink"){
        const n=+el.dataset.ref,r=chosen().supports[n];enter("unlink");
        main.innerHTML=`<div class="cx-form"><h3>撤回补证 ${n+1}</h3><p>${esc(r.anchor.exact)}</p>
        <p>依赖它的意见会转入历史，相关人工判断需重新确认。已转存的摘录不会自动删除。</p></div>
        <footer>${button("pairs","取消")+button("withdraw","确认撤回","secondary",`data-ref="${n}"`)}</footer>`;return;
      }
      if(cmd==="withdraw"){
        const p=chosen();
        const r=await send("withdraw",{...revision(p),support_id:p.supports[+el.dataset.ref].id});
        filter="all";return load(r.report);
      }
      if(cmd==="add"){
        const data=await send("pair",{ends:[endpoint(0),endpoint(1)],kind:find("kind").value,note:find("pair-note").value});
        pairId=data.pair_id;filter="all";return load(data.report);
      }
      if(cmd==="promote")return transfer();
      if(cmd==="confirm"){
        const p=chosen(),topic=catalog.topics.find(t=>t.id===find("topic").value);
        const data=await send("promote",{...revision(p),revision:p.decisions.length,confirmed:true,title:find("name").value,
          topic_id:topic?.id,statement_rev:topic?.statement_rev,reason:find("reason").value,roles:[0,1].map(i=>find("role"+i).value)});
        load(data.report);
        if(state.activeView==="evidence")window.EvidenceUI.enter();
        return;
      }
      if(cmd==="evidence"){
        const saved=chosen().saved[+el.dataset.saved];remember();
        window.EvidenceUI.fromComparison(saved.topic,saved.items[0]);return;
      }
      if(["context","locate","listen"].includes(cmd))return returnToSource(+el.dataset.side,cmd);
      if(cmd==="agent"){prior=recheckTarget=fullList=null;return agent()}
      if(cmd==="target")return scoped()?focused():agent(true);
      if(cmd==="preview")return preview();
      if(cmd==="start"&&grant){
        await send("start",grant);return load(await send("get"));
      }
      if(cmd==="stop"){
        await send("stop");return load(await send("get"));
      }
      if(cmd==="log")return log();
      if(cmd==="export"){
        enter("export");
        main.innerHTML=`<div class="cx-form"><h3>导出离线回放</h3>
        <p>导出执行统计、仍有效的原话对、所在段落与判断记录。包含材料名称、片段、匿名化前的原发言标签和核对意见，未加密。请保存到获准的私密目录。</p>
        ${report.pairs.some(p=>!p.stale&&activeRefs(p).length)?`<label class="cx-check"><input id="cx-with-support" type="checkbox">包含有效补证选文及依赖它的意见</label>
        <small>未勾选时不导出这些补证和相关判断。若同段另作主引，其所在整段仍会导出。</small>`:""}
        <p>HTML 可直接离线打开，JSON 可用独立回放命令核验。标准备份暂不含这些记录。</p></div>
        <footer>${button("json","保存 JSON","secondary")+button("html","保存 HTML","primary")}</footer>`;return;
      }
      if(["html","json"].includes(cmd))return download(cmd);
    }
    d.onclick=e=>{
      const b=e.target.closest("button");if(!b)return;
      if(b.dataset.cross==="close")return d.close();
      if(busy)return;
      if(b.dataset.related){
        filter="all";find("filter").value=filter;
        pairId=b.dataset.related;list();find("detail").focus({preventScroll:true});
      }
      if(b.dataset.pair){pairId=b.dataset.pair;list();find("detail").focus({preventScroll:true})}
      if(b.dataset.cross)guard(()=>execute(b.dataset.cross,b),
        ({"fact-seek":"正在补查这一侧…","fact-agent":"正在筛选可复核的材料…","fact-locate":"正在核对出处…",attach:"正在核对已选材料…",target:"正在准备本机候选…",follow:"正在查找可补充的文字…",seek:"正在查找这一侧…",create:"正在本机核对选稿和出处…",new:"正在刷新项目…",start:"正在重新核对授权和版本…",preview:"正在生成发送预览…"})[b.dataset.cross]);
    };
    d.oninput=e=>{
      if(e.target===find("search")){
        const q=e.target.value.trim().toLowerCase();
        find("docs").querySelectorAll("[data-row]").forEach(x=>x.hidden=!chosenSources[x.dataset.row].rel_path.toLowerCase().includes(q));
      }
      if(screen==="agent")authorization++;
      if(screen==="agent"&&grant){
        grant=null;find("permission").innerHTML="";find("send").innerHTML=button("preview","预览发送范围","primary");
      }
    };
    d.onchange=e=>{
      if(e.target===find("history")){
        pairId="";filter="all";guard(async()=>load(await send("get",{run_id:e.target.value})),"正在核对文稿版本…");
      }
      if(e.target===find("filter")){filter=e.target.value;list()}
      if(e.target.hasAttribute("data-source"))updateCount();
      if(e.target===find("projected")){refreshMode();if(!e.target.checked){find("password").value="";lockVault()}}
      if(e.target===find("supplement")){
        if(targeted&&scoped())refreshMode();
        for(const input of d.querySelectorAll("[data-share-ref]")){
          const r=activeRefs(chosen()).find(z=>z.id===input.dataset.shareRef);
          input.disabled=e.target.value==="none"||r.anchor.stop-r.anchor.start>420;
          if(input.disabled)input.checked=false;
        }
      }
      if(e.target===find("client")){
        find("model").value=models[e.target.value];
        find("model-row").hidden=e.target.value==="api";
      }
    };
    d.onsubmit=e=>{
      e.preventDefault();
      if(e.target===find("decision"))guard(async()=>{
        const p=chosen();
        const data=await send("decision",{...revision(p),revision:p.decisions.length,depends:[...d.querySelectorAll("[data-dep]:checked")].map(n=>n.dataset.dep),choice:find("choice").value,note:find("note").value});
        load(data.report);
        find("detail").focus({preventScroll:true});
      });
    };
    await guard(()=>init(),"正在读取本项目的访谈稿…");
  }
  window.ConsistencyUI={open,label:project=>back?.project===project?"返回跨访谈核对":"跨访谈核对"};
})();
