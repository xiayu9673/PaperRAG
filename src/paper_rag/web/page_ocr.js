/* Mixed PDFs: inspect local thumbnails, review editable text, then commit only selected pages. */
(() => {
  "use strict";
  const endpoint = "/api/file/page-ocr";
  const call = body => api(endpoint, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const pending = row => !row.ignored && !row.text;
  async function open(doc, launcher) {
    if (document.querySelector(".page-ocr[open]")) return;
    const dialog = document.createElement("dialog");
    dialog.className = "page-ocr";
    dialog.setAttribute("aria-labelledby","po-title");
    dialog.innerHTML = `
      <header><div><h2 id="po-title">按页补扫</h2><span title="${esc(doc.filename)}">${esc(doc.filename)}</span></div>
        <button type="button" class="icon-btn" id="po-close" aria-label="关闭按页补扫">✕</button></header>
      <div id="po-message" role="status">正在检查 PDF 的文字层…</div>
      <div id="po-body" hidden>
        <section class="po-index" aria-label="疑似扫描页">
          <div class="po-nav"><strong id="po-count"></strong><button id="po-all" class="btn btn-xs btn-ghost">全选待处理</button></div>
          <div id="po-list"></div>
        </section>
        <section class="po-document">
          <div class="po-nav"><strong id="po-page"></strong><button class="btn btn-xs btn-secondary" id="po-zoom">放大原页</button></div>
          <div id="po-image" tabindex="0" aria-label="原页预览"></div>
          <details id="po-existing"><summary>查看本页已有文字</summary><p></p></details>
        </section>
        <section id="po-review" hidden>
          <label for="po-text" id="po-label">核对补扫文字</label>
          <textarea id="po-text" spellcheck="false" maxlength="30000"></textarea>
          <span id="po-advice">请对照原页检查数字、单位和分栏顺序。</span>
        </section>
      </div>
      <footer>
        <span id="po-total"></span>
        <button id="po-undo" class="btn btn-secondary btn-sm" hidden>恢复待处理</button>
        <button id="po-ignore" class="btn btn-secondary btn-sm" hidden>标记无需识别</button>
        <button id="po-recognize" class="btn btn-primary btn-sm" hidden>识别所选页</button>
        <button id="po-stop" class="btn btn-secondary btn-sm" hidden>停止后续识别</button>
        <button id="po-save" class="btn btn-primary btn-sm" hidden>确认入库</button>
        <button id="po-done" class="btn btn-secondary btn-sm">关闭</button>
      </footer>`;
    document.body.append(dialog);
    const el = id => dialog.querySelector("#po-"+id);
    const selected=new Set(), urls=new Set();
    let info, active, observer, changed=false, busy="", stopping=false, serial=0;
    const writable = () => !info.read_only;
    const selectedRows = () => info.pages.filter(row=>selected.has(row.page));
    const ready = r => r.draft != null && r.draft.trim() && !r.error;
    const message=(text,error=false)=>{
      el("message").textContent=text;
      el("message").classList.toggle("po-error",error);
    };
    const normalMessage=()=>info.read_only ? "只读项目仅可预览，原件和标记不会改变。"
      : !info.available ? "本机识别工具暂不可用。仍可查看原页或标记无需识别。"
      : info.whole ? "已有整本识别稿。请对照本页已有文字，只补充缺失内容。原识别稿保留。"
      : "只在本机识别所选页面。核对并确认后才加入检索，原 PDF 保持不变。";
    function controls(editing=false){
      if (!info || !active) return;
      const chosen=selectedRows(), count=chosen.length;
      const done=chosen.filter(ready).length, left=info.pages.filter(pending).length;
      const candidates=chosen.filter(r=>r.draft==null||r.error);
      el("total").textContent=busy==="ocr" ? "正在本机识别…" : busy==="saving" ? "正在保存…"
        : writable() ? `已选 ${count} 页${done?" · 可入库 "+done+" 页":""}` : "";
      el("count").textContent=`待处理 ${left} / ${info.pages.length}`;
      el("all").hidden=!writable()||!left;
      el("all").textContent=count===left?"取消全选":"全选待处理";
      el("ignore").hidden=!writable()||!left||!!busy;
      el("ignore").disabled=!count;
      el("undo").hidden=!writable()||!active.ignored||!!busy;
      el("recognize").hidden=!writable()||!info.available||!left||!!busy||(count>0&&!candidates.length);
      el("recognize").disabled=!count;
      el("recognize").textContent=candidates.some(r=>r.error)?"重试未完成页":"识别所选页";
      el("recognize").classList.toggle("btn-primary",!done);
      el("recognize").classList.toggle("btn-secondary",!!done);
      el("save").hidden=!writable()||!!busy||!done;
      el("save").textContent=`确认入库 ${done} 页`;
      el("stop").hidden=busy!=="ocr";
      el("stop").disabled=stopping;
      el("stop").textContent=stopping?"正在停止…":"停止后续识别";
      el("close").disabled=el("done").disabled=!!busy;
      el("all").disabled=!!busy;
      el("text").readOnly=!!busy||!!active.text;
      for(const row of editing ? [active] : info.pages){
        row.check.disabled=!!busy||!writable()||!pending(row);
        row.check.checked=selected.has(row.page);
        row.check.hidden=!pending(row)||!writable();
        row.button.setAttribute("aria-pressed",String(active===row));
        row.status.textContent=row.text?"已入库":row.ignored?"无需识别":row.error?"需重试":row.draft!=null?"待核对":"待处理";
      }
    }
    async function image(row,large,host){
      const id=large?++serial:0;
      const valid=()=>dialog.open && (!large||id===serial);
      try{
        const response=await fetch(endpoint,{method:"POST",headers:{"Content-Type":"application/json",
          "X-PaperRAG-Library":document.documentElement.dataset.library},
          body:JSON.stringify({token:info.token,action:"image",page:row.page,large})});
        if(!response.ok)throw requestError(await response.json(),"GET");
        const blob=await response.blob();
        if(!valid())return;
        const url=URL.createObjectURL(blob);
        urls.add(url);
        const img=new Image();
        img.alt=large?`PDF 第 ${row.page} 页`:"";
        img.src=url;
        host.replaceChildren(img);
      }catch(e){
        if(valid())host.textContent=large?issueMessage(e):"预览失败";
      }
    }
    function show(row){
      const different=active!==row;
      active=row;
      el("page").textContent=`PDF 第 ${row.page} 页 / 共 ${info.total} 页`;
      const host=el("image");
      if(different || !host.querySelector("img")){
        const previous=host.querySelector("img")?.src;
        if(previous){URL.revokeObjectURL(previous);urls.delete(previous);}
        host.classList.remove("zoom");
        el("zoom").textContent="放大原页";
        host.textContent="正在读取原页…";
        host.scrollTop=host.scrollLeft=0;
        image(row,true,host);
      }
      el("existing").hidden=!row.existing&&!row.prior;
      el("existing").querySelector("p").textContent=[row.existing,row.prior&&"整本识别稿\n"+row.prior].filter(Boolean).join("\n\n");
      el("review").hidden=row.draft==null && !row.text;
      el("body").classList.toggle("po-editing",!el("review").hidden);
      el("label").textContent=row.text?"已入库的补扫文字":"核对补扫文字";
      el("text").value=row.text||row.draft||"";
      el("advice").hidden=!!row.text;
      if(!busy)message(row.error||normalMessage(),!!row.error);
      controls();
    }
    function build(){
      const list=el("list");
      list.replaceChildren();
      observer=new IntersectionObserver(entries=>{
        for(const entry of entries)if(entry.isIntersecting){
          observer.unobserve(entry.target);
          image(info.pages[Number(entry.target.dataset.index)],false,entry.target);
        }
      },{root:list,rootMargin:"100px"});
      info.pages.forEach((row,index)=>{
        const item=document.createElement("div");
        item.className="po-row";
        item.innerHTML=`<input type="checkbox" aria-label="选择第 ${row.page} 页">
          <button type="button" data-page="${row.page}"><span class="po-thumb" data-index="${index}"></span>
          <span>第 ${row.page} 页<small></small></span></button>`;
        row.button=item.querySelector("button");
        row.status=item.querySelector("small");
        row.check=item.querySelector("input");
        row.check.onchange=()=>{
          if(row.check.checked)selected.add(row.page);else selected.delete(row.page);
          show(row);
        };
        row.button.onclick=()=>show(row);
        list.append(item);
        observer.observe(item.querySelector(".po-thumb"));
      });
      show(info.pages.find(pending)||info.pages[0]);
    }
    el("all").onclick=()=>{
      const clear=selected.size===info.pages.filter(pending).length;
      for(const row of info.pages)if(pending(row)){
        if(clear)selected.delete(row.page);else selected.add(row.page);
      }
      controls();
    };
    el("zoom").onclick=()=>{el("zoom").textContent=el("image").classList.toggle("zoom")?"适合窗口":"放大原页";};
    el("text").oninput=()=>{
      if(!active.text && !busy){
        const hadText=ready(active);
        active.draft=el("text").value;
        if(hadText===ready(active)&&selected.has(active.page))return;
        selected.add(active.page);
        controls(true);
      }
    };
    el("stop").onclick=()=>{stopping=true;controls();};
    el("recognize").onclick=async()=>{
      if(busy)return;
      const targets=selectedRows().filter(r=>r.draft==null||r.error);
      busy="ocr";stopping=false;controls();
      let n=0;
      for(const row of targets){
        if(stopping||!dialog.open)break;
        show(row);
        row.button.scrollIntoView({block:"nearest"});
        message(`正在识别第 ${row.page} 页 · ${n+1} / ${targets.length}`);
        try{
          const res=await call({action:"ocr",token:info.token,page:row.page});
          row.draft=res.text;row.error="";
        }catch(e){row.error=issueMessage(e);}
        n++;controls();
      }
      busy="";
      const failed=targets.filter(r=>r.error);
      const first=failed[0]||targets.find(ready)||targets[0];
      show(first);
      first.button.scrollIntoView({block:"nearest"});
      const progress=`已识别 ${targets.filter(ready).length} 页，未开始 ${targets.length-n} 页。${stopping?"已停止后续识别。":""}`;
      message(progress+(failed.length?`${failed.length} 页未完成。${failed[0].error}`:"请逐页核对后再入库。"),!!failed.length);
    };
    async function commit(action){
      if(busy)return;
      const saving=action==="save",undo=action==="restore";
      const rows=undo?[active]:selectedRows().filter(r=>!saving||ready(r));
      if(!rows.length)return;
      if(saving && rows.some(row=>row.draft.length>30000)){
        message("单页文字超过 3 万字，请检查后再保存。",true);
        return;
      }
      const pages=rows.map(r=>r.page);
      const title=saving?"确认补扫文字入库":undo?"恢复待处理":"标记无需识别";
      const scope=pages.length<=12?`第 ${pages.join("、")} 页`:`所选 ${pages.length} 页`;
      const detail=saving?"请核对文字和数字。仅将所选页新增文字加入本机检索，已有的相同行将跳过。"
        :undo?"重新显示这页的识别提醒。":"将不再提示这些页面。未入库的本次识别文字将丢弃，之后可恢复提醒。";
      if(!await confirmAction(title,scope+"。"+detail,title))return;
      busy="saving";controls();message(saving?"正在合并文字并更新检索…":"正在保存标记…");
      try{
        const res=await call({action,token:info.token,pages,confirmed:true,
          texts:saving?Object.fromEntries(rows.map(r=>[r.page,r.draft])):undefined});
        for(const row of rows){
          row.ignored=action==="ignore";row.text=res.saved?.[row.page]||"";
          row.draft=null;row.error="";selected.delete(row.page);
        }
        changed=true;busy="";
        invalidateFrontendSearchCache();
        show(info.pages.find(pending)||rows[0]);
        message((saving?`已补入 ${pages.length} 页，可检索。`:undo?"已恢复提醒。":"已标记无需识别。")
          +(res.remaining?`还有 ${res.remaining} 页待处理。`:"疑似扫描页已全部核对。"));
      }catch(e){
        busy="";controls();message(issueMessage(e),true);
      }
    }
    el("save").onclick=()=>commit("save");
    el("ignore").onclick=()=>commit("ignore");
    el("undo").onclick=()=>commit("restore");
    async function close(){
      if(busy)return;
      if(info?.pages.some(r=>r.draft!=null) && !await confirmAction("关闭按页补扫",
          "未确认的识别文字将丢弃。已入库的内容与标记保留。","放弃并关闭"))return;
      dialog.close();
    }
    el("close").onclick=el("done").onclick=close;
    dialog.oncancel=e=>{e.preventDefault();close();};
    dialog.onclose=async()=>{
      observer?.disconnect();
      if(info)call({action:"close",token:info.token}).catch(()=>{});
      for(const url of urls)URL.revokeObjectURL(url);
      dialog.remove();
      launcher.focus({preventScroll:true});
      if(!changed)return;
      try{
        await refreshOverview();
        if(state.drawerDoc!==doc)return;
        const fresh=await api("/api/file/preview?"+new URLSearchParams({
          kb:doc.kb,project:doc.project||"",rel_path:doc.relative_path}));
        if(state.drawerDoc!==doc)return;
        const warn=$("drawer-warning");
        warn.textContent=fresh.warnings.length?"⚠ "+fresh.warnings.join(" "):"";
        warn.classList.toggle("hidden",!fresh.warnings.length);
        const bar=$("drawer-oxr-bar"), label=bar.querySelector("span");
        bar.classList.toggle("highlight",fresh.warning_kind==="扫描件");
        if(label)label.textContent=`已补扫 ${fresh.page_ocr.done||0} 页 · 无需识别 ${fresh.page_ocr.ignored||0} 页`;
        $("drawer-chunk-count").textContent=String(fresh.chunk_count);
      }catch{toast("结果已保存，请刷新工作台查看最新状态。","error");}
    };
    dialog.showModal();
    try{
      info=await call({action:"open",kb:doc.kb,project:doc.project||"",rel_path:doc.relative_path});
      if(!dialog.open){call({action:"close",token:info.token}).catch(()=>{});return;}
      if(!info.pages.length){message("没有发现需要核对的扫描页。");return;}
      el("body").hidden=false;build();
    }catch(e){message(issueMessage(e),true);}
  }
  window.PageOCR={open};
})();
