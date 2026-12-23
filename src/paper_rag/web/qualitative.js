/* The evidence service owns source identity and permissions. The browser keeps no persistent records. */
(() => {
  "use strict";
  const post = (scope, action, body = {}, signal) => api("/api/evidence/qa/" + action, {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({...scope,...body}), signal
  });
  const btn = (key,label,kind="ghost") =>
    `<button type="button" class="btn btn-sm btn-${kind}" data-qa="${key}">${esc(label)}</button>`;
  const one = (root,key) => root.querySelector('[data-qa="'+key+'"]');
  const ref = c => ({id:c.id,rev:c.rev});
  const open = c => c.state==="draft" || c.state==="active";
  const label = state => ({draft:"暂定",active:"正式",archived:"已停用",merged:"已合并"})[state];
  const stamp = s => new Date(s).toLocaleString();
  const locationLabel = text => (text||"").replace(/\bL(\d+)(?:[-–]L?(\d+))?\b/g,
    (_,a,b)=>b?"第 "+a+" 至 "+b+" 行":"第 "+a+" 行");
  const marker = text => `<span class="qa-tag">${esc(text)}</span>`;
  const ctrl = (root,key) => root.querySelector('[name="'+key+'"]');
  const data = root => Object.fromEntries(new FormData(root.querySelector("form")));
  const dialog = (...args) => {
    const d = window.EvidenceUI.dialog(...args);
    d.classList.add("qa-dialog");
    return d;
  };
  function action(root,key,fn){
    const b = one(root,key);
    if(!b)return;
    b.onclick = async e=>{
      e.preventDefault();
      if(b.disabled||b.hasAttribute("aria-busy"))return;
      const error = root.querySelector(".ev-error");
      if(error)error.textContent="";
      const original=b.textContent;
      // Keep the launch control focusable so a nested dialog can restore keyboard focus.
      b.setAttribute("aria-busy","true");
      const timer=setTimeout(()=>{if(b.isConnected)b.textContent="处理中…";},250);
      try{await fn();}
      catch(err){
        if(error && root.isConnected)error.textContent=issueMessage(err);
        else if(root.isConnected)toast(issueMessage(err),"error");
      }finally{clearTimeout(timer);b.removeAttribute("aria-busy");b.textContent=original;}
    };
  }
  function paths(codes){
    const names = new Map();
    for(const c of codes) names.set(c.id,(names.get(c.parent_id)?names.get(c.parent_id)+" / ":"")+c.name);
    return names;
  }
  function menu(codes,names,current,exclude){
    return codes.filter(c=>open(c)&&c.id!==exclude).map(c=>
      `<option value="${esc(c.id)}" ${current===c.id?"selected":""}>${esc(names.get(c.id))}</option>`).join("");
  }
  function definitions(code){
    return [["定义","definition"],["纳入条件","inclusion"],["排除条件","exclusion"],["示例","example"]]
      .filter(([,k])=>code[k]).map(([t,k])=>`<p><b>${t}</b>　${esc(code[k])}</p>`).join("");
  }

  // Shared by new selections and previously saved excerpts. Retain the original
  // checked set while filtering, and never turn an existing mark into a reapproval.
  function picker(root,book,quote,marks=[],recent=[]){
    const names=paths(book.codes);
    const choices=book.codes.filter(c=>open(c)&&!c.category&&!marks.some(m=>m.code_id===c.id));
    root.innerHTML=`
      <div class="qa-fields"><label>新编码<input name="name" maxlength="80" placeholder="输入名称，先记为暂定码"></label>
        <label>上级编码<select name="parent"><option value="">顶层</option>${menu(book.codes,names)}</select></label></div>
      <div class="qa-row">${btn("literal","用选中原词")}<small class="ev-note">也可直接选用已有编码</small></div>
      ${choices.length?`<input type="search" name="find-code" placeholder="查找已有编码" aria-label="查找已有编码">
        <div class="qa-choices">${choices.map((c,n)=>`<label class="qa-check" title="${esc(c.definition||names.get(c.id))}">
          <input type="checkbox" value="${n}"><span>${esc(names.get(c.id))}${c.state==="draft"?" · 暂定":""}</span></label>`).join("")}</div>`:""}
      <small role="status" class="ev-note qa-pick-info"></small>
      <details><summary>本次赋码备忘（可选）</summary><textarea name="memo" rows="2" aria-label="本次赋码备忘" maxlength="4000"></textarea></details>`;
    const name=ctrl(root,"name"), find=ctrl(root,"find-code");
    const checked=()=>[...root.querySelectorAll("input:checked")].map(b=>ref(choices[Number(b.value)]));
    const info=root.querySelector(".qa-pick-info");
    const filter=()=>{
      const q=find?.value.toLocaleLowerCase().trim()||"";
      const all=[...root.querySelectorAll(".qa-check")];
      all.forEach((el,i)=>el.hidden=!(names.get(choices[i].id)+" "+choices[i].definition).toLocaleLowerCase().includes(q));
      const n=checked().length;
      info.textContent=(all.length&&all.every(el=>el.hidden)?"没有匹配码。":"")+(n?"已选 "+n+" 个已有编码":"");
    };
    const again=choices.filter(c=>recent.some(x=>x.id===c.id&&x.rev===c.rev));
    if(again.length){
      find.insertAdjacentHTML("beforebegin",btn("repeat","勾选上次使用的编码 · "+again.length+" 个","secondary"));
      const repeat=one(root,"repeat");
      repeat.title=again.map(c=>names.get(c.id)).join("、");
      repeat.onclick=()=>{
        find.value="";
        root.querySelectorAll(".qa-check input").forEach(b=>{
          if(again.includes(choices[Number(b.value)]))b.checked=true;
        });
        filter();root.querySelector("input:checked")?.scrollIntoView({block:"nearest"});
        info.textContent="已勾选 "+checked().map(c=>names.get(c.id)).join("、")+"。确认后才会添加。";
      };
    }
    if(find)find.oninput=filter;
    root.onchange=filter;
    one(root,"literal").onmousedown=e=>e.preventDefault();
    one(root,"literal").onclick=()=>{
      const text=quote().trim();
      if(!text || /[\r\n]/.test(text)||Array.from(text).length>80){
        info.textContent="请选一段不超过 80 字的单行原词，或直接输入名称。";return;
      }
      name.value=text;
      name.focus();
    };
    return ()=>{
      const selected=checked();
      if(!name.value.trim()&&!selected.length)throw new StudioProblem("请勾选已有编码或填写新编码。");
      return {serial:book.serial,codes:selected,memo:ctrl(root,"memo").value,
        new:name.value.trim()?{name:name.value.trim(),parent_id:ctrl(root,"parent").value}:null};
    };
  }

  function linkCapture(root,scope,area,direct){
    const section=root.querySelector(".qa-capture");
    if(!section)return ()=>undefined;
    let read,loading=false;
    async function load(){
      if(!section.open||read||loading||!root.open)return;
      loading=true;
      const target=section.querySelector(".qa-picker");
      target.textContent="正在读取项目码本…";
      try{
        const book=await post(scope,"book");
        if(root.open)read=picker(target,book,()=>area.value.slice(area.selectionStart,area.selectionEnd));
      }catch(e){
        target.textContent=issueMessage(e);
        target.insertAdjacentHTML("beforeend",btn("reload","重试"));
        one(target,"reload").onclick=load;
      }finally{loading=false;}
    }
    section.ontoggle=load;
    if(direct){section.open=true;load();}
    return ()=>{
      if(!section.open){
        if(direct)throw new StudioProblem("展开「编码」选择或新建一个编码，再保存。");
        return undefined;
      }
      if(!read)throw new StudioProblem("码本尚未就绪，请展开编码后重试。");
      return read();
    };
  }

  function decisionTitle(op,impact){
    const {direct,overlap,pending,undo,target}=impact;
    if(op==="merge")return `将“${impact.name}”并入“${target}”。共 ${direct} 条，其中 ${overlap} 条已有目标码，另 ${pending} 条转入待复核。原码和历史保留。`;
    if(op==="unmerge")return `恢复合并前的编码，撤回 ${undo} 条仅由本次合并转入的待核项。目标码已有、后来已复核或其他合并仍需的记录保留。`;
    if(op==="split")return `新建 ${impact.children.join("、")}。原编码保留，原来的 ${direct} 条需逐句复核，可选择转到子码。`;
    if(op==="archive")return `停用“${impact.name}”。${direct} 条旧关系和历史保留，不再参与上级汇总，可随时恢复。`;
    if(op==="restore")return `恢复“${impact.name}”及原有关系。仍需核对的记录不会自动通过。`;
    return `保存“${impact.new_name}”的新版本。${pending?"定义或示例有变化，"+pending+" 条旧赋码将标为待复核。":"原赋码和判断保持不变。"}`;
  }

  async function revise(scope,book,code,d,body,done){
    const p=await post(scope,"preview",{code:ref(code),serial:book.serial,...body});
    if(!d.open || !await confirmAction("核对码本变更",decisionTitle(body.op,p),"确认变更") || !d.open)return;
    const result=await post(scope,"commit",{ticket:p.ticket,confirmed:true});
    d.close();
    done(result.id);
  }

  function editCode(scope,book,code,parent,done){
    const names=paths(book.codes);
    const d=dialog(code?"编辑编码":"新建编码",`<form class="modal-form">
      <label>编码名称<input name="name" maxlength="80" required value="${esc(code?.name)}" placeholder="例如，干部代送"></label>
      <div class="qa-fields">
        <label>上级编码<select name="parent_id"><option value="">顶层</option>${menu(book.codes,names,parent,code?.id)}</select></label>
        <label>状态<select name="state"><option value="draft">暂定</option><option value="active" ${code?.state==="active"?"selected":""}>正式</option></select></label>
      </div>
      <label>定义<textarea name="definition" rows="2" maxlength="2000" placeholder="什么情况适用这个码？">${esc(code?.definition)}</textarea></label>
      <details><summary>纳入条件、排除条件和示例</summary>
        ${[["纳入条件","inclusion"],["排除条件","exclusion"],["示例","example"]].map(([title,k])=>
          `<label>${title}<textarea name="${k}" maxlength="2000" rows="2">${esc(code?.[k])}</textarea></label>`).join("")}
      </details>
      <small class="ev-note">改名称和层级保留原判断。修改定义、条件或示例后，原有赋码会提醒复核。</small>
      </form>`,btn("save-code","保存编码","primary"));
    ctrl(d,"name").focus();
    const form=d.querySelector("form");
    form.onsubmit=e=>{e.preventDefault();one(d,"save-code").click();};
    action(d,"save-code",async()=>{
      if(!form.reportValidity())return;
      const values=data(d);
      if(code)return revise(scope,book,code,d,{op:"edit",...values},done);
      const r=await post(scope,"create",{serial:book.serial,...values});
      d.close();
      done(r.id);
    });
  }

  async function manage(scope,book,c,done){
    const names=paths(book.codes);
    const d=dialog("管理编码",`<strong>${esc(names.get(c.id))}</strong>
      <div class="ev-note">${label(c.state)} · 第 ${c.rev} 版 · 直接赋码 ${c.direct} 条 · 待复核 ${c.pending} 条</div>
      ${definitions(c)}
      ${open(c)?`<div class="qa-row">${btn("edit-code","编辑名称、定义或层级","secondary")}${btn("child","新建子码")}</div>
        <details><summary>拆分为子码</summary><label>每行一个新子码
          <textarea name="branches" rows="3" placeholder="例如，干部代办、邻居代办分别写在两行"></textarea></label>
          ${btn("split","预览拆分","secondary")}</details>
        <details><summary>合并或停用</summary>
          <label>合并到<select name="target"><option value="">选择目标编码</option>${menu(book.codes,names,null,c.id)}</select></label>
          <div class="qa-row">${btn("merge","预览合并","secondary")}${btn("archive","停用编码")}</div></details>`:
        c.state==="merged"?`已并入 ${esc(names.get(c.merged_into))}。${btn("unmerge","撤销合并","secondary")}`:btn("restore","恢复使用","secondary")}
      <h3>版本记录</h3><div class="qa-history ev-note" role="status">正在读取…</div>`);
    if(open(c)){
      one(d,"edit-code").onclick=()=>{d.close();editCode(scope,book,c,c.parent_id,done);};
      one(d,"child").onclick=()=>{d.close();editCode(scope,book,null,c.id,done);};
    }
    for(const op of ["archive","restore","merge","split","unmerge"])action(d,op,()=>{
      const body={op};
      if(op==="merge"){
        const selected=book.codes.find(x=>x.id===ctrl(d,"target").value);
        if(!selected)throw new StudioProblem("请先选择合并到的编码。");
        body.target=ref(selected);
      }
      if(op==="split")body.children=ctrl(d,"branches").value.split("\n").map(s=>s.trim()).filter(Boolean);
      return revise(scope,book,c,d,body,done);
    });
    const hist=d.querySelector(".qa-history");
    try{
      const r=await post(scope,"history",{id:c.id});
      if(!d.open)return;
      hist.innerHTML=r.versions.map(({rev,stamp:at,action:op,snapshot:s})=>`<details>
        <summary>第 ${rev} 版 · ${esc(op)} · ${esc(s.name)} · ${esc(stamp(at))}</summary>
        ${esc(label(s.state))} · ${s.parent_id?"上级 "+esc(names.get(s.parent_id)):"顶层"}
        ${definitions(s)}
        ${rev<c.rev&&open(c)?btn("reuse-"+rev,"用此版名称和定义重新编辑"):""}</details>`).join("");
      for(const {rev,snapshot} of r.versions){
        const b=one(d,"reuse-"+rev);
        if(b)b.onclick=()=>{
          d.close();
          editCode(scope,book,{...snapshot,id:c.id,rev:c.rev,state:c.state},c.parent_id,done);
        };
      }
    }catch(e){hist.textContent=issueMessage(e);}
  }

  function itemDialog(scope,id,done,showEvidence,queue=null){
    const d=dialog("原句与编码",'<span class="ev-note" role="status">正在核对原文版本…</span>');
    const body=d.querySelector(".ev-dialog-body"),footer=d.querySelector("footer");
    let sequence=0,changedList=false;
    const ids=queue?.ids||[id];
    if(queue)d.addEventListener("close",()=>{
      if(changedList)done();
      else queue.locate(id);
    },{once:true});
    async function load(){
      const seq=++sequence;
      d.onkeydown=null;
      footer.replaceChildren();
      body.textContent="正在核对原文版本…";
      d.querySelector(".ev-error").textContent="";
      const [book,r]=await Promise.all([post(scope,"book"),post(scope,"item",{id})]);
      if(!d.open||seq!==sequence)return;
      if(book.serial!==r.serial)throw new StudioProblem("研究记录发生变化，请重开这条原句。");
      const x=r.item,p=r.proof,names=paths(book.codes);
      if(queue)window.MatrixFlow.position(scope,"coding",id);
      const index=ids.indexOf(id),hasNext=index+1<ids.length;
      function move(by){
        if(!d.open||sequence!==seq||!ids[index+by])return;
        id=ids[index+by];load().catch(failed);
      }
      const submit=async (mode,m,extra={})=>{
        const target=book.codes.find(c=>c.id===m.code_id);
        if(mode==="withdraw"&&!await confirmAction("撤回本次赋码？","保留摘录、其他编码和历次判断。","撤回赋码"))return;
        if(!d.open)return;
        await post(scope,"mark",{serial:book.serial,id,rev:x.rev,code:ref(target),mark_rev:m.rev,mode,...extra});
        changed();
      };
      function changed(){
        if(queue)changedList=true;else done();
        if(d.open)load().catch(failed);
      }
      body.scrollTop=0;
      body.innerHTML=`${ids.length>1?`<div class="qw-actions">${btn("prior-item","上一句")}
        <span class="qw-position">已载入的原句　${index+1} / ${ids.length}</span>${btn("next-item","下一句")}</div>`:""}
        <div class="ev-note">${esc(x.title_snapshot)}  · ${esc(p.label||window.EvidenceUI.editions[x.edition])}
         · ${esc(locationLabel(p.location||x.selector.location))}</div>
        ${!p.valid?`<div class="ev-warn">旧摘录仅供对照。${esc(p.reason)}</div>`:""}
        <blockquote class="qa-quote">${esc(x.exact)}</blockquote>
        ${p.valid?`<details class="qa-context"><summary>原句定位与上下文</summary><p>${esc(p.before)}<mark>${esc(x.exact)}</mark>${esc(p.after)}</p></details>`:""}
        ${p.corrected?`<details><summary>对照原始转录</summary><p>${esc(p.original)}</p></details>`:""}
        <div class="qa-row">${p.valid?btn("source","回到原文","secondary")+btn("copy","复制原句及出处"):""}
          ${btn("evidence",p.valid?"查看研究摘录":"到研究证据核对")}
          ${window.EvidenceUI.canReviewPrivacy(scope,x,p)?btn("privacy-here","在脱敏稿中核对"):""}</div>
        ${window.ResearchComparison?window.ResearchComparison.itemActions(x):""}
        ${x.marks.map((m,n)=>`<details class="qa-mark">
          <summary>${esc(names.get(m.code_id))}　${label(m.state)}${m.pending?' · <b class="ev-warn">待复核</b>':""}</summary>
          ${m.pending&&open(m)?'<p class="ev-note">'+(m.source_changed?"影印页依据已更新，请对照原页再判断。":!m.checked_rule?"从其他编码合并而来，请按目标定义核对。":"编码规则有调整或已拆分，请重新判断这句是否适用。")+'</p>':""}
          ${definitions(m)}
          ${p.valid&&open(m)?`<label>赋码备忘<textarea name="note${n}" rows="2" maxlength="4000">${esc(m.memo)}</textarea></label>
            <div class="qa-row">${btn("confirm"+n,m.source_changed?"已核对出处与定义":m.pending?"已按当前定义复核":"保存备忘","secondary")}
            ${btn("withdraw"+n,"撤回赋码")}</div>
            <div class="qa-row"><select name="destination${n}" aria-label="转移到另一编码"><option value="">选择其他编码或子码</option>${menu(book.codes,names,null,m.code_id)}</select>
            ${btn("move"+n,"转移")}</div>`:`<p>${esc(m.memo)}</p>${open(m)?btn("withdraw"+n,"撤回赋码"):"" }`}
        </details>`).join("")}
        ${p.valid?'<div class="qa-picker"></div>':""}
        ${x.changes.length?`<details class="qa-actions"><summary>赋码历史 · ${x.changes.length} 次</summary>${x.changes.map(ch=>
          `<p>${esc(stamp(ch.stamp))} · ${esc(ch.action)} · ${esc(ch.name)}（第 ${ch.code_rev} 版）</p>
          ${ch.definition?`<small>当时定义　${esc(ch.definition)}</small>`:""}
          ${ch.memo?`<p>${esc(ch.memo)}</p>`:""}`).join("")}</details>`:""}`;
      footer.innerHTML=btn("close","关闭")+(p.valid?btn("assign","添加编码","primary")+(hasNext?btn("assign-next","添加并下一句","secondary"):""):"");
      if(ids.length>1){
        let dirty=false;
        body.oninput=e=>{if(e.target.name!=="find-code")dirty=true;};
        async function jump(by){
          if(d.querySelector('[aria-busy="true"]'))return;
          if((dirty||body.querySelector(".qa-picker input:checked"))&&
              !await confirmAction("切换原句？","本句未保存的改动会丢失，已保存的编码和备忘不受影响。","放弃并切换"))return;
          move(by);
        }
        one(d,"prior-item").disabled=!index;
        one(d,"next-item").disabled=!hasNext;
        one(d,"prior-item").onclick=()=>jump(-1);
        one(d,"next-item").onclick=()=>jump(1);
        window.MatrixFlow.shortcuts(d,"prior-item","next-item");
      }
      one(d,"close").onclick=()=>d.close();
      one(d,"evidence").onclick=()=>{d.close();showEvidence(id);};
      const review=one(d,"privacy-here");
      if(review){
        review.title="按原句的位置核对脱敏副本。当前摘录与已保存的编码不变。";
        review.onclick=()=>window.EvidenceUI.reviewPrivacy(scope,x,p);
      }
      if(p.valid){
        const ctx=body.querySelector(".qa-context");
        ctx.ontoggle=()=>{
          if(ctx.open){
            const mark=ctx.querySelector("mark"), panel=mark.parentElement;
            panel.scrollTop+=mark.getBoundingClientRect().top-panel.getBoundingClientRect().top-panel.clientHeight/3;
          }
        };
        action(d,"source",async()=>{
          const {item,proof}=await post(scope,"item",{id});
          if(!d.open)return;
          if(!proof.valid||item.rev!==x.rev){
            await load();
            return;
          }
          d.close();
          openDocDrawer(item.kb,item.kb==="primary"?scope.project:"",item.relative_path,"preview",proof.page||0,null,{evidence:{item,proof}});
        });
        action(d,"copy",async()=>{
          const result=await api("/api/evidence/copy",{method:"POST",headers:{"Content-Type":"application/json"},
            body:JSON.stringify({...scope,id,rev:x.rev})});
          if(d.open)await copyPlainText(result.text,"已复制原句及出处");
        });
        const read=picker(d.querySelector(".qa-picker"),book,()=>{
          const selected=window.getSelection(), quote=body.querySelector(".qa-quote");
          return selected && !selected.isCollapsed && quote.contains(selected.anchorNode) && quote.contains(selected.focusNode)
            ?selected.toString():x.exact;
        },x.marks,queue?.recent);
        async function save(advance){
          if(d.querySelectorAll('[aria-busy="true"]').length>1)return;
          const result=await post(scope,"assign",{id,rev:x.rev,...read()});
          if(queue){
            queue.recent.splice(0,queue.recent.length,...result.added.map(id=>({id,rev:book.codes.find(c=>c.id===id)?.rev||1})));
            changedList=true;
          }
          if(!queue||!d.open)done();
          if(advance)move(1);else d.close();
        }
        action(d,"assign",()=>save(false));
        action(d,"assign-next",()=>save(true));
      }
      window.ResearchComparison?.connectItem(d,scope,x,changed);
      x.marks.forEach((m,n)=>{
        action(d,"withdraw"+n,()=>submit("withdraw",m));
        action(d,"confirm"+n,()=>submit("confirm",m,{memo:ctrl(d,"note"+n).value}));
        action(d,"move"+n,async()=>{
          const selected=book.codes.find(c=>c.id===ctrl(d,"destination"+n).value);
          if(!selected)throw new StudioProblem("请先选择目标编码。");
          if(await confirmAction("转移这一处赋码？","将“"+m.name+"”改为“"+names.get(selected.id)+"”。原记录可在历史中查看。","确认转移"))
            await submit("transfer",m,{target:ref(selected)});
        });
      });
    }
    function failed(e){
      if(!d.open)return;
      body.textContent=issueMessage(e);
      footer.innerHTML=btn("retry","重新核对");
      one(d,"retry").onclick=()=>load().catch(failed);
    }
    load().catch(failed);
  }

  function mount(view,scope,name,back,showEvidence){
    view.innerHTML=`<section id="qa-workbench" aria-label="质性分析工作台">
      <header class="view-header"><div class="view-header-lead"><div class="view-title-line"><span class="breadcrumb">${esc(name)} / 研究证据</span><h1>质性分析工作台</h1></div></div>
        <div class="header-actions">${btn("back","← 研究证据")}${btn("create","＋ 新建编码","primary")}</div></header>
      <div class="qa-panels">
        <section class="qa-catalog" aria-label="项目码本"><div class="qa-row qt-title"><h2>项目码本</h2>${btn("tidy","整理码本")}</div>
          <input type="search" class="qa-search" aria-label="搜索码本" placeholder="搜编码、旧称或定义" id="qa-search">
          <div id="qa-tree"></div>
        </section>
        <section aria-label="原句列表" class="qa-right">
          <div id="qa-top"></div>
          <input type="search" class="qa-search" id="qa-key" aria-label="搜索原句、题名和备忘" placeholder="搜索原句、题名和备忘" maxlength="256">
          <div class="ev-note" id="qa-status" role="status"></div><div id="qa-list"></div>
        </section>
      </div></section>`;
    const root=$("qa-workbench"),tree=$("qa-tree"),list=$("qa-list");
    const status=$("qa-status"),top=$("qa-top"),find=$("qa-search"),keyword=$("qa-key");
    let book,chosen="",direct=false,next=null,seq=0,kill;
    const collapsed=new Set(),recent=[];
    const locate=id=>{
      const entry=[...list.querySelectorAll(".qa-entry")].find(b=>b.dataset.excerpt===id);
      if(entry&&!document.querySelector("dialog[open]")){
        entry.focus({preventScroll:true});
        entry.scrollIntoView({block:"nearest"});
      }
    };
    const current=()=>book?.codes.find(c=>c.id===chosen);
    const live=()=>root.isConnected;
    const activeCode=()=>current()&&open(current());
    one(root,"back").onclick=back;
    one(root,"create").disabled=true;
    one(root,"create").onclick=()=>editCode(scope,book,null,null,updated);
    const updated=id=>{
      if(!live())return;
      if(id){chosen=id;direct=false;collapsed.clear();find.value="";keyword.value="";}
      refresh();
    };
    function displayTree(){
      if(!book)return;
      const query=find.value.trim().toLocaleLowerCase();
      const names=paths(book.codes);
      const rows=book.codes.filter(c=>!query||[names.get(c.id),c.definition,...(c.other_names||[])].join(" ").toLocaleLowerCase().includes(query));
      const parents=new Set(rows.filter(open).map(c=>c.parent_id));
      const branch=(id,label,n=null)=>`<button class="qa-node" data-node="${esc(id)}" aria-pressed="${id===chosen}">
        <span>${esc(label)}</span>${n==null?"":`<small>${n}</small>`}</button>`;
      const bins=rows.filter(c=>!open(c));
      const shown=rows.filter(open);
      let clipped=-1;
      tree.innerHTML=branch("","全部摘录")+branch("uncoded","未编码")+
        (book.codes.some(c=>open(c)&&c.pending)||chosen==="pending"?branch("pending","待复核"):"")+
        '<div class="qa-tree-body">'+shown.map(c=>{
          if(!query&&clipped>=0&&c.depth>clipped)return "";
          clipped=!query&&collapsed.has(c.id)?c.depth:-1;
          const prefix=parents.has(c.id)&&!query?`<button type="button" class="qa-fold" aria-label="${collapsed.has(c.id)?"展开":"收起"}${esc(c.name)}"
            aria-expanded="${!collapsed.has(c.id)}" data-fold="${c.id}">${collapsed.has(c.id)?"▸":"▾"}</button>`:'<span class="qa-spacer"></span>';
          return `<div class="qa-line" style="--level:${query?0:Math.min(6,c.depth)}" title="${esc(names.get(c.id))}">${prefix}${branch(c.id,(query?names.get(c.id):c.name)+(c.category?" · 分组":c.state==="draft"?" · 暂定":""),c.count)}</div>`;
        }).join("")+'</div>'+
        (!rows.length?`<p class="ev-note">${query?"未找到匹配编码。":"先给原句编码，也可以直接新建。"}</p>`:"")+
        (bins.length?`<details ${bins.some(c=>c.id===chosen)||query?"open":""}><summary>已停用与合并 · ${bins.length}</summary>${bins.map(c=>branch(c.id,names.get(c.id)+" · "+label(c.state),c.direct)).join("")}</details>`:"");
      tree.querySelectorAll("[data-node]").forEach(b=>b.onclick=()=>{
        chosen=b.dataset.node;
        direct=false;
        keyword.value="";
        displayTree();
        displayTitle();
        queryRows();
        tree.querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
      });
      tree.querySelectorAll("[data-fold]").forEach(b=>b.onclick=()=>{
        const id=b.dataset.fold;
        if(collapsed.has(id))collapsed.delete(id);else collapsed.add(id);
        displayTree();
        tree.querySelector('[data-fold="'+id+'"]')?.focus({preventScroll:true});
      });
    }
    function displayTitle(){
      const c=current();
      const title=c?paths(book.codes).get(c.id):chosen==="pending"?"待复核":chosen?"未编码":"全部摘录";
      const children=c&&book.codes.some(x=>x.parent_id===c.id&&open(x));
      if(!children)direct=false;
      top.innerHTML=`<div class="ev-between"><h2>${esc(title)}</h2>
          ${c?btn("manage","管理编码","secondary"):""}</div>
        ${c?`<div class="qa-row"><span class="ev-note">${label(c.state)} · 第 ${c.rev} 版${c.pending?" · "+c.pending+" 条待复核":""}</span>
          ${children?`<label class="qa-check"><input type="checkbox" name="direct" ${direct?"checked":""}> 只看直接赋码</label>`:""}
          ${activeCode()?btn("child","＋ 子码"):""}</div>
          ${c.definition?`<p class="qa-definition">${esc(c.definition)}</p>`:""}`:""}`;
      if(c){
        action(root,"manage",()=>manage(scope,book,c,updated));
        if(one(root,"child"))one(root,"child").onclick=()=>editCode(scope,book,null,c.id,updated);
        const filter=ctrl(root,"direct");
        if(filter)filter.onchange=()=>{direct=filter.checked;queryRows();};
      }
    }
    function error(err){
      if(!live())return;
      list.innerHTML=btn("retry","重新读取","secondary");
      status.textContent=issueMessage(err);
      one(root,"retry").onclick=refresh;
    }
    async function refresh(){
      if(!live())return;
      const task=++seq;
      kill?.abort();
      status.textContent="正在读取码本…";
      one(root,"create").disabled=true;
      try{
        const nextBook=await post(scope,"book");
        if(!live()||task!==seq)return;
        book=nextBook;
        if(chosen&&!current()&&!["uncoded","pending"].includes(chosen))chosen="";
        one(root,"create").disabled=false;
        displayTree();displayTitle();
        await queryRows();
      }catch(e){if(task===seq)error(e);}
    }
    async function queryRows(append=false){
      if(!book||!live())return;
      const task=++seq;
      kill?.abort();
      kill=new AbortController();
      const filters={q:keyword.value.trim(),direct,...(current()?{code_id:chosen}:{coding:chosen})};
      if(!append)list.replaceChildren();
      status.textContent="正在查找原句…";
      try{
        const r=await post(scope,"query",{filters,cursor:append?next:null},kill.signal);
        if(!live()||task!==seq)return;
        if(book.serial!==r.serial){refresh();return;}
        status.textContent=r.total+" 条摘录 · "+r.sources+" 份资料 · "+(direct?"直接赋码":current()?"包含子码，同句只计一次":"按原句位置去重")+"。打开时核对出处。";
        next=r.cursor;
        one(root,"more")?.remove();
        if(!r.total){
          list.innerHTML=`<div class="empty-state">${chosen||filters.q?"当前范围没有匹配的摘录。":"打开资料原文，选择一句话，点「编码」。"}<div>${btn("start",chosen||filters.q?"查看全部摘录":"去检索原文","secondary")}</div></div>`;
          one(root,"start").onclick=()=>{if(chosen||filters.q){chosen="";direct=false;keyword.value="";refresh();}else switchView("search");};
          return;
        }
        const full=paths(book.codes),seen=new Set(),duplicate=new Set();
        for(const c of book.codes.filter(open)){
          if(seen.has(c.name_key))duplicate.add(c.name_key);
          seen.add(c.name_key);
        }
        const shortName=new Map(book.codes.map(c=>[c.id,duplicate.has(c.name_key)?full.get(c.id):c.name]));
        for(const x of r.items){
          const b=document.createElement("button");
          b.className="qa-entry";
          b.innerHTML=`<span class="ev-note">${esc(x.title_snapshot)} · ${esc(window.EvidenceUI.editions[x.edition])} · ${esc(locationLabel(x.selector.location))}</span>
            <span class="qa-text">${esc(x.exact)}</span><span>${x.marks.filter(m=>open(m)).map(m=>marker(shortName.get(m.code_id)+(m.pending?" · 待复核":""))).join("")||"点击赋码"}</span>`;
          b.dataset.excerpt=x.id;
          b.onclick=()=>{
            const ids=[...list.querySelectorAll(".qa-entry")].map(row=>row.dataset.excerpt);
            const queue={ids,recent,locate};
            itemDialog(scope,x.id,async()=>{
              const last=window.MatrixFlow.position(scope)?.key;
              const offset=list.scrollTop;
              await refresh();
              if(!live())return;
              list.scrollTop=offset;
              locate(last);
            },showEvidence,queue);
          };
          list.append(b);
        }
        if(next){
          list.insertAdjacentHTML("beforeend",btn("more","再看 50 条"));
          one(root,"more").onclick=()=>queryRows(true);
        }
      }catch(e){if(task===seq)error(e);}
    }
    find.oninput=displayTree;
    let timer;
    keyword.oninput=()=>{
      clearTimeout(timer);
      list.replaceChildren();
      seq++;kill?.abort();
      if(book)timer=setTimeout(()=>queryRows(),180);
      else refresh();
    };
    refresh();
    async function resume(){
      // A round trip to read the source should keep the current page, scroll and focus.
      if(!live()||!book)return;
      const task=seq;
      try{
        const now=await post(scope,"book");
        if(live()&&task===seq&&book.serial!==now.serial)await refresh();
      }catch(e){if(task===seq)error(e);}
    }
    if(window.ResearchComparison){
      return window.ResearchComparison.mount(root,scope,showEvidence,{refresh,resume});
    }
    return {refresh,resume};
  }
  window.Qualitative={linkCapture,mount,itemDialog,ui:{action,dialog,btn,one,ctrl,post,locationLabel,paths,stamp,editCode,manage,label,open,definitions}};
})();
