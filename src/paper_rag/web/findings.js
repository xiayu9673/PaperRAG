/* Analysis snapshots and local export. Downloads always require a fresh, server-bound preview. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,post,stamp}=window.Qualitative.ui;
  const {newDialog,options,option,checked,checks,counts,units,writable}=window.ResearchComparison.ui;
  const tick=(k,label,on=false)=>`<label class="qa-check"><input name="${k}" type="checkbox" ${on?"checked":""}>${label}</label>`;
  const rangeInfo=r=>[r.names?"含案例名称":"案例用代号",r.quotes?"含原话":"不含原话",
    r.summaries?"含格内概括":"",r.notes?"含所选研究备忘":""].filter(Boolean).join(" · ");
  function contents(root,report,cat,quotes=null,env=null){
    const m=report.matrix,sources=Object.entries(report.sources);
    const sections=[...new Set(report.rows.map(x=>x.section))];
    const issues=report.skipped;
    root.innerHTML=`<div class="qf-cover">
      <h2>${esc(report.title)}</h2>
      <p class="ev-note">${esc(stamp(report.stamp))} · ${rangeInfo(report)}</p>
      ${m?`<p><b>${m.matched} / ${m.total} 个案例有命中</b>　${counts(m.counts)}</p>
        <p class="ev-note">${esc(m.criteria)} · ${esc(report.unit)} · 按${esc(report.layout)}编排</p>`:""}
      <p class="ev-note">${sources.length} 条原句依据${issues.length?" · "+issues.length+" 项未计入":""}</p>
      ${issues.length?`<details class="qf-issues"><summary>查看未计入原因</summary>
        ${issues.map(x=>`<p>${esc(x.label)}　${esc(x.reason)}</p>`).join("")}</details>`:""}
      <div class="qa-row"><select class="qa-search" name="section" aria-label="查看成果章节">
        <option value="">全部章节</option>${options(sections)}
        ${sources.length?'<option value="references">出处与版本</option>':""}</select>
        <small class="ev-note">切换章节仅影响预览</small></div>
      </div><div class="qf-page"></div>`;
    const page=root.querySelector(".qf-page"),list=ctrl(root,"section");
    function show(){
      const rows=list.value?report.rows.filter(x=>x.section===list.value):report.rows;
      const output=[];
      let section="";
      for(const x of rows){
        if(section!==x.section){
          section=x.section;
          output.push(`<h3>${esc(section)}</h3>`);
        }
        const context=[x.case,x.code,x.topic,x.role].filter(t=>t&&t!==x.title&&!x.counts);
        output.push(`<div class="qf-line"><b>${esc(x.title)}</b>
          ${x.counts?`<span class="ev-note">${counts(x.counts)}</span>`:""}
          ${context.length?`<small>${esc(context.join(" · "))}</small>`:""}
          ${x.body?`<p>${esc(x.body)}</p>`:""}
          ${x.refs.length?`<small>依据　${x.refs.map(k=>esc(report.sources[k].ref)).join("、")}</small>`:""}</div>`);
      }
      if(sources.length&&(!list.value||list.value==="references")){
        output.push("<h3>出处与版本</h3>");
        for(const [id,s] of sources){
          const source=[s.ref,s.source,s.edition,s.location,"版本 "+s.version].join(" · ");
          output.push(`<div class="qf-line"><small>${esc(source)}</small>
            ${quotes?.[id]?`<blockquote>${esc(quotes[id])}</blockquote>`:""}
            ${env?cat.byItem.has(id)?`<button class="ev-go" data-ref="${id}">核对当前原句</button>`:
              '<span class="ev-warn">摘录已删除</span>':""}</div>`);
        }
      }
      page.innerHTML=output.join("")||'<p class="ev-note">没有可导出的内容。请调整范围或先核对上面的排除原因。</p>';
      if(env)page.querySelectorAll("[data-ref]").forEach(b=>b.onclick=()=>
        window.Qualitative.itemDialog(env.scope,b.dataset.ref,()=>env.refresh(),env.showEvidence));
    }
    list.onchange=show;show();
  }

  function diff(d){
    if(!d)return "";
    if(d.same)return '<p class="qf-status">复算一致。已按当时的条件核对原件和研究记录。</p>';
    const changes=(title,x)=>title+"　新增 "+x.added+" · 移除 "+x.removed+" · 变化 "+x.updated;
    return `<section class="qf-status"><b>复算有变化，未改写旧快照。以下是当前结果，旧快照暂停导出。</b>
      <p>${changes("原句",d.sources)}<br>${changes("分析记录",d.versions)}</p>
      ${d.before&&d.after?`<p>原来　${counts(d.before)}<br>现在　${counts(d.after)}</p>`:""}
      ${d.details?.length?`<details><summary>查看变动的原句</summary>${d.details.map(t=>`<p>${esc(t)}</p>`).join("")}</details>`:""}
      <p>对照时不展开原句。请核对变化后重新预览，可另存为新快照。</p></section>`;
  }

  async function download(scope,ticket,fmt,d){
    let resp;
    try{
      resp=await fetch("/api/evidence/qa/results-render",{method:"POST",headers:{"Content-Type":"application/json",
        "X-PaperRAG-Library":document.documentElement.dataset.library},
        body:JSON.stringify({...scope,ticket,fmt,confirmed:true})});
    }catch{throw new StudioProblem("未能连接本机工作台。请确认后台运行后重新预览。");}
    if(!resp.ok)throw requestError(await resp.json().catch(()=>null),"POST");
    const blob=await resp.blob();
    if(!d.open)return;
    const link=document.createElement("a");
    link.href=URL.createObjectURL(blob);link.download="质性分析成果."+fmt;
    link.click();
    if(!window.paperRagNativeDownloads)setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    d.querySelector(".qf-download").textContent="已生成文件，请在保存窗口或下载记录中查看。";
  }

  function preview(env,payload,settings,saved=false){
    const {scope}=env;
    const {report,ticket,comparison,quotes}=payload;
    const d=newDialog(saved?"复算与导出":"成果预览",`${diff(comparison)}
      <section class="qf-report"></section><div class="qf-download ev-note" role="status"></div>`,
      btn("adjust","重新选择")+(ticket?`${saved?"":btn("freeze","保存快照","secondary")}
        <select name="fmt" aria-label="导出格式"><option value="docx">Word</option>
        <option value="md">Markdown</option><option value="csv">CSV</option></select>
        ${btn("download","导出文件","primary")}`:""),true);
    d.classList.add("qf-preview");
    contents(d.querySelector(".qf-report"),report,env.cat,quotes);
    one(d,"adjust").onclick=()=>{
      d.close();configure(env,{...settings,title:report.title});
    };
    action(d,"freeze",async()=>{
      const result=await post(scope,"snapshot-save",{ticket,confirmed:true});
      d.close();
      env.go("output",result.id);
    });
    action(d,"download",()=>download(scope,ticket,ctrl(d,"fmt").value,d));
  }

  function configure(env,preset){
    const {cat,index,scope}=env;
    const records=index.records.filter(x=>!x.archived),notes=cat.notes.filter(x=>!x.archived&&!x.cell);
    const hasMatrix=cat.codes.length&&cat.cases.some(c=>!c.archived);
    const spec=preset||{matrix:!!hasMatrix};
    const query=spec.query||env.query;
    const limited=!!(query.cases?.length||query.columns?.length||Object.keys(query.filters||{}).length);
    const d=newDialog("选择分析成果",`
      <label>成果标题<input name="title" maxlength="160" placeholder="如，村级代办与办事往返" value="${esc(spec.title||"")}"></label>
      ${hasMatrix?`<div class="qf-choice">${tick("matrix",limited?"纳入所选矩阵范围":"纳入全项目证据矩阵",spec.matrix)}
        <p class="ev-note">${limited?"沿用已选择的案例、编码或条件。要更换请回到「证据矩阵」调整。":"按顶层编码汇总，含子码。可先到「证据矩阵」设定范围。"}事件和解释按下方单独选择。</p>
        <div class="qc-pair"><label>赋码依据编排<select name="layout">${options(["案例","编码","论点"],spec.layout)}</select></label>
        <label>统计口径<select name="unit">${Object.entries(units).map(([k,v])=>option(k,v,spec.unit||env.unit)).join("")}</select></label></div>
        ${tick("summaries","附上已核对的格内概括",spec.summaries)}</div>`:""}
      ${["event","contest"].map(k=>{
        const rows=records.filter(r=>r.kind===k);
        return rows.length?`<details open><summary>${k==="event"?"事件时间线":"竞争性解释"}</summary>
          <div class="qa-row">${checks(rows,k,spec.process,x=>x.title)}</div></details>`:"";
      }).join("")}
      ${index.diagrams?.some(x=>!x.archived)?`<details open><summary>概念关系与机制图</summary>
      <div class="qa-row">${checks(index.diagrams.filter(x=>!x.archived),"diagrams",spec.diagrams,x=>x.title)}</div>
      <small class="ev-note">列出关系、判断与依据。图名和节点可能含身份线索，导出前请核对。</small></details>`:""}
      ${index.arguments?.some(x=>!x.archived)?`<details open><summary>研究论证</summary><div class="qa-row">
        ${checks(index.arguments.filter(x=>!x.archived),"arguments",spec.arguments,x=>x.title)}</div>
        <small class="ev-note">包含命题、适用条件、理由及缺口。请检查文字中的身份线索。</small></details>`:""}
      ${notes.length?`<details ${spec.notes?.length?"open":""}><summary>可选的私人研究备忘</summary>
        <div class="qa-row">${checks(notes,"notes",spec.notes,x=>x.title)}</div></details>`:""}
      <div class="qa-row">${tick("quotes","附上原句全文",spec.quotes)}${tick("names","显示案例名称",spec.names)}</div>
      <small class="ev-note">默认以代号表示案例和资料。只选解释会列出关联事件名称，勾选事件后才附该事件的原句依据。附上的原句沿用摘录时的版本，不会自动换成脱敏副本。事件、解释和所选备忘中的文字仍可能含姓名。请核对预览，妥善保管导出文件。快照保存在本机，记录当时的结果和出处编号，不另存原句副本。</small>`,
      btn("preview-results","核对并预览","primary"),true);
    const matrix=ctrl(d,"matrix");
    if(matrix){
      const toggle=()=>{
        for(const k of ["summaries","layout","unit"])ctrl(d,k).disabled=!matrix.checked;
        const unit=ctrl(d,"unit"),attached=ctrl(d,"summaries").checked;
        if(!attached&&unit.value==="summary")unit.value="items";
        unit.querySelector('option[value="summary"]').disabled=!attached;
      };
      toggle();matrix.onchange=ctrl(d,"summaries").onchange=toggle;
    }
    action(d,"preview-results",async()=>{
      const isOn=k=>!!ctrl(d,k)?.checked;
      const options={matrix:isOn("matrix"),layout:ctrl(d,"layout")?.value||"案例",
        unit:ctrl(d,"unit")?.value||"items",query,process:[...checked(d,"event"),...checked(d,"contest")],
        names:isOn("names"),quotes:isOn("quotes"),summaries:isOn("matrix")&&isOn("summaries"),
        diagrams:checked(d,"diagrams"),arguments:checked(d,"arguments"),notes:checked(d,"notes")};
      if(!options.matrix&&!options.process.length&&!options.notes.length&&!options.arguments.length&&!options.diagrams.length)throw new StudioProblem("请勾选矩阵、事件、解释、研究论证、关系图或备忘。");
      const result=await writable(scope,cat,"results-preview",{title:ctrl(d,"title").value,settings:options});
      if(!d.open)return;
      d.close();preview(env,result,options);
    });
  }

  function mount(env,add){
    const {host,index,scope,cat}=env;
    add.onclick=()=>configure(env);
    const snapshots=index.snapshots;
    host.innerHTML=`<div class="qc-columns qf-layout"><section class="qc-index">
       <h2>分析快照</h2><input class="qa-search" type="search" aria-label="查找快照" name="find" placeholder="输入快照标题">
       <div class="qc-list"></div></section><section class="qc-main"></section></div>`;
    const list=host.querySelector(".qc-list"),main=host.querySelector(".qc-main");
    let sequence=0;
    async function show(){
      const task=++sequence;
      const rows=snapshots.filter(s=>s.title.toLocaleLowerCase().includes(ctrl(host,"find").value.trim().toLocaleLowerCase()));
      const current=rows.find(r=>r.id===env.chosen.output)||rows[0];
      list.innerHTML=rows.map(r=>`<button class="qa-entry" data-snapshot="${r.id}" aria-pressed="${r===current}">
        <b>${esc(r.title)}</b><span class="ev-note">${esc(stamp(r.stamp))}</span></button>`).join("");
      if(!current){
        main.innerHTML=`<div class="empty-state">${snapshots.length?"没有同名快照，请修改关键词。":
          "点「预览成果」，选取证据矩阵、事件或解释。核对后可保存快照，或导出 Word、Markdown、CSV。"}</div>`;
        if(!snapshots.length&&!index.records.some(r=>!r.archived)&&!cat.notes.some(n=>!n.archived&&!n.cell)&&
            (!cat.codes.length||!cat.cases.some(c=>!c.archived))){
          main.innerHTML=`<div class="empty-state">先建立案例与编码、记录事件，或写一篇研究备忘。这里可以预览成果、保存快照并导出。${btn("first-note","去研究备忘","secondary")}</div>`;
          one(main,"first-note").onclick=()=>env.go("note");
          add.disabled=true;
        }
        return;
      }
      list.querySelectorAll("[data-snapshot]").forEach(b=>b.onclick=()=>{
        env.chosen.output=b.dataset.snapshot;show();list.querySelector('[aria-pressed="true"]')?.focus();
      });
      main.textContent="正在读取当时的分析结果…";
      try{
        const s=await post(scope,"snapshot",{id:current.id});
        if(task!==sequence||!main.isConnected)return;
        main.innerHTML=`<div class="ev-between"><small class="ev-note">历史记录 · 导出前按原条件复算</small>
            <div class="qa-row">${btn("replay","复算与导出","secondary")}${btn("drop-snap","删除快照")}</div></div>
          <div class="qf-report"></div>`;
        main.scrollTop=0;
        contents(main.querySelector(".qf-report"),s.report,cat,null,env);
        action(main,"replay",async()=>{
          const r=await writable(scope,cat,"results-preview",{snapshot_id:current.id});
          if(main.isConnected)preview(env,r,s.settings,true);
        });
        action(main,"drop-snap",async()=>{
          if(!await confirmAction("删除这份分析快照？","将永久删除此次保存的结果，原件、编码和其他研究记录保留。","删除快照"))return;
          await writable(scope,cat,"snapshot-delete",{id:current.id,confirmed:true});
          env.go("output");
        });
      }catch(e){
        if(main.isConnected&&task===sequence){
          main.innerHTML=`<p role="alert">${esc(issueMessage(e))}</p>${btn("retry-snap","重试")}`;
          one(main,"retry-snap").onclick=show;
        }
      }
    }
    ctrl(host,"find").oninput=show;show();
  }
  window.AnalysisFindings={mount,configure};
})();
