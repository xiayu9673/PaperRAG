/* Paper-level handoff. The browser never stores a grant or a manuscript in persistent storage. */
(() => {
  "use strict";
  const labels={accepted:"已确认",ai_proposed:"待核对",rejected:"已退回",withdrawn:"已撤回",
    deferred:"暂缓",superseded:"旧版",needs_recheck:"依据需重核",fact:"事实",claim:"论点",
    counter:"反例",mapping:"稿件依据",checkpoint:"阶段交接",entity_rule:"匿名规则"};
  const button=(id,name,kind="secondary")=>`<button type="button" id="paper-${id}" class="btn btn-sm btn-${kind}">${name}</button>`;
  const option=(value,title)=>`<option value="${esc(value)}">${esc(title)}</option>`;
  function download(text,name){
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([text],{type:"text/markdown;charset=utf-8"}));
    a.download=name; a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),2000);
  }
  async function read(file){
    if(!file || !/\.(docx|md)$/i.test(file.name) || file.size>16*1024**2)
      throw Error("请选择 16 MB 以内的 Word 或 Markdown 稿件。");
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve({suffix:file.name.toLowerCase().endsWith(".md")?".md":".docx",
                                data:String(reader.result).split(",")[1]});
      reader.onerror=()=>reject(Error("未能读取文件，请重新选择。"));
      reader.readAsDataURL(file);
    });
  }
  function open(scope,title){
    const d=window.EvidenceUI.dialog("论文研究 / "+title,"",button("close","关闭","ghost"));
    d.classList.add("paper-research");
    const el=id=>d.querySelector("#paper-"+id);
    const body=d.querySelector(".ev-dialog-body"), error=d.querySelector(".ev-error");
    const send=(name,params={})=>api("/api/evidence/research/"+name,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...scope,...params})
    });
    let selected="", state=null, brief=null, report=null, sequence=0;
    const fail=e=>{if(d.open)error.textContent=issueMessage(e)||"操作未完成，请刷新后重试。";};
    function bind(id,fn){
      const b=el(id);
      if(!b)return;
      b.onclick=async()=>{
        error.textContent="";
        b.disabled=true;
        try{await fn();}catch(e){fail(e);}finally{if(b.isConnected)b.disabled=false;}
      };
    }
    el("close").onclick=()=>d.close();
    const status=text=>{if(el("message"))el("message").textContent=text;};
    async function load(message=""){
      const seq=++sequence;
      const current=await send("open");
      if(seq!==sequence||!d.open)return;
      state=current;
      if(!current.books.some(x=>x.id===selected))selected=current.books[0]?.id||"";
      const details=selected?await send("brief",{book:selected}):null;
      if(seq!==sequence||!d.open)return;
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
        if(!title)throw Error("请填写论文或案例名称。");
        const x=await send("create",{title,question:el("question").value,
          works:el("works").value.split("\n").map(x=>x.trim()).filter(Boolean)});
        selected=x.id;report=null;
        await load("研究本已保存。");
      });
    }
    function entry(x,i){
      const live=!x.replaced_by;
      const accepted=x.decision==="accepted";
      return `<article><div class="paper-hint">${esc(labels[x.kind])}　${esc(labels[x.state])}　${esc(x.work)} ${esc(x.paragraph)}</div>
       <strong>${esc(x.title)}</strong><p>${esc(x.statement)}</p>
       ${x.scope_limit?`<p>适用范围　${esc(x.scope_limit)}</p>`:""}
       ${x.next_step?`<p>下一步　${esc(x.next_step)}</p>`:""}
       ${x.issues.length?`<p>${x.issues.length} 处依据已变化，请重新核对原件。</p>`:""}
       ${x.references.map(ref=>`<p class="paper-reference">${esc(ref.role||"待核")}　${esc(ref.quote)}
        <br><span class="paper-hint">${esc(ref.relative_path)}　${esc(ref.segment_id||ref.location||"")} ${ref.page?esc("第 "+ref.page+" 页"):""}</span></p>`).join("")}
       ${x.history.length?`<details><summary>历次决定（${x.history.length}）</summary>${x.history.map(h=>`<p>${esc(labels[h.decision])}　${esc(h.reason)}　${esc(h.stamp.slice(0,10))}</p>`).join("")}</details>`:""}
       ${live?`<details><summary>${accepted?"撤回决定":"核对并记录决定"}</summary>
        <label>判断理由（仅本机）<input maxlength="1200" id="paper-reason-${i}"></label>
        <div class="paper-tools">${(accepted?["withdrawn"]:["accepted","deferred","rejected"]).map(k=>
          button(k+i,({accepted:"已核对，确认采用",withdrawn:"确认撤回",deferred:"暂缓",rejected:"退回"})[k])).join("")}</div></details>`:""}</article>`;
    }
    function auditView(){
      if(!report)return "";
      const summary=report;
      return `<h3>核对结果</h3><p>引语 ${summary.quote_count} 处，待核段落 ${summary.changes.length} 处，失效依据 ${summary.affected.length} 项。</p>
        <p class="paper-hint">${esc(summary.note)} ${summary.baseline?"":"未选对照稿，已列出全部段落。"}</p>
        ${summary.masked?.length?`<p>已遮蔽敏感写法　段落 ${summary.masked.join("、")}</p>`:""}
        ${["missing_references","unused_references","duplicate_references","orphan_notes","removed_or_unmatched"].map((k,i)=>
          summary[k].length?`<p>${["缺书目","未匹配正文","重复编号","孤立注释","原稿删除或未定位段落"][i]}　${esc(summary[k].join("、"))}</p>`:"").join("")}
        ${summary.affected.map(x=>`<p>需重核　${esc(x.title)}　${esc(x.work)} ${esc(x.paragraph)}</p>`).join("")}
        <details><summary>查看引语及其依据</summary>${summary.quotes.filter(q=>q.status!=="short_term").map(q=>
          `<p>第 ${q.paragraph} 段　${esc(q.quote)}<br>${
            q.source_match && q.in_ledger ? "已匹配研究记录，请核稿中出处"
            : q.status==="kb_exact_match" ? "知识库已匹配（尚未登记入研究本）"
            : q.status==="kb_original_only" ? "仅原始转录命中，请确认校对稿"
            : q.status==="draft_only" ? "仅命中未发布清洗草稿，定稿前须发布"
            : (q.status==="ambiguous" || q.status==="kb_ambiguous") ? "多处可能对应，请核对"
            : q.status==="not_found_in_kb" ? "双库未检索到精确原话，请核查是否转述或改写"
            : "需要核对来源或版本"
          }　${esc(q.relative_path||"")} ${esc(q.location||"")}</p>`).join("")}</details>
        ${summary.changes.map(r=>`<article><b>第 ${r.paragraph} 段${r.table?"（表格）":""}　${esc(r.manual.join("、"))}</b>
          ${r.previous?`<p class="paper-old">原稿　${esc(r.previous)}</p>`:""}<p>${esc(r.text)}</p>
          ${r.notes.map(n=>`<p class="paper-hint">${n.kind==="footnote"?"脚注":"尾注"}　${esc(n.content)}（第 ${n.offset} 字后）</p>`).join("")}</article>`).join("")}`;
    }
    function render(){
      if(!brief){newBook();return;}
      const book=brief.notebook;
      const authorized=state.active.includes(selected);
      body.innerHTML=`<div class="paper-tools"><select id="paper-book" aria-label="当前论文">${state.books.map(x=>option(x.id,x.title)).join("")}</select>
        ${button("new","新建研究本","ghost")}${button("refresh","刷新","ghost")}</div>
        <div role="status" id="paper-message" class="paper-hint"></div>
        ${book.question?`<p>${esc(book.question)}</p>`:""}
        <div class="paper-hint">${brief.entries.length} 条研究记录　${brief.delivery_count} 组资料交付，已回交 ${brief.received_count} 组，待回交 ${brief.remaining_count} 组　${brief.open_gaps} 条项目缺口</div>
        <details id="paper-access" ${state.pending.length?"open":""}><summary>助手接入与授权${authorized?"（已连接）":""}</summary>
          <p class="paper-hint">仅开放理论库、当前项目的一手资料和所选研究本。助手可能把文字发给云端模型。停止后不再交付新材料，已交付的无法收回。</p>
          <div class="paper-tools">${button("settings","复制 MCP 配置")}${button("skill","下载研究指引")}
          ${button("pending","刷新连接请求")}${state.active.length?button("stop","停止本项目授权"):""}</div>
          <p>用本机配置连接后，请助手调用 get_research_brief。对照助手显示的标识，在这里确认。30 分钟无操作或最长 2 小时后自动失效。</p>
          ${state.pending.length?`<label>待授权连接<select id="paper-connection">${state.pending.map(x=>option(x.id,x.id+(x.readonly?"（只读）":""))).join("")}</select></label>
           <label class="ev-toggle"><input type="checkbox" id="paper-submit">允许提交候选并记录阅读进度（不能代替我确认）</label>
           <label>额外允许预核一份未发布草稿<select id="paper-draft">${option("","不开放草稿")}${state.drafts.map(x=>option(x,x)).join("")}</select></label>
           ${report?'<label class="ev-toggle"><input type="checkbox" id="paper-share">允许核对本次稿件结果，含改动段落、原句及关联注释</label>':""}
           ${button("grant","确认授权当前论文","primary")}`:""}
        </details>
        <details id="paper-audit" ${report?"open":""}><summary>核对 Word 或 Markdown 稿件</summary>
          <label>当前稿件<input type="file" id="paper-file" accept=".docx,.md"></label>
          <label>对照稿件（可选）<input type="file" id="paper-before" accept=".docx,.md"></label>
          ${book.works.length?`<label>稿件用途<select id="paper-work">${book.works.map(x=>option(x,x)).join("")}</select></label>`:""}
          <label>本次需遮蔽的敏感写法（可选，每行一项）<textarea id="paper-mask" rows="2"></textarea></label>
          ${button("compare","本机只读核对")}<div id="paper-result">${auditView()}</div>
        </details>
        ${brief.entries.length?button("export","预览交接摘要"):""}
        <div class="paper-list">${brief.entries.map(entry).join("")}</div>`;
      el("book").value=selected;
      if (report && el("work")) el("work").value=report.work;
      el("book").onchange=async()=>{
        selected=el("book").value;report=null;
        body.textContent="正在读取研究记录…";
        try{await load();}catch(e){retry(e);}
      };
      bind("settings",()=>copyPlainText(JSON.stringify({mcpServers:{"paper-rag":{command:state.python,
        args:["-I","-m","paper_rag.mcp_server","--project",scope.project,"--studio-port",location.port||"8765"]}}},null,2)));
      bind("skill",()=>download(state.skill,"SKILL.md"));
      bind("new",newBook);
      bind("refresh",()=>load("已刷新。"));
      bind("pending",async()=>{await load();el("access").open=true;});
      bind("stop",async()=>{await send("revoke");report=null;await load("已停止本项目授权。");});
      if(el("connection")){
        el("connection").onchange=()=>{
          const x=state.pending.find(v=>v.id===el("connection").value);
          el("submit").disabled=x.readonly;el("submit").checked=false;
        };
        el("connection").onchange();
      }
      bind("grant",async()=>{
        await send("grant",{book:selected,connection:el("connection").value,submit:el("submit").checked,
          manuscript:el("share")?.checked?report.version:"",draft:el("draft").value,confirmed:true});
        await load("已授权。请让同一助手继续，原连接已停止。");
      });
      bind("compare",async()=>{
        const seq=sequence, id=selected, a=el("file").files[0], b=el("before").files[0], work=el("work")?.value||"";
        el("result").textContent="正在核对正文与注释…";
        try{
          const mask=el("mask").value.split("\n").map(x=>x.trim()).filter(Boolean);
          const res=await send("audit",{book:id,work,mask,document:await read(a),baseline:b?await read(b):null});
          if(sequence!==seq||!d.open)return;
          report=res;render();el("result").scrollIntoView({block:"nearest"});
        }catch(e){if(sequence===seq)el("result").textContent="本次未完成，请重试。";throw e;}
      });
      bind("export",()=>{
        const text=[book.title,book.question,...brief.entries.filter(x=>x.state!=="superseded" && x.state!=="rejected" && x.kind!=="entity_rule").map(x=>
          [labels[x.state]+"　"+x.title,x.statement,x.scope_limit,x.next_step].filter(Boolean).join("\n"))].join("\n\n");
        const preview=window.EvidenceUI.dialog("导出交接摘要",'<p>不含私人理由、原始引文和身份对照表。请检查自写文字，删除识别线索后再导出。</p><textarea rows="12" aria-label="交接摘要"></textarea>',button("save","保存 Markdown","primary"));
        const area=preview.querySelector("textarea");area.value=text;
        preview.querySelector("#paper-save").onclick=()=>{download(area.value,"研究交接.md");preview.close();};
      });
      brief.entries.forEach((x,i)=>["accepted","withdrawn","rejected","deferred"].forEach(k=>bind(k+i,async()=>{
        await send("decision",{book:selected,entry_id:x.id,previous:x.decision_id,confirmed:true,decision:k,
          request_id:crypto.randomUUID(),reason:el("reason-"+i).value});
        await load("决定已保存。");
      })));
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
