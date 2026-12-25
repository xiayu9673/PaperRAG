/* Cleaning, research evidence and coding share one project-bound view. No browser storage or clipboard writes. */
(() => {
  "use strict";
  const kinds={person:"人物",contact:"联系方式",id:"个人标识",org:"单位",place:"地点",birth:"出生信息",rare:"特殊经历",other:"其他信息"};
  const decisions={mask:"遮盖",keep:"保留",pending:"待核对",general:"概括"};
  const relation={same:"同一人",different:"不同人",uncertain:"暂时分开",risk:"残留风险",excess:"遮盖过宽"};
  const clients={codex:"Codex CLI",antigravity:"Antigravity（反重力）",claude:"Claude Code",api:"当前 API"};
  const models={codex:"gpt-6.3-astra",antigravity:"gemini-4-neon-high",claude:"claude-opus-5-5",api:""};
  const btn=(a,text,style="ghost",attrs="")=>`<button type="button" class="btn btn-sm btn-${style}" data-pr="${a}" ${attrs}>${esc(text)}</button>`;
  const opt=(items,value)=>Object.entries(items).map(([k,t])=>`<option value="${esc(k)}" ${value===k?"selected":""}>${esc(t)}</option>`).join("");
  const cut=(t,n=33)=>Array.from(t).slice(0,n).join("")+(Array.from(t).length>n?"…":"");
  const cp=(t,a,b)=>Array.from(t).slice(a,b).join("");
  const highlight=(text,a,b)=>esc(cp(text,0,a))+"<mark>"+esc(cp(text,a,b))+"</mark>"+esc(cp(text,b));
  const edition=d=>d.edition==="confirmed"?"已确认忠实稿":"原始转录";
  const when=t=>new Date(t).toLocaleString("zh-CN",{hour12:false});
  const name=d=>d.rel_path.split("/").at(-1);
  const disabled=v=>v?"disabled":"";
  let active=null;
  async function open(project,from="",origin=null){
    if(active?.open||!project)return;
    const d=active=document.createElement("dialog"), launcher=document.activeElement;
    d.className="prv";d.setAttribute("aria-labelledby","pr-title");
    d.innerHTML=`<header><div class="view-title-line"><span class="breadcrumb">${esc(formatProjectName(project))}</span><h2 id="pr-title">生成脱敏副本</h2></div>
      <nav id="pr-nav"></nav>${btn("close","关闭")}</header>
      <div id="pr-message" role="status" hidden></div><div id="pr-error" role="alert" hidden></div>
      <div id="pr-main"></div>`;
    document.body.append(d);
    const el=k=>d.querySelector("#pr-"+k), main=el("main");
    let ctx={project},catalog,data,doc="",unit=0,chosen="",filter="all",busy=false,paused=false,screen="",timer,expire;
    let client="codex",model=models.codex,format="txt",preview=null,focus=null,grant=null;
    let selected=[],pool=[],follow="",legend="";
    const live=()=>active===d&&d.open&&state.selectedProject===project;
    let purpose="internal",equal=false;
    const purposes={internal:"研究组内核对",review:"助手复核用稿",share:"对外分享"};
    const current=()=>data?.docs[doc];
    const entries=()=>Object.entries(data?.docs||{});
    function tell(text="",target="message"){el(target).textContent=text;el(target).hidden=!text;}
    function resetIdle(){clearTimeout(expire);expire=setTimeout(()=>d.close(),14*60*1000);}
    function dismiss(){
      clearTimeout(timer);clearTimeout(expire);paused=true;
      if(ctx.session)api("/api/privacy/lock",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(ctx)}).catch(()=>{});
      if(active===d)active=null;
      d.remove();data=catalog=preview=grant=null;
      if(launcher?.isConnected)launcher.focus({preventScroll:true});
    }
    d.addEventListener("close",dismiss,{once:true});
    d.showModal();
    async function send(action,extra={}){
      if(!live())throw new Error();
      const result=await api("/api/privacy/"+action,{method:"POST",headers:{"Content-Type":"application/json"},
        cache:"no-store",body:JSON.stringify({...ctx,...extra})});
      if(!live())throw new Error();
      if(result.session){
        data=result;ctx={...ctx,revision:result.revision,session:result.session};resetIdle();
      }
      return result;
    }
    async function perform(fn){
      if(busy||!live())return;
      busy=true;tell("","error");tell();main.setAttribute("aria-busy","true");
      try{await fn()}
      catch(e){if(live()){tell();tell(e instanceof StudioProblem?e.message:"操作未完成，请刷新记录后重试。","error")}}
      finally{busy=false;main.removeAttribute("aria-busy")}
    }
    function header(where,wide=false){
      screen=where;
      d.classList.toggle("prv-wide",wide);main.className="prv-"+where;
      preview=grant=null;clearTimeout(timer);
      el("nav").innerHTML=!data?"":`${where==="board"?
        btn("choose","选稿")+btn("history","记录")+btn("ai","助手复核","secondary")+btn("preview","预览副本","primary",disabled(!current()?.complete)):
        doc?btn("back","返回核对","secondary"):""}${btn("refresh","刷新")}`;
      main.scrollTop=0;
    }
    function login(){
      header("login");
      const create=!catalog.exists,mode=catalog.mode||(catalog.device?"device":"password");
      main.innerHTML=`<h3>${create?"创建本机身份映射":"解锁本机身份映射"}</h3>
        <p>原件只读。姓名、代号和核对记录单独加密保管，不进入常规备份或 MCP。普通知识库仍可按既有权限读取原稿。</p>
        <label>保护方式<select id="pr-mode" ${disabled(!create)}>${opt(catalog.device?{device:"当前系统账户",password:"独立口令"}:{password:"独立口令"},mode)}</select></label>
        <p id="pr-device">使用本机系统凭据。重装系统、换账户或丢失密钥可能无法找回映射。</p>
        <div id="pr-pass"><label>独立口令<input id="pr-secret" type="password" autocomplete="off" maxlength="512"></label>
        ${create?'<label>重复口令<input id="pr-again" type="password" autocomplete="off" maxlength="512"></label>':""}
        <p>至少 12 个字符，遗忘后无法恢复。口令仅在本机使用。</p></div>
        <footer>${btn("unlock",create?"创建并选稿":"解锁","primary")}</footer>`;
      el("mode").onchange=()=>{el("pass").hidden=el("mode").value==="device";el("device").hidden=!el("pass").hidden;};
      el("mode").onchange();
      (el("pass").hidden?main.querySelector("button"):el("secret")).focus();
    }
    function choose(){
      header("choose");
      main.innerHTML=`<h3>选取本项目访谈</h3><p>仅处理可定位的正文与发言标签，原音、图片、附件和批注不随副本交付。${catalog.mounted?"当前为外部只读目录。":""}</p>
        ${catalog.files.map((f,i)=>{
          const version=from===f.rel_path&&origin?origin.edition:f.edition;
          return `<div class="prv-file"><label><input type="checkbox" data-source="${i}" ${disabled(f.stale)} ${f.rel_path===from&&!f.stale?"checked":""}>${esc(f.rel_path)}</label>
          ${f.stale?"请先核对已变化的原件":f.version?`<select aria-label="稿件版本" id="pr-version-${i}">${opt({confirmed:"已确认忠实稿",original:"原始转录"},version)}</select>`:"原始转录"}</div>`;
        }).join("")||"<p>没有可选的访谈，请在一手资料清洗中检查材料类型。</p>"}
        <label><input id="pr-scan" type="checkbox" checked>本机扫描敏感信息，未安装模型时仅用规则</label>
        <details><summary>离线识别模型 · ${catalog.model_files?"已找到目录，扫描时校验":"尚未导入"}</summary>
        <p>如已有获准使用的两个中文模型，可从本机复制到模型缓存，约 488 MiB。仅接受通过校验的 p、x 文件。不会联网下载。只影响新扫描。</p>
        ${catalog.model_files?"":btn("install","选择并导入本机模型","secondary")}</details>
        <footer>${btn("add","开始逐段核对","primary",disabled(!catalog.files.length))}</footer>`;
    }
    function jump(id,n=0,mark="",at=null){
      doc=id;unit=n;chosen=mark;focus=at;filter="all";board();
    }
    function resume(){
      let entry=entries().find(([id,x])=>x.rel_path===from&&!x.stale&&(!origin||x.edition===origin.edition));
      if(entry){
        const [id,x]=entry;
        if(origin){
          const i=x.units.findIndex(r=>r.segment_id===origin.segment);
          if(origin.rev!==x.source_rev||i<0||cp(x.units[i].text,origin.start,origin.stop)!==origin.exact){
            choose();tell("摘录版次或位置已变，请返回研究证据重新核对。","error");return;
          }
          jump(id,i,"",{...origin,field:"text"});origin=null;return;
        }
        jump(id,Math.max(0,x.units.findIndex(u=>!u.approved)));return;
      }
      if(from||!entries().length)choose();
      else jump(entries().find(([,x])=>!x.stale)?.[0]||entries()[0][0]);
    }
    async function add(){
      const sources=[...main.querySelectorAll("[data-source]:checked")].map(node=>{
        const i=node.dataset.source,f=catalog.files[i],version=el("version-"+i)?.value;
        return version==="original"?{...f,edition:"original",version:""}:f;
      });
      if(!sources.length){tell("请至少选一篇访谈。","error");return}
      const scan=el("scan").checked;
      if(!sources.some(s=>s.rel_path===from)){origin=null;from=sources[0].rel_path}
      tell("正在读取所选版本…");await send("add",{sources,scan});tell();
      if(scan)await scanAll(true);else resume();
    }
    async function scanAll(fresh=false,rulesOnly=false,single=""){
      paused=false;
      const ids=entries().filter(([k,x])=>(!single||single===k)&&!x.scan_done&&!x.stale).map(([id])=>id);
      for(const [j,id] of ids.entries()){
        while(live()&&!paused&&!data.docs[id].scan_done){
          const x=data.docs[id];doc=id;unit=0;chosen="";
          header("scan");
          main.innerHTML=`<h3>本机扫描　${j+1} / ${ids.length} 篇</h3><p>${esc(name(x))} · 已检查 ${x.progress} / ${x.units.length} 段</p>
            <progress aria-label="当前稿扫描进度" value="${x.progress}" max="${x.units.length}"></progress>
            <footer>${btn("pause","本批后暂停","secondary")}</footer>`;
          try{await send("scan",{doc:id,offset:x.progress,rules_only:rulesOnly})}
          catch(e){if(live()){board();tell("扫描中断，已完成的段落保留。可继续扫描或仅用规则完成剩余段落。");}throw e}
        }
      }
      if(live()){
        if(!paused&&ids.length){
          tell("正在查找项目内遗漏的称呼…");
          await send("sweep",{automatic:true});tell();
        }
        if(fresh)resume();else jump(ids[0]||doc);
        if(paused)tell("已保留扫描进度，可继续未完成的稿件。")
      }
    }

    const persons=()=>entries().flatMap(([id,x])=>x.marks.filter(m=>m.kind==="person"&&m.choice==="mask"&&!x.stale).map(m=>({...m,doc:id})));
    const getMark=()=>current().marks.find(m=>m.id===chosen);
    function board(){
      const x=current();
      if(!x){choose();return}
      header("board",true);
      const u=x.units[unit], total=x.units.length;
      const marks=x.marks.filter(m=>m.unit===unit).sort((a,b)=>a.field.localeCompare(b.field)||a.start-b.start);
      const m=marks.find(v=>v.id===chosen)||(!focus&&marks.find(v=>v.choice==="pending"));
      chosen=m?.id||"";
      const locked=x.stale||!x.scan_done;
      const linked=data.links.some(e=>[e.left,e.right].includes(chosen));
      const ids=x.units.map((v,i)=>i).filter(i=>{
        const row=x.units[i];
        return filter==="all"||(filter==="unchecked"&&!row.approved)||(filter==="pending"&&row.pending&&!row.omit)||
               (filter==="clean"&&!x.marks.some(t=>t.unit===i&&t.field==="text"))||
               (filter==="person"&&x.marks.some(t=>t.unit===i&&t.kind==="person"&&t.field==="text"));
      });
      const approved=x.units.filter(v=>v.approved).length;
      const problem=x.stale?"此版本已失效，旧稿只供回看。请重新选稿。":x.blocked?"关联稿件已失效，请在记录中撤回相关身份关系。":
        u.collision?"原句与系统代号重名，请标记后替换或跳过此段。":"";
      const maskList=marks.map(t=>btn("pick",`${t.field==="speaker"?"发言标签":kinds[t.kind]} · ${cut(t.exact,16)}　${decisions[t.choice]}${t.choice==="mask"&&t.code?t.code:""}`,"ghost",
          `data-id="${t.id}" aria-pressed="${t.id===chosen}"`)).join("");
      main.innerHTML=`<div class="prv-bar">
        <select aria-label="当前稿件" id="pr-doc">${opt(Object.fromEntries(entries().map(([k,t])=>[k,t.rel_path+" · "+edition(t)+(t.stale?"（失效）":"")])),doc)}</select>
        <span>已核对 ${approved} / ${total} 段</span><small>${esc(x.profile)}</small>${!locked?btn("rescan","补扫本稿"):""}${entries().some(([,v])=>!v.scan_done&&!v.stale)?btn("continue","继续扫描","secondary")+btn("rules","仅用规则继续"):""}
        </div>${problem?`<div class="prv-warn">${problem}</div>`:""}
        <div class="prv-grid"><aside>
        <select id="pr-filter" aria-label="筛选发言">${opt({all:"全部发言",unchecked:"尚未核对",pending:"待处理候选",person:"含人物称呼",clean:"正文无候选"},filter)}</select>
        <div class="prv-list">${ids.map(i=>{const v=x.units[i];return btn("row",`${i+1}　${v.omit?"已跳过":v.approved?"已核对":v.pending?v.pending+" 处待定":"待核对"}\n${cut(v.text,21)}`,"ghost",`data-unit="${i}" aria-pressed="${unit===i}"`)}).join("")||"没有符合条件的发言。"}</div></aside>
        <article>
          <div class="prv-line"><strong>${esc(u.location)}</strong>${btn("prev","上一段","ghost",disabled(!unit))}${btn("next","下一段","ghost",disabled(unit+1===total))}</div>
          <div class="prv-label">${edition(x)} · 在下方选择原字补标或调整范围</div>
          ${u.speaker?`<input type="text" readonly aria-label="原发言标签" id="pr-speaker">`:""}
          <textarea id="pr-text" aria-label="当前段原文" readonly rows="${Math.min(14,Math.max(4,Math.ceil(u.text.length/28)+1))}"></textarea>
          <div class="prv-line">${btn("manual","选区补标","secondary",disabled(locked))}
          ${m&&!linked?btn("adjust","按选区改范围","ghost",disabled(locked)):""}<small id="pr-selection"></small></div>
          <h3>副本对照</h3>
          <div id="pr-copy">${u.omit?"此段已从交付物中排除。":`<strong>${esc(u.label)}</strong>　${esc(u.copy)}`}</div>
          ${u.pending&&!u.omit?'<small>待核对处暂时遮盖，处理后才可交付。</small>':""}
          ${[unit-1,unit+1].filter(i=>x.units[i]).map(i=>`<details><summary>${i<unit?"上一":"下一"}段原文</summary><p>${esc(x.units[i].text)}</p></details>`).join("")}
        </article>
        <section class="prv-actions">
          <h3>逐处核对</h3><div class="prv-marks">${maskList||'<small>未检出候选，请通读原文，注意罕见经历和组合线索。</small>'}</div>
          ${m?`<small>${esc(m.why)} · 第 ${m.start+1}–${m.stop} 字</small>
            ${m.hints?.length?`<p class="prv-flag">${esc(m.hints.join("。"))}</p>`:""}
            ${m.evidence?.length>1?`<details><summary>核对重叠边界</summary>${m.evidence.map(v=>`<p>${esc(v.reason)} · ${kinds[v.kind]} · ${v.start+1}–${v.stop}</p>`).join("")}</details>`:""}
            ${m.general?`<p>概括为 ${esc(m.general)}</p>`:""}`:""}
          <label>类别<select id="pr-kind" ${disabled(locked||linked)}>${opt(kinds,m?.kind||"person")}</select></label>
          ${!locked&&!linked?`<label>概括语（选填）<input id="pr-general" type="text" value="${esc(m?.general||"")}" maxlength="60" placeholder="例如，乡镇工作人员"></label>
            ${m?`<div class="prv-line">${btn("mask","遮盖","secondary")}${btn("general","用概括语")}${btn("keep","仅保留这处")}${btn("remove","撤去标记")}</div>`:""}`:""}
          ${linked?'<small>先撤回关系，再改动已关联的标记。</small>':""}
          ${!locked&&m?.kind==="person"?`<div class="prv-line">${btn("repeat","查找其他提及","secondary")}${m.choice==="mask"?btn("relate","核对同一人","secondary"):""}</div>`:""}
          ${!locked&&m?.code&&m.choice==="mask"?`<details><summary>更改此人代号</summary>
            <label>代号<input type="text" id="pr-code" placeholder="如受访者07" maxlength="18"></label>
            <small>同时更新关联的 ${m.size} 处，需重新核对。</small>${btn("rename","确认改名","secondary")}</details>`:""}
        </section></div>
        <footer><small>${x.complete?"已逐段核对，可预览独立副本。":u.approved?"本段已核对。":"核对金额、否定词和人物组合。原件不变。"}</small>
        ${locked||x.blocked?"":u.approved?btn("clear","重新核对本段","secondary"):
         btn("omit","排除本段")+btn("approve","本段已核对","primary",disabled(u.pending||u.collision))}</footer>`;
      el("filter").onchange=()=>{filter=el("filter").value;board()};
      el("doc").onchange=()=>jump(el("doc").value);
      legend="text";
      for(const f of ["speaker","text"]){
        const input=el(f);if(!input)continue;
        input.value=u[f];
        input.onfocus=input.onselect=()=>{legend=f};
      }
      const spot=focus||m;focus=null;
      if(spot){
        const input=el(spot.field);
        if(input){
          legend=spot.field;input.focus({preventScroll:true});
          input.setSelectionRange(cp(input.value,0,spot.start).length,cp(input.value,0,spot.stop).length);
          el("selection").textContent=`已定位 ${spot.start+1}–${spot.stop} 字`;
        }
      }
      main.querySelector('[data-pr="row"][aria-pressed=true]')?.scrollIntoView({block:"nearest"});
    }
    function selection(input){
      const a=input.selectionStart,b=input.selectionEnd,s=input.value;
      if(a===b||!s.slice(a,b).trim())return null;
      return {start:Array.from(s.slice(0,a)).length,stop:Array.from(s.slice(0,b)).length,exact:s.slice(a,b)};
    }
    async function edit(cmd){
      const m=getMark();
      const adjust=["manual","adjust"].includes(cmd);
      const pos=adjust?selection(el(legend)):m;
      if(!pos){tell("请先在发言标签或原文中选中连续文字。","error");return}
      const general=el("general")?.value.trim()||"";
      const choice=adjust?(general?"general":"mask"):cmd;
      const payload={doc,unit,field:adjust?legend:m.field,start:pos.start,stop:pos.stop,exact:pos.exact,
        id:cmd==="manual"?null:m.id,choice,kind:el("kind").value,general};
      await send("edit",payload);
      chosen=current().marks.find(v=>v.unit===unit&&v.field===payload.field&&v.start===pos.start)?.id||"";
      if(current().units[unit].pending&&cmd!=="manual")chosen="";
      board();
    }
    function relate(){
      header("relate");
      const list=persons(),left=list.find(m=>m.id===chosen);
      const options=list.filter(m=>m.entity!==left.entity).sort((a,b)=>Number(b.exact===left.exact)-Number(a.exact===left.exact));
      const sample=m=>{
        const t=data.docs[m.doc],r=t.units[m.unit];
        return `<div class="prv-quote"><strong>${esc(name(t))} · 第 ${m.unit+1} 段 · ${esc(m.code)}</strong>
        <p>${m.field==="text"?highlight(r.text,m.start,m.stop):`<mark>${esc(m.exact)}</mark>　${esc(r.text)}`}</p>
        <small>${esc(m.hints.join("。"))}</small></div>`;
      };
      main.innerHTML=`<h3>核对两处称呼</h3>${sample(left)}
        ${options.length?`<label>对照另一处<select id="pr-other">${opt(Object.fromEntries(options.map(m=>[m.id,`${cut(m.exact)} · ${name(data.docs[m.doc])} · 第 ${m.unit+1} 段 · ${m.code}`])),options[0].id)}</select></label>
        <div id="pr-comparison"></div>`:"<p>没有其他已确认为人物代号的称呼，请先核对候选。</p>"}`;
      if(!options.length)return;
      el("other").onchange=async()=>{
        const right=options.find(m=>m.id===el("other").value);
        const affected=list.filter(m=>[left.entity,right.entity].includes(m.entity));
        const docs=[...new Set(affected.map(m=>data.docs[m.doc].rel_path))];
        const box=el("comparison");
        box.textContent="正在核对称呼与身份线索…";
        let pair;
        try{pair=await send("compare",{left:left.id,right:right.id})}
        catch(e){box.textContent="两端版本已变化，请刷新后再核对。";return}
        if(!box.isConnected||el("other").value!==right.id)return;
        box.innerHTML=sample(right)+`<strong>${esc(pair.advice)}</strong>　${esc(pair.reasons.join(" "))}`+`<p>影响 ${affected.length} 处 · ${esc(docs.join("、"))}。同一人采用较早代号。相关段落需重新核对。</p>
          <p>同名和同岗不能单独证明同人。暂时分开或认定为不同人后，撤回决定前禁止合并。</p>
          <footer>${btn("uncertain","暂时分开","secondary")}${btn("different","不同人","secondary")}${btn("same","确认同一人","primary",disabled(pair.blocked))}</footer>`;
      };el("other").onchange();
    }
    async function previewCopy(){
      const v=await send("preview",{doc,fmt:format,purpose});
      header("preview",true);preview=v;
      main.innerHTML=`<div class="prv-bar"><h3>交付前核对</h3><select id="pr-purpose" aria-label="交付用途">${opt(purposes,purpose)}</select><select id="pr-format" aria-label="副本格式">${opt({txt:"纯文本 TXT",docx:"Word DOCX"},format)}</select>
        ${btn("locate","选字查回原句","secondary")}</div>
        <textarea id="pr-final" readonly aria-label="完整脱敏副本"></textarea><div id="pr-hits"></div>
        <p>${purpose==="share"?"分享前请再次检查工作单位、地点与罕见经历能否合起来认出个人。":purpose==="review"?"交给助手前，请优先用工作台的助手复核来限制范围。":""}仅保存上方正文和处理后的发言标签。文件使用随机名称。请检查组合线索与交付对象，代号稿仍可能识别个人。</p>
        <footer><small>${esc(v.folder)}</small>${btn("export","确认并生成独立副本","primary")}</footer>`;
      el("final").value=v.text;
      el("purpose").onchange=()=>perform(async()=>{purpose=el("purpose").value;await previewCopy()});
      el("format").onchange=()=>perform(async()=>{format=el("format").value;await previewCopy()});
    }
    let hits=[];
    async function locate(){
      const pos=selection(el("final"));
      if(!pos){tell("请选择副本中的连续文字。","error");return}
      const r=await send("locate",{...pos,stamp:preview.stamp,doc});
      hits=r.ranges;
      el("hits").innerHTML=hits.map((p,i)=>btn("origin",`${p.location} · ${p.changed?"已替换，核对原话":"原字"} · ${cut(p.exact,22)}`,"secondary",`data-i="${i}"`)).join("");
    }

    const status={submitted:"已提交，回执未确认",verified:"已核验",failed:"未收到有效答复，可能已提交",rejected:"引用或格式未通过核验",expired:"版本已变化",stopped:"已停止，已提交内容无法撤回"};
    function receipt(r){
      const container=`data-id="${r.id}"`;
      const subtitle=`${clients[r.client]} · ${esc(r.model)} · ${when(r.at)} · ${r.invalid?"旧版，仅供回看":status[r.status]}`;
      const info=r.result?.opinions?.map(item=>`<div class="prv-quote"><strong>${relation[item.choice]}</strong>　${esc(item.reason)}
        <div>${item.quotes.map(q=>btn("quote",q.row+" · "+cut(q.exact,30),"secondary",container+` data-row="${esc(q.row)}" data-offset="${q.start}" data-stop="${q.stop}" ${disabled(r.invalid)}`)).join("")}</div></div>`).join("");
      return `<section class="prv-receipt"><strong>${subtitle}</strong>
        <small>${r.stage==="select"?"补证申请":"定向复核"} · ${r.reported?"客户端已回报型号":"请求型号，未独立回报"}${r.usage?.input_tokens!=null?` · 输入 ${r.usage.input_tokens}，输出 ${r.usage.output_tokens} 词元`:""}</small>
        ${r.stage==="select"&&r.result?`<p>${r.result.read.length?"申请补看 "+r.result.read.join("、"):"未申请额外片段"}。未自动发送补证。</p>
        ${!r.invalid?btn("follow","预览本次复核","secondary",container):""}`:info||(r.result?"<p>本轮未提出新意见。</p>":"")}
        ${!r.invalid&&r.status!=="verified"&&r.id!==data.running?btn("retry","重新预览未完成请求","secondary",container):""}
        ${!r.invalid&&r.stage==="judge"?btn("again","另一模型复核相同范围","ghost",container):""}
        <details><summary>回放已批准的片段</summary>${Object.entries(r.rows).map(([k,t])=>`<p>${esc(k)}　${esc(t)}</p>`).join("")}</details>
      </section>`;
    }
    function history(){
      header("history");
      const marks=new Map(entries().flatMap(([k,x])=>x.marks.map(m=>[m.id,`${name(x)} 第${m.unit+1}段 · ${cut(m.exact,20)}`])));
      main.innerHTML=`<h3>交付记录</h3>
        ${data.deliveries.slice().reverse().map(t=>`<div class="prv-file"><span>${esc(t.filename)} · ${purposes[t.purpose]||"组内核对"} · ${when(t.at)}${t.invalid?" · 旧版，已交付文件需自行收回":""}</span>${btn("reveal","查看文件","secondary",`data-file="${esc(t.filename)}"`)}</div>`).join("")||"<p>尚未生成副本。</p>"}
        <h3>助手意见</h3>${data.reviews.slice().reverse().map(receipt).join("")||"<p>还没有外部复核。</p>"}
        <h3>人工决定</h3>${data.events.slice().reverse().map(e=>{
          const desc=e.action==="rename"?`代号变更 · ${e.code}`:e.action==="link"?`${marks.get(e.left)||"旧标记"} ↔ ${marks.get(e.right)||"旧标记"} · ${relation[e.choice]}`:
            `${name(data.docs[e.doc])} · ${cut((e.after||e.before).exact,22)} · ${decisions[e.after?.choice]||"撤去标记"}`;
          return `<div class="prv-file"><span>${esc(desc)}<small>${when(e.at)}</small></span>
            ${e.undone?"已撤销":btn("undo",e.action==="link"?"撤回关系":"撤销","secondary",`data-id="${e.id}"`)}</div>`;
        }).join("")||"<p>还没有逐处决定。</p>"}`;
    }
    function quote(button){
      const r=data.reviews.find(v=>v.id===button.dataset.id);
      const x=r.anchors[button.dataset.row],a=Number(button.dataset.offset),b=Number(button.dataset.stop);
      const p=x.ranges.find(v=>v.end>a&&v.begin<b);
      if(!p)return;
      const at=p.changed?p:{...p,start:p.start+Math.max(0,a-p.begin),stop:p.stop-Math.max(0,p.end-b)};
      jump(x.doc,x.unit,p.mark,at);
      tell("已定位复核意见对应的原句。助手意见不会自动写入人工决定。");
    }
    const refkey=(id,i)=>id+"/"+i;
    const refs=list=>list.map(k=>{const [doc,unit]=k.split("/");return {doc,unit:Number(unit)}});
    function agent(reset=false){
      header("ai");
      if(reset){selected=[];pool=[];follow="";equal=false;}
      const items=entries().filter(([,x])=>x.complete);
      if(!items.length){main.innerHTML="<p>请先逐段核对至少一篇访谈。只有核准副本中的片段能用于复核。</p>";return}
      if(reset&&current()?.complete&&!current().units[unit].omit)selected=[refkey(doc,unit)];
      main.innerHTML=`<h3>选择已核准的段落</h3><p>主段直接进入本次预览。备选补证只提供编号与相对位置，助手申请后需另行批准正文。每个接收方单独授权。</p>
        <div class="prv-bar"><label>接收方<select id="pr-client">${opt(clients,client)}</select></label>
        <label>模型<input type="text" id="pr-model" maxlength="96" value="${esc(model)}" ${disabled(client==="api")}></label></div>
        ${items.map(([id,x])=>`<details open><summary>${esc(x.rel_path)} · ${edition(x)}</summary>${x.units.map((r,i)=>{
          const k=refkey(id,i);
          return r.omit?"":`<label class="prv-file"><span>第 ${i+1} 段　${esc(cut(r.copy,64))}</span>
            <select data-ref="${k}" aria-label="第 ${i+1} 段用途">${opt({none:"不发送",target:"主段",pool:"备选补证"},selected.includes(k)?"target":pool.includes(k)?"pool":"none")}</select></label>`;
        }).join("")}</details>`).join("")}
        <label><input type="checkbox" id="pr-equal" ${equal?"checked":""}>附上哪些编号写法相同的提示，会额外披露关系</label>
        <footer>${btn("plan","预览提交内容","primary")}</footer>`;
      el("client").onchange=()=>{client=el("client").value;model=models[client];el("model").value=model;el("model").disabled=client==="api"};
    }
    async function plan(){
      tell("正在核对版本和接收方…");
      const payload=follow?{client,model,follow}:{client,model,targets:refs(selected),pool:refs(pool)};
      const g=await send("ai_preview",{...payload,equal});
      header("grant");grant=g;tell();
      main.innerHTML=`<h3>${g.stage==="select"?"申请补证":"定向复核"} · 仅本次有效</h3>
        <p>${esc(g.recipient)} · ${esc(g.model)} · ${g.total} 段 · 1 次请求${g.estimate!=null?" · 预计 "+esc(g.estimate)+" "+esc(g.currency):""}</p>
        <p>${equal?"已勾选同写法提示。":""}以下文字会提交给接收方。编号与上下文仍可能暴露身份，请逐段检查。不会提交映射、文件名或原始录音。</p>
        ${Object.entries(JSON.parse(g.messages[1].content).rows).map(([k,t])=>`<div class="prv-quote"><strong>${esc(k)}</strong>　${esc(t)}</div>`).join("")}
        <details><summary>查看完整请求与补证目录</summary>${g.messages.map(m=>`<pre>${esc(m.content)}</pre>`).join("")}</details>
        <footer>${btn("ai","重新选择")}${btn("start","授权并提交一次","primary")}</footer>`;
    }
    async function poll(){
      await send("get");
      if(!data.running){history();return}
      header("waiting");
      main.innerHTML=`<h3>正在等待外部复核</h3><p>关闭窗口后可从记录查看结果。已提交的内容无法撤回。</p>${btn("stop","停止本轮","secondary")}`;
      timer=setTimeout(()=>perform(poll),1100);
    }
    async function sendGrant(){
      const {ticket,signature,client,model}=grant;
      await send("ai_start",{ticket,signature,client,model,confirmed:true});
      grant=null;await poll();
    }

    async function act(action,target){
      const id=target.dataset.id;
      const row=current()?.units[unit];
      switch(action){
        case "unlock":{
          const mode=el("mode").value,secret=mode==="device"?"":el("secret").value;
          if(mode==="password"&&el("again")&&el("again").value!==secret){tell("两次口令不一致。","error");return}
          tell("正在解锁本机映射…");await send("unlock",{mode,secret,create:!catalog.exists});
          tell();resume();return;
        }
        case "install":{
          tell("请选择本机模型文件夹，正在核对并复制文件…");
          const result=await send("install",{confirmed:true});
          if(result.installed){catalog.model_files=true;target.hidden=true}
          tell(result.installed?"离线模型已导入，扫描时将再次校验。":"已取消导入。");return;
        }
        case "add":return add();
        case "choose":case "refresh":{
          tell("正在核对项目版本…");
          catalog=await send("open");
          await send("get");tell();
          if(action==="choose"){from="";choose()}else board();return;
        }
        case "rescan":header("rescan");main.innerHTML=`<h3>补扫当前稿</h3><p>本机使用当前可用的模型和规则重新检查，保留已有标记和人工决定。新增候选所在段落需重新核对。扫描完成前暂停生成副本。</p><footer>${btn("run-rescan","开始补扫","primary")}</footer>`;return;
        case "run-rescan":await send("rescan",{doc,confirmed:true});return scanAll(false,false,doc);
        case "continue":return scanAll();
        case "rules":return scanAll(false,true);
        case "back":return board();
        case "row":unit=Number(target.dataset.unit);chosen="";return board();
        case "prev":case "next":unit+=action==="next"?1:-1;chosen="";return board();
        case "pick":chosen=id;return board();
        case "manual":case "adjust":case "mask":case "general":case "keep":case "remove":return edit(action);
        case "repeat":{
          const count=()=>entries().reduce((n,[,x])=>n+x.marks.length,0);
          const before=count();await send("repeat",{doc,id:chosen});board();
          tell(`新增 ${count()-before} 处待核对。已标注和未扫完的段落不会重复标记。`);return;
        }
        case "approve":case "omit":case "clear":{
          await send("approve",{doc,unit,stamp:row.stamp,omit:action==="omit",clear:action==="clear"});
          const units=current().units;
          if(action!=="clear"){
            let i=units.findIndex((r,j)=>!r.approved&&j>unit);
            if(i<0)i=units.findIndex(r=>!r.approved);
            if(i>=0)unit=i;
          }
          chosen="";board();if(units.every(r=>r.omit))tell("全部段落已排除，无法生成空副本。");return;
        }
        case "rename":await send("rename",{id:chosen,code:el("code").value,confirmed:true});board();return;
        case "relate":return relate();
        case "same":case "different":case "uncertain":
          await send("link",{left:chosen,right:el("other").value,choice:action,confirmed:true});board();tell("已保存关系。请重新核对受影响的段落。");return;
        case "history":await send("get");if(data.running)return poll();return history();
        case "undo":await send("undo",{event:id});history();tell("已撤回。请重新核对受影响的段落。");return;
        case "preview":return previewCopy();
        case "locate":return locate();
        case "origin":{const hit=hits[Number(target.dataset.i)];return jump(doc,hit.unit,hit.mark,hit)}
        case "export":{
          const result=await send("export",{doc,ticket:preview.ticket,fmt:format,purpose,confirmed:true});
          history();tell("独立副本已保存到 "+result.folder+"，原件未改动。");return;
        }
        case "reveal":await send("reveal",{filename:target.dataset.file});return;
        case "ai":return agent(true);
        case "plan":
          equal=el("equal").checked;
          model=el("model").value.trim();
          selected=[...main.querySelectorAll("[data-ref]")].filter(i=>i.value==="target").map(i=>i.dataset.ref);
          pool=[...main.querySelectorAll("[data-ref]")].filter(i=>i.value==="pool").map(i=>i.dataset.ref);
          follow="";return plan();
        case "start":return sendGrant();
        case "stop":await send("stop",{id:data.running});tell("已请求停止。已交给接收方的内容无法撤回。");return;
        case "quote":return quote(target);
        case "retry":{
          const r=data.reviews.find(t=>t.id===id);
          client=r.client;model=r.model;follow=r.follow;equal=r.equal;
          selected=r.targets.map(t=>refkey(t.doc,t.unit));pool=Object.values(r.directory).map(t=>refkey(t.doc,t.unit));
          return plan();
        }
        case "follow":case "again":{
          const r=data.reviews.find(t=>t.id===id);
          if(action==="follow"){equal=r.equal;client=r.client;model=r.model;follow=r.id;return plan()}
          equal=false;client=r.client==="codex"?"antigravity":"codex";model=models[client];follow="";
          selected=Object.values(r.anchors).map(t=>refkey(t.doc,t.unit));pool=[];return agent();
        }
      }
    }
    d.addEventListener("click",e=>{
      const b=e.target.closest("[data-pr]");if(!b||b.disabled)return;
      const a=b.dataset.pr;
      if(a==="close"){d.close();return}
      if(a==="pause"){paused=true;tell("正在保存本批进度…");return}
      perform(()=>act(a,b));
    });
    d.addEventListener("keydown",e=>{
      if(screen==="login"&&e.key==="Enter"&&e.target.type==="password"){e.preventDefault();perform(()=>act("unlock",e.target))}
    });
    await perform(async()=>{
      tell("正在读取项目…");catalog=await send("open");ctx=catalog.scope;tell();login();
    });
  }
  window.PrivacyUI={open};
})();
