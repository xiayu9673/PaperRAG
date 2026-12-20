/* Explicit, temporary comparison. No persisted pairing or automatic name merging. */
(() => {
  "use strict";
  const {btn,action,ctrl,one,post}=window.Qualitative.ui;
  const {checks,checked,option,counts}=window.ResearchComparison.ui;
  const {note,warn,tick,download}=window.ExchangeUI;
  async function mount(ctx){
    const {env,page}=ctx;
    const base=env.scope.project;
    const {projects}=await ctx.call("cross/projects",{});
    if(!ctx.live())return;
    if(!base||projects.length<2){
      page.innerHTML=`<div class="qs-sheet"><h2>跨项目比较</h2>${note("请先在两个一手资料项目中建立可比较的案例和编码，再从其中一个项目开始。")}</div>`;return;
    }
    let grant=null,timer=null,read=null;
    function clear(){
      const g=grant;grant=null;
      clearTimeout(timer);read?.close();read=null;
      if(g)post(env.scope,"cross/revoke",{ticket:g.ticket}).catch(()=>{});
    }
    ctx.signal.addEventListener("abort",clear,{once:true});
    function choose(message=""){
      clear();
      page.innerHTML=`<div class="qs-sheet">
        <h2>选择可比较的项目</h2>${message?note(message):""}
        ${note("在本机临时对照码本、案例和有效赋码。默认仅看统计，案例以代号显示。各项目独立去重，不合并资料或计算跨项目总人数。")}
        <div class="qs-permissions">${[base,...projects.filter(x=>x!==base)].map((name,i)=>`<div class="ev-between">
          <label class="qa-check"><input name="project" type="checkbox" value="${esc(name)}" ${i?"":"checked disabled"}>${esc(name)}${i?"":"（当前项目）"}</label>
          <label class="qa-check"><input name="text" type="checkbox" value="${esc(name)}" ${i?"disabled":""}>允许回看原句</label></div>`).join("")}</div>
        ${tick("names","同时查看案例名称、类型和观察期")}
        ${note("比较限本次页面，最长 15 分钟。切换页面或手动结束即清理授权。不会将内容提供给助手。")}
        ${btn("allow","核对比较范围","primary")}</div>`;
      page.querySelectorAll('[name="project"]').forEach(x=>x.onchange=()=>{
        const t=ctrl(x.closest(".ev-between"),"text");
        t.disabled=!x.checked;if(!x.checked)t.checked=false;
      });
      action(page,"allow",async()=>{
        const selected=checked(page,"project"),texts=checked(page,"text"),names=ctrl(page,"names").checked;
        if(selected.length<2||selected.length>6)throw new StudioProblem("请连同当前项目选择 2 至 6 个项目。");
        if(!await confirmAction("允许本次跨项目比较？",[["项目",selected.join("、")],["回看原句",texts.join("、")||"不允许"],
            ["范围","编码名称、定义、条件和统计"+(names?"，含案例名称、类型与观察期":"，案例用代号")],["有效期","仅本机本次页面，最长 15 分钟。"]],"允许本次比较")||!ctx.live())return;
        grant=await ctx.call("cross/open",{projects:selected,texts,names,confirmed:true});
        if(!ctx.live()){clear();return;}
        timer=setTimeout(()=>{if(ctx.live())choose("本次授权已到期。");},grant.seconds*1000);
        build(grant);
      });
    }
    function build(g){
      page.innerHTML=`<div class="qs-sheet"><div class="ev-between"><h2>对应编码与案例</h2>${btn("end","结束比较","secondary")}</div>
        ${note("名称相同也可能含义不同。请先核对定义、纳入与排除条件，以及各项目的适用范围。")}
        <div class="qs-projects">${g.projects.map((p,i)=>`<section><b>${esc(p.name)}</b>${note(g.texts.includes(p.name)?"可回看原句":"仅统计")}
          <details><summary>选择案例 · 默认全部 ${p.cases.length} 个</summary>
          <div class="qa-row">${checks(p.cases,"case-"+i,p.cases.map(x=>x.id),x=>[x.name,x.kind,x.period].filter(Boolean).join(" · "))}</div></details>
          ${!p.cases.length||!p.codes.length?warn("本项目尚无可选案例或编码，请先完善资料。"):""}</section>`).join("")}</div>
        <div class="qs-axes"></div><div class="qa-row">${btn("another","＋ 添加比较维度","secondary")}
          ${tick("direct","只看直接赋码")}${tick("formal","只计正式码")}</div>
        <div class="qa-row">${tick("mapped","已对读定义，确认这些编码可以按本次口径比较")}${btn("compare","计算结果","primary")}</div>
        <div class="qs-result"></div></div>`;
      const axes=page.querySelector(".qs-axes"),result=page.querySelector(".qs-result");
      let seq=0;
      function dirty(){
        seq++;result.replaceChildren();ctrl(page,"mapped").checked=false;
      }
      page.addEventListener("input",e=>{if(e.target.name!=="mapped"||!e.target.checked){seq++;result.replaceChildren();if(e.target.name!=="mapped")ctrl(page,"mapped").checked=false;}});
      function add(){
        const row=document.createElement("section");
        row.className="qs-axis";axes.append(row);
        row.innerHTML=`<div class="ev-between"><input class="qa-search" name="name" aria-label="比较维度" placeholder="给共同维度命名，例如，办事往返" maxlength="100">${btn("remove","移除")}</div>
          <div class="qs-projects">${g.projects.map((p,i)=>`<label>${esc(p.name)}
            <select name="code-${i}" class="qa-search">${option("","选择对应编码")}${p.codes.map(v=>option(v.id,v.name+(v.state==="draft"?"（暂定）":""))).join("")}</select>
            <small class="ev-note"></small></label>`).join("")}</div>`;
        row.querySelectorAll("select").forEach((el,i)=>el.onchange=()=>{
          dirty();
          const code=g.projects[i].codes.find(x=>x.id===el.value);
          el.nextElementSibling.textContent=code?[code.definition,code.inclusion?"纳入　"+code.inclusion:"",code.exclusion?"排除　"+code.exclusion:""].filter(Boolean).join(" · ")||"没有填写定义，请另行核实。":"";
        });
        action(row,"remove",()=>{if(axes.children.length===1)throw new StudioProblem("至少保留一个比较维度。");row.remove();dirty();});
        dirty();
      }
      add();
      one(page,"another").onclick=add;
      one(page,"end").onclick=()=>choose("已结束本次比较。");
      action(page,"compare",async()=>{
        const rows=[...axes.children],n=++seq;
        const params={names:rows.map(r=>ctrl(r,"name").value.trim()),cases:g.projects.map((p,i)=>checked(page,"case-"+i)),
          columns:g.projects.map((p,i)=>rows.map(r=>ctrl(r,"code-"+i).value)),
          direct:ctrl(page,"direct").checked,formal:ctrl(page,"formal").checked,mapped:ctrl(page,"mapped").checked};
        if(params.names.some(x=>!x)||params.columns.some(row=>row.includes(""))||params.cases.some(row=>!row.length))throw new StudioProblem("请填写比较维度，在每个项目中选编码和至少一个案例。");
        if(!params.mapped)throw new StudioProblem("请核对每个项目的编码定义，再勾选确认。");
        result.innerHTML=note("正在核对所选项目的资料版本…");
        try{
          const report=await ctx.call("cross/compare",{ticket:g.ticket,...params});
          if(ctx.live()&&g===grant&&seq===n)show(report,result,g);
        }catch(e){if(ctx.live()&&grant===g)result.innerHTML=warn(issueMessage(e));}
      });
    }
    function show(report,box,g){
      const body={ticket:g.ticket,result:report.result};
      box.innerHTML=`<div class="ev-between"><h2>分项目结果</h2>${btn("export","导出统计 CSV","secondary")}</div>
        ${note("数字按各自范围去重，项目可能包含同一来源。未见编码不能推出没有这种现象。")}
        <div class="qs-projects">${report.projects.map(p=>`<section><h3>${esc(p.name)}</h3>
          <b>${p.matched} / ${p.total} 个案例有命中</b>${note(counts(p.counts))}
          ${note("另有 "+p.unassigned+" 条未归案例，"+p.excluded+" 条因版本或出处未计入。")}</section>`).join("")}</div>
        ${report.labels.map((name,j)=>`<h3>${esc(name)}</h3><div class="qs-projects">${report.projects.map((p,i)=>`<section>
          <b>${esc(p.name)}</b>${note(p.labels[j]+" · "+counts(p.totals[j]))}
          ${p.rows.map((row,n)=>`<div class="ev-between"><span>${esc(row.name)}</span>
          ${g.texts.includes(p.name)&&row.cells[j].counts.items?btn("detail-"+i+"-"+n+"-"+j,row.cells[j].counts.items+" 条 · 回看","secondary"):
              `<small>${esc(row.cells[j].empty||row.cells[j].counts.items+" 条摘录")}</small>`}</div>`).join("")}
        </section>`).join("")}</div>`).join("")}`;
      report.labels.forEach((name,column)=>report.projects.forEach((p,index)=>p.rows.forEach((x,row)=>{
        action(box,"detail-"+index+"-"+row+"-"+column,async()=>{
          const data=await ctx.call("cross/detail",{...body,index,row,column});
          if(!ctx.live()||grant!==g||!box.isConnected)return;
          read=ctx.dialog(p.name+" · "+x.name,note(name)+data.quotes.map(v=>`<blockquote class="qt-quote">${esc(v.text)}</blockquote>${note([v.source,v.edition,v.location,v.relation].join(" · "))}`).join(""),"",true);
        });
      })));
      action(box,"export",async()=>{
        if(await confirmAction("导出分项目统计？","包含项目名、维度名、本地编码及去重数字，不包含原句、案例名或私人备忘。","确认导出")&&grant===g)
          await download(ctx,"cross/export",body,"comparison.csv");
      });
      box.scrollIntoView({block:"nearest"});
    }
    choose();
  }
  window.CrossUI={mount};
})();
