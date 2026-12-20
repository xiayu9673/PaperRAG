/* Project-bound local downloads. Loading a file never commits an import. */
(() => {
  "use strict";
  const {btn,action,one,ctrl,post,stamp}=window.Qualitative.ui;
  const {checks,checked,pickItems,option,newDialog}=window.ResearchComparison.ui;
  const note=t=>`<p class="ev-note">${esc(t)}</p>`;
  const warn=t=>`<p class="ev-warn">${esc(t)}</p>`;
  const tick=(name,text)=>`<label class="qa-check"><input type="checkbox" name="${name}">${text}</label>`;
  const offsets=()=>`<label>文本位置口径<select name="offsets">
    <option value="exclusive">按字符 · 结束位置不计入（常用）</option><option value="inclusive">按字符 · 包含末字</option>
    <option value="utf16">按 UTF-16 · 结束位置不计入</option><option value="utf16-inclusive">按 UTF-16 · 包含末位</option>
    </select></label>`;
  const count=v=>v.codes+" 个编码 · "+v.sources+" 份正文 · "+v.selections+" 条选文 · "+v.assignments+" 次赋码 · "+v.cases+" 个案例";
  function codeList(cat,all=false,groups=false){
    const codes=cat.codes.filter(x=>groups||!x.category);
    return `<div class="qs-picker"><div class="qa-row">
      <input class="qa-search" type="search" aria-label="搜索编码名称" placeholder="搜索编码名称">
      ${btn("all-codes","勾选当前结果")}${btn("clear-codes","全部清空")}<small role="status"></small></div>
      <div class="qa-row">${checks(codes,"codes",all?codes.map(x=>x.id):[],c=>cat.paths.get(c.id)+(c.category?" · 分组":""))}</div></div>`;
  }
  function bindCodes(d){
    const picker=d.querySelector(".qs-picker"),input=picker.querySelector("input[type=search]");
    const codes=[...picker.querySelectorAll('[name="codes"]')];
    function update(){
      for(const el of codes)el.parentElement.hidden=!el.parentElement.textContent.toLocaleLowerCase().includes(input.value.trim().toLocaleLowerCase());
      picker.querySelector("small").textContent="已选 "+codes.filter(el=>el.checked).length+" 个编码";
    }
    input.oninput=picker.onchange=update;
    one(d,"all-codes").onclick=()=>{for(const el of codes)if(!el.parentElement.hidden)el.checked=true;update();};
    one(d,"clear-codes").onclick=()=>{for(const el of codes)el.checked=false;update();};
    update();
  }
  function payload(input,limit=24){
    const file=input.files[0];
    if(!file)throw new StudioProblem("请先选择文件。");
    if(!file.size||file.size>limit*1024*1024)throw new StudioProblem("请选择非空文件，最多 "+limit+" MB。");
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result.split(",")[1]);
      reader.onerror=()=>reject(new StudioProblem("读不到这份文件，请检查文件是否已下载到本机。"));
      reader.readAsDataURL(file);
    });
  }
  async function download(ctx,action,body,fallback){
    let r;
    try{
      r=await fetch("/api/evidence/qa/"+action,{method:"POST",signal:ctx.signal,
        headers:{"Content-Type":"application/json","X-PaperRAG-Library":document.documentElement.dataset.library},
        body:JSON.stringify({...ctx.env.scope,serial:ctx.env.cat.serial,...body,confirmed:true})});
    }catch{throw new StudioProblem("工作台当前不可用，请重新核对后再试。");}
    if(!r.ok)throw requestError(await r.json().catch(()=>null),"POST");
    const blob=await r.blob();
    if(!ctx.live())return;
    const link=document.createElement("a");
    link.download=r.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1]||fallback;
    link.href=URL.createObjectURL(blob);document.body.append(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    toast("已生成文件，请在保存窗口或下载记录中查看。");
  }
  function overview(v){
    return `<p><b>${count(v)}</b>${v.characters?" · "+v.characters+" 字":""}</p>
      ${v.created!=null?note("新建 "+v.created+" 个编码，复用 "+v.reused+" 个已有编码。已有定义和赋码保留。"):""}
      ${v.renames?.length?warn("发生同名或标识冲突，将另存为新码。"+v.renames.slice(0,20).map(([a,b])=>a+" → "+b).join("、")):""}
      ${v.caseRenames?.length?warn("同名案例另存　"+v.caseRenames.map(x=>x.join(" → ")).join("、")):""}
      ${Object.keys(v.losses).length?`<details open><summary>差异清单</summary>
      ${Object.entries(v.losses).map(([k,n])=>note(k+" · "+n)).join("")}</details>`:""}
      ${v.labels.length?`<details><summary>编码与说明 · 展示前 ${v.labels.length} 个</summary>${v.labels.map(x=>`<p><b>${esc(x.name)}</b>${x.category?"（分组）":""}　${esc(x.definition)}</p>`).join("")}</details>`:""}
      ${v.examples.length?`<details open><summary>选文核对 · 展示前 ${v.examples.length} 条</summary>${v.examples.map(x=>`<div class="qs-sample"><small class="ev-note">${esc(x.name)} · 第 ${x.start+1} 至 ${x.stop} 字</small><p>${esc(x.quote)}${x.stop-x.start>180?"…":""}</p></div>`).join("")}</details>`:""}`;
  }
  function exportForm(ctx,format){
    const project=format==="qdpx",cat=ctx.env.cat;
    const d=ctx.dialog(project?"导出 REFI-QDA Project":"导出 REFI-QDA Codebook",`
      <details ${!project?"open":""}><summary>交换的项目码本 · 默认包含全部可用码</summary>
        <div class="qa-row">${codeList(cat,true,true)}</div></details>
      ${tick("extras","在说明中附上纳入和排除条件、示例及状态")}
      ${note("默认保留名称、层级、标识和定义。附加示例可能包含原话。")}
      ${project?`<b>要带走的摘录</b><div class="qc-source"></div>
        ${tick("full","改为附上所选资料的整份解析正文，包括未选段落")}
        ${tick("titles","保留资料题名（可能含身份信息）")}
        <div class="qc-pair"><label>案例<select name="cases"><option value="none">不附案例</option>
        <option value="alias">案例代号与选文关联</option><option value="names">案例名称与选文关联</option></select></label>${offsets()}</div>
        ${note("默认只带所选原句及有效赋码。整份正文限文本、转录与网页正文。所选文字不会自动换成脱敏副本。原始音频、附件、私人备忘和助手意见不导出。") }`:""}`,btn("preview","预览导出范围","primary"),true);
    bindCodes(d);
    const read=project?pickItems(d.querySelector(".qc-source"),cat,[],false):()=>[];
    action(d,"preview",async()=>{
      const on=k=>!!ctrl(d,k)?.checked;
      const spec={format,codes:checked(d,"codes"),extras:on("extras"),items:read(),titles:on("titles"),full:on("full"),
        cases:ctrl(d,"cases")?.value||"none",offsets:ctrl(d,"offsets")?.value||"exclusive"};
      const v=await ctx.call("exchange/export-preview",spec);
      if(!d.open||!ctx.live())return;
      const pr=ctx.dialog("确认导出",`${spec.full?warn("将附上整份解析正文，包含未选中的文字。"):""}
        ${spec.extras||spec.titles||spec.cases==="names"?warn("已选择附加说明、题名或案例名称，请检查是否包含个人信息。"):""}
        ${note("文件不加密。确认有权共享这些材料后再交给他人。")}
        ${overview(v)}`,btn("generate","确认下载 ."+format,"primary"),true);
      action(pr,"generate",async()=>{
        await download(ctx,"exchange/export",{ticket:v.ticket},"PaperRAG."+format);pr.close();d.close();
      });
    });
  }
  function importForm(ctx){
    const d=ctx.dialog("导入 REFI-QDA 文件",`<label>本机文件<input type="file" name="source" accept=".qdc,.qdpx"></label>
      ${note("支持 .qdc 与 .qdpx，单包最多 24 MB。只处理内置纯文本和选文，不访问外部路径。")}
      <div class="qs-offsets" hidden>${offsets()}${note("如果原句少字或多字，请换口径重新预览。")}</div>
      ${tick("reuse","同级同名且定义、条件和示例相同，允许复用不同标识的本地码")}
      ${note("同一标识且内容相同会复用。其余冲突另存，不覆盖本机记录。QDPX 会在当前项目新建文本副本。") }`,
      btn("preview","读取并预览","primary"));
    const picker=ctrl(d,"source");
    picker.onchange=()=>d.querySelector(".qs-offsets").hidden=!picker.files[0]?.name.toLowerCase().endsWith(".qdpx");
    action(d,"preview",async()=>{
      const format=picker.files[0]?.name.split(".").at(-1).toLowerCase();
      if(!["qdpx","qdc"].includes(format))throw new StudioProblem("请选 .qdc 码本或 .qdpx 项目。");
      const content=await payload(picker);
      const v=await ctx.call("exchange/preview",{format,payload:content,reuse:ctrl(d,"reuse").checked,offsets:ctrl(d,"offsets").value});
      if(!d.open||!ctx.live())return;
      const pr=ctx.dialog("核对导入范围",`<strong>${esc(ctx.env.scope.project||"当前分析空间")}</strong>
        ${v.sources?note("将新建 "+v.sources+" 份独立的纯文本副本。原件和已有赋码不会改动。请检查选文的起止位置。"):""}
        ${overview(v)}`,btn("commit","确认导入","primary"),true);
      action(pr,"commit",async()=>{
        const r=await ctx.call("exchange/import",{ticket:v.ticket,payload:content,confirmed:true});
        pr.close();d.close();ctx.env.exchangeNotice="已导入　"+count(r)+(r.sources?"。需要全文检索时请增量同步。":"");
        ctx.env.refresh();
      });
    });
  }
  async function files(ctx){
    const {page,env}=ctx;
    page.innerHTML=`<div class="qs-sheet">
      <div class="ev-between"><h2>交换研究文件</h2>${btn("import","导入文件","primary")}</div>
      ${note("先预览，再确认。交换文件不能替代完整备份，默认不附私人备忘、音频或身份对照。")}
      <section class="qs-file"><div><h3>REFI-QDA Codebook　.qdc</h3>${note("交换编码名称、层级和定义。可逐项选择，自动带上必要的上级编码。")}</div>${btn("qdc","导出码本","secondary")}</section>
      <section class="qs-file"><div><h3>REFI-QDA Project　.qdpx</h3>${note("交换内置文本、选文和赋码，可附案例关联。导入前查看不保留的内容。")}</div>${btn("qdpx","导出文本项目","secondary")}</section>
      <div class="qs-history" role="status"></div></div>`;
    action(page,"import",()=>importForm(ctx));
    action(page,"qdc",()=>exportForm(ctx,"qdc"));
    action(page,"qdpx",()=>exportForm(ctx,"qdpx"));
    if(!env.cat.codes.length){one(page,"qdc").disabled=true;one(page,"qdpx").disabled=true;
      one(page,"qdc").parentElement.querySelector("p").textContent="请先新建编码或导入码本。";}
    if(!env.cat.items.length||!env.scope.project){one(page,"qdpx").disabled=true;
      one(page,"qdpx").parentElement.querySelector("p").textContent="请选择一手资料项目并保存摘录后再导出。";}
    const r=await ctx.call("exchange/imports",{});
    if(ctx.live()&&r.rows.length)page.querySelector(".qs-history").innerHTML=`<h3>本项目的导入记录</h3>
      ${r.rows.map(x=>`<details><summary>${esc(stamp(x.stamp))} · ${count(x)}</summary>${note("复用编码 "+x.reused+" 个")}
      ${Object.entries(x.losses).map(([kind,n])=>note(kind+" · "+n)).join("")}</details>`).join("")}`;
  }
  function mount(env,signal){
    const {host,cat,scope}=env;
    const modes={files:"文件交换",panel:"独立编码",cross:"跨项目比较"},mode=env.exchangeMode||"files";
    host.innerHTML=`<div class="qt-bar"><nav class="qc-nav" aria-label="交换与协作">
      ${Object.entries(modes).map(([id,label])=>`<button data-share="${id}" aria-pressed="${mode===id}">${label}</button>`).join("")}</nav>
      <span role="status" class="ev-note">${esc(env.exchangeNotice||"")}</span></div><div class="qs-host"></div>`;
    env.exchangeNotice="";
    const page=host.querySelector(".qs-host"),modals=new Set();
    const ctx={env,page,signal,live:()=>page.isConnected&&!signal.aborted,dialog:(...args)=>{
      const d=newDialog(...args);
      d.classList.add("qs-dialog");modals.add(d);d.addEventListener("close",()=>modals.delete(d),{once:true});
      return d;
    },call:(k,body)=>post(scope,k,{...body,serial:cat.serial},signal)};
    signal.addEventListener("abort",()=>{for(const d of modals)if(d.open)d.close();},{once:true});
    host.querySelectorAll("[data-share]").forEach(b=>b.onclick=()=>{env.exchangeMode=b.dataset.share;env.refresh();});
    const run=mode==="files"?files:mode==="panel"?window.IndependentUI.mount:window.CrossUI.mount;
    run(ctx).catch(e=>{
      if(!ctx.live())return;
      page.innerHTML=`<p role="alert">${esc(issueMessage(e))}</p>${btn("retry","重新读取","secondary")}`;
      one(page,"retry").onclick=env.refresh;
    });
  }
  window.ExchangeUI={mount,download,payload,note,warn,codeList,tick,bindCodes};
})();
