"use strict";
/* Human review only. All groups, exclusions, positions and decisions are rechecked in Studio. */
window.createReviewDecisions = function ({
  post, scope, sameDraft, documentState, displayPath, mutate, guarded, jump, notice, refresh,
  byId, layerNames, closeBtn, kinds, canPlay, play, pause
}) {
  const labels = {
    format:"低风险格式", exact:"词表精确匹配", individual:"逐项核对", listen:"待回听",
    conflict:"有冲突", deferred:"格式暂缓", unverified:"已阅，未核实", retained_listen:"已留回听提示"
  };
  const origins={local:"本机规则",manual:"人工",agent:"智能助手",api:"模型接口",rebase:"旧稿重新定位"};
  const stamp=()=>({ ...scope(), decision_stamp:documentState()?.decision_stamp });
  const valid=base=>sameDraft(base) && documentState()?.decision_stamp===base.decision_stamp;
  const label=(k,n)=>labels[k]+(n==null?"":" · "+n);
  const matches=(p,key)=>key==="all" || p.status===key || p.lane===key;
  function filters(c) {
    const out={pending:"待核对 · "+c.pending};
    for(const k of ["conflict","listen","individual","format","exact","deferred","unverified","retained_listen"])
      if(c[k])out[k]=label(k,c[k]);
    return {...out,approved:"已接受",rejected:"未采用",all:"所有记录"};
  }
  function unresolved(c) {
    if(!c?.unresolved)return "";
    const groups=["conflict","listen","individual","format","exact","deferred","unverified","retained_listen"]
      .filter(k=>c[k]).map(k=>(k==="unverified"?"已阅未核":labels[k])+" "+c[k]);
    return `未决 ${c.unresolved} 条（${groups.join("、")}）`;
  }

  function show(title,content,setup,{wide=false,base=stamp()}={}) {
    const focus=document.activeElement;
    let played=false;
    openModal(title,`<form class="modal-form rv-form rv-decisions">${content}</form>`,root=>{
      const form=root.querySelector("form");
      form.reviewScope=base;
      form.onsubmit=e=>e.preventDefault();
      setup(form,(s)=>{
        if(!valid(base))return;
        played=true;
        play(s);
      });
      const first=form.querySelector("[data-focus]") || form.querySelector("button:not([type=submit])");
      first?.focus({preventScroll:true});
    },{wide,onClose:()=>{
      if(played)pause();
      if(focus?.isConnected)focus.focus({preventScroll:true});
    }});
  }

  function summary() {
    const doc=documentState(),c=doc.decision_counts,base=stamp();
    const sections=[];
    const rules=new Map();
    for(const p of doc.proposals)if(p.lane==="exact"){
      if(!rules.has(p.rule_id))rules.set(p.rule_id,{first:p,n:0});
      rules.get(p.rule_id).n++;
    }
    if(c.format)sections.push(`<button type="button" data-whole-format class="rv-category">
      <strong>整稿格式 · ${c.format} 处</strong><span>仅限易读整理稿，可排除个别位置</span></button>`);
    for(const {first:p,n} of rules.values())sections.push(`<button type="button" class="rv-category" data-rule-preview="${p.id}">
      <strong>${esc(p.original)} → ${esc(p.suggestion)} · ${n} 处</strong>
      <span>${esc(layerNames[p.rule_scope])}词表 · 逐处选择</span></button>`);
    const hints={conflict:"并列查看不同写法，保留已有决定",listen:"同音推断与建议回听",
      individual:"数字、发言人、事实和其他需判断的修改",deferred:"先核对重叠的文字修改",
      unverified:"查看待查备注，找到出处后再核对",retained_listen:"回到原话核对录音"};
    for(const k of Object.keys(hints))if(c[k])sections.push(`<button type="button" data-lane="${k}" class="rv-category">
      <strong>${esc(label(k,c[k]))}</strong><span>${esc(hints[k])}</span></button>`);
    show("集中核对",`<div class="rv-decision-heading">${esc(displayPath(base.rel_path))} · ${c.unresolved} 条未决</div>
      <div class="rv-decision-list">${sections.join("")}</div>
      <div class="modal-footer">${closeBtn}</div>`,form=>{
      form.onclick=e=>{
        const btn=e.target.closest("button");
        if(!btn)return;
        if(!valid(base))return stale(form);
        if(btn.dataset.lane){
          closeModal();
          jump(btn.dataset.lane);
        }else if("wholeFormat" in btn.dataset)request(btn,{kind:"format"},form);
        else if(btn.dataset.rulePreview)request(btn,{kind:"exact",id:Number(btn.dataset.rulePreview)},form);
      };
    });
  }

  function recheck(form,err) {
    if(!form){
      notice(issueMessage(err),refresh);
      return;
    }
    if(!form.isConnected)return;
    if(err)fieldIssue(form,err);
    const issue=form.querySelector(".field-issue");
    if(!issue)return;
    const reload=document.createElement("button");
    reload.className="btn btn-xs btn-ghost";
    reload.type="button";
    reload.textContent="刷新文稿";
    reload.dataset.refreshReview="";
    reload.onclick=()=>{closeModal();refresh();};
    issue.append(" ",reload);
    issue.scrollIntoView({block:"nearest"});
  }
  function stale(form){
    recheck(form,new StudioProblem("文稿或审核进度已变化。请刷新文稿再核对，这次没有提交。"));
  }
  function request(btn,opts,form=null) {
    const base=stamp();
    return guarded(btn,async()=>{
      try {
        const preview=await post("decision_preview",{...base,...opts});
        if(!btn.isConnected)return;
        if(!valid(base))return stale(form);
        showPreview(base,opts,preview);
      }catch(err){
        if(btn.isConnected)recheck(form,err);
      }
    },form);
  }

  function text(value,empty) {
    if(value==="")return empty;
    if(/^ +$/.test(value))return value.length+" 个空格";
    if(/^[ \t\n]+$/.test(value))
      return value.split("").map(ch=>ch==="\n"?"↵":ch==="\t"?"⇥":"␣").join("");
    return value;
  }

  function queueText(value,empty){
    const name=new Map([[",","半角逗号"],["，","全角逗号"],[";","半角分号"],["；","全角分号"],[":","半角冒号"],["：","全角冒号"]]);
    return name.has(value)?name.get(value)+" "+value:text(value,empty);
  }

  function position(card) {
    return [card.location,card.time,card.speaker].filter(Boolean).join(" · ");
  }

  function showPreview(base,opts,pre) {
    const conflict=opts.kind==="conflict",rule=pre.rule;
    const title=conflict?"比较并裁决":rule?"逐处核对同一词条":opts.segment_id?"核对本段格式调整":"核对整稿格式调整";
    const ids=pre.items.map(p=>p.id);
    const picked=new Set(conflict||rule?[]:ids);
    const byIdMap=new Map(pre.items.map((card,i)=>[card.id,{card,index:i+1}]));
    const guide=conflict?(pre.items.every(p=>p.blocked)?
      "已有决定受保护。可以不采用下列建议，或先查看、撤销已有决定。":
      "选一条写法，仅排除与它直接冲突的待审建议。已接受的决定不会被替换。"):
      rule?"仅列出本稿中符合当前词表的精确错写。请核对每处语境后勾选。同音推断和冲突另行处理。":
      "仅调整易读稿的空格、标点和排版。取消勾选可留待单独核对。下方随选择更新整理后的文字。";
    const info=rule ? `<div class="rv-rule-proof"><strong>${esc(rule.alias)} → ${esc(rule.canonical)}</strong>
      <small>${esc(layerNames[rule.scope])}词表 · ${esc(rule.kind)} · ${esc(rule.reason||"未填写依据")}</small></div>`:"";
    const fixed=pre.accepted.map(p=>`<div class="rv-fixed">
       <strong>已接受 · ${esc(p.original)} → ${esc(p.suggestion || "移除此处")}</strong>
       <small>${esc(position(p))}</small>
       <button type="button" class="btn btn-xs btn-ghost" data-fixed-proposal="${p.id}">查看已接受记录</button></div>`).join("");
    show(title,`<div class="rv-decision-heading">${esc(formatProjectName(base.project))} · ${esc(displayPath(base.rel_path))}</div>
      ${info}<small>${guide}</small>${fixed}
      <div class="rv-line">
        <strong data-chosen aria-live="polite"></strong>
        ${conflict?"":`<div class="rv-tools">${rule?"":'<button type="button" class="btn btn-xs btn-ghost" data-select-safe>全选格式</button>'}
          <button type="button" class="btn btn-xs btn-ghost" data-clear-picked>清空</button></div>`}
      </div>
      <div class="rv-decision-list" tabindex="0" aria-label="前后文和修改差异"></div>
      <div class="rv-line rv-page" hidden>
        <button class="btn btn-xs btn-ghost" type="button" data-page="-1">上一页</button>
        <small data-page-info></small>
        <button class="btn btn-xs btn-ghost" type="button" data-page="1">下一页</button>
      </div>
      ${conflict?'<label class="inline-check"><input type="radio" name="choice" value="keep" data-keep-group>不采用本组待审建议</label>':""}
      ${conflict?`<div data-custom hidden>
        <label class="inline-check"><input type="checkbox" data-handwrite>选中原句后，改用自己的写法</label>
        <label data-custom-input hidden><small data-writing-for></small>
          <textarea data-wording rows="2" maxlength="120000" aria-label="核对后的手写内容" disabled></textarea>
        </label>
      </div>`:""}
      <small data-impact></small>
      <div class="modal-footer">${closeBtn}
        <button type="submit" class="btn btn-primary" data-apply-group disabled>确认所选</button></div>`,
      (form,listen)=>{
        const list=form.querySelector(".rv-decision-list"),submit=form.querySelector("[data-apply-group]");
        const nav=form.querySelector(".rv-page");
        const perPage=24;
        const segments=new Map();
        if(opts.kind==="format"){
          for(const item of pre.items){
            if(!segments.has(item.segment_id))segments.set(item.segment_id,[]);
            segments.get(item.segment_id).push(item);
          }
        }
        function renderAfter(){
          for(const node of list.querySelectorAll("[data-projection]")){
            const sid=node.dataset.projection;
            const source=Array.from(byId(sid).readable);
            const patches=segments.get(sid).filter(p=>picked.has(p.id)).sort((a,b)=>a.display_start-b.display_start);
            let start=0,parts=[];
            for(const p of patches){
              parts.push(source.slice(start,p.display_start).join(""),p.suggestion);
              start=p.display_start+Array.from(p.original).length;
            }
            const result=parts.join("")+source.slice(start).join("");
            if(result.length<110)node.textContent="整理后　"+result;
            else {
              const expanded=node.querySelector("details")?.open;
              node.innerHTML=`<details><summary>查看本段整理结果</summary>${esc(result)}</details>`;
              node.querySelector("details").open=!!expanded;
            }
          }
        }
        const custom=form.querySelector("[data-handwrite]"),wording=form.querySelector("[data-wording]");
        const drafts=new Map();
        let offset=0,keep=false,spent=false;
        function update(){
          let help="";
          if(conflict){
            const chosen=byIdMap.get([...picked][0]);
            const editable=!!chosen && chosen.card.type!=="fold" && !chosen.card.repositioned;
            form.querySelector("[data-custom]").hidden=!editable;
            wording.disabled=!editable || !custom.checked;
            form.querySelector("[data-custom-input]").hidden=wording.disabled;
            if(!wording.disabled)form.querySelector("[data-writing-for]").textContent=
              "原文　"+chosen.card.original+" · 请输入核对后的写法";
            form.querySelector("[data-chosen]").textContent=keep?"保留已有内容":
              chosen?(custom.checked?`另写第 ${chosen.index} 条`:`采用第 ${chosen.index} 条`):"请选择核对结果";
            if(chosen){
              const victims=chosen.card.rivals.map(id=>byIdMap.get(id).index);
              help=`同时不采用第 ${victims.join("、")} 条。其余待审建议保持原状态。`;
            }else if(keep)help=`本组 ${ids.length} 条将记为未采用，可以整批撤销。`;
            else help="没有选定时可直接关闭，所有建议保持原状态。";
            submit.textContent=custom.checked?"确认手写裁决":"确认裁决";
          }else{
            form.querySelector("[data-chosen]").textContent=`已选 ${picked.size} / ${ids.length} 处`;
            submit.textContent=`接受所选 ${picked.size} 处`;
            help=rule?"只应用勾选位置。需另行确认校对稿才会更新正式检索。":
              `不会更改忠实校对稿或原件。${pre.deferred?"另有 "+pre.deferred+" 处格式等候文字核对。":""}`;
          }
          form.querySelector("[data-impact]").textContent=help;
          submit.disabled=spent || !(keep || picked.size) || (conflict && !wording.disabled &&
            (!wording.value.trim() || wording.value===byIdMap.get([...picked][0]).card.suggestion));
          renderAfter();
        }
        function draw(){
          list.innerHTML=pre.items.slice(offset,offset+perPage).map((p,i)=>{
            const prior=text(p.original,"此处插入"),next=text(p.suggestion,"移除此处");
            const why=conflict?[origins[p.source]||p.source,kinds[p.type],
              p.target==="corrected"?"忠实校对稿":"易读整理稿",p.reason,p.evidence].filter(Boolean).join(" · "):"";
            const where=position(p);
            const projectLine=segments.size&&(i===perPage-1||pre.items[offset+i+1]?.segment_id!==p.segment_id);
            return `<article class="rv-review-option">
              <label class="rv-group-row">
                <input type="${conflict?"radio":"checkbox"}" name="choice" data-decision-id="${p.id}"
                 value="${p.id}" ${picked.has(p.id)?"checked":""} ${p.blocked?"disabled":""}/>
                <span class="rv-group-text">
                  <small>${offset+i+1}. ${esc(where)}${p.repositioned?" · 已按当前文稿重新定位":""}</small>
                  <span class="rv-diff">${esc(p.before)}<del>${esc(prior)}</del><i aria-label="改为"> → </i><ins>${esc(next)}</ins>${esc(p.after)}</span>
                  ${why?`<small>${esc(why)}</small>`:""}
                  ${p.blocked?'<small class="rv-warning">已有决定或重叠修改，不能直接替换</small>':""}
                </span>
              </label>
              ${canPlay(p)?`<button type="button" class="btn btn-xs btn-ghost" data-play-proposal="${p.id}" aria-label="回听第 ${offset+i+1} 条">回听</button>`:""}
            </article>${projectLine?`<div class="rv-projection" data-projection="${esc(p.segment_id)}"></div>`:""}`;
          }).join("");
          list.scrollTop=0;
          nav.hidden=ids.length<=perPage;
          nav.querySelector("[data-page-info]").textContent=`${offset+1}–${Math.min(offset+perPage,ids.length)} / ${ids.length}`;
          nav.querySelector("[data-page='-1']").disabled=offset===0;
          nav.querySelector("[data-page='1']").disabled=offset+perPage>=ids.length;
          update();
        }
        if(wording)wording.oninput=update;
        form.onchange=e=>{
          const target=e.target;
          if(target===custom){
            update();
            if(custom.checked)wording.focus();
            return;
          }
          if(!target.matches("[name=choice]"))return;
          if(conflict){
            if(picked.size)drafts.set([...picked][0],{text:wording.value,checked:custom.checked});
            const draft=drafts.get(Number(target.value));
            picked.clear();
            custom.checked=Boolean(draft?.checked);
            wording.value=draft?.text||"";
          }
          keep=target.value==="keep";
          if(!keep){
            const id=Number(target.value);
            if(target.checked)picked.add(id);else picked.delete(id);
          }
          update();
        };
        form.onclick=e=>{
          const button=e.target.closest("button");
          if(!button)return;
          const d=button.dataset;
          if(d.fixedProposal && valid(base)){
            closeModal();
            jump("approved",Number(d.fixedProposal));
          }else if(d.page){
            offset+=Number(d.page)*perPage;
            draw();
            list.focus({preventScroll:true});
          }else if(d.playProposal){
            const entry=byIdMap.get(Number(d.playProposal));
            if(entry)listen(byId(entry.card.segment_id));
          }else if("selectSafe" in d||"clearPicked" in d){
            picked.clear();
            if("selectSafe" in d && !rule && !conflict)ids.forEach(id=>picked.add(id));
            list.querySelectorAll("[data-decision-id]").forEach(box=>box.checked=picked.has(Number(box.value)));
            update();
          }
        };
        form.onsubmit=async e=>{
          e.preventDefault();
          if(submit.disabled||spent)return;
          if(!valid(base))return stale(form);
          spent=true;
          const result=await mutate("decision_apply",{ticket:pre.ticket,selected:[...picked],
            decision_stamp:base.decision_stamp,confirmed:true,reject_all:keep,
            ...(conflict&&!wording.disabled?{manual:wording.value}:{})},
            {filter:"pending",selected:"",view:"original"},form);
          if(!result && form.isConnected){
            submit.disabled=true;
            recheck(form);
          }
        };
        draw();
      },{wide:true,base});
  }
  function note(p,advance) {
    const base=stamp();
    show("已阅，未核实",`<div class="rv-sample">${esc(p.original)}</div>
      <small>只在修改记录里留待查备注。不会认定为已核事实，也不加入校对稿和整理稿。</small>
      <label>待查备注（可选）<textarea name="note" rows="3" maxlength="1000" data-focus>${esc(p.review_note||"")}</textarea></label>
      <div class="modal-footer">${closeBtn}<button type="submit" class="btn btn-primary" data-save-note>保存为已阅未核</button></div>`,
      form=>form.onsubmit=e=>{
        e.preventDefault();
        if(!valid(base))return stale(form);
        mutate("decide",{id:p.id,status:"unverified",note:form.elements.note.value,
          decision_stamp:base.decision_stamp},advance,form);
      },{base});
  }
  async function undo(group,count) {
    const base=stamp();
    const ok=await confirmAction("撤销这批决定？",`这 ${count} 条将重新待核对，其他决定保留。已发布版本保持不变，需重新确认才更新检索。`,"撤销这批决定");
    if(ok && valid(base))await mutate("decision_undo",{decision_group:group,confirmed:true,
      decision_stamp:base.decision_stamp},{filter:"pending",selected:"",view:"original"});
  }
  return {summary,request,note,undo,filters,matches,unresolved,label,queueText};
};
