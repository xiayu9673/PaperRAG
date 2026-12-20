/* Human-authored assertions. Keep the sources, judgments and model proposals separate. */
(() => {
  "use strict";
  const {action,btn,ctrl,one,post,stamp,locationLabel}=window.Qualitative.ui;
  const {newDialog,options,option,quote,pickItems,linkClicks,writable}=window.ResearchComparison.ui;
  const decisions=["待核对","支持","有条件支持","存在反例","证据不足","需补证"];
  const roles=["待核","支持","直接反例","可能反例","限定","可并存"];
  const hint=text=>`<p class="ev-note">${esc(text)}</p>`;
  const warning=text=>`<p class="ev-warn">${esc(text)}</p>`;
  const value=(r,k)=>ctrl(r,k).value.trim();
  const status=r=>r.upstream||Object.keys(r.issues||{}).length?"依据待复核":"";
  const fields=(p,keys)=>Object.fromEntries(keys.map(k=>[k,value(p,k)]));
  const area=(k,name,content="",limit=1200,prompt="")=>`<label>${name}<textarea name="${k}" rows="2"
    maxlength="${limit}" placeholder="${esc(prompt)}">${esc(content)}</textarea></label>`;
  const label=x=>x.title+" · "+locationLabel(x.location);
  const origins={cell:"证据矩阵",note:"研究备忘",contest:"竞争性解释",topic:"已有论点"};
  function selectRefs(env,root,existing,issues){
    const selected=new Map();
    const add=ref=>{
      const x=env.cat.byItem.get(ref.id);
      const row=document.createElement("div");
      row.className="qv-link";
      row.innerHTML=`<div class="ev-between"><small class="ev-note">${x?esc(label(x)):"原摘录已删除"}</small>
        <div class="qa-row">${x?btn("read","对照全文"):""}${btn("detach","移除")}</div></div>
        ${issues?.[ref.id]?warning(issues[ref.id]):""}
        ${x?`<p>${esc(x.quote)}</p>`:""}
        <div class="qv-role"><label>原句作用<select name="role">${options(roles,ref.role)}</select></label>
        <label>这句能说明什么<input name="reason" maxlength="1500" value="${esc(ref.reason||"")}" placeholder="可注明与其他材料的差异"></label></div>`;
      root.append(row);
      selected.set(ref.id,row);
      one(row,"detach").onclick=()=>{selected.delete(ref.id);row.remove();};
      action(row,"read",async()=>{
        const {item,proof}=await post(env.scope,"item",{id:x.id});
        if(row.isConnected)newDialog("对照原句",hint(label(x))+
          (proof.valid?`<p class="qa-quote">${esc(proof.before)}<mark>${esc(item.exact)}</mark>${esc(proof.after)}</p>`:
            warning(proof.reason)+hint(item.exact))+(proof.corrected?hint("原始转录　"+proof.original):""));
      });
    };
    existing.forEach(add);
    const tools=document.createElement("div");
    tools.className="qa-row";
    root.after(tools);
    tools.innerHTML=btn("add-links","＋ 关联原句或补证","secondary");
    one(tools,"add-links").onclick=()=>{
      const d=newDialog("选择核验材料",'<div class="qc-source"></div>',btn("link","应用选择","primary"),true);
      const read=pickItems(d.querySelector(".qc-source"),env.cat,[...selected.keys()].filter(k=>env.cat.byItem.has(k)),false);
      one(d,"link").disabled=!env.cat.items.length;
      one(d,"link").onclick=()=>{
        const ids=new Set(read());
        for(const [k,row] of selected)if(!ids.has(k)){selected.delete(k);row.remove();}
        for(const id of ids)if(!selected.has(id))add({id});
        d.close();
      };
    };
    return ()=>[...selected.entries()].map(([id,row])=>({id,...fields(row,["role","reason"])}));
  }

  function edit(env,old=null,preset={}){
    const {cat,scope}=env;
    const src=old||preset,origin=src.origin?.kind?src.origin:null;
    const first=src.points||[{text:src.text||"",refs:(src.items||[]).map(id=>({id}))}];
    const d=newDialog(old?"编辑研究论证":"新建研究命题",`
      <label>研究命题<input name="title" maxlength="300" value="${esc(src.title||"")}" placeholder="如，代办是否降低了家庭办事成本？"></label>
      ${origin?hint("来自"+origins[origin.kind]+"。拆开判断后请分别核对每条依据。"):""}
      ${src.upstream?warning(src.upstream)+`<label class="qa-check"><input type="checkbox" name="detach">已回看原记录，解除旧版关联并作为独立命题保存</label>`:""}
      ${preset.review?`<details open><summary>本次核验备忘 · 新增依据请逐条确认</summary>${hint(preset.review)}</details>`:""}
      <div class="qv-points"></div>
      <div class="qa-row">${btn("append","＋ 添加一项判断","secondary")}</div>
      ${hint("可先保存待核判断。原件保持只读，AI 需另行授权。")}
      `,btn("save-argument","核对并保存","primary"),true);
    d.classList.add("qv-editor");
    const root=d.querySelector(".qv-points"),rows=new Map();
    function add(p){
      const row=document.createElement("section");
      root.append(row);
      row.className="qv-point";
      row.innerHTML=`<div class="ev-between"><b>可核对的判断</b><div class="qa-row">
        ${btn("split","按句拆分")}${btn("remove","移除本项")}</div></div>
        ${area("text","具体判断",p.text,1200,"如，村民本人往返镇里的次数减少了")}
        <div class="qv-role"><label>研究者判断<select name="decision">${options(decisions,p.decision)}</select></label>
        <label>适用范围<input name="scope" maxlength="1000" placeholder="主体、业务、地点和时期" value="${esc(p.scope||"")}"></label></div>
        <div class="qv-refs"></div>
        ${area("why","核验理由",p.why,3000,"这些证据为何足以或不足以支持这个判断？")}
        ${area("gap","还需补什么",p.gap,2000,"例如，缺少亲属的交通和误工支出") }`;
      const read=selectRefs(env,row.querySelector(".qv-refs"),p.refs||[],src.issues);
      rows.set(row,()=>({...fields(row,["text","decision","scope","why","gap"]),refs:read()}));
      action(row,"remove",async()=>{
        if(rows.size===1)throw new StudioProblem("请至少保留一项判断。");
        if(!await confirmAction("移除本项判断？","只从当前草稿移除，保留项目摘录和已保存的版本。","移除"))return;
        rows.delete(row);row.remove();
      });
      action(row,"split",()=>{
        const parts=value(row,"text").split(/(?<=[。？！；!?])|\n+/u).map(t=>t.trim()).filter(Boolean);
        if(parts.length<2)throw new StudioProblem("请用句号或换行分开不同判断。");
        ctrl(row,"text").value=parts.shift();
        ctrl(row,"decision").value="待核对";
        for(const text of parts)add({text});
        toast("依据仍在原项。请为拆出的判断逐项关联原句。");
      });
      return row;
    }
    first.forEach(add);
    one(d,"append").onclick=()=>ctrl(add({}),"text").focus();
    action(d,"save-argument",async()=>{
      const points=[...rows.values()].map(read=>read());
      const title=value(d,"title");
      if(!title||points.some(p=>!p.text))throw new StudioProblem("请填写研究命题和每项具体判断。");
      if(points.some(p=>Array.from(p.text).length>1200))throw new StudioProblem("有一项判断超过 1200 字，请拆分再保存。");
      const detached=ctrl(d,"detach")?.checked;
      if(src.upstream&&!detached)throw new StudioProblem("请先核实变更，或从最新记录重新提出命题。");
      const links=points.flatMap(p=>p.refs);
      if(!await confirmAction("保存本次研究判断？",[["研究命题",title],["核对范围",points.length+" 项判断 · "+new Set(links.map(x=>x.id)).size+" 条不同摘录"],
        ["判断结果",points.map(p=>p.text+"（"+p.decision+"）").join("\n")],
        ["请确认",status(src)?"依据有变化，已逐项重新核对。原版本保留。":"已核对原句、限定条件和仍缺少的依据。"]],"确认保存")||!d.open)return;
      const r=await writable(scope,cat,"argument/save",{id:old?.id,rev:old?.rev,title,origin:detached?{}:origin,points,confirmed:true,reviewed:!!status(src)});
      d.close();env.argumentSearch="";env.argumentArchive=false;env.go("argument",r.id);
    });
    ctrl(d,"title").focus();
  }

  function paragraphs(env,r,history=false){
    return r.points.map((p,i)=>`<section class="qv-point">
      <div class="ev-between"><h3>${esc(p.text)}</h3><span class="qa-tag">${esc(!history&&
        (r.upstream||p.refs.some(x=>r.issues[x.id]))?"待重新核对":p.decision)}</span></div>
      ${p.scope?hint("适用范围　"+p.scope):""}
      ${p.why?`<p>${esc(p.why)}</p>`:""}
      ${p.gap?hint("待补证据　"+p.gap):""}
      ${p.refs.map(x=>{
        const item=env.cat.byItem.get(x.id);
        const role=(x.role===p.decision&&!history&&!status(r)?"":x.role)+(x.reason?"　"+x.reason:"");
        if(history)return hint(role+" · "+(item?label(item):"原摘录已删除"));
        return (r.issues[x.id]?warning(r.issues[x.id]):"")+(item?quote(item,role):hint(role));
      }).join("")||hint("尚无关联原句。")}
      ${!history&&!r.archived&&!status(r)&&p.refs.length?`<div class="qa-row">${btn("verify-"+i,"交给助手独立核验")}</div>`:""}
      </section>`).join("");
  }

  function mount(env,add,signal){
    const {host,scope,cat,index}=env;
    host.innerHTML=`<div class="qc-columns qv-board">
      <aside class="qc-index"><input class="qa-search" name="query" aria-label="查找命题" type="search" placeholder="查找命题" value="${esc(env.argumentSearch||"")}">
      <label class="qa-check"><input type="checkbox" name="archived" ${env.argumentArchive?"checked":""}>查看已归档</label>
      <div class="qc-list"></div></aside><article class="qc-main"></article></div>`;
    const main=host.querySelector(".qc-main"),list=host.querySelector(".qc-list");
    add.onclick=()=>edit(env);
    let seq=0;
    async function show(){
      const version=++seq;
      env.argumentSearch=value(host,"query");env.argumentArchive=ctrl(host,"archived").checked;
      const rows=index.arguments.filter(v=>v.archived===env.argumentArchive&&v.title.toLocaleLowerCase().includes(env.argumentSearch.toLocaleLowerCase()));
      const selected=rows.find(x=>x.id===env.chosen.argument)||rows[0];
      list.innerHTML=rows.map(x=>`<button class="qa-entry" data-argument="${x.id}" aria-pressed="${x===selected}">
        <b>${esc(x.title)}</b><small class="ev-note">${x.count} 项判断 · 第 ${x.rev} 版</small></button>`).join("");
      if(!selected){
        main.innerHTML=hint(index.arguments.length?"没有符合筛选条件的记录。":"可直接新建命题，或从研究备忘、竞争性解释和矩阵明细中提出命题。把不同判断拆开，分别对照原句。");
        return;
      }
      env.chosen.argument=selected.id;
      for(const b of list.querySelectorAll("[data-argument]"))b.onclick=()=>{env.chosen.argument=b.dataset.argument;show();};
      main.innerHTML='<p class="ev-note" role="status">正在核对判断与原句…</p>';
      try{
        const r=await post(scope,"argument/detail",{id:selected.id,serial:cat.serial},signal);
        if(version!==seq||!main.isConnected||signal.aborted)return;
        main.innerHTML=`<div class="ev-between"><h2>${esc(r.title)}</h2>
          <div class="qa-row">${r.archived?"":btn("edit-argument","编辑","secondary")}${btn("arg-history","第 "+r.rev+" 版 ▾")}
          <details class="qc-tools"><summary aria-label="更多操作">•••</summary>${btn("archive-argument",r.archived?"恢复使用":"归档")}</details></div></div>
          ${r.upstream?warning(r.upstream+"。核对后再使用。"):""}
          ${r.origin.kind?btn("upstream","回到"+origins[r.origin.kind]):""}
          ${paragraphs(env,r)}${r.archived?"":btn("arg-output","预览这项成果","secondary")}`;
        main.scrollTop=0;
        linkClicks(main,env);
        action(main,"edit-argument",()=>edit(env,r));
        action(main,"upstream",()=>{
          const o=r.origin;
          if(o.kind==="cell"){
            env.query={cases:[o.case_id],columns:[o.code_id],filters:o.filters};
            env.detail=[{case_id:o.case_id,code_id:o.code_id}];env.go("matrix");
          }else if(o.kind==="topic")env.showEvidence();
          else env.go(o.kind,o.id);
        });
        action(main,"arg-output",()=>window.AnalysisFindings.configure(env,{arguments:[r.id]}));
        r.points.forEach((p,i)=>action(main,"verify-"+i,()=>window.FocusUI.verify(env,r,i)));
        action(main,"archive-argument",async()=>{
          if(!await confirmAction(r.archived?"恢复命题？":"归档命题？","保留历次判断和原句。归档后旧快照需重新核对。","确认"))return;
          await writable(scope,cat,"argument/archive",{id:r.id,rev:r.rev,confirmed:true});
          env.argumentArchive=!r.archived;env.refresh();
        });
        action(main,"arg-history",async()=>{
          const h=await writable(scope,cat,"argument/history",{id:r.id});
          if(!main.isConnected||version!==seq)return;
          newDialog("历次研究判断",hint("仅供核对当时记录。请回到当前版本确认原文是否仍有效。")+h.versions.map(v=>`<details><summary>第 ${v.rev} 版 · ${esc(stamp(v.stamp))} · ${esc(v.title)}</summary>${paragraphs(env,v,true)}</details>`).join(""),"",true);
        });
      }catch(e){
        if(!main.isConnected||signal.aborted||version!==seq)return;
        main.innerHTML=warning(issueMessage(e))+btn("retry","重新读取","secondary");
        one(main,"retry").onclick=env.refresh;
      }
    }
    ctrl(host,"query").oninput=ctrl(host,"archived").onchange=show;
    show();
  }
  window.ArgumentUI={edit,mount,selectRefs};
})();
