/* Researcher reviews each multi-source suggestion against the frozen evidence.
   The assistant never receives a note ID or an approval endpoint. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,post,stamp,locationLabel}=window.Qualitative.ui;
  const {newDialog,option}=window.ResearchComparison.ui;
  const names={concept:"概念归纳",compare:"跨案例解释",counter:"反例发现",verify:"命题核验"};
  const decisions={pending:"待核对",defer:"已暂缓",reject:"已退回",accept:"已存为备忘",revoke:"已撤回",checked:"已核对"};
  const last=x=>x.history[x.history.length-1];
  const state=x=>last(x)?.action||"pending";
  const isPending=x=>["pending","defer"].includes(state(x));
  const scopeText=t=>t.grants[t.grants.length-1].batches.length<t.coverage.batches?"本轮助手只收到部分批次，综合建议不代表整项任务。":"";
  const claim=(t,x)=>["counter","verify"].includes(x.kind)?t.claim:"";
  function inspect(env,t,x){
    const accepted=state(x)==="accept";
    const extras=new Set();
    const canSave=!accepted&&!x.insufficient;
    const title=x.title;
    const omitted=t.manifest.filter(u=>!x.refs.some(link=>link.unit===u.unit));
    const text=[claim(t,x)&&"待检验命题　"+t.claim,x.statement,"解释边界　"+x.limit].filter(Boolean).join("\n\n");
    const d=newDialog("核对"+names[x.kind],`
      <div class="ev-note">第 ${x.turn} 次授权 · ${esc(t.grants[x.turn-1].recipient)} · ${decisions[state(x)]}</div>
      <h3>${esc(title)}</h3>
      ${claim(t,x)?`<p><b>待检验命题</b>　${esc(t.claim)}</p>`:""}
      <p>${esc(x.statement)}</p>
      <p class="qai-limit"><b>解释边界</b>　${esc(x.limit)}</p>
      ${x.insufficient?'<p class="ev-note">材料不足。只记录核对状态，不能作为已经证实的解释。</p>':
        `<section class="qai-support" role="status">正在核对 ${x.refs.length} 条原句…</section>`}
      ${omitted.length?`<div class="qa-row">${btn("other-evidence","对照未引用的材料","secondary")}<small class="ev-note">请检查每个具体判断是否都有原文支持。</small></div>`:""}
      <div class="ev-note qv-added" role="status">${accepted&&last(x).details.supplements?.length?"另有 "+last(x).details.supplements.length+" 条研究者补证，见已采纳备忘。":""}</div>
      ${accepted?btn("arg-from-note",t.focus?.argument?"带回原判断复核":"从已采纳备忘提出命题","secondary"):""}
      ${x.history.length?`<details><summary>历次人工决定 · ${x.history.length}</summary>${x.history.map(h=>
        `<p>${esc(stamp(h.stamp))} · ${decisions[h.action]} ${esc(h.details.title||"")}</p>`).join("")}</details>`:""}
      ${canSave?`<details class="qai-note"><summary>编辑后保存（保留助手原建议）</summary>
        <label>备忘标题<input name="draft-title" maxlength="150" value="${esc(title)}"></label>
        <label>分析备忘<textarea name="draft-body" rows="6" maxlength="40000">${esc(text)}</textarea></label></details>
        <small class="ev-note">采纳时会关联上方核实的原句与案例，不修改原件或码本。研究判断由你负责。</small>`:""}`,
      accepted?btn("undo-insight","撤回并归档备忘","secondary"):
        btn("later-insight","暂缓")+btn("reject-insight","退回")+btn("accept-insight",canSave?"采纳为研究备忘":"标为已核对","primary"),true);
    const dest=d.querySelector(".qai-support");
    if(canSave)one(d,"accept-insight").disabled=true;
    async function load(){
      try{
        const data=await post(env.scope,"ai/insight-view",{task:t.id,ordinal:x.ordinal});
        if(!d.open)return;
        dest.innerHTML=`<h3>原句依据 · ${data.sources.length}</h3>`+data.sources.map((s,i)=>{
          const l=x.refs[i],chars=Array.from(s.text);
          const prefix=chars.slice(Math.max(0,l.start-100),l.start).join(""),suffix=chars.slice(l.stop,l.stop+100).join("");
          return `<article><div class="ev-note"><b>${esc(l.role)}</b>　${esc([s.case_name,l.case,s.title,s.edition,locationLabel(s.location)].filter(Boolean).join(" · "))}</div>
            <blockquote>${esc(prefix)}<mark>${esc(l.quote)}</mark>${esc(suffix)}</blockquote>
            ${l.start>100||chars.length-l.stop>100?`<details><summary>查看整片文字</summary><p>${esc(s.text)}</p></details>`:""}
          </article>`;
        }).join("");
        if(canSave)one(d,"accept-insight").disabled=false;
      }catch(e){
        if(!d.open)return;
        dest.innerHTML=`<p class="ev-warn">无法核实当时的依据。${esc(issueMessage(e))}</p>${btn("verify-insight","重新核对")}`;
        one(dest,"verify-insight").onclick=load;
      }
    }
    action(d,"arg-from-note",async()=>{
      const note=env.cat.byNote.get(last(x).details.note);
      if(!note||note.archived)throw new StudioProblem("备忘已归档或变更，请在研究备忘中核对。");
      if(t.focus?.argument){
        const r=await post(env.scope,"argument/detail",{id:t.focus.argument,serial:env.cat.serial});
        if(!d.open)return;
        if(r.archived||r.rev!==t.focus.rev||r.upstream||Object.keys(r.issues).length)
          throw new StudioProblem("原判断或依据已有变化。已保留备忘，请在研究论证中核对当前版本。");
        const point=r.points[t.focus.point],prior=new Set(point.refs.map(ref=>ref.id));
        point.decision="待核对";
        for(const id of note.items)if(!prior.has(id))point.refs.push({id,role:"待核",reason:"来自已采纳的核验备忘"});
        d.close();
        window.ArgumentUI.edit(env,r,{review:note.body});
        return;
      }
      d.close();
      window.ArgumentUI.edit(env,null,{title:note.title,text:note.body,items:note.items,origin:{kind:"note",id:note.id,rev:note.rev}});
    });
    if(dest)load();
    if(omitted.length)one(d,"other-evidence").onclick=()=>reviewGaps(env,t,omitted,x,canSave?{
      extras,update:()=>{d.querySelector(".qv-added").textContent=extras.size?
        "研究者补证　"+[...extras].map(k=>"第 "+k.slice(1)+" 片").join("、")+"。采纳时一起保存，原建议保留。":"";}
    }:null);
    for(const [key,decision] of [["accept-insight",canSave?"accept":"checked"],["later-insight","defer"],["reject-insight","reject"],["undo-insight","revoke"]]){
      action(d,key,async()=>{
        const args={task:t.id,ordinal:x.ordinal,decision_rev:x.history.length,decision,confirmed:true};
        if(decision==="accept"){
          args.supplements=[...extras];
          args.title=ctrl(d,"draft-title").value.trim();args.body=ctrl(d,"draft-body").value.trim();
          if(!args.title||!args.body)throw new StudioProblem("请补齐备忘标题和内容。");
          if(!await confirmAction("将这项判断保存为私人备忘？","同时保存或复用 "+x.refs.length+" 处原句"+(extras.size?"和 "+extras.size+" 条人工补证":"")+"。未选择的其他建议保持待核。","确认保存"))return;
        }
        if(decision==="revoke"&&!await confirmAction("撤回这次采纳？","已保存的研究备忘会归档，原句与历次判断保留。","撤回"))return;
        if(!d.open)return;
        await post(env.scope,"ai/insight-decide",args);
        d.close();env.refresh();
      });
    }
  }
  function reviewGaps(env,t,parts,item=null,selection=null){
    const d=newDialog("复查未引用片段",`<p>${esc(item?.title||t.claim)}</p>
      <small class="ev-note">${item?"以下材料没有列入这项建议的依据。可修订判断，或在研究备忘中另行关联。":"这些片段没有作为反例依据被引用，仍需核对否定、转述和自我修正。"}不额外调用助手。</small>
      <section class="qai-local" role="status"></section>`,
      btn("prev-gap","上一片")+'<span class="ev-note qai-position"></span>'+btn("next-gap","下一片","secondary"),true);
    const root=d.querySelector(".qai-local");
    let pos=0,seq=0;
    async function show(){
      const task=++seq;
      one(d,"prev-gap").disabled=pos===0;
      one(d,"next-gap").disabled=pos===parts.length-1;
      d.querySelector(".qai-position").textContent=(pos+1)+" / "+parts.length;
      root.textContent="正在核对原句…";
      const unit=parts[pos].unit;
      try{
        const data=await post(env.scope,"ai/source",{task:t.id,unit});
        if(!d.open||task!==seq)return;
        const related=t.candidates.filter(c=>c.unit===unit&&c.proposal);
        root.innerHTML=`<small>${esc(data.title)} · ${esc(data.edition)} · ${esc(locationLabel(data.location))}</small>
          <blockquote>${esc(data.text)}</blockquote>
          ${selection?btn("add-proof",selection.extras.has(unit)?"取消这条补证":"将本片作为补证","secondary"):""}
          ${related.length?"本片另有编码建议　"+related.map(c=>esc(c.proposal.new?.name||t.codes[c.proposal.code]?.name)).join("、"):""}`;
        action(root,"add-proof",()=>{
          if(selection.extras.has(unit))selection.extras.delete(unit);
          else{
            if(selection.extras.size>=2)throw new StudioProblem("已选择两条补证，请先取消一条。");
            selection.extras.add(unit);
          }
          selection.update();show();
        });
      }catch(e){
        if(d.open&&task===seq){
          root.innerHTML=esc(issueMessage(e))+btn("gap-retry","重试");
          one(root,"gap-retry").onclick=show;
        }
      }
    }
    one(d,"prev-gap").onclick=()=>{pos--;show();};
    one(d,"next-gap").onclick=()=>{pos++;show();};
    show();
  }
  function render(env,t,root){
    const rows=t.insights||[];
    const active=t.goals.map(k=>names[k]).join("、");
    if(!rows.length){
      root.innerHTML=`<p class="ev-note">${esc(active)} · ${t.finished?"未收到综合回交，仅保留逐片结果。":
        t.coverage.remaining.length?"逐片结果交齐后核对综合建议。":"尚未收到综合判断。请让助手在结束时提交，或另开任务。"}</p>`;
      return;
    }
    const waiting=rows.filter(isPending).length;
    root.innerHTML=`<div class="ev-between"><h3>综合建议 · 待核 ${waiting} 项</h3>
      <select class="qa-search" name="kind" aria-label="筛选综合建议"><option value="">全部类型</option>${t.goals.map(k=>option(k,names[k])).join("")}</select></div>
      ${scopeText(t)?`<p class="ev-warn">${scopeText(t)}</p>`:""}
      <div class="qai-exceptions qa-row"></div>
      <div class="qai-results"></div>`;
    const filter=ctrl(root,"kind"),list=root.querySelector(".qai-results");
    const selected=env.goalFilter||{};
    if(selected.task===t.id)filter.value=selected.value;
    function draw(){
      env.goalFilter={task:t.id,value:filter.value};
      const shown=rows.filter(x=>!filter.value||x.kind===filter.value);
      const area=root.querySelector(".qai-exceptions");
      area.replaceChildren();
      if(t.goals.includes("counter")&&(!filter.value||filter.value==="counter")){
        const used=new Set(rows.filter(x=>x.kind==="counter").flatMap(x=>x.refs.filter(l=>l.role==="反例").map(l=>l.unit)));
        const parts=t.manifest.filter(u=>!used.has(u.unit));
        if(parts.length){
          area.innerHTML=btn("gaps","复查未引用片段（"+parts.length+"）","secondary")+'<small class="ev-note">未列为反例的片段</small>';
          one(area,"gaps").onclick=()=>reviewGaps(env,t,parts);
        }
      }
      list.innerHTML=shown.map(x=>`<div class="qai-result"><button class="qa-entry" data-insight="${x.ordinal}">
        <span class="ev-note">${names[x.kind]} · ${x.insufficient?"材料不足":x.refs.length+" 条依据"} · ${decisions[state(x)]}</span>
        <b>${esc(x.title)}</b><span class="qai-abstract">${esc(x.statement)}</span></button>
        ${state(x)==="accept"?`<button class="ev-go" data-note="${esc(last(x).details.note)}">查看研究备忘</button>`:""}</div>`).join("");
      list.querySelectorAll("[data-insight]").forEach(b=>b.onclick=()=>inspect(env,t,rows.find(x=>x.ordinal===Number(b.dataset.insight))));
      list.querySelectorAll("[data-note]").forEach(b=>b.onclick=()=>env.go("note",b.dataset.note));
    }
    filter.onchange=draw;draw();
  }
  window.AnalysisInsights={render};
})();
