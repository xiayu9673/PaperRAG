/* Mixed PDFs: inspect local thumbnails, review editable text, then commit only selected pages. */
(() => {
  "use strict";
  const endpoint = "/api/file/page-ocr";
  const call = body => api(endpoint, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const pending = row => !row.ignored && !row.text;
  // A match is a review hint only. The OCR adapters have no cell coordinates.
  const lineKey = line => line.normalize("NFKC").replace(/\s+/g,"").toLowerCase();
  function matchingLines(row){
    if (!row.draft || (!row.existing && !row.prior)) return [];
    const known = new Set([row.existing,row.prior].join("\n").split(/\r?\n/).map(lineKey).filter(Boolean));
    const matches = [];
    row.draft.split(/\r?\n/).forEach((line,i)=>{
      if (known.has(lineKey(line))) matches.push(i+1);
    });
    return matches;
  }
  const parked = new Map();
  const edited = row => row.draft != null && row.draft !== row.savedDraft;
  async function open(doc, launcher) {
    if (document.querySelector(".page-ocr[open]")) return;
    const key=JSON.stringify([document.documentElement.dataset.library,doc.kb,doc.project||"",doc.relative_path,doc.doc_id]);
    if(parked.has(key))return parked.get(key)(doc,launcher);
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
        <button id="po-recognize" class="btn btn-ghost btn-sm" hidden>仅识别核对</button>
        <button id="po-stop" class="btn btn-secondary btn-sm" hidden>停止后续识别</button>
        <button id="po-save" class="btn btn-primary btn-sm" hidden>确认补扫并入库</button>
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
      : !info.pages.some(pending) ? "疑似扫描页已全部核对，原 PDF 保持不变。"
      : info.whole ? "已有整本识别稿。可取消勾选无需补扫的页，点确认直接补入缺失内容，原识别稿保留。"
      : "已默认选中待处理页，点「确认补扫并入库」直接本机识别并加入检索（原 PDF 不变）；如需改字可先点「仅识别核对」。";
    function controls(editing=false){
      if (!info || !active) return;
      const chosen=selectedRows(), count=chosen.length;
      const done=chosen.filter(ready).length, left=info.pages.filter(pending).length;
      const candidates=chosen.filter(r=>r.draft==null||r.error);
      const ocrTargets=info.available ? candidates : [];
      const actionCount=done+ocrTargets.length;
      const canSaveAny=left>0 && (info.available || info.pages.some(r=>pending(r)&&ready(r)));
      el("total").textContent=busy==="ocr" ? "正在本机识别…" : busy==="saving" ? "正在保存…"
        : writable() ? `已选 ${count} 页${done?" · 待核对 "+done+" 页":""}` : "";
      el("count").textContent=`待处理 ${left} / ${info.pages.length}`;
      el("all").hidden=!writable()||!left;
      el("all").textContent=count===left?"取消全选":"全选待处理";
      el("ignore").hidden=!writable()||!left||!!busy;
      el("ignore").disabled=!count;
      el("undo").hidden=!writable()||!active.ignored||!!busy;
      el("recognize").hidden=!writable()||!info.available||!left||!!busy||(count>0&&!candidates.length);
      el("recognize").disabled=!count;
      el("recognize").textContent=candidates.some(r=>r.error)?"仅重试识别":"仅识别核对";
      el("save").hidden=!writable()||!!busy||!canSaveAny;
      el("save").disabled=!actionCount;
      el("save").textContent=ocrTargets.length
        ? (ocrTargets.some(r=>r.error)?`重试并入库 ${actionCount} 页`:`确认补扫并入库 ${actionCount} 页`)
        : actionCount ? `确认入库 ${actionCount} 页`
        : info.available ? "确认补扫并入库" : "确认入库";
      el("stop").hidden=busy!=="ocr";
      el("stop").disabled=stopping;
      el("stop").textContent=stopping?"正在停止…":"停止后续识别";
      el("close").disabled=el("done").disabled=busy==="ocr";
      el("done").textContent=busy==="saving"?"转到后台":"关闭";
      el("close").setAttribute("aria-label",busy==="saving"?"转到后台":"关闭按页补扫");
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
        if(large&&row===active)mapImage(row);
      }catch(e){
        if(valid())host.textContent=large?issueMessage(e):"预览失败";
      }
    }
    function mapImage(row){
      const host=el("image");
      window.ScanProof?.connect(host,host.querySelector("img"),el("text"),row.regions,row.mappedText);
    }
    function reviewAdvice(row){
      const matches=matchingLines(row);
      const lines=matches.slice(0,4).join("、")+(matches.length>4?" 等":"");
      el("advice").textContent=matches.length
        ? `第 ${lines} 行与已有文字相同。请对照原页，只删同一位置的重复内容，保留不同位置的同值。`
        : row.regions?.length && row.draft!==row.mappedText ? "文字已编辑，原定位已暂停。请对照原页核实。"
        : row.regions?.length ? "点文字或原图中的区域互查，核对数字、单位和顺序。"
        : "仅定位到页。请对照原图检查数字、单位和分栏顺序。";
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
      reviewAdvice(row);
      mapImage(row);
      if(!busy)message(row.error||(row.savedDraft?
        (row.cloud_draft?"云端 OXR 草稿尚未入库。":"批量识别草稿尚未入库。")+"可直接点「确认入库」，或修改后再确认。":normalMessage()),!!row.error);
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
      const hasDrafts=info.pages.some(row=>row.draft!=null&&pending(row));
      info.pages.forEach((row,index)=>{
        row.savedDraft=row.draft;
        row.userEdited=false;
        row.mappedText=row.text||row.draft||"";
        if(pending(row) && writable() && (!hasDrafts || row.draft!=null))selected.add(row.page);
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
      show(info.pages.find(ready)||info.pages.find(pending)||info.pages[0]);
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
        active.userEdited=true;
        reviewAdvice(active);
        if(hadText===ready(active)&&selected.has(active.page))return;
        selected.add(active.page);
        controls(true);
      }
    };
    el("stop").onclick=()=>{stopping=true;controls();};
    async function runOcr(targets){
      busy="ocr";stopping=false;controls();
      let n=0;
      for(const row of targets){
        if(stopping||!dialog.open)break;
        show(row);
        row.button.scrollIntoView({block:"nearest"});
        message(`正在识别第 ${row.page} 页 · ${n+1} / ${targets.length}`);
        try{
          const res=await call({action:"ocr",token:info.token,page:row.page});
          row.draft=res.text;row.error="";row.userEdited=false;
          row.mappedText=row.draft;row.regions=res.regions||[];
        }catch(e){row.error=issueMessage(e);}
        n++;controls();
      }
      if (stopping) {
        // The next confirmation is for completed drafts. Unstarted and
        // failed pages remain available for a separate explicit retry.
        for (const row of targets) if (!ready(row)) selected.delete(row.page);
      }
      busy="";
      return {processed:n,stopped:stopping,failed:targets.slice(0,n).filter(r=>r.error)};
    }
    el("recognize").onclick=async()=>{
      if(busy||!info?.available)return;
      const targets=selectedRows().filter(r=>r.draft==null||r.error);
      if(!targets.length)return;
      const {processed,stopped,failed}=await runOcr(targets);
      if(!dialog.open)return;
      const first=failed[0]||targets.find(ready)||targets[0];
      show(first);
      first.button.scrollIntoView({block:"nearest"});
      const progress=`已识别 ${targets.filter(ready).length} 页，未开始 ${targets.length-processed} 页。${stopped?"已停止后续识别，未完成页已取消勾选。":""}`;
      message(progress+(failed.length?`${failed.length} 页未完成。${failed[0].error}`:"核对后点「确认入库」即可保存。"),!!failed.length);
    };
    async function commit(action, opts={}){
      if(busy)return;
      const saving=action==="save",undo=action==="restore";
      const rows=opts.rowsOverride||(undo?[active]:selectedRows().filter(r=>!saving||ready(r)));
      const failedRows=opts.failedRows||[];
      if(!rows.length)return;
      if(saving){
        const oversized=rows.find(row=>row.draft.length>30000);
        if(oversized){
          show(oversized);
          oversized.button.scrollIntoView({block:"nearest"});
          message("单页文字超过 3 万字，请检查后再保存。",true);
          return;
        }
      }
      if(action==="ignore"){
        // Restoring a reminder cannot restore a discarded batch draft or its edits.
        const discarded=rows.filter(r=>r.savedDraft!=null || r.userEdited || r.draft?.trim());
        const cloud=discarded.filter(r=>r.savedDraft!=null && r.cloud_draft).length;
        if(discarded.length && !await confirmAction(
          "标记无需识别",
          `所选 ${rows.length} 页中，有 ${discarded.length} 页的草稿或手动修改将被丢弃`+
          (cloud?`（含 ${cloud} 页云端 OXR 草稿）`:"")+
          "。恢复待处理只能恢复提醒，无法找回这些内容。",
          "丢弃并标记"
        ))return;
      }
      const pages=rows.map(r=>r.page);
      busy="saving";controls();
      const taskId=genTaskId("page");
      const started=Date.now();
      let stage=saving?"正在核对原件和页码":"正在保存标记";
      function progress(){
        const elapsed=Math.floor((Date.now()-started)/1000);
        message(`${stage} · 已用 ${elapsed} 秒。可转到后台，稍后从本资料的「按页补扫」返回。`);
      }
      progress();
      const timer=setInterval(progress,1000);
      const unsubscribe=subscribeTask(taskId,task=>{
        if(task.status==="running" && task.stage_label){stage=task.stage_label;progress();}
      });
      try{
        const res=await call({action,task_id:taskId,token:info.token,pages,confirmed:true,
          texts:saving?Object.fromEntries(rows.map(r=>[r.page,r.draft])):undefined});
        for(const row of rows){
          row.ignored=action==="ignore";row.text=res.saved?.[row.page]||"";
          row.draft=null;row.savedDraft=null;row.userEdited=false;row.error="";selected.delete(row.page);
        }
        changed=true;busy="";
        invalidateFrontendSearchCache();
        const summary=failedRows.length
          ? `已补入 ${pages.length} 页，可检索。另有 ${failedRows.length} 页未完成：${failedRows[0].error}`
          : (saving?`已补入 ${pages.length} 页，可检索。`:undo?"已恢复提醒。":"已标记无需识别。")
            +(res.remaining?`还有 ${res.remaining} 页待处理。`:"疑似扫描页已全部核对。");
        if(dialog.open){
          if(saving && !res.remaining && !failedRows.length && !info.pages.some(edited)){
            toast(`已补入 ${pages.length} 页，可检索。`,"success");
            dialog.onclose=finish;
            dialog.close();
            return;
          }
          show(failedRows[0]||info.pages.find(pending)||rows[0]);
          message(summary,!!failedRows.length);
        }else{
          message(summary,!!failedRows.length);
          toast(summary,failedRows.length?"error":"success");
          if(!info.pages.some(edited) && !failedRows.length)finish();
          else controls();
        }
      }catch(e){
        busy="";controls();message(issueMessage(e),true);
        if(!dialog.open)toast("补扫未能确认保存。请回到原资料的「按页补扫」查看，当前窗口仍保留修改。","error");
      }finally{
        clearInterval(timer);
        unsubscribe();
      }
    }
    el("save").onclick=async()=>{
      if(busy)return;
      const chosen=selectedRows();
      if(!chosen.length)return;
      const targets=info.available?chosen.filter(r=>r.draft==null||r.error):[];
      let failed=[];
      if(targets.length){
        const res=await runOcr(targets);
        if(!dialog.open)return;
        failed=res.failed;
        if(res.stopped){
          const first=failed[0]||targets.find(ready)||targets[0];
          show(first);
          first.button.scrollIntoView({block:"nearest"});
          message(`已识别 ${targets.filter(ready).length} 页，未开始 ${targets.length-res.processed} 页。已停止后续识别。未完成页已取消勾选，请核对已识别的内容。`,!!failed.length);
          return;
        }
      }
      const readyRows=selectedRows().filter(ready);
      if(!readyRows.length){
        const first=failed[0]||targets[0]||chosen[0];
        if(first){show(first);first.button.scrollIntoView({block:"nearest"});}
        message(failed.length?`${failed.length} 页未完成。${failed[0].error}`:"没有可入库的识别文字。请重试或标记无需识别。",true);
        return;
      }
      await commit("save",{rowsOverride:readyRows,failedRows:failed});
    };
    el("ignore").onclick=()=>commit("ignore");
    el("undo").onclick=()=>commit("restore");
    async function close(){
      if(busy==="saving"){
        parked.set(key,(current,button)=>{
          parked.delete(key);
          doc=current;launcher=button;
          document.body.append(dialog);
          dialog.showModal();
          if(busy)controls();
          else{
            const last=el("message").textContent, error=el("message").classList.contains("po-error");
            show(info.pages.find(row=>row.error)||info.pages.find(edited)||active);
            message(last,error);
          }
        });
        dialog.onclose=null;
        dialog.close();
        dialog.remove();
        launcher.focus({preventScroll:true});
        return;
      }
      if(busy)return;
      if(info?.pages.some(edited) && !await confirmAction("关闭按页补扫",
          "未保存的修改将丢弃。批量草稿、已入库的内容与标记保留。","放弃并关闭"))return;
      dialog.onclose=finish;
      dialog.close();
    }
    el("close").onclick=el("done").onclick=close;
    dialog.oncancel=e=>{e.preventDefault();close();};
    async function finish(){
      parked.delete(key);
      observer?.disconnect();
      window.ScanProof?.detach(el("image"));
      if(info)call({action:"close",token:info.token}).catch(()=>{});
      for(const url of urls)URL.revokeObjectURL(url);
      if(dialog.isConnected)launcher.focus({preventScroll:true});
      dialog.remove();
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
        if(label)label.textContent=fresh.page_ocr.drafts?`待核对 ${fresh.page_ocr.drafts} 页`:
          `已补扫 ${fresh.page_ocr.done||0} 页 · 无需识别 ${fresh.page_ocr.ignored||0} 页`;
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
  window.PageOCR={open,hasPending:()=>parked.size>0};
})();
