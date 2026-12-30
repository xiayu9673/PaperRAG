/* No manuscript, draft note, or sharing choice is kept in browser storage. */
(() => {
  "use strict";
  const noteName=(n)=>n.kind==="endnote"?"尾注":"脚注";
  function open({brief,send,live,reload,read}){
    const book=brief.notebook;
    const d=window.EvidenceUI.dialog("稿件与研究依据",`
      <div class="paper-tools">
        <label>操作<select id="pl-mode"><option value="write">生成 Word 稿</option><option value="link">关联已有稿件</option></select></label>
        ${book.works.length?`<label>稿件<select id="pl-work">${book.works.map(x=>`<option>${esc(x)}</option>`).join("")}</select></label>`:""}
      </div>
      <section id="pl-writing">
        <div class="paper-tools"><label>标题（选填）<input id="pl-title" maxlength="200"></label>
          <label>注释<select id="pl-kind"><option value="footnote">脚注</option><option value="endnote">尾注</option></select></label></div>
        <label>论文正文与注文<textarea rows="9" spellcheck="false" id="pl-text" placeholder="这里只粘贴论文正文，另行保留工作说明和待办。"></textarea></label>
        <p class="paper-hint">支持纯文本和基础 Markdown。若粘贴助手完整回答，请用 &lt;paper&gt; 和 &lt;/paper&gt; 标出正文与注文，标记外的说明不导出。没有标记时会使用全部文字。</p>
        <details><summary>插入一处注释</summary>
          <label>在正文选好位置，再填写完整出处。多份来源可写在同一注内。<textarea rows="2" id="pl-note"></textarea></label>
          <button class="btn btn-sm btn-secondary" id="pl-add">在光标处加注</button>
          <p class="paper-hint">也可以直接在句末标 [^1]，另起一行写 [^1]: 注文。注释内容由你核对，研究记录和私人理由不会自动写入。</p>
        </details>
      </section>
      <section id="pl-upload" hidden><label>只读核对 Word 或 Markdown 文件<input type="file" id="pl-file" accept=".docx,.md"></label>
        <p class="paper-hint">只在本机读取。核对关联后，研究本会保留所选文字与位置，原稿不变。</p>
      </section>
      <button class="btn btn-sm btn-secondary" id="pl-preview">预览正文与注释</button>
      <section id="pl-choice" hidden>
        <div class="paper-tools"><strong id="pl-count"></strong><button class="btn btn-xs btn-ghost" id="pl-back">返回编辑</button></div>
        <div class="paper-tools"><select aria-label="显示段落" id="pl-filter"><option value="all">全部段落</option><option value="notes">含注释</option><option value="suggested">有关联建议</option></select>
        <input id="pl-search" aria-label="找段落或注释" placeholder="查正文、注文或输入段号"></div>
        <div class="paper-tools"><button class="btn btn-xs btn-secondary" id="pl-prev">上一段</button>
          <select id="pl-select" aria-label="选择段落"></select>
          <button class="btn btn-xs btn-secondary" id="pl-next">下一段</button></div>
        <p class="paper-hint" id="pl-boundary" hidden>仅列标记内的正文与注文。标记外的工作说明不导出。</p>
        <div id="pl-place"></div>
        <details id="pl-all"><summary>通读交付内容</summary><div id="pl-all-text"></div></details>
        <div id="pl-links"></div>
      </section>
      `,`<span class="paper-hint" id="pl-status" role="status"></span>
          <button class="btn btn-sm btn-primary" id="pl-commit" hidden>确认并下载 Word</button>`);
    d.classList.add("paper-research","pl-dialog");
    const get=k=>d.querySelector("#pl-"+k), status=t=>get("status").textContent=t;
    let busy=false,plan=null,args=null,chosen=[],list=[];
    const issue=d.querySelector(".ev-error"),panel=d.querySelector(".ev-dialog-body");
    const valid=()=>live()&&d.open;
    const action=fn=>async()=>{
      if(busy||!valid())return;
      issue.textContent="";
      busy=true;panel.inert=true;get("commit").disabled=true;
      try{await fn();}catch(e){if(valid()){issue.textContent=issueMessage(e);status("未完成，请核对提示。");}}
      finally{busy=false;panel.inert=false;get("commit").disabled=false;}
    };
    // Closing a preview cancels it. Do not leave the result of a save in doubt.
    const close=d.querySelector("[data-dismiss]");
    d.oncancel=e=>{e.preventDefault();close.click();};
    close.onclick=async()=>{
      if(busy)return;
      if((chosen.length||get("text").value.trim())&&!await confirmAction("关闭稿件窗口？","尚未下载的正文和未保存的关联将不再保留。","关闭窗口"))return;
      if(valid())d.close();
    };
    function mode(){
      get("writing").hidden=get("mode").value!=="write";
      get("upload").hidden=!get("writing").hidden;
    }
    get("mode").onchange=mode;
    get("add").onclick=()=>{
      const field=get("text"),value=get("note").value.trim();
      if(!value||!field.value.trim()||!field.selectionEnd){
        issue.textContent="请先把光标放在正文句末，并填写注文。";return;
      }
      let i=1;
      while(field.value.includes("[^"+i+"]"))i++;
      const key="[^"+i+"]",end=field.selectionEnd;
      field.setRangeText(key,end,end,"end");
      field.value+="\n\n"+key+": "+value.replace(/\n/g,"\n    ");
      get("note").value="";issue.textContent="";
      field.focus();field.setSelectionRange(end+key.length,end+key.length);
    };
    function screen(preview){
      get("mode").disabled=preview;
      if(get("work"))get("work").disabled=preview;
      get("preview").hidden=preview;
      get("choice").hidden=get("commit").hidden=!preview;
      if(preview)get("writing").hidden=get("upload").hidden=true;
      else mode();
    }
    function basket(){
      get("links").innerHTML=chosen.map((x,i)=>`<div class="pl-link">
        <span>第 ${x.paragraph} 段${x.note?" · "+noteName(x.note)+" "+esc(x.note.id):""}　${esc(x.title)}（${x.numbers.length} 处）</span>
        <button data-remove="${i}" class="btn btn-xs btn-ghost">移除</button></div>`).join("");
      for(const b of get("links").querySelectorAll("[data-remove]"))b.onclick=()=>{
        chosen.splice(Number(b.dataset.remove),1);basket();
      };
      status("已选 "+chosen.length+" 处关联，未确认");
      get("commit").textContent=plan.exportable?(chosen.length?"确认关联并下载 Word":"确认并下载 Word"):"确认保存关联";
    }
    function choose(){
      const select=get("select"),host=get("place"),i=select.selectedIndex;
      get("next").disabled=i<0||i>=list.length-1;get("prev").disabled=i<=0;
      if(i<0){host.textContent="没有符合条件的段落。";return;}
      const row=list[i], notes=row.notes,validIDs=new Set(plan.eligible);
      let entries=brief.entries.filter(e=>validIDs.has(e.id));
      const hints=new Set(row.suggestions);
      entries.sort((a,b)=>Number(hints.has(b.id))-Number(hints.has(a.id)));
      host.innerHTML=`
        <p class="pl-paragraph" tabindex="0">${esc(row.text)}</p>
        ${notes.map(n=>`<p class="paper-hint">${noteName(n)} ${esc(n.id)} · 第 ${n.offset} 字后　${esc(n.content)}</p>`).join("")}
        ${row.manual||!row.bindable?'<p class="paper-hint">此段为特殊格式、目录、书目或含待定修订，请核对原件。</p>':
          !entries.length?'<p class="paper-hint">没有当前稿件可用的已确认判断。核对依据后再关联。</p>':`
          <div class="paper-tools"><select id="pl-note-choice" aria-label="关联位置">
            ${notes.map((n,j)=>`<option value="${j}">${noteName(n)} ${esc(n.id)} · 第 ${n.offset} 字后</option>`).join("")}
            <option value="">仅关联段落</option></select>
            <select id="pl-entry" aria-label="研究判断"><option value="">选择研究判断</option>${entries.map(e=>`<option value="${e.id}">${hints.has(e.id)?"建议核对 · ":""}${esc(e.title)}</option>`).join("")}</select></div>
          <div id="pl-ref"></div>`}`;
      if(!get("entry"))return;
      const entrySelect=get("entry"),noteSelect=get("note-choice");
      function pick(){
        const e=entries.find(x=>x.id===entrySelect.value);
        const box=get("ref");box.replaceChildren();
        if(!e)return;
        const note=notes[noteSelect.value];
        const start=note?Array.from(row.text).slice(0,note.offset).join(""):row.text;
        const proposed=[e.excerpt,e.statement].find(t=>t&&start.includes(t))||start;
        box.innerHTML=`${e.statement===proposed?"":"<p>研究判断　"+esc(e.statement)+"</p>"}
          <label>正文中的原句（可缩小选区）<textarea id="pl-exact" rows="2" maxlength="3000"></textarea></label>
          <div class="pl-refs">${e.references.map((r,n)=>`<label class="ev-toggle">
          <input type="checkbox" value="${n+1}" checked><span>${esc(r.role||"待核")}　${esc([r.relative_path,r.location].filter(Boolean).join(" · "))}　${esc(r.quote||"")}</span></label>`).join("")}</div>
          <button type="button" class="btn btn-sm btn-secondary" id="pl-link">加入这处关联</button>`;
        get("exact").value=proposed;
        if(e.scope_limit){
          const limit=document.createElement("p");
          limit.className="paper-hint";limit.textContent="适用范围　"+e.scope_limit;box.prepend(limit);
        }
        get("link").onclick=()=>{
          const exact=get("exact").value.trim(),numbers=Array.from(box.querySelectorAll("input:checked"),n=>Number(n.value));
          if(!exact||exact.length>3000||start.indexOf(exact)<0||row.text.indexOf(exact)!==row.text.lastIndexOf(exact)||!numbers.length){
            issue.textContent="请选择至少一处依据，并核对正文原句。原句须在本段中唯一、在注号之前且不超过 3000 字。";return;
          }
          const item={paragraph:row.paragraph,entry:e.id,title:e.title,numbers,excerpt:exact,
            note:note?{id:note.id,kind:note.kind}:null};
          if(chosen.some(x=>JSON.stringify(x)===JSON.stringify(item))){issue.textContent="已加入这处关联。";return;}
          chosen.push(item);issue.textContent="";basket();
        };
      }
      entrySelect.onchange=noteSelect.onchange=pick;
      if(hints.size===1){entrySelect.value=Array.from(hints)[0];pick();}
    }
    function filter(){
      const term=get("search").value.trim(),mode=get("filter").value;
      list=plan.paragraphs.filter(r=>(mode==="all"||(mode==="notes"?r.notes.length:r.suggestions.length))&&
        (!term||String(r.paragraph)===term||r.text.includes(term)||r.notes.some(n=>n.content.includes(term))));
      get("select").replaceChildren(...list.map(r=>new Option("第 "+r.paragraph+" 段"+(r.notes.length?" · 有注释":"")+
        (r.suggestions.length?" · 建议核对":"")+"　"+r.text.slice(0,22),r.paragraph)));
      choose();
    }
    get("filter").onchange=get("search").oninput=filter;
    get("select").onchange=choose;
    for(const [k,step] of [["prev",-1],["next",1]])get(k).onclick=()=>{get("select").selectedIndex+=step;choose();};
    get("back").onclick=async()=>{
      if(chosen.length&&!await confirmAction("返回编辑？","重新预览时需要重新选择关联。","返回编辑"))return;
      chosen=[];plan=null;args=null;screen(false);status("");issue.textContent="";
    };
    get("preview").onclick=action(async()=>{
      if(get("mode").value==="write"&&get("note").value.trim())throw new StudioProblem("还有未插入的注文，请先加注或清空。");
      status("正在本机核对稿件和原文…");
      const request={book:book.id,work:get("work")?.value||""};
      if(get("mode").value==="write")Object.assign(request,{text:get("text").value,title:get("title").value,kind:get("kind").value});
      else request.document=await read(get("file").files[0]);
      const data=await send("paper-preview",request);
      if(!valid())return;
      const prior=new Map(brief.entries.map(row=>[row.id,row.decision_id]));
      if(data.eligible.some(id=>prior.get(id)!==data.decisions[id])){
        throw new StudioProblem("研究判断已有变化。请先保留当前文稿，刷新研究本后再预览。");
      }
      args=request;plan=data;screen(true);
      get("boundary").hidden=!/<paper>/i.test(args.text||"");
      get("count").textContent=data.paragraphs.length+" 段 · "+data.paragraphs.reduce((s,r)=>s+r.notes.length,0)+" 处注释";
      get("search").value="";get("filter").value=data.paragraphs.some(r=>r.suggestions.length)?"suggested":"all";
      const all=get("all");all.open=false;get("all-text").replaceChildren();
      all.ontoggle=()=>{
        if(all.open&&plan&&!get("all-text").childElementCount){
          const frag=document.createDocumentFragment();
          for(const row of plan.paragraphs){
            const p=document.createElement("p");p.textContent=row.paragraph+"　"+row.text;frag.append(p);
            for(const n of row.notes){
              const msg=document.createElement("p");msg.className="paper-hint";msg.textContent=noteName(n)+" "+n.id+"　"+n.content;frag.append(msg);
            }
          }
          get("all-text").append(frag);
        }
      };
      filter();basket();panel.scrollTop=0;
    });
    get("commit").onclick=action(async()=>{
      if(!plan||(!chosen.length&&!plan.exportable))throw new StudioProblem("请先选择研究判断和依据，再点「加入这处关联」。");
      status("正在核对原件与所选位置…");
      const data=await send("paper-confirm",{...args,preview:plan.preview,confirmed:true,
        selections:chosen.map(({title,...x})=>x)});
      if(!valid())return;
      if(data.docx){
        const url=URL.createObjectURL(new Blob([Uint8Array.from(atob(data.docx),c=>c.charCodeAt(0))],
          {type:"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}));
        const a=document.createElement("a");a.href=url;a.download="论文正文.docx";d.append(a);a.click();a.remove();
        setTimeout(()=>URL.revokeObjectURL(url),30000);
      }
      d.close();await reload((data.docx?"已生成 Word 稿。":"")+(data.ids.length?"已保存 "+data.ids.length+" 处关联。":""));
    });
  }
  window.PaperLinks={open};
})();
