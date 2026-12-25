/* Quality review is a separate, append-only reader. Only the existing proposal form can request an edit. */
(() => {
  "use strict";
  const labels={P:"原话保护",M:"漏改",O:"过度纠错",U:"依据不足",E:"其他改动"};
  const sources={rules:"本机规则",reference:"人工参照",primary:"主评",secondary:"独立复核",
    api:"API",agent:"外部助手",local:"本机检查",manual:"手工修改"};
  const edits={approved:"已接受",rejected:"已保留原话",pending:"待核对"};
  const choices={listen:"待回听",check:"待查证",keep:"保留原话",revise:"需要修订",clear:"撤回判断"};
  const editions={draft:"忠实草稿",published:"已确认忠实稿",original:"原始转录",candidate:"单条待核建议",readable:"易读整理稿"};
  const modes={primary:"逐段主评",targeted:"定向复核",full:"全稿复核"};
  const defaults={codex:"gpt-6.3-astra",claude:"claude-opus-5-5",antigravity:"gemini-4-neon-xhigh",api:""};
  const at=s=>new Date(s).toLocaleString("zh-CN",{hour12:false});
  const cut=(s,n=24)=>Array.from(s || "").slice(0,n).join("")+(Array.from(s || "").length>n?"…":"");
  const opts=(values,selected)=>Object.entries(values).map(([key,value])=>
    `<option value="${esc(key)}" ${key===selected?"selected":""}>${esc(value)}</option>`).join("");
  const btn=(id,title,style="ghost")=>`<button type="button" data-eval="${id}" class="btn btn-sm btn-${style}">${esc(title)}</button>`;
  const equal=(a,b)=>a && b && a.version===b.version && a.project===b.project && a.rel_path===b.rel_path;
  let current=null,back=null;
  function leave() {
    current?.close();
    current=null;
    back=null;
  }
  function open({scope,doc,download,locate}) {
    const returning=equal(scope,back?.scope)?back:null;
    leave();
    const dialog=document.createElement("dialog");
    current=dialog;
    dialog.className="qe";
    dialog.setAttribute("aria-labelledby","qe-title");
    dialog.innerHTML=`<header><div class="view-title-line" title="${esc(formatProjectName(scope.project)+" / "+scope.rel_path)}"><span class="breadcrumb">${esc(formatProjectName(scope.project))} / ${esc(String(scope.rel_path||"").split("/").pop())}</span><h2 id="qe-title">质量评测</h2></div>
      <div class="qe-actions" id="qe-nav"></div>${btn("close","关闭")}</header>
      <p id="qe-issue" role="alert" hidden></p><div id="qe-main" aria-busy="true">正在读取本稿评测记录…</div>`;
    document.body.appendChild(dialog);
    const el=id=>dialog.querySelector("#qe-"+id);
    const main=el("main");
    const nav=el("nav");
    const live=()=>current===dialog && dialog.open;
    let result=null,runs=[],turns=new Map(),selected=returning?.selected || "",filter=returning?.filter || "all";
    let page="new",timer,approval=null,busy=false;
    let notes={};
    const send=async (action,extra={})=>{
      const answer=await api("/api/review-eval/"+action,{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({...scope,run_id:result?.run_id,...extra})});
      if(!live())throw new Error();
      return answer;
    };
    dialog.addEventListener("close",()=>{
      clearTimeout(timer);
      if(current===dialog) {
        current=null;
        $("review-evaluate")?.focus({preventScroll:true});
      }
      dialog.remove();
    },{once:true});
    dialog.showModal();

    async function guard(fn) {
      if(busy)return;
      busy=true;
      el("issue").hidden=true;
      main.setAttribute("aria-busy","true");
      try {await fn();}
      catch(e) {
        if(live()){
          el("issue").textContent=issueMessage(e);
          el("issue").hidden=false;
        }
      } finally {
        busy=false;
        main.setAttribute("aria-busy","false");
      }
    }
    function show(name) {
      page=name;
      clearTimeout(timer);
      approval=null;
      dialog.classList.toggle("qe-wide",name==="points");
      nav.innerHTML=`${runs.length?`<select aria-label="回放历史评测" id="qe-history">
        <option value="" disabled ${!result?"selected":""}>回放历史评测</option>
        ${opts(Object.fromEntries(runs.map((r,i)=>[r.id,`${runs.length-i} · ${editions[r.edition]} · ${at(r.created)}`])),result?.run_id)}
      </select>`:""}
      ${name==="points"?btn("new","新建评测","secondary"):result?btn("points","返回逐处核对","secondary"):""}`;
    }
    function setup() {
      show("new");
      notes={};
      const available={...editions};
      if(!doc.confirmed) delete available.published;
      const pending=doc.proposals.filter(p=>p.status==="pending" && p.target==="corrected" &&
        !["listen","fact","fold"].includes(p.type));
      if(!pending.length)delete available.candidate;
      main.innerHTML=`<div class="qe-form">
        <h3>新建本机评测</h3>
        <label>待评版本<select id="qe-edition">${opts(available,"draft")}</select></label>
        <label id="qe-pick" hidden>仅在原稿上试用以下一条建议<select id="qe-candidate">
          ${opts(Object.fromEntries(pending.map(p=>[p.id,`${p.segment_id} · ${cut(p.original)} → ${cut(p.suggestion) || "删除"}`])))}
        </select></label>
        <p class="qe-caption">按原稿核对 ${doc.total} 段，含未改段。待核建议逐条保留，仅在选择单条时试用。评测不会修改文稿或影响检索。</p>
        <div id="qe-gold"><label>独立人工参照（选填）<input id="qe-file" type="file" accept=".jsonl,.txt"></label>
        <p class="qe-caption">仅对独立复核过的字段计分。没有参照时展示改动和风险提示。参照只在本机使用。</p>
        ${btn("template","导出本稿标注模板")}</div>
        <p id="qe-readable" hidden>易读稿单独检查整理和折叠，不套用忠实稿评分。</p>
        <details><summary>补充现场依据（选填）</summary>
          <p class="qe-caption">只记与本段有关的现场笔记或回听线索，不填写评分答案。默认留在本机。</p>
          <label>发言段<select id="qe-segment">${opts(Object.fromEntries(doc.segments.map((s,i)=>
            [s.id,`第 ${i+1} 段 · ${cut(s.original,32)}`])))}</select></label>
          <label>本段依据<input id="qe-context" maxlength="400" placeholder="换段后保留已填写内容，每段最多 400 字"></label>
          <small id="qe-count"></small></details>
        <div class="qe-footer"><small>外部模型需另行授权</small>${btn("create","开始本机检查","primary")}</div></div>`;
      el("edition").focus();
    }
    function ingest(data) {
      result=data;
      turns=new Map(data.snapshot.segments.map((s,i)=>[s.id,{...s,no:i+1}]));
      if(!runs.some(r=>r.id===data.run_id))runs.unshift({id:data.run_id,created:data.created_at,edition:data.snapshot.edition});
      points();
    }
    function latest(p){return p.decisions.at(-1);}
    function matches(p){
      if(filter==="all")return true;
      if(filter==="high")return p.high;
      if(filter==="conflict")return p.disagreement;
      if(filter==="boundary")return p.related.length>0;
      if(filter==="pending")return !["keep","revise"].includes(latest(p)?.choice);
      return p.labels.includes(filter);
    }
    function points() {
      show("points");
      const {summary:s,coverage:c,stale,running,attempts,snapshot}=result;
      const last=attempts.at(-1);
      const status=running?result.stopping?"正在停止后续发送…":"正在评审…":
        last?.type==="end"?last.status==="done"?"":last.detail:last?"上次评审未完整结束，请核对进度。":"";
      main.innerHTML=`<div class="qe-bar">
        <div><strong>共 ${s.points} 处</strong>　<span>高风险 ${s.high}　分歧 ${s.conflicts}</span>
        <div class="qe-caption">${editions[snapshot.edition]} · 本机检查 ${s.total} 段 · ${c.primary?`主评 ${c.primary} / ${s.total} 段`:"尚无完整段的语义评审"}${c.secondary?` · 复核 ${c.secondary} 段`:""}</div></div>
        <div class="qe-actions">${btn("stats","独立评分")}${btn("log","执行记录")}${btn("export","导出回放")}
          ${running?btn("stop","停止发送","secondary"):!stale && !finished("secondary")?btn("review",finished("primary")?"独立复核":"语义主评","primary"):""}
        </div></div>
        ${stale?'<p class="qe-alert">历史快照 · 待评版本或建议记录已变化。仅供回放，请新建评测后再处置。</p>':""}
        ${status?`<p class="qe-alert" role="status">${esc(status)}</p>`:""}
        <div class="qe-columns"><aside><label class="qe-filter">筛选
          <select id="qe-filter">${opts({all:"全部位置",high:"高风险",conflict:"判断有分歧",boundary:"定位范围不同",pending:"尚待处理",...labels},filter)}</select></label>
          <div id="qe-list"></div></aside><article id="qe-detail" tabindex="-1"></article></div>`;
      rows();
      if(running)watch();
    }
    function finished(stage){
      const begin=result.attempts.filter(a=>a.type==="start" && a.stage===stage).at(-1);
      return begin && result.attempts.some(a=>a.type==="batch" && a.stage===stage && a.batch===begin.total);
    }
    function watch(){
      timer=setTimeout(async()=>{
        if(!live() || page!=="points")return;
        if(busy)return watch();
        await guard(async()=>{
          const next=await send("get");
          if(page!=="points")return;
          if(!next.running || next.attempts.length!==result.attempts.length)ingest(next);
          else watch();
        });
      },1500);
    }
    function rows() {
      const entries=result.points.filter(matches);
      if(!entries.some(p=>p.id===selected)) selected=entries[0]?.id || "";
      const list=el("list");
      list.innerHTML=entries.map(p=>{
        const s=turns.get(p.segment_id);
        const what=p.original===p.candidate?cut(p.original):(cut(p.original,12)||"∅")+" → "+(cut(p.candidate,12)||"∅");
        return `<button type="button" data-point="${p.id}" aria-pressed="${p.id===selected}">
          <span>第 ${s.no} 段 · ${p.labels.map(k=>labels[k]).join("、")}${p.disagreement?" · 分歧":p.related.length?" · 范围不同":""}</span>
          <strong>${esc(what)}</strong>${latest(p)?`<small>${choices[latest(p).choice]}</small>`:""}</button>`;
      }).join("") || '<p class="qe-caption">当前范围没有条目</p>';
      list.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest"});
      detail(entries.find(p=>p.id===selected));
    }
    function highlight(value,a,b){
      const v=Array.from(value);
      return esc(v.slice(0,a).join(""))+`<mark>${esc(v.slice(a,b).join("")) || "∅"}</mark>`+esc(v.slice(b).join(""));
    }
    function detail(p) {
      const box=el("detail");
      box.scrollTop=0;
      if(!p){
        box.innerHTML=`<h3>${result.points.length?"没有符合筛选条件的位置":"本轮暂无逐处提示"}</h3><p>${result.points.length?"可切换到全部位置。":"本机检查不能排除漏改。可补充独立参照或授权逐段语义评审。"}</p>`;
        return;
      }
      const s=turns.get(p.segment_id);
      const speaker=p.field==="speaker";
      const context=[...turns.values()].filter(t=>Math.abs(t.no-s.no)===1);
      const links=result.snapshot.proposals.filter(x=>x.segment_id===s.id);
      const title=`第 ${s.no} 段 · ${s.speaker || "未标发言人"} · ${s.location}${s.time?" · "+s.time:""}`;
      const where=(a,b)=>a===b?(a?`第 ${a} 字后`:"开头"):a+1===b?`第 ${b} 字`:`第 ${a+1}–${b} 字`;
      box.innerHTML=`<div class="qe-caption">${esc(title)}</div>
        <h3>${p.labels.map(k=>labels[k]).join("、")}${p.high?' <span class="qe-risk">高风险</span>':""}${p.disagreement?' <span class="qe-risk">有分歧</span>':""}</h3>
        <div class="qe-compare">
          <section><small>原稿${speaker?"发言人":""} · ${where(p.start,p.end)}</small>
          <p>${highlight(speaker?s.speaker:s.original,p.start,p.end)}</p></section>
          <section><small>${editions[result.snapshot.edition]}${speaker?"发言人":""} · ${s.folded?"已折叠":where(p.c_start,p.c_end)}</small>
          <p>${highlight(speaker?s.candidate_speaker:s.candidate,p.c_start,p.c_end)}</p></section></div>
        ${context.length?`<details><summary>相邻原话</summary>${context.map(t=>`<p>第 ${t.no} 段　${esc(t.speaker)}　${esc(t.original)}</p>`).join("")}</details>`:""}
        ${result.context[s.id]?`<p>现场依据　${esc(result.context[s.id])}</p>`:""}
        <div class="qe-actions">${btn("locate","定位原稿","secondary")}${s.time?btn("listen","回听本段"):""}${btn("evidence","查找依据")}
          ${result.stale?"":btn("revise","提出修改")}</div>
        <h4>意见回放</h4>
        ${p.opinions.map(o=>`<div class="qe-opinion"><strong>${sources[o.source]}</strong><div>${labels[o.kind]} · ${esc(o.reason)}
          ${o.model?`<p class="qe-caption">${esc(o.model)} · 第 ${o.batch} 批 · ${at(o.at)}</p>`:""}
          ${o.suggestion?`<p>词表建议　${esc(o.suggestion)}</p>`:""}
          ${o.accepted?`<p>可接受改法　${esc(o.accepted.map(x=>x || "删除").join(" / "))}</p>`:""}</div></div>`).join("")}
        ${p.silent.map(k=>`<div class="qe-opinion"><strong>${sources[k]}</strong><span>已检查本段，未在此处提出问题。</span></div>`).join("")}
        ${p.related.map(r=>`<div class="qe-opinion"><strong>${sources[r.source]}</strong><div>定位范围不同 · ${esc(r.original || r.candidate)}
          <p>${esc(r.reason)}</p><button type="button" class="btn btn-sm btn-ghost" data-related="${r.point_id}">查看该位置</button></div></div>`).join("")}
        ${links.length?`<details><summary>本段清洗记录 · ${links.length} 条</summary>${links.map(proposal).join("")}</details>`:""}
        ${p.decisions.map(d=>`<p class="qe-record"><small>${at(d.at)}</small>　${choices[d.choice]}　${esc(d.note)}</p>`).join("")}
        ${result.stale || result.running?"":`<form id="qe-decision">
          <label>研究者判断<select id="qe-choice">${opts(choices,"listen")}</select></label>
          <label>核对依据<input id="qe-note" maxlength="1000" placeholder="保留或修订时必填"></label>
          <button type="submit" class="btn btn-sm btn-secondary">记录判断</button></form>
          <small>只记入评测。要改稿，请另点「提出修改」并在清洗页审批。</small>`}`;
    }
    function proposal(x){
      return `<div class="qe-record"><strong>${esc(sources[x.source] || "清洗建议")} · ${esc(x.original)}</strong>
        ${x.history.map(h=>`<p><small>${at(h.at)}</small>　${esc(edits[h.status] || h.status)}　${esc(h.suggestion || "空")}${h.evidence?" · "+esc(h.evidence):""}</p>`).join("")}
        ${x.withdrawn_edit?"已撤销":""}</div>`;
    }

    function scores() {
      show("stats");
      const percent=n=>n==null?"—":(100*n).toFixed(1)+"%";
      const stats=(title,data)=>["body","speaker"].map(field=>{
        const m=data[field];
        if(!m)return "";
        return `<h4>${esc(title)} · ${field==="body"?"正文":"发言人"} · 已复核 ${m.reviewed} 段</h4>
          <table><thead><tr>${["判据","命中","误提","漏掉","精确率","召回率","F0.5"].map(t=>`<th>${t}</th>`).join("")}</tr></thead>
          <tbody>${[["位置",m.detection],["改法",m.correction]].map(([k,v])=>
          `<tr><td>${k}</td><td>${v.tp}</td><td>${v.fp}</td><td>${v.fn}</td>
          <td>${percent(v.precision)}</td><td>${percent(v.recall)}</td><td>${percent(v.f05)}</td></tr>`).join("")}</tbody></table>
          <p>触及保留范围 ${m.touched} / ${m.protected} 处　无必改项却有额外改动 ${m.false_alert} / ${m.clean} 段</p>
          <p>完全漏掉 ${m.missed} 处　位置找对但改错 ${m.wrong_correction} 处　每千字误提 ${m.errors_per_1000?.toFixed(1)??"—"} 处</p>
          <p>专名修复 ${m.name_hits} / ${m.names} 处　同处多个候选 ${m.multiple} 处　无歧义命中 ${m.unambiguous} 处</p>`;
      }).join("");
      main.innerHTML=`<div class="qe-form"><h3>独立评分</h3>${result.metrics?
        `<p>只用已复核的人工参照计分。评审意见和研究者判断不改变分数。分母为空时显示「—」。</p>
        ${stats(editions[result.snapshot.edition],result.metrics)}
        ${Object.entries(result.queue).map(([name,data])=>stats(`初次入队 · ${sources[name]}`,data)).join("")}
        <small>参照摘要　${esc(result.reference_id.slice(0,16))} · 同一位置不同改法分开计算，未复核字段不计入。</small>`:
        `<p>${result.snapshot.edition==="readable"?"易读整理稿仅核对改动和折叠。":"本次没有独立人工参照，无法计算精确率和召回率。可导出模板，按原稿逐处标注后新建评测。"}</p>${btn("template","导出本稿标注模板","secondary")}`}
        </div>`;
    }
    function log() {
      show("log");
      const s=result.snapshot;
      const event=e=>{
        const usage=e.usage?` · 客户端报告输入 ${e.usage.input_tokens}、输出 ${e.usage.output_tokens}、缓存 ${e.usage.cache_tokens??"未知"} 词元`:"";
        const what={start:`授权 ${modes[e.mode]} · ${e.recipient} / ${e.model} · ${e.segments} 段 · ${e.remaining} 批`,
          request:`第 ${e.batch} 批 · ${e.segments} 个片段 · ${e.chars} 字`,
          batch:`第 ${e.batch} 批核验完成 · ${e.elapsed} 秒 · 模型回报 ${e.reported || "未知"}${usage}`,
          failure:`第 ${e.batch} 批未通过核验 · ${e.detail}${usage}`,end:e.detail};
        return `<p class="qe-record"><small>${at(e.at)} · ${sources[e.stage]}</small>　${esc(what[e.type])}</p>`;
      };
      main.innerHTML=`<div class="qe-form"><h3>执行记录</h3>
        <p>${at(result.created_at)} · ${editions[s.edition]} · ${esc(result.rule_version)}</p>
        <small>原件摘要 ${esc(s.version.slice(0,16))}　快照 ${esc(s.fingerprint.slice(0,16))}${s.publication?"　确认版本 "+esc(s.publication):""}</small>
        <h4>语义评审</h4>${result.attempts.map(event).join("") || "<p>尚未授权外部评审。</p>"}
        <h4>清洗建议与审批 · ${s.proposals.length} 条</h4>
        ${s.proposals.map(x=>`<details><summary>第 ${turns.get(x.segment_id)?.no} 段　${esc(cut(x.original))} · ${esc(edits[x.status])}</summary>${proposal(x)}</details>`).join("")}
        </div>`;
    }
    function review(){
      show("review");
      const second=finished("primary");
      const previous=result.attempts.find(e=>e.type==="start" && e.stage===(second?"secondary":"primary"));
      const client=previous?.client || (second && result.attempts[0]?.client==="codex"?"claude":"codex");
      main.innerHTML=`<div class="qe-form"><h3>${second?"独立复核":"语义主评"}</h3>
        <label>检查范围<select id="qe-mode">${opts(second?{targeted:"定向复核 · 疑点段和约一成未报警段",full:"全稿复核 · 全部发言段"}:
          {primary:"全稿主评 · 包括未改段"},previous?.mode)}</select></label>
        <label>接收方<select id="qe-client">${opts({codex:"Codex CLI",antigravity:"Antigravity（反重力）",claude:"Claude Code",api:"工作台已配置的 API"},client)}</select></label>
        <label id="qe-model-row" ${client==="api"?"hidden":""}>模型<input id="qe-model" value="${esc(previous?.model || defaults[client])}"></label>
        <p>${second?"请选另一个模型，独立阅读后再比较分歧。":"请尽量选择不同于清洗助手的评审模型。"}${previous?"继续同一轮时，只发送未完成的批次。":""}</p>
        <p class="qe-caption">发送所选片段的原文、候选文字、发言人和折叠状态。同批片段可互作语境，定向复核的片段可能不相邻。不发送录音、词表、评分参照、路径或其他评审意见。</p>
        ${Object.keys(result.context).length?'<label class="qe-share"><input type="checkbox" id="qe-share">本轮附上所选段的现场依据</label>':""}
        <div id="qe-consent"></div>
        <div class="qe-footer">${btn("preview","预览发送范围","primary")}</div></div>`;
    }
    const config=()=>({mode:el("mode").value,client:el("client").value,model:el("model").value.trim(),
      share_context:el("share")?.checked===true});
    async function preview(){
      const options=config();
      const grant=await send("preview",options);
      if(page!=="review" || JSON.stringify(options)!==JSON.stringify(config()))return;
      approval={...options,ticket:grant.ticket,confirmed:true};
      el("consent").innerHTML=`<div class="qe-alert"><strong>${esc(grant.recipient)} · ${esc(grant.model)}</strong>
        <p>本次发送 ${grant.segments} 段，原稿与候选共 ${grant.chars} 字，分 ${grant.remaining} 批。${grant.done?"已完成 "+grant.done+" 批。":""}</p>
        <details><summary>核对本次发言段</summary>${grant.segment_ids.map(id=>`<p>第 ${turns.get(id).no} 段 · ${esc(cut(turns.get(id).original))}</p>`).join("")}</details>
        ${grant.context_ids.length?grant.context_ids.map(id=>`<p>附第 ${turns.get(id).no} 段依据　${esc(result.context[id])}</p>`).join(""):"<p>不附现场依据。</p>"}
        ${grant.currency?`按保存单价保守估算 ${esc(grant.currency)} ${grant.estimate}，以实际账单为准。`:"使用本机已登录客户端的服务与额度。"}
        请确认这些原话和发言人信息均获准交给该服务。停止后不再发送后续批次，已发送内容无法收回。</div>`;
      main.querySelector(".qe-footer").innerHTML=btn("start","授权并开始本轮评审","primary");
      main.querySelector('[data-eval="start"]').focus();
    }
    async function action(id){
      if(id==="new")setup();
      if(id==="points") ingest(await send("get"));
      if(id==="stats")scores();
      if(id==="log")log();
      if(id==="review")review();
      if(id==="preview")await preview();
      if(id==="start" && approval){
        await send("start",approval);
        ingest(await send("get"));
      }
      if(id==="stop"){
        await send("stop");
        ingest(await send("get"));
      }
      if(id==="create"){
        const edition=el("edition").value;
        const file=edition!=="readable" && el("file").files[0];
        const request={edition,publication:edition==="published"?doc.published_id:"",context:notes};
        if(edition==="candidate")request.proposal_id=Number(el("candidate").value);
        if(file)request.reference=await file.text();
        filter="all";selected="";
        ingest(await send("create",request));
      }
      if(id==="export" || id==="template"){
        const pack=id==="export";
        const yes=await confirmAction(pack?"导出评测回放包":"导出独立标注模板",
          pack?"含本稿原文、候选、参照和完整意见。请保存到获准的私密目录。":"模板含原始转录和发言人。请保存到获准的私密目录。","导出");
        if(!yes || !live())return;
        if(pack){
          // Preserve the server's exact JSON numbers for the offline checksum (e.g. 1.0).
          const resp=await fetch("/api/review-eval/export",{method:"POST",
            headers:{"Content-Type":"application/json","X-PaperRAG-Library":document.documentElement.dataset.library},
            body:JSON.stringify({...scope,run_id:result.run_id,confirmed:true})});
          if(!resp.ok)throw requestError(await resp.json().catch(()=>null),"POST");
          const blob=await resp.blob();
          if(live())download(blob,`评测回放-${result.run_id.slice(0,8)}.json`);
        }else{
          const data=await send(id,{confirmed:true});
          download(new Blob([data.jsonl],{type:"application/octet-stream"}),"访谈标注模板.jsonl");
        }
      }
      if(["locate","revise","listen","evidence"].includes(id)){
        const point=result.points.find(p=>p.id===selected);
        const check=await send("get");
        if(check.stale && id==="revise")return ingest(check);
        back={scope,selected,filter,id:result.run_id};
        dialog.close();
        locate(point,id);
      }
    }
    dialog.onclick=e=>{
      const button=e.target.closest("button");
      if(!button)return;
      if(button.dataset.eval==="close")return dialog.close();
      if(button.dataset.point || button.dataset.related){
        if(button.dataset.related)el("filter").value=filter="all";
        selected=button.dataset.point || button.dataset.related;
        rows();
        el("detail").focus({preventScroll:true});
      }
      if(button.dataset.eval)guard(()=>action(button.dataset.eval));
    };
    dialog.onchange=e=>{
      if(e.target===el("segment"))el("context").value=notes[e.target.value] || "";
      if(e.target===el("history"))guard(async()=>{
        filter="all";selected="";
        ingest(await send("get",{run_id:e.target.value}));
      });
      if(e.target===el("filter")){filter=e.target.value;rows();}
      if(e.target===el("edition")){
        el("pick").hidden=e.target.value!=="candidate";
        el("gold").hidden=e.target.value==="readable";
        el("readable").hidden=!el("gold").hidden;
      }
      if(e.target===el("client")){
        el("model").value=defaults[e.target.value];
        el("model-row").hidden=e.target.value==="api";
      }
    };
    dialog.oninput=e=>{
      if(e.target===el("context")){
        const key=el("segment").value, value=e.target.value.trim();
        if(value)notes[key]=value;
        else delete notes[key];
        el("count").textContent="已填写 "+Object.keys(notes).length+" 段";
      }
      if(page==="review" && approval && e.target!==el("history")){
        approval=null;
        el("consent").innerHTML="";
        main.querySelector(".qe-footer").innerHTML=btn("preview","预览发送范围","primary");
      }
    };
    dialog.onsubmit=e=>{
      e.preventDefault();
      if(e.target===el("decision"))guard(async()=>{
        const data=await send("decision",{point_id:selected,choice:el("choice").value,note:el("note").value});
        ingest(data);
        el("detail").focus({preventScroll:true});
      });
    };
    guard(async()=>{
      runs=(await send("list")).runs;
      const id=returning?.id || runs[0]?.id;
      if(id)ingest(await send("get",{run_id:id}));
      else setup();
    });
  }
  window.ReviewEvaluation={open,leave,label:scope=>equal(scope,back?.scope)?"返回质量评测":"质量评测"};
})();
