/* Paper-level handoff. The browser never stores a grant or a manuscript in persistent storage. */
(() => {
  "use strict";
  const labels={accepted:"已确认",ai_proposed:"待核对",rejected:"已退回",withdrawn:"已撤回",
    deferred:"暂缓",superseded:"旧版",needs_recheck:"依据需重核",fact:"事实",claim:"论点",
    counter:"反例",mapping:"稿件依据",checkpoint:"阶段交接",entity_rule:"匿名规则",paraphrase:"转述",
    question:"研究问题",disagreement:"分歧",memo:"复算备忘",listen:"待听词项",
    verified:"已核原句",range:"已定位区间",source:"已找到来源",unresolved:"待关联",
    located:"已定位",review:"需复核",ambiguous:"多处可能对应",missing:"未定位"};
  const label=key=>Object.hasOwn(labels,key)?labels[key]:"待核对";
  const roles=["支持","反例","限定","待核","背景","可并存"];
  const button=(id,name,kind="secondary")=>`<button type="button" id="paper-${id}" class="btn btn-sm btn-${kind}">${name}</button>`;
  const option=(value,title,current)=>`<option value="${esc(value)}"${value===current?" selected":""}>${esc(title)}</option>`;
  const join=parts=>esc(parts.filter(Boolean).join(" · "));
  const position=x=>join([x.work, x.paragraph && (/^\d+$/.test(x.paragraph)?`第 ${x.paragraph} 段`:x.paragraph),x.note_id && "注 "+x.note_id]);
  const origin=x=>join([x.file,x.line && "第 "+x.line+(/\.docx$/i.test(x.file)?" 段":" 行")]);
  const roleMenu=role=>roles.map(x=>option(x,x,role||"待核")).join("");
  const edition=ref=>ref.edition==="original" && !ref.segment_id?"原稿":window.EvidenceUI.editions[ref.edition]||"";
  function leads(items=[]){
    return items.map(x=>{
      const source=join([label(x.status),x.source_key,x.relative_path,
        edition({edition:x.current_edition||x.edition,segment_id:x.segment_id}),x.version_label,x.role]);
      const loc=join([x.page&&"文件第 "+x.page+" 页",x.printed_page&&"印刷第 "+x.printed_page+" 页",
        x.line_range&&"行号 "+x.line_range,x.time,x.basis,x.range,x.location||x.segment_id]);
      return `<p class="paper-hint">${source}　${loc}　${esc(x.note)}</p>
        ${x.quote?`<p>${x.status==="verified"?"已核原句":"底稿引文，待核"}　${esc(x.quote)}</p>`:""}`;
    }).join("");
  }
  function download(text,name){
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([text],{type:"text/markdown;charset=utf-8"}));
    a.download=name; a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),2000);
  }
  function readData(file){
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(String(reader.result).split(",")[1]||"");
      reader.onerror=()=>reject(new StudioProblem("未能读取文件，请重新选择。"));
      reader.readAsDataURL(file);
    });
  }
  async function read(file){
    if(!file || !/\.(docx|md)$/i.test(file.name) || file.size>16*1024**2)
      throw new StudioProblem("请选择 16 MB 以内的 Word 或 Markdown 稿件。");
    return {suffix:file.name.toLowerCase().endsWith(".md")?".md":".docx",data:await readData(file)};
  }
  function open(scope,title,refreshEvidence){
    const d=window.EvidenceUI.dialog("论文研究 / "+title,"",button("close","关闭","ghost"));
    d.classList.add("paper-research");
    // Some WebKit versions retain the initial vw size of an already-open
    // top-layer dialog. Refit without closing the dialog or discarding edits.
    const fitViewport = () => {
      const width = Math.min(window.innerWidth, document.documentElement.clientWidth);
      if (width > 0) d.style.setProperty("--paper-width-limit", Math.floor(width * 0.94) + "px");
    };
    fitViewport();
    window.addEventListener("resize", fitViewport);
    const viewportObserver = typeof ResizeObserver === "function" ? new ResizeObserver(fitViewport) : null;
    viewportObserver?.observe(document.documentElement);
    d.addEventListener("close", () => {
      window.removeEventListener("resize", fitViewport);
      viewportObserver?.disconnect();
    }, {once:true});
    const el=id=>d.querySelector("#paper-"+id);
    const body=d.querySelector(".ev-dialog-body"), error=d.querySelector(".ev-error");
    const send=(name,params={})=>api("/api/evidence/research/"+name,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...scope,...params})
    });
    let selected="", state=null, brief=null, report=null, sequence=0;
    const fail=e=>{if(d.open)error.textContent=issueMessage(e)||"操作未完成，请刷新后重试。";};
    function bind(id,fn,pending=""){
      const b=typeof id==="string"?el(id):id;
      if(!b)return;
      b.onclick=async()=>{
        if(body.inert||b.disabled)return;
        error.textContent="";
        const text=b.textContent;
        b.disabled=true;
        if(pending){body.inert=true;b.textContent=pending;}
        try{await fn();}catch(e){fail(e);}finally{
          if(pending){body.inert=false;b.textContent=text;}
          b.disabled=false;
        }
      };
    }
    el("close").onclick=()=>d.close();
    const status=text=>{if(el("message"))el("message").textContent=text;};
    async function load(message=""){
      const seq=++sequence;
      const current=await send("open");
      if(seq!==sequence||!d.open)return;
      const id=current.books.some(x=>x.id===selected)?selected:current.books[0]?.id||"";
      const details=id?await send("brief",{book:id}):null;
      if(seq!==sequence||!d.open)return;
      if(selected!==id)report=null;
      state=current;
      selected=id;
      brief=details; render(); status(message);
    }
    function newBook(){
      ++sequence;
      body.innerHTML=`<label>论文或案例名称<input id="paper-name" maxlength="160" required></label>
        <label>核心研究问题<textarea id="paper-question" rows="3" maxlength="1600"></textarea></label>
        <label>配套稿件（选填，每行一个）<textarea id="paper-works" rows="3" placeholder="案例正文&#10;分析报告&#10;调研报告"></textarea></label>
        <div class="paper-tools">${button("create","保存研究本","primary")}${selected?button("back","返回","ghost"):""}</div>`;
      el("name").focus();
      bind("back",()=>load());
      bind("create",async()=>{
        const title=el("name").value.trim();
        if(!title)throw new StudioProblem("请填写论文或案例名称。");
        const x=await send("create",{title,question:el("question").value,
          works:el("works").value.split("\n").map(x=>x.trim()).filter(Boolean)});
        selected=x.id;report=null;
        await load("研究本已保存。");
      },"正在保存…");
    }
    const target=()=>`项目「${esc(title)}」 · 研究本「${esc(brief.notebook.title)}」`;
    function importPanel(){
      const batches=brief.batches||[];
      return `<details id="paper-import"><summary>导入历史研究底稿${batches.length?" · "+batches.length+" 批":""}</summary>
        <p class="paper-hint">${target()}</p>
        <p class="paper-hint">可同时选 Markdown、CSV、TSV、JSON，附 Word 对照稿。仅在本机预览，底稿不作为原始资料入库。采纳前请先检查身份线索，获授权的研究助手可以查看已采纳的判断。</p>
        <label>底稿与对照稿<input type="file" multiple id="paper-files" accept=".md,.markdown,.csv,.tsv,.json,.docx"></label>
        <div class="paper-tools">${button("preview","本机预览")}<span id="paper-file-count" class="paper-hint">最多 40 份，每份不超过 16 MB，合计不超过 24 MB。</span></div>
        <div id="paper-preview-result"></div>
        <div id="paper-batches">${batches.map((b,i)=>`<details><summary>${esc(new Date(b.stamp).toLocaleString())} · 本批现有 ${b.count} 条，保护 ${b.protected} 条</summary>
          <p class="paper-hint">${join([...new Set(brief.entries.filter(x=>x.origin?.batch===b.batch).map(x=>x.origin.file))])}</p>
          <p class="paper-hint">${target()} · 只移除本批新增且未经人工处理的候选。原有摘录和已处理记录保留。需要恢复时请重新选择底稿导入。</p>
          ${b.count>b.protected?`<label class="ev-toggle"><input type="checkbox" data-undo-check="${i}">确认移除本批未处理的 ${b.count-b.protected} 条候选</label>
          <button type="button" class="btn btn-sm btn-danger" data-undo="${i}" disabled>撤销本批导入</button>`:""}</details>`).join("")}</div>
      </details>`;
    }
    function previewView({counts:c,warnings,rows}){
      return `<p role="status">已预检 ${c.files} 份文件，提取 ${c.rows} 条候选、${c.citations} 次引注，去重后 ${c.unique_ranges} 处区间，匹配 ${c.mapped_sources} 份来源，${c.unresolved} 处待关联。</p>
        ${warnings.length?`<details><summary>查看 ${warnings.length} 条预检提示</summary>${warnings.map(w=>`<p class="ev-warn">${esc(w)}</p>`).join("")}</details>`:""}
        ${rows.length?`<div class="paper-tools">${button("select-new","选择未导入项","ghost")}${button("clear","清空选择","ghost")}</div>
        <div class="paper-preview-list" tabindex="0" role="group" aria-label="选择导入条目">${rows.map((x,i)=>`<article>
          <label class="ev-toggle"><input type="checkbox" data-import-row="${i}">${esc(x.title)}</label>
          <div class="paper-hint">${join([x.duplicate?"已记录":null,label(x.kind),x.locators?.length?label(x.status):"未附来源"])}　${origin(x)}　${position(x.work===x.file?{...x,work:"",paragraph:String(x.paragraph)===String(x.line)?"":x.paragraph}:x)}</div>
          <p>${esc(x.statement)}</p>
          ${x.excerpt && x.excerpt!==x.statement?`<p class="paper-old">稿件转述　${esc(x.excerpt)}</p>`:""}
          ${x.note_text?`<p class="paper-hint">注释　${esc(x.note_text)}</p>`:""}
          ${x.word_paragraph?`<p class="paper-hint">Word 对照稿第 ${esc(x.word_paragraph)} 段${x.table?"（表格）":""}</p>`:""}
          ${leads(x.locators)}
        </article>`).join("")}</div>
        <p class="paper-hint">${target()} · 仅存为候选，找到位置的线索仍需逐条核对。</p>
        <div class="paper-tools">${button("commit","确认导入所选项","primary")}<span id="paper-selected" role="status"></span></div>`:"<p>没有可导入的候选，请检查底稿与预检提示。</p>"}`;
    }
    async function previewFiles(retryIds){
      const input=el("files"), result=el("preview-result");
      const chosen=Array.from(input.files), files=[];
      if(!chosen.length||chosen.length>40||chosen.some(f=>f.size>16*1024**2)||chosen.reduce((total,f)=>total+f.size,0)>24*1024**2)
        throw new StudioProblem("请选择 1 至 40 份文件，单份不超过 16 MB，合计不超过 24 MB。");
      if(chosen.some(f=>!/\.(md|markdown|csv|tsv|json|docx)$/i.test(f.name)))
        throw new StudioProblem("请使用 Markdown、CSV、TSV 或 JSON 底稿和 DOCX 对照稿。");
      result.replaceChildren();
      for(const f of chosen){
        if(!d.open)return;
        files.push({name:f.name,data:await readData(f)});
      }
      if(!d.open)return;
      const preview=await send("import-preview",{book:selected,files});
      if(!d.open)return;
      result.innerHTML=previewView(preview);
      if(!preview.rows.length)return;
      const boxes=[...result.querySelectorAll("[data-import-row]")];
      const selection=()=>boxes.filter(b=>b.checked).map(b=>preview.rows[b.dataset.importRow].id);
      function update(){
        const n=selection().length;
        el("selected").textContent=`已选 ${n} / ${boxes.length} 条`;
        el("commit").disabled=!n;
      }
      boxes.forEach(b=>b.onchange=update);
      if(retryIds)boxes.forEach((b,i)=>b.checked=!preview.rows[i].duplicate && retryIds.has(preview.rows[i].id));
      bind("select-new",()=>{boxes.forEach((b,i)=>b.checked=!preview.rows[i].duplicate);update();});
      bind("clear",()=>{boxes.forEach(b=>b.checked=false);update();});
      update();
      bind("commit",async()=>{
        const ids=selection();
        if(!ids.length)return;
        const r=await send("import-commit",{book:selected,ticket:preview.ticket,ids,confirmed:true});
        const filesToRetry=input.files;
        const summary=`导入结果　新增 ${r.added}，复用 ${r.reused}，跳过 ${r.skipped}，失败 ${r.failed}。`;
        await load(summary);
        if(!d.open)return;
        el("import").open=true;
        const output=el("preview-result");
        output.innerHTML=(r.errors||[]).map(s=>`<p class="ev-warn">${esc(s)}</p>`).join("");
        if(r.failed){
          output.insertAdjacentHTML("beforeend",`<p>重新预检时，只勾选上次选择且尚未导入的条目。请核对后再提交。</p>${button("retry-import","重新预检并选择未完成项")}`);
          bind("retry-import",async()=>{
            el("files").files=filesToRetry;
            el("files").onchange();
            status("正在重新预检底稿…");
            try{await previewFiles(new Set(ids));}finally{status("");}
          },"正在预检底稿…");
        }
      },"正在复查来源并导入…");
    }
    function bindImport(){
      const input=el("files"), result=el("preview-result");
      input.onchange=()=>{
        error.textContent="";
        result.replaceChildren();
        el("file-count").textContent=Array.from(input.files,f=>f.name).join("、");
      };
      bind("preview",()=>previewFiles(),"正在预检底稿…");
      el("batches").querySelectorAll("[data-undo]").forEach(b=>{
        const box=b.parentElement.querySelector("[data-undo-check]");
        box.onchange=()=>b.disabled=!box.checked;
        bind(b,async()=>{
          if(!box.checked)return;
          const batch=brief.batches[b.dataset.undo].batch;
          const r=await send("import-undo",{book:selected,batch,confirmed:true});
          await load(`已撤销 ${r.removed} 条，保留 ${r.protected} 条已保护记录。`);
          if(d.open)el("import").open=true;
        },"正在撤销…");
      });
    }
    function proposalFields(x={},suffix=""){
      const topics=brief.topics||[], available=brief.evidence||[];
      return `<label>标题<input id="paper-title${suffix}" maxlength="180" value="${esc(x.title)}" required></label>
        <label>判断与理由<textarea id="paper-statement${suffix}" maxlength="3000" rows="3" required>${esc(x.statement)}</textarea></label>
        ${topics.length?`<label>研究问题或论点<select id="paper-topic${suffix}">${option("","暂不归类")}${topics.map(t=>option(t.id,t.title,x.topic_id)).join("")}</select></label>`:""}
        ${(x.references||[]).map((r,n)=>`<label class="paper-role"><span>依据 ${n+1}　${esc(r.quote)}</span>
          <select aria-label="依据 ${n+1} 用途" id="paper-role${suffix}-${n}">${roleMenu(r.role)}</select></label>`).join("")}
        ${brief.evidence_cursor?`<div class="paper-tools" data-evidence-more><span class="paper-hint">本次列出 ${available.length} / ${brief.evidence_total} 条摘录。</span>${button("more"+suffix,"再看 50 条摘录","ghost")}</div>`:""}
        ${!available.length?`<p id="paper-empty${suffix}" class="paper-hint">本项目还没有摘录。可在研究证据或阅读器中先保存原句。</p>`:""}
        <div id="paper-picker${suffix}" ${available.length?"":"hidden"}><div class="paper-tools">
          <select id="paper-pick${suffix}" aria-label="已有摘录">${option("","选择本项目已有摘录")}${available.map(r=>
            `<option value="${esc(r.id)}" ${r.valid?"":"disabled"}>${join([r.valid?null:"需复核",r.title,r.location,r.quote?.slice(0,45)])}</option>`).join("")}</select>
          <select id="paper-role${suffix}" aria-label="新摘录用途">${roleMenu("支持")}</select>
          ${button("add"+suffix,"添加依据")}</div>
          <p class="paper-hint" id="paper-quote${suffix}"></p><div id="paper-added${suffix}"></div></div>`;
    }
    function picker(x={},suffix=""){
      const pick=el("pick"+suffix), list=el("added"+suffix);
      const evidence=()=>list?Array.from(list.children,row=>({id:row.dataset.item,role:row.querySelector("select").value})):[];
      if(pick){
        bind("more"+suffix,async()=>{
          const previous=brief;
          const page=await send("evidence-page",{book:selected,cursor:brief.evidence_cursor});
          if(!d.open||previous!==brief)return;
          brief.evidence_cursor=page.next_cursor;
          for(const row of page.evidence){
            if(brief.evidence.some(e=>e.id===row.id))continue;
            brief.evidence.push(row);
            for(const field of body.querySelectorAll('select[id^="paper-pick"]')){
              const option=new Option([row.valid?"":"需复核",row.title,row.location,row.quote?.slice(0,45)].filter(Boolean).join(" · "),row.id);
              option.disabled=!row.valid;
              field.add(option);
            }
          }
          body.querySelectorAll("[data-evidence-more]").forEach(panel=>{
            if(!page.next_cursor)panel.remove();
            else panel.querySelector("span").textContent="本次列出 "+brief.evidence.length+" / "+page.total+" 条摘录。";
          });
        },"正在核对摘录…");
        const current=()=>brief.evidence.find(r=>r.id===pick.value);
        pick.onchange=()=>el("quote"+suffix).textContent=current()?.quote||"";
        bind("add"+suffix,()=>{
          const r=current(), role=el("role"+suffix).value;
          if(!r?.valid)throw new StudioProblem("请选择一条有效摘录。");
          if((x.references||[]).some((ref,n)=>(ref.evidence_id||ref.linked_id)===r.id && el("role"+suffix+"-"+n).value===role)
             ||evidence().some(ref=>ref.id===r.id && ref.role===role))
            throw new StudioProblem("已添加这条摘录和用途。");
          if((x.references?.length||0)+evidence().length>=20)throw new StudioProblem("每条判断最多关联 20 处原句。");
          const row=document.createElement("div");
          row.dataset.item=r.id;
          row.className="paper-role paper-reference";
          row.innerHTML=`<span><span data-exact>${esc(r.quote)}</span><br><span class="paper-hint">${join([r.title,r.location])}</span></span>
            <select aria-label="已添加摘录用途">${roleMenu(role)}</select>
            <button type="button" class="btn btn-sm btn-ghost">移除</button>`;
          row.querySelector("button").onclick=()=>{row.remove();pick.focus();};
          list.append(row);
          pick.value="";pick.onchange();pick.focus();
        });
      }
      return ()=>{
        const title=el("title"+suffix).value.trim(), statement=el("statement"+suffix).value.trim();
        if(!title||!statement)throw new StudioProblem("请填写标题和判断理由。");
        if(pick?.value)throw new StudioProblem("请点击「添加依据」，或取消选择这条摘录。");
        return {title,statement,topic_id:el("topic"+suffix)?.value??x.topic_id??"",evidence:evidence()};
      };
    }
    function composePanel(){
      const works=brief.notebook.works;
      return `<details id="paper-compose"><summary>用已有摘录记录转述</summary>
        <div class="paper-form">
          <p class="paper-hint">把一段匿名转述与支持材料、反例和限定条件一起保存。原句留在摘录中，转述可用于核对稿件。</p>
          <div class="paper-fields">
            ${works.length?`<label>配套稿件<select id="paper-use-work">${option("","暂不指定")}${works.map(w=>option(w,w)).join("")}</select></label>`:""}
            <label>段号（选填）<input id="paper-paragraph" maxlength="120" placeholder="如 12"></label>
            <label>注号（选填）<input id="paper-note" maxlength="80" placeholder="脚注或尾注"></label>
          </div>
          <label>稿件中的匿名转述（选填）<textarea id="paper-excerpt" maxlength="3000" rows="2"></textarea></label>
          ${proposalFields()}
          <div>${button("propose","保存为待核对项","primary")}</div>
        </div>
      </details>`;
    }
    function bindCompose(){
      const values=picker();
      let previous="", request="";
      bind("propose",async()=>{
        const data={...values(),excerpt:el("excerpt").value.trim(),paragraph:el("paragraph").value.trim(),
          note_id:el("note").value.trim(),work:el("use-work")?.value||""};
        if(!data.evidence.length)throw new StudioProblem("请先添加至少一条已有摘录。");
        const content=JSON.stringify(data);
        if(previous!==content){previous=content;request=crypto.randomUUID();}
        await send("propose",{book:selected,kind:"paraphrase",data,request_id:request});
        el("compose")?.remove();
        await load("转述已保存，待核对。");
      },"正在核对依据…");
    }
    function issueNotes(issues){
      const reasons=new Set(issues.map(x=>x.reason));
      const out=[];
      if(reasons.delete("working_draft"))out.push("作者成果仅供写作对照，请另核原始出处。原有判断已保留。");
      if(reasons.delete("pending_index"))out.push("检索索引还没准备好。请同步知识库，确认稿可在批量发布中更新检索。");
      if(reasons.delete("needs_recheck"))out.push("旧记录不足以判断原文是否变化，请核对原稿和引用位置。");
      if(reasons.delete("stale"))out.push("原稿、版本或引用位置已不匹配，请重新核对。");
      if(reasons.size)out.push("还有依据未能核实，请查看对应原件和稿本。");
      return out.map(note=>`<p class="paper-hint">${note}</p>`).join("");
    }
    function reference(x,i,r,n){
      const key=i+"-"+n, stale=x.issues.some(v=>v.number===n+1);
      const source=join([edition(r),r.relative_path,r.location||r.segment_id,r.page&&"文件第 "+r.page+" 页"]);
      return `<section class="paper-reference">
        <div class="paper-tools"><b class="ev-role" data-use="${esc(r.role)}">${n+1} · ${esc(r.role||"待核")}</b>
          <span class="paper-hint">${r.evidence_id?"已有摘录 · ":""}${source}</span></div>
        <p>${esc(r.quote)}</p>
        ${stale?'<span class="ev-warn">此处依据需重新核对</span>':`<div class="paper-tools">
          ${button("context-"+key,"查看原文上下文","ghost")}
          ${r.kb==="primary" && r.segment_id?button("listen-"+key,"对照与回听","ghost"):""}</div>`}
        <div id="paper-source-${key}" class="paper-context" hidden></div>
      </section>`;
    }
    function mayShare(x){
      return x.decision_id&&x.kind!=="entity_rule"&&!x.replaced_by&&(!x.origin||x.decision==="accepted");
    }
    function explanation(x,i){
      if(!mayShare(x))return "";
      return `<details class="pl-note"><summary>学术取舍说明${x.public_note?"（已留存）":""}</summary>
        <p class="paper-hint">另写给接手者的说明，不会复制私人理由。保存后仅留在本机，每次授权需单独勾选。请去掉不宜分享的身份信息。</p>
        <label>为什么做这个决定<textarea id="paper-why-${i}" rows="2" maxlength="1200">${esc(x.public_note?.summary||"")}</textarea></label>
        <label>什么证据会改变判断（选填）<textarea id="paper-condition-${i}" rows="2" maxlength="600">${esc(x.public_note?.condition||"")}</textarea></label>
        <div class="paper-tools">${button("note-save-"+i,"保存说明")}
        ${x.public_note?button("note-remove-"+i,"删除说明","ghost"):""}</div></details>`;
    }
    function shareChoices(){
      const rows=brief.entries.filter(x=>mayShare(x)&&x.public_note&&!x.issues.length);
      if(!rows.length)return "";
      return `<details><summary>本次分享学术取舍（选填）</summary>
        <p class="paper-hint">只分享勾选的说明。重新授权需重新选择。历史项要在助手主动查看历史时才会出现，已交付内容无法收回。</p>
        <div class="pl-share">${rows.map(row=>`<label class="ev-toggle">
            <input type="checkbox" value="${row.public_note.id}" data-grant-note>
            <span><b>${esc(row.title)}</b> · ${label(row.state)}<br>${esc(row.public_note.summary)}
            ${row.public_note.condition?"<br>改判条件　"+esc(row.public_note.condition):""}</span></label>`).join("")}</div></details>`;
    }
    function savedLinks(x,i){
      return (x.paper_links||[]).map((p,j)=>`<div class="pl-association">
        <p class="paper-hint">${p.current?"登记位置":"原决定已变"}　${position(p)}　依据 ${p.numbers.join("、")}　稿件 ${esc(p.version.slice(0,8))}</p>
        <p>${esc(p.excerpt)}</p>
        ${button("unlink-"+i+"-"+j,"解除这处关联","ghost")}</div>`).join("");
    }
    function entry(x,i){
      const topic=brief.topics?.find(t=>t.id===x.topic_id)?.title;
      const prior=x.supersedes&&brief.entries.find(e=>e.id===x.supersedes);
      const change=x.replacement_blocked?"这条记录与原记录用途不同，原判断仍保留。":
        !prior||x.replaced_by?"":x.decision==="accepted"?
        "已替换《"+prior.title+"》。撤回这条决定后，原条目将按原状态重新显示。":
        "若采用此项，《"+prior.title+"》将转为旧版，原文与决定仍保留。";
      return `<article data-entry="${i}" tabindex="-1">
        <div class="paper-hint">${join([label(x.kind),label(x.state),topic])}　${position(x)}</div>
        <strong>${esc(x.title)}</strong><p>${esc(x.statement)}</p>
        ${change?`<p class="ev-warn" data-replacement>${esc(change)}</p>`:""}
        ${x.origin?`<p class="paper-hint">底稿　${origin(x.origin)}　${join([x.origin.chapter,x.origin.topic,x.origin.word_paragraph&&"Word 对照稿第 "+x.origin.word_paragraph+" 段",x.origin.table&&"表格"])}</p>`:""}
        ${x.origin?.note_text?`<p class="paper-hint">原注释　${esc(x.origin.note_text)}</p>`:""}
        ${x.excerpt && x.excerpt!==x.statement?`<p>稿件转述　${esc(x.excerpt)}</p>`:""}
        ${x.scope_limit?`<p>适用范围　${esc(x.scope_limit)}</p>`:""}
        ${x.next_step?`<p>下一步　${esc(x.next_step)}</p>`:""}
        ${issueNotes(x.issues)}
        ${savedLinks(x,i)}
        ${explanation(x,i)}
        ${x.revision_links?.length?`<p class="paper-hint">已按原稿和原句位置复核 ${x.revision_links.length} 处旧记录，保留原有决定。</p>`:""}
        ${x.leads?.length?`<details><summary>${x.decision==="accepted"?"底稿原有定位 "+x.leads.length+" 处 · 仅供追溯":"待核线索 "+x.leads.length+" 处 · 尚未核实原句"}</summary>
          ${x.leads.map((l,n)=>leads([l])+(l.current_revision && !x.replaced_by&&x.decision!=="accepted"?
            button("lead-"+i+"-"+n,"打开来源并选取原句","ghost"):"")).join("")}</details>`:""}
        <div class="paper-references">${x.references.map((r,n)=>reference(x,i,r,n)).join("")}</div>
        ${x.original?`<details><summary>查看原建议</summary><strong>${esc(x.original.title)}</strong>
          <p>${esc(x.original.statement)}</p><p class="paper-hint">${join(x.original.roles||[])}</p></details>`:""}
        ${x.history.length?`<details><summary>历次决定（${x.history.length}）</summary>${x.history.map(h=>`<p>${join([label(h.decision),h.reason,h.stamp.slice(0,10)])}</p>`).join("")}</details>`:""}
        ${!x.replaced_by?`<details id="paper-review-${i}"><summary>${x.decision==="accepted"?"撤回决定":"核对并记录决定"}</summary>
          <div class="paper-form"></div></details>`:""}
      </article>`;
    }
    function bindReference(x,i,n){
      const key=i+"-"+n, panel=el("source-"+key), show=el("context-"+key);
      if(!show)return;
      const resolve=()=>send("context",{book:selected,entry_id:x.id,number:n+1});
      bind(show,async()=>{
        if(!panel.hidden){
          panel.hidden=true;
          panel.replaceChildren();
          show.textContent="查看原文上下文";
          return;
        }
        show.textContent="正在核对出处…";
        try{
          const r=await resolve();
          if(!d.open||!panel.isConnected)return;
          const chars=Array.from(r.text), exact=chars.slice(r.start,r.stop).join("");
          const text=exact && exact===x.references[n].quote
            ?`${esc(chars.slice(0,r.start).join(""))}<mark>${esc(exact)}</mark>${esc(chars.slice(r.stop).join(""))}`
            :esc(r.text);
          panel.innerHTML=`<p class="paper-hint">${join([edition(r),r.relative_path,r.location])}</p><p>${text}</p>`;
          panel.hidden=false;
          panel.querySelector("mark")?.scrollIntoView({block:"nearest"});
        }finally{show.textContent=panel.hidden?"查看原文上下文":"收起上下文";}
      });
      bind("listen-"+key,async()=>{
        const r=await resolve();
        if(!d.open||!panel.isConnected)return;
        if(r.kb!=="primary"||!r.segment_id)throw new StudioProblem("未找到对应发言，请刷新后核对来源。");
        const top=body.scrollTop;
        window.EvidenceUI.listenFromResearch(scope,r,()=>{
          document.body.appendChild(d);d.showModal();
          body.scrollTop=top;
          if(el("connection"))el("connection").onchange();
          el("listen-"+key).focus({preventScroll:true});
          status("已返回研究本。若改过原稿或发布状态，请刷新后再确认。");
        });
        d.close();
      },"正在定位…");
    }
    function bindLeads(x,i){
      (x.leads||[]).forEach((lead,n)=>{
        bind("lead-"+i+"-"+n,async()=>{
          const id=selected;
          const target=await send("lead-target",{book:id,entry_id:x.id,number:n+1});
          if(!d.open||selected!==id||scope.project!==target.project)return;
          await window.EvidenceUI.capture(target,"","","",false,async saved=>{
            if(!d.open||selected!==id)return;
            if(!brief.evidence.some(e=>e.id===saved.id))brief.evidence.unshift(saved);
            const box=el("review-"+i);
            if(!box)return;
            box.open=true;
            // The review form is created only when first expanded.
            box.ontoggle?.();
            const pick=el("pick-"+i);
            el("picker-"+i).hidden=false;
            el("empty-"+i)?.remove();
            if(!Array.from(pick.options).some(o=>o.value===saved.id))
              pick.add(new Option(saved.title+" · "+saved.quote.slice(0,45),saved.id));
            pick.value=saved.id;
            pick.onchange();
            el("role-"+i).value=roles.includes(lead.role)?lead.role:"待核";
            el("add-"+i).click();
            status("原句已保存。请核对本条判断和用途，再决定是否采用。");
            box.scrollIntoView({block:"nearest"});
            refreshEvidence?.();
          });
        });
      });
    }
    function bindEntry(x,i){
      const editNote=remove=>async()=>{
        if(remove&&!await confirmAction("删除这份交接说明？","研究决定和私人理由保留。旧授权不能再取回这份说明，已交付的内容无法收回。","删除说明"))return;
        await send("explanation",{book:selected,entry_id:x.id,decision_id:x.decision_id,confirmed:true,
          previous:x.public_note?.id||"",remove,summary:remove?"":el("why-"+i).value,
          condition:remove?"":el("condition-"+i).value});
        await load(remove?"已删除交接说明。":"说明已保存。授权时可单独勾选。");
      };
      bind("note-save-"+i,editNote(false),"正在保存…");
      bind("note-remove-"+i,editNote(true),"正在删除…");
      (x.paper_links||[]).forEach((p,j)=>bind("unlink-"+i+"-"+j,async()=>{
        if(!await confirmAction("解除这一处稿件关联？","保留稿件、研究判断、原件和证据。","解除关联"))return;
        await send("paper-detach",{book:selected,entry_id:x.id,link_id:p.id,confirmed:true});
        report=null;await load("已解除稿件关联。");
      }));
      bindLeads(x,i);
      x.references.forEach((r,n)=>bindReference(x,i,n));
      const review=el("review-"+i);
      if(!review)return;
      // Build the excerpt selector only for the item under review.
      review.ontoggle=()=>{
        if(!review.open)return;
        review.ontoggle=null;
        const accepted=x.decision==="accepted", actions=accepted?["withdrawn"]:["accepted","deferred","rejected"];
        review.querySelector(".paper-form").innerHTML=`
          ${accepted?"":`<p class="paper-hint">可修改判断、归类与依据用途。只有确认采用时保存修改，原建议保留。</p>${proposalFields(x,"-"+i)}`}
          <label>判断理由（仅本机）<input maxlength="1200" id="paper-reason-${i}"></label>
          <div class="paper-tools">${actions.map(k=>button(k+i,
            ({accepted:"已核对，确认采用",withdrawn:"确认撤回",deferred:"暂缓",rejected:"退回"})[k],k==="accepted"?"primary":"secondary")).join("")}</div>`;
        const values=accepted?null:picker(x,"-"+i);
        actions.forEach(k=>bind(k+i,async()=>{
          const params={book:selected,entry_id:x.id,previous:x.decision_id,confirmed:true,decision:k,
            request_id:crypto.randomUUID(),reason:el("reason-"+i).value};
          if(k==="accepted"){
            const edits=values();
            edits.roles=x.references.map((r,n)=>el("role-"+i+"-"+n).value);
            if(edits.title!==x.title||edits.statement!==x.statement||edits.topic_id!==(x.topic_id||"")||
               edits.evidence.length||x.references.some((r,n)=>edits.roles[n]!== (r.role||"待核")))params.edits=edits;
          }
          await send("decision",params);
          if(k==="accepted"||k==="withdrawn")refreshEvidence?.();
          await load("决定已保存。");
        },"正在保存…"));
      };
    }
    function bindingsView(items=[]){
      if(!items.length)return "";
      return `<section id="paper-bindings"><h4>转述与稿件位置</h4>
        <p class="paper-hint">定位结果仅供回查，请另核转述是否符合语境。原登记位置保留。</p>
        ${items.map((x,i)=>`<article>
          <strong>${esc(x.title)} · ${label(x.status)}</strong>
          <div class="paper-hint">${position(x)}${x.table?" · 表格":""}　依据 ${x.sources} 处
            ${x.available?.length?" · 可回查第 "+esc(x.available.join("、"))+" 处":""}</div>
          ${x.source_numbers?`<p class="paper-hint">已选依据　${x.source_numbers.map((n,j)=>n+" "+esc(x.roles[j])).join("、")}</p>`:""}
          ${x.possible_paragraphs?`<p class="paper-hint">可核对段落　${x.possible_paragraphs.map(v=>v.join("–")).join("、")}</p>`:""}
          ${x.warnings.map(w=>`<p class="ev-warn">${esc(w)}</p>`).join("")}
          ${button("binding-"+i,"查看研究记录","ghost")}
        </article>`).join("")}</section>`;
    }
    // Decisions are kept only with this exact, local report. They never enter a grant.
    const localNotes = new WeakMap();
    function argumentView(){
      const s=report?.argument_summary;
      if(!s || !s.claims&&!s.total&&!s.partial)return "";
      return `<details class="paper-links" id="paper-links" ${s.total?"open":""}>
        <summary>跨段论证核对 · ${s.total} 组</summary>
        <p class="paper-hint">当前稿 ${s.after} 段，${s.claims} 处论点线索，${s.reflows} 处拆并。${esc(s.note)}</p>
        ${s.partial?`<p class="ev-warn">${s.omitted?"还有 "+s.omitted+" 组候选未列出。":""}${s.frequent_terms?"部分关联词出现过多，已限制组合。":""}可指定核心原句或改用更具体的词后重新核对。</p>`:""}
        ${s.total?`<div class="paper-tools">
          <select id="paper-link-filter" aria-label="跨段核对范围">
          ${option("all","全部线索")}${option("focus","指定原句")}${option("counter","反例与限定")}
          ${option("source","引注与拆并")}${option("left","尚未标记")}</select>
          ${button("link-prev","上一组","ghost")}<span role="status" id="paper-link-count"></span>${button("link-next","下一组","ghost")}
        </div>
        <div id="paper-argument"></div>
        <div class="paper-tools">${button("link-save","导出跨段复核单","ghost")}</div>
        <p class="paper-hint">作者标记仅在本次核对中保留，关闭或切换稿件前可导出。复核单含节选和个人说明。</p>`
        :'<p class="paper-hint">未找到可关联的变化。可以用核心原句和文中不同叫法缩小范围。</p>'}
      </details>`;
    }
    function bindArgument(){
      if(!report?.argument?.length)return;
      const current=report;
      if(!localNotes.has(current))localNotes.set(current,new Map());
      const choices=localNotes.get(current),rows=current.argument,range=el("link-filter"),panel=el("argument");
      const labels=["待核对","保留原解释","收窄适用范围","有据改判","只改表述","待补证"];
      const position=x=>[x.heading.replace(/^#{1,6}\s+/,""),"第 "+x.paragraphs.join("、")+" 段"].filter(Boolean).join(" · ");
      const clip=x=>(x.omitted_before?"…":"")+x.text+(x.omitted_after?"…":"");
      function side(x,tag){
        return x?`<div><b>${tag} · ${esc(position(x))}</b><p>${esc(clip(x))}</p></div>`
          : `<div class="paper-hint">${tag}未唯一定位，需回稿件核对。</div>`;
      }
      function drawGroup(g,title){
        const a=g.before,b=g.after;
        const unchanged=a&&b&&a.text===b.text&&!a.omitted_after&&!a.omitted_before&&!b.omitted_before&&!b.omitted_after;
        return `<div class="paper-strand"><strong>${title}</strong>${g.roles.length?" · "+esc(g.roles.join("、")):""}
          <div class="paper-sides">${current.baseline&&!unchanged?side(a,"对照稿"):""}
          ${side(b,unchanged?"显示文字相同（原第 "+a.paragraphs.join("、")+" 段）":"当前稿")}</div>
          ${g.sources_before!==g.sources_after&&current.baseline?`<small>识别到的引注从 ${g.sources_before} 处变为 ${g.sources_after} 处。</small>`:""}</div>`;
      }
      let cursor=0;
      function draw(){
        const filter=range.value;
        const list=rows.map((x,i)=>({x,i})).filter(({x,i})=>filter==="all"||
          (filter==="focus"&&x.focused)||(filter==="left"&&!choices.get("arg"+i)?.decision)||
          (filter==="counter"&&x.flags.some(v=>/反例|限定|范围/.test(v)))||
          (filter==="source"&&(x.kind==="structure"||x.flags.some(v=>/注|出处|依据/.test(v)))));
        cursor=Math.max(0,Math.min(cursor,list.length-1));
        el("link-count").textContent=list.length?(cursor+1)+" / "+list.length:"没有符合的线索";
        el("link-prev").disabled=cursor===0;
        el("link-next").disabled=cursor>=list.length-1;
        if(!list.length){panel.replaceChildren();return;}
        const {x,i}=list[cursor],id="arg"+i, local=choices.get(id)||{decision:0,reason:""};
        panel.innerHTML=`<p class="paper-flags">${esc(x.flags.join(" · "))}</p>
          <p class="paper-hint">${esc(x.prompt)} 关联线索　${esc(x.reasons.join("、"))}</p>
          ${drawGroup(x.claim,x.focused?"指定核心原句":x.kind==="structure"?"段落调整":"论点线索")}
          ${x.related?drawGroup(x.related,"对应材料与限定"):""}
          <div class="paper-tools"><select aria-label="跨段作者标记">${labels.map((s,n)=>option(n,s,local.decision)).join("")}</select>
          <input type="text" maxlength="800" placeholder="复核理由或待查出处（选填）" aria-label="跨段复核理由"></div>`;
        const choice=panel.querySelector("select"),note=panel.querySelector("input");
        note.value=local.reason;
        choice.onchange=note.oninput=()=>choices.set(id,{decision:choice.selectedIndex,reason:note.value});
      }
      range.onchange=()=>{cursor=0;draw();};
      el("link-prev").onclick=()=>{cursor--;draw();};
      el("link-next").onclick=()=>{
        if(range.value!=="left"||!panel.querySelector("select")?.selectedIndex)cursor++;
        draw();
      };
      bind("link-save",()=>{
        if(report!==current)return;
        const lines=["# 跨段论证复核单","当前稿版本 "+current.document_version,
          current.baseline?"对照稿版本 "+current.baseline:"只核对当前稿",current.argument_summary.note];
        if(current.argument_summary.partial)lines.push("仅含本次列出的线索，未覆盖所有候选。");
        const raw=s=>String(s).split(/[\r\n]/).map(v=>"    "+v).join("\n");
        rows.forEach((x,i)=>{
          lines.push("## "+(i+1)+" · "+x.flags.join(" · "),x.prompt);
          for(const [g,title] of [[x.claim,"论点或段落"],[x.related,"对应材料与限定"]]){
            if(!g)continue;
            lines.push(title);
            for(const [part,tag] of [[g.before,"对照稿"],[g.after,"当前稿"]]){
              if(part)lines.push(raw(tag+" · "+position(part)+"\n"+clip(part)));
            }
          }
          const v=choices.get("arg"+i);
          lines.push("作者标记　"+labels[v?.decision||0]);
          if(v?.reason)lines.push(raw(v.reason));
        });
        download(lines.join("\n\n"),"跨段论证复核单.md");
      });
      draw();
    }
    function revisionView(){
      const stats=report?.revision_summary;
      if(!stats)return "";
      const focus=stats.focus_paragraph?" · 核心原句在对照稿第 "+stats.focus_paragraph+" 段":"";
      const rows=report.revision;
      return `<section class="paper-boundary">
        <h4>论点与证据边界</h4>
        <p>对照稿 ${stats.baseline_count} 段，当前稿 ${stats.current_count} 段${focus}。</p>
        <p class="paper-hint">${esc(stats.note)}</p>
        ${!rows.length?'<p>没有发现需要重点提示的变化。请结合上下文判断两稿含义是否一致。</p>':`
          <div class="paper-tools">
            <select id="paper-order" aria-label="选择改稿核对范围">
              ${option("all","全部提示 · "+rows.length)}
              ${option("priority","优先核对 · "+stats.priority_count)}
              ${option("sources","出处与依据")}${option("left","尚未标记")}
            </select>${button("save-review","导出复核单","ghost")}
          </div><div id="paper-pairs"></div>
          <div class="paper-tools">${button("prev-change","上一页","ghost")}
            <span id="paper-page-status" role="status"></span>${button("next-change","下一页","ghost")}</div>
          <p class="paper-hint">标记与说明仅在本次核对中保留，不随授权发给助手。切换研究本、改选文件或关闭前可导出复核单，含稿件节选和个人说明。</p>`}
      </section>`;
    }
    function reviewTitle(r){
      return [r.focused?"指定核心原句":"",r.baseline_paragraph&&"对照稿第 "+r.baseline_paragraph+" 段",
        r.paragraph&&"当前稿第 "+r.paragraph+" 段"].filter(Boolean).join(" · ");
    }
    function bindRevision(){
      if(!report?.revision?.length)return;
      const current=report;
      if(!localNotes.has(current))localNotes.set(current,new Map());
      const rows=current.revision, choices=localNotes.get(current), limit=6;
      let start=0;
      const statuses=["待核对","保留原判断","有据改判","只改表述","待补证"];
      function show(){
        const key=el("order").value;
        const list=rows.map((r,i)=>({r,i})).filter(({r,i})=>key==="all"||
          (key==="priority"&&r.priority)||(key==="sources"&&r.flags.some(f=>/出处|注释|依据/.test(f)))||
          (key==="left"&&!(choices.get(i)?.decision)));
        start=list.length?Math.max(0,Math.min(start,Math.floor((list.length-1)/limit)*limit)):0;
        el("prev-change").disabled=start===0;
        el("next-change").disabled=start+limit>=list.length;
        el("page-status").textContent=list.length?(start+1)+"–"+Math.min(list.length,start+limit)+" / "+list.length:"当前范围没有提示";
        const pairs=el("pairs");pairs.replaceChildren();
        for(const {r,i} of list.slice(start,start+limit)){
          const local=choices.get(i)||{decision:0,reason:""};
          const item=document.createElement("article");
          item.innerHTML=`<strong>${esc(reviewTitle(r))}</strong>
            <p class="paper-flags">${esc(r.flags.join(" · "))}</p>
            <div class="paper-sides">
            <div><b>对照稿</b><p>${esc(r.prior||"未唯一定位原段")}</p>${r.removed_sources?`<small>${esc(r.removed_sources)}</small>`:""}</div>
            <div><b>当前稿</b><p>${esc(r.current||"未唯一定位新段")}</p>${r.added_sources?`<small>${esc(r.added_sources)}</small>`:""}</div>
            </div><p class="paper-hint">${esc(r.prompt)}${r.previous_sources!==r.current_sources?" 识别到的引注从 "+r.previous_sources+" 处变为 "+r.current_sources+" 处。":""}</p>
            <div class="paper-tools">
              <select aria-label="作者标记">${statuses.map((s,n)=>option(n,s,local.decision)).join("")}</select>
              <input type="text" maxlength="800" aria-label="改判依据或复核说明" placeholder="改判依据或复核说明（选填）">
            </div>`;
          const select=item.querySelector("select"),reason=item.querySelector("input");
          reason.value=local.reason;
          select.onchange=reason.oninput=()=>{
            choices.set(i,{decision:select.selectedIndex,reason:reason.value});
          };
          pairs.append(item);
        }
      }
      el("order").onchange=()=>{start=0;show();};
      for(const [key,delta] of [["prev-change",-limit],["next-change",limit]]){
        el(key).onclick=()=>{start+=delta;show();el("order").scrollIntoView({block:"nearest"});};
      }
      bind("save-review",()=>{
        if(report!==current)return;
        // Quote user text as literal lines, even if the manuscript contains Markdown or HTML.
        const literal=s=>String(s).split(/\r?\n/).map(x=>"    "+x).join("\n");
        const text=["# 论点与证据边界复核单","对照稿版本 `"+current.baseline+"`","当前稿版本 `"+current.document_version+"`",
          "作者标记仅供复核，不改动稿件或研究本。省略号表示节选，请按段号核对原文。"];
        rows.forEach((r,i)=>{
          const x=choices.get(i)||{};
          text.push("## "+reviewTitle(r),r.flags.join(" · "),"对照稿",literal([r.prior||"未定位",r.removed_sources].filter(Boolean).join("\n")),"当前稿",literal([r.current||"未定位",r.added_sources].filter(Boolean).join("\n")),
            "作者标记　"+statuses[x.decision||0], x.reason?literal(x.reason):"未填复核说明");
        });
        download(text.join("\n\n"),"改稿复核单.md");
      });
      show();
    }
    function quotesView(){
      if(!(report.quotes?.length||report.quote_count))return "";
      return `<details id="paper-quotes"><summary>查看引语及其依据</summary>
        <div class="paper-tools">
          <select id="paper-quote-view" aria-label="引语核对范围和顺序">
            ${option("priority","引语优先 · 按线索强弱")}${option("likely","全部疑似引语 · 按稿序")}${option("all","所有引号 · 按稿序")}
          </select>
          ${button("prev-quote","上一页","ghost")}<span id="paper-quote-count" role="status"></span>${button("next-quote","下一页","ghost")}
        </div>
        <p class="paper-hint" id="paper-quote-hint"></p>
        <div id="paper-quote-rows"></div></details>`;
    }
    function quoteRow(q){
      const status=q.evidence_status==="working_draft" ? "作者成果中有同文，请另核原始出处"
        : q.status==="short_term" ? "未查库，请按语境判断是否要核对"
        : q.source_match && q.in_ledger ? "研究记录有同文，请核对稿中出处"
        : q.status==="binding_review" ? "本处依据待核，请回看已登记位置，不要用其他同文替代"
        : q.status==="kb_exact_match" ? "库内有同文，尚未登记入研究本，请核对出处与发言人"
        : (q.status==="kb_original_only" || q.status==="original_only") ? "仅原始转录命中，请回听并确认校对稿"
        : q.status==="draft_only" ? "仅命中未发布清洗草稿，定稿前须发布"
        : (q.status==="ambiguous" || q.status==="kb_ambiguous") ? "多处可能对应，请核对"
        : q.status==="not_found_in_kb" ? "双库未检索到精确原话，请核查是否转述或改写"
        : q.note||"需要核对来源或版本";
      const where=join(["第 "+q.paragraph+" 段",q.note_kind && (q.note_kind==="footnote"?"脚注 ":"尾注 ")+q.note_id,
        Number.isInteger(q.offset) && "第 "+(q.offset+1)+" 字",q.priority_reason]);
      return `<article><b>${where}</b><p>${esc(q.quote)}</p>
        <p class="paper-hint">${join([status,q.relative_path,q.location,q.speaker])}</p>
        ${q.candidates?.length?`<details><summary>查看候选出处</summary>${q.candidates.map(x=>
          `<p>${join([x.kb==="primary"?"一手资料":"理论文献",x.relative_path,edition(x),x.source_notice])}</p>`).join("")}</details>`:""}</article>`;
    }
    function bindQuotes(){
      const picker=el("quote-view");
      if(!picker)return;
      const rows=report.quotes||[],limit=12;
      const levels=["bound","strong","possible","concept"];
      // Older reports do not have per-occurrence priority. Keep all their
      // candidates accessible, including terms the old check skipped.
      const level=q=>levels.includes(q.quote_priority)?q.quote_priority
        :q.in_ledger?"bound":q.status==="short_term"?"concept":"possible";
      const likely=rows.filter(q=>level(q)!=="concept");
      const priority=[...likely].sort((a,b)=>levels.indexOf(level(a))-levels.indexOf(level(b)));
      const count=report.quote_summary;
      const partial=report.quote_count>rows.length;
      let start=0;
      function show(){
        const list=picker.value==="all"?rows:picker.value==="likely"?likely:priority;
        const end=Math.min(list.length,start+limit);
        el("prev-quote").hidden=el("next-quote").hidden=list.length<=limit;
        el("prev-quote").disabled=start===0;
        el("next-quote").disabled=end>=list.length;
        el("quote-count").textContent=list.length?(start+1)+"–"+end+" / "+list.length:"此范围暂无引语";
        const hint=partial?[`仅收到 ${rows.length} / ${report.quote_count} 处，请重新核对稿件。`]:[];
        if(count)hint.push(`研究记录 ${count.bound} 处，发言或引注线索 ${count.strong} 处，其他疑似引语 ${count.possible} 处。`);
        if(rows.length>likely.length)hint.push(picker.value==="all"
          ?`疑似概念或短语 ${rows.length-likely.length} 处。请按语境检查人名、专名和简短回答。`
          :`另有 ${rows.length-likely.length} 处疑似概念或短语，可选「所有引号」查看。`);
        el("quote-hint").textContent=hint.join(" ");
        el("quote-rows").innerHTML=list.slice(start,end).map(quoteRow).join("");
      }
      picker.onchange=()=>{start=0;show();};
      for(const [key,delta] of [["prev-quote",-limit],["next-quote",limit]]){
        el(key).onclick=()=>{start+=delta;show();picker.scrollIntoView({block:"nearest"});};
      }
      show();
    }
    function auditView(){
      if(!report)return "";
      const summary=report;
      return `<h3>核对结果</h3><p>识别到 ${summary.quote_count} 处引号，待核段落 ${summary.changes.length} 处，需复核的依据 ${summary.affected.length} 项。</p>
        <p class="paper-hint">${esc(summary.note)} ${summary.baseline?"":"未选对照稿，已列出全部段落。"}</p>
        ${summary.reference_review_count?`<p class="paper-hint">有 ${summary.reference_review_count} 段引注需要人工核对，请查看下方的出处提示。</p>`:""}
        ${summary.masked?.length?`<p>已遮蔽敏感写法　段落 ${esc(summary.masked.join("、"))}</p>`:""}
        ${argumentView()}
        ${revisionView()}
        ${summary.unbound_count?`<p class="ev-warn">有 ${summary.unbound_count} 条已采纳判断未登记此稿位置。若已写入正文，可从「生成 Word 或关联已有稿件」补充关联。</p>`:""}
        ${bindingsView(summary.bindings)}
        ${["missing_references","unused_references","duplicate_references","orphan_notes","removed_or_unmatched"].map((k,i)=>
          summary[k].length?`<p>${["缺书目","未匹配正文","重复编号","孤立注释","原稿删除或未定位段落"][i]}　${esc(summary[k].join("、"))}</p>`:"").join("")}
        ${summary.affected.map(x=>`<p>需重核　${esc(x.title)}　${esc(x.work)} ${esc(x.paragraph)}</p>
          ${x.positions?.map(y=>`<p class="paper-hint">${y.paragraph?position(y):"位置待核"}　${label(y.status)}</p>`).join("")||""}
          ${x.more_positions?'<p class="paper-hint">更多位置请查上方稿件关联。</p>':""}${issueNotes(x.issues)}`).join("")}
        ${quotesView()}
        <div class="paper-tools" id="paper-range" hidden>
          ${button("earlier","上一页","ghost")}<span id="paper-range-count" role="status"></span>${button("later","下一页","ghost")}
        </div><div id="paper-passages"></div>`;
    }
    function bindPassages(){
      if(!report)return;
      const items=report.changes,limit=24;
      let start=0;
      function renderPage(){
        el("range").hidden=items.length<=limit;
        el("earlier").disabled=start===0;
        el("later").disabled=start+limit>=items.length;
        el("range-count").textContent="正文与注释　"+(start+1)+"–"+Math.min(start+limit,items.length)+" / "+items.length;
        el("passages").innerHTML=items.slice(start,start+limit).map(r=>`<article><b>第 ${r.paragraph} 段${r.table?"（表格）":""}　${esc(r.manual.join("、"))}</b>
          ${r.previous?`<p class="paper-old">原稿　${esc(r.previous)}</p>`:""}<p>${esc(r.text)}</p>
          ${r.notes.map(n=>`<p class="paper-hint">${n.kind==="footnote"?"脚注":"尾注"}　${esc(n.content)}（第 ${n.offset} 字后）</p>`).join("")}</article>`).join("");
      }
      for(const [id,delta] of [["earlier",-limit],["later",limit]]){
        el(id).onclick=()=>{start+=delta;renderPage();el("range").scrollIntoView({block:"nearest"});};
      }
      renderPage();
    }
    // Keep an unfinished local paragraph when another action refreshes the same book.
    // Never carry over grants or checkboxes, or silently reattach changed excerpts.
    function keepParagraph(){
      const panel=el("compose");
      if(!panel||body.dataset.book!==selected)return null;
      const values=["title","statement","excerpt","note","paragraph","use-work","topic"].map(k=>[k,el(k)?.value]);
      const added=Array.from(el("added")?.children||[]);
      if(!added.length && !values.some(([,v])=>v))return null;
      const expanded=panel.open;
      return ()=>{
        el("compose").open=expanded;
        values.forEach(([k,v])=>{if(el(k)&&v)el(k).value=v;});
        const list=el("added");
        added.forEach(row=>{
          const item=brief.evidence?.find(r=>r.id===row.dataset.item);
          if(!item?.valid || item.quote!==row.querySelector("[data-exact]").textContent){
            error.textContent="部分摘录已变化，请核对转述并重新选择依据。";
            return;
          }
          row.querySelector("button").onclick=()=>{row.remove();el("pick").focus();};
          list.append(row);
        });
      };
    }
    function render(){
      if(!brief){newBook();return;}
      const restore=keepParagraph();
      body.dataset.book=selected;
      const book=brief.notebook;
      const authorized=state.active.includes(selected);
      body.innerHTML=`<div class="paper-tools"><select id="paper-book" aria-label="当前论文">${state.books.map(x=>option(x.id,x.title)).join("")}</select>
        ${button("new","新建研究本","ghost")}${button("refresh","刷新","ghost")}</div>
        <div role="status" id="paper-message" class="paper-hint"></div>
        ${book.question?`<p>${esc(book.question)}</p>`:""}
        <div class="paper-hint">${brief.entries.length} 条研究记录　${brief.delivery_count} 组资料交付，已回交 ${brief.received_count} 组，待回交 ${brief.remaining_count} 组　${brief.open_gaps} 条项目缺口</div>
        <details id="paper-access" ${state.pending.length?"open":""}><summary>助手接入与授权${authorized?"（已连接）":""}</summary>
          <p class="paper-hint">仅开放理论库、当前项目的一手资料和所选研究本。助手可能把文字发给云端模型。停止后不再交付新材料，已交付的无法收回。</p>
          <p class="paper-hint">新助手可以展开长判断和反例。默认不列退回、撤回及被替换的记录。助手可主动查询历史项，私人理由不共享。查表时点「待核」回看原页。</p>
          <div class="paper-tools">${button("settings","复制 MCP 配置")}${button("skill","下载研究指引")}
          ${button("pending","刷新连接请求")}${state.active.length?button("stop","停止本项目授权"):""}</div>
          <p>用本机配置连接后，请助手调用 get_research_brief。对照助手显示的标识，在这里确认。30 分钟无操作或最长 2 小时后自动失效。</p>
          ${state.pending.length?`<label>待授权连接<select id="paper-connection">${state.pending.map(x=>option(x.id,x.id+(x.readonly?"（只读）":""))).join("")}</select></label>
           <label class="ev-toggle"><input type="checkbox" id="paper-submit">允许提交候选并记录阅读进度（不能代替我确认）</label>
           <label>额外开放本项目已有摘录<select id="paper-evidence">${option("none","不开放摘录")}
             ${option("sources","仅开放出处和用途类别")}${option("quotes","开放出处、用途及原句")}</select></label>
           <label>额外允许预核一份未发布草稿<select id="paper-draft">${option("","不开放草稿")}${state.drafts.map(x=>option(x,x)).join("")}</select></label>
           ${report?'<label class="ev-toggle"><input type="checkbox" id="paper-share">允许核对本次稿件结果，含单稿正文或两稿差异、移位内容、删段节选、原句和注释，不含作者标记与说明</label>':""}
           ${report?.argument?.length?'<label class="ev-toggle" hidden><input type="checkbox" id="paper-share-argument">一并开放跨段节选（含未改动的相关原文和章节名）</label>':""}
           ${shareChoices()}
           ${button("grant","确认授权当前论文","primary")}`:""}
        </details>
        ${importPanel()}
        ${composePanel()}
        <div class="paper-tools">${button("word","生成 Word 或关联已有稿件","secondary")}</div>
        <details id="paper-audit" ${report?"open":""}><summary>核对 Word 或 Markdown 稿件</summary>
          <label>当前稿件<input type="file" id="paper-file" accept=".docx,.md"></label>
          <label>对照稿件（可选）<input type="file" id="paper-before" accept=".docx,.md"></label>
          ${book.works.length?`<label>稿件用途<select id="paper-work">${book.works.map(x=>option(x,x)).join("")}</select></label>`:""}
          <label>核心论点原句（可选）<input id="paper-focus" maxlength="1600" placeholder="两稿选对照稿原句，单稿选当前稿原句，不含注号"></label>
          <details class="paper-terms"><summary>同一概念的不同叫法（可选）</summary>
            <label>每组一行，例如 夜间门诊=晚诊。只在本次寻找跨段线索，原稿不替换。<textarea id="paper-aliases" rows="2" maxlength="9030"></textarea></label></details>
          <label>仅在本次稿件结果中遮蔽（可选，每行一项，不改变研究本内容）<textarea id="paper-mask" rows="2"></textarea></label>
          ${button("compare","本机只读核对")}<div id="paper-result">${auditView()}</div>
        </details>
        ${brief.entries.length?`<div class="paper-tools">
          ${brief.topics?.length?`<select aria-label="按问题筛选" id="paper-filter-topic">${option("","全部问题与论点")}${brief.topics.map(t=>option(t.id,t.title)).join("")}</select>`:""}
          <select aria-label="按决定筛选" id="paper-filter">${option("","全部研究记录")}${["ai_proposed","accepted","needs_recheck","deferred","rejected","withdrawn","superseded"].map(k=>option(k,label(k))).join("")}</select>
          ${button("export","预览交接摘要")}</div><div id="paper-empty" class="paper-hint" hidden>没有符合条件的记录，请更换筛选条件。</div>`:""}
        <div class="paper-tools" id="paper-navigation" hidden>
          <input id="paper-find-record" type="search" placeholder="查标题或判断" aria-label="查研究记录">
          <span class="paper-hint" id="paper-slice" role="status"></span>
          ${button("back-page","上一页","ghost")}${button("forward-page","下一页","ghost")}
        </div>
        <div class="paper-list"></div>`;
      body.scrollTop=0;
      el("book").value=selected;
      if (report && el("work")) el("work").value=report.work;
      el("book").onchange=async()=>{
        selected=el("book").value;report=null;
        error.textContent="";
        body.textContent="正在读取研究记录…";
        try{await load();}catch(e){retry(e);}
      };
      bind("settings",()=>copyPlainText(JSON.stringify({mcpServers:{"paper-rag":{command:state.python,
        args:["-I","-m","paper_rag.mcp_server","--project",scope.project,"--studio-port",location.port||"8765"]}}},null,2)));
      bind("skill",()=>download(state.skill,"SKILL.md"));
      bind("new",newBook);
      bindImport();
      bindCompose();
      restore?.();
      bind("word",()=>{
        const id=selected;
        window.PaperLinks.open({brief,send,read,live:()=>d.open&&id===selected,
          reload:message=>{report=null;return load(message);}});
      });
      bind("refresh",()=>load("已刷新。"),"正在刷新…");
      bind("pending",async()=>{await load();el("access").open=true;},"正在刷新…");
      bind("stop",async()=>{await send("revoke");report=null;await load("已停止本项目授权。");},"正在停止…");
      if(el("connection")){
        el("connection").onchange=()=>{
          for(const choice of body.querySelectorAll("[data-grant-note]"))choice.checked=false;
          const x=state.pending.find(v=>v.id===el("connection").value);
          el("submit").disabled=x.readonly;el("submit").checked=false;
          el("evidence").value="none";el("draft").value="";
          if(el("share")){
            const shared=el("share"),links=el("share-argument");
            shared.checked=false;
            shared.onchange=()=>{
              if(links){links.checked=false;links.closest("label").hidden=!shared.checked;}
            };
            shared.onchange();
          }
        };
        el("connection").onchange();
      }
      bind("grant",async()=>{
        await send("grant",{book:selected,connection:el("connection").value,submit:el("submit").checked,
          share_decisions:Array.from(body.querySelectorAll("[data-grant-note]:checked"),x=>x.value),
          share_argument:!!(el("share")?.checked&&el("share-argument")?.checked),
          manuscript:el("share")?.checked?report.version:"",draft:el("draft").value,evidence:el("evidence").value,confirmed:true});
        await load("已授权。请让同一助手继续，原连接已停止。");
      },"正在授权…");
      bindQuotes();
      bindPassages();
      bindArgument();
      bindRevision();
      for(const field of ["file","before","work","mask","focus","aliases"]){
        if(el(field))el(field).oninput=()=>{
          if(!report)return;
          report=null;
          el("share")?.closest("label").remove();
          el("share-argument")?.closest("label").remove();
          el("result").textContent="本次选择已变化，请重新核对稿件。";
        };
      }
      bind("compare",async()=>{
        const seq=sequence, id=selected, a=el("file").files[0], b=el("before").files[0], work=el("work")?.value||"";
        el("result").textContent="正在核对正文与注释…";
        try{
          const mask=el("mask").value.split("\n").map(x=>x.trim()).filter(Boolean);
          const aliases=el("aliases").value.split("\n").map(x=>x.trim()).filter(Boolean);
          const res=await send("audit",{book:id,work,mask,aliases,focus:el("focus").value.trim(),document:await read(a),baseline:b?await read(b):null});
          if(sequence!==seq||!d.open)return;
          report=res;render();el("result").scrollIntoView({block:"nearest"});
        }catch(e){if(sequence===seq)el("result").textContent="本次未完成，请重试。";throw e;}
      },"正在核对…");
      bind("export",()=>{
        const text=[book.title,book.question,...brief.entries.filter(x=>!x.replaced_by && !["withdrawn","rejected"].includes(x.decision) &&
          (!x.origin||x.decision==="accepted") && x.kind!=="entity_rule").map(x=>
          [label(x.state)+" · "+label(x.kind)+"　"+x.title,x.statement,
           x.scope_limit&&"适用范围　"+x.scope_limit,
           x.references.length&&"依据用途　"+x.references.map((r,n)=>(n+1)+" "+(r.role||"待核")+
             (x.issues.some(t=>t.number===n+1&&t.reason==="working_draft")?"（作者成果，需另核原始出处）":
              x.issues.some(t=>t.number===n+1)?"（需重核）":"")).join("、"),
           x.next_step&&"下一步　"+x.next_step].filter(Boolean).join("\n"))].join("\n\n");
        const options=brief.entries.filter(e=>mayShare(e)&&e.public_note&&!e.issues.length);
        const id=selected;
        const preview=window.EvidenceUI.dialog("导出交接摘要",`<p>不附摘录、私人理由和身份对照表。历史底稿仅列已采纳的判断。正文可能仍含引文和身份线索，请检查后再导出。</p>
          <textarea rows="12" aria-label="交接摘要"></textarea>
          ${options.length?`<details><summary>在摘要末尾附上学术取舍（选填）</summary>
            <div class="pl-share">${options.map((e,i)=>`<label class="ev-toggle"><input type="checkbox" value="${i}" data-export-note>
            <span>${label(e.state)}　${esc(e.title)}</span></label>`).join("")}</div></details>
            <p id="paper-note-preview" hidden></p>`:""}`,button("save","保存 Markdown","primary"));
        const area=preview.querySelector("textarea");area.value=text;
        const appendix=preview.querySelector("#paper-note-preview");
        const checked=()=>Array.from(preview.querySelectorAll("[data-export-note]:checked"),c=>options[c.value]);
        preview.onchange=()=>{
          if(!appendix)return;
          const values=checked();
          appendix.hidden=!values.length;
          appendix.textContent=values.map(x=>[label(x.state)+"　"+x.title,x.public_note.summary,
            x.public_note.condition&&"改判条件　"+x.public_note.condition].filter(Boolean).join("\n")).join("\n\n");
        };
        preview.querySelector("#paper-save").onclick=async()=>{
          const selectedNotes=checked(),output=[area.value,appendix?.textContent].filter(Boolean).join("\n\n");
          const panel=preview.querySelector(".ev-dialog-body"),save=preview.querySelector("#paper-save");
          save.disabled=panel.inert=true;
          try{
            if(selectedNotes.length){
              const latest=await send("brief",{book:id});
              if(selectedNotes.some(e=>!latest.entries.some(x=>x.id===e.id&&x.public_note?.id===e.public_note.id&&
                    x.decision_id===e.decision_id&&!x.issues.length&&mayShare(x)))){
                throw new StudioProblem("取舍说明或依据已经变化，请刷新后重新预览。");
              }
            }
            if(!preview.open||!d.open||id!==selected)return;
            download(output,"研究交接.md");preview.close();
          }catch(e){preview.querySelector(".ev-error").textContent=issueMessage(e);}
          finally{save.disabled=panel.inert=false;}
        };
      });
      const filter=el("filter"),topic=el("filter-topic"),search=el("find-record");
      const list=body.querySelector(".paper-list"),cache=new Map(),batch=36;
      let start=0,visible=[];
      function page(){
        list.replaceChildren();
        for(const i of visible.slice(start,start+batch)){
          let node=cache.get(i);
          if(node){list.append(node);continue;}
          list.insertAdjacentHTML("beforeend",entry(brief.entries[i],i));
          node=list.lastElementChild;cache.set(i,node);
          bindEntry(brief.entries[i],i);
        }
        el("empty").hidden=!!visible.length;
        el("slice").textContent=visible.length?(start+1)+"–"+Math.min(start+batch,visible.length)+" / "+visible.length:"";
        el("back-page").disabled=!start;
        el("forward-page").disabled=start+batch>=visible.length;
      }
      function filterEntries(focus=null){
        const q=search.value.trim().toLocaleLowerCase();
        visible=[];
        brief.entries.forEach((x,i)=>{
          if((filter.value&&filter.value!==x.state)||(topic?.value&&topic.value!==x.topic_id))return;
          if(!q||(x.title+" "+x.statement).toLocaleLowerCase().includes(q))visible.push(i);
        });
        start=focus===null?0:Math.floor(visible.indexOf(focus)/batch)*batch;
        page();
      }
      if(filter){
        el("navigation").hidden=brief.entries.length<=batch;
        el("back-page").onclick=()=>{start-=batch;page();};
        el("forward-page").onclick=()=>{start+=batch;page();};
        search.oninput=filter.onchange=()=>filterEntries();
        if(topic)topic.onchange=()=>filterEntries();
        filterEntries();
      }
      report?.bindings?.forEach((x,i)=>bind("binding-"+i,()=>{
        const index=brief.entries.findIndex(e=>e.id===x.entry);
        if(index<0)throw new StudioProblem("研究记录已变化，请重新核对稿件。");
        if(!cache.get(index)?.isConnected){
          filter.value="";if(topic)topic.value="";search.value="";filterEntries(index);
        }
        const row=cache.get(index);
        row.focus();row.scrollIntoView({block:"start"});
      }));
    }
    function retry(e){
      fail(e);
      if(!d.open)return;
      body.innerHTML=button("retry","重新加载研究本");
      bind("retry",()=>load().catch(retry));
    }
    body.textContent="正在读取研究本…";load().catch(retry);
  }
  window.ResearchUI={open};
})();
