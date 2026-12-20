/* Same matrix, different views. Assistant and local suggestions remain editable until approval. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,post,stamp,locationLabel}=window.Qualitative.ui;
  const {option,options,checks,checked,newDialog,queryDialog,matrixView,detail,quote,linkClicks,describeQuery,counts,units,writable}=window.ResearchComparison.ui;
  const views={matrix:"证据矩阵",bar:"条形图",heat:"热力图",list:"材料明细",timeline:"事件时间线",pairs:"编码共现"};
  const negative={item:"同一摘录未赋下列码",segment:"同一段未赋下列码",source:"已通读的同份文档未赋下列码",case:"同一案例未赋下列码",denial:"明确否认，改查已标记的否认编码"};
  const note=text=>`<p class="ev-note">${esc(text)}</p>`;
  const choices=(obj,id)=>Object.entries(obj).map(([k,v])=>option(k,v,id)).join("");
  const menu=(k,text,html)=>`<label>${text}<select name="${k}">${html}</select></label>`;
  function draftIntro(d){
    if(!d)return "";
    return `${d.question?`<b>${esc(d.question)}</b>`:""}${note("只执行下方勾选的条件。请检查未识别的词、时间与否定范围。")}
      ${d.warnings?.length?`<div class="ev-warn">${d.warnings.map(esc).join(" ")}</div>`:""}`;
  }
  function extraFields(env,d,f){
    const {cat}=env,s=f.search||{};
    return `<details class="qx-advanced" ${d?.negative||f.search?"open":""}><summary>排除范围、通读和原句文字</summary>
      ${menu("neg","如何理解没有或未提到",option("","不排除编码")+choices(negative,s.denial?"denial":s.absence))}
      <section class="qx-without"><b>排除这些编码中的任一个</b><div class="qa-row">${checks(cat.codes,"without",s.without||d?.excluded||[],x=>cat.paths.get(x.id))}</div>
        ${note("检查同一范围内的现有赋码。资料尚未通读时，不对整份文档作缺失判断。")}</section>
      <section class="qx-denial">${menu("denial-code","请选择明确表示否认的编码",option("","选择实际赋码")+cat.codes.map(x=>option(x.id,cat.paths.get(x.id),s.denial?f.intersect:"")).join(""))}</section>
      <div class="qc-pair">${menu("nature","材料性质",option("","不限性质")+options(["受访者陈述","政策依据","理论依据","经验事实","其他","待分"],s.nature))}
      <label>主列原句含有<input name="phrase" maxlength="160" value="${esc(s.phrase||"")}" placeholder="按原文字面查找"></label></div>
      <div class="qa-row">${[["interview","只看访谈转录"],["complete","只看人工登记通读的版本"]].map(([k,v])=>
      `<label class="qa-check"><input name="${k}" type="checkbox" ${s[k]?"checked":""}>${v}</label>`).join("")}</div></details>
      ${d?`<div class="qc-pair">${menu("query-unit","统计口径",choices(Object.fromEntries(Object.entries(units).filter(([k])=>k!=="summary")),d.unit))}
        ${menu("view","查看方式",choices(views,d.view))}</div>
        <label>保存查询（可选）<input name="save" maxlength="100" placeholder="起个名字，下次可调整并重新核对"></label>
        ${d.negative||d.warnings?.length?'<label class="qa-check"><input type="checkbox" name="ack">已核对未识别内容和歧义，按以上条件查询</label>':""}`:""}`;
  }
  function bindFields(d){
    const neg=ctrl(d,"neg"),complete=ctrl(d,"complete");
    neg.onchange=()=>{
      d.querySelector(".qx-without").hidden=!neg.value||neg.value==="denial";
      d.querySelector(".qx-denial").hidden=neg.value!=="denial";
      complete.disabled=neg.value==="source";
      if(complete.disabled)complete.checked=true;
    };
    neg.onchange();
  }
  function readFields(d,spec,draft){
    const scope=ctrl(d,"neg").value,f=spec.filters;
    const ack=ctrl(d,"ack");
    if(draft?.negative&&!scope)throw new StudioProblem("先选择排除范围或明确否认的编码。如无需否定条件，请返回修改问题。");
    if(ack&&!ack.checked)throw new StudioProblem("请先核对存在歧义的内容。");
    const s={phrase:ctrl(d,"phrase").value.trim(),complete:ctrl(d,"complete").checked,interview:ctrl(d,"interview").checked,nature:ctrl(d,"nature").value};
    if(scope==="denial"){
      const id=ctrl(d,"denial-code").value;
      if(!id)throw new StudioProblem("请指定已经人工核实的否认编码。没有这种编码时请先回看原话。");
      if(!spec.columns.length)spec.columns=[id];
      else if(!spec.columns.includes(id)&&id!==f.intersect){
        if(!f.intersect){f.intersect=id;f.range="item";}
        else f.also=[...new Set([...(f.also||[]),id])];
      }
      s.denial=true;
    }else if(scope){
      s.absence=scope;s.without=checked(d,"without");
      if(!s.without.length)throw new StudioProblem("请勾选要排除的编码。");
    }
    if(Object.values(s).some(Boolean))f.search=s;
  }
  function describe(f,cat){
    const s=f.search;
    if(!s)return "";
    return [s.interview?"仅访谈转录":"",s.nature,s.complete?"已通读":"",s.phrase?"原句含“"+s.phrase+"”":"",
      s.denial?"按明确否认的编码查找":"",s.without.length?negative[s.absence]+" "+s.without.map(k=>cat.paths.get(k)).join("、"):""].filter(Boolean).join(" · ");
  }
  function reopen(env,parent,plan,question,warnings=[]){
    const {cat}=env,q=plan.query,f=q.filters;
    const current=new Set(cat.codes.map(c=>c.id));
    if(q.cases.some(k=>!cat.byCase.has(k)||cat.byCase.get(k).archived)||
      [...q.columns,f.intersect,...(f.also||[]),...(f.search?.without||[])].some(k=>k&&!current.has(k))||
      f.topic&&!cat.topics.some(t=>t.id===f.topic))throw new StudioProblem("部分案例或编码已停用，请重新描述范围。");
    queryDialog(env,{...plan,question,warnings},parent);
  }
  async function ask(env){
    const {cat,scope}=env;
    const saved=await writable(scope,cat,"explore/list",{});
    if(env.mode!=="matrix"||!env.host.isConnected||env.cat!==cat)return;
    const examples=cat.codes.slice(0,2).map(c=>"「"+c.name+"」");
    const example=(examples.length>1?"按村比较同一案例中同时有"+examples.join("和")+"的资料数，画条形图":"列出"+examples.join("")+"的原话");
    const d=newDialog("组合查询",`<label>想查什么？<textarea rows="3" name="question" maxlength="1200"
      placeholder="${esc(example)}"></textarea></label>
      <div class="qa-row">${btn("example","试用本项目示例")}</div>
      ${note("本机按当前项目的案例、属性、编码和范围识别条件。可用引号标出名称，输入“原句包含「交通费」”限定文字。先生成草案，核对后才执行。")}
      ${saved.queries.length?`<h3>已保存的查询</h3>${saved.queries.map((r,i)=>`<div class="ev-between qx-saved"><b>${esc(r.name)}</b>
        <div class="qa-row">${btn("load-"+i,"查看条件","secondary")}${btn("remove-"+i,"删除")}</div></div>`).join("")}`:""}`,
      btn("parse","识别条件","primary"));
    const input=ctrl(d,"question");
    input.focus();
    one(d,"example").onclick=()=>{input.value=example;input.focus();};
    action(d,"parse",async()=>{
      if(!input.value.trim())throw new StudioProblem("请输入问题，也可以先试用示例。");
      const data=await writable(scope,cat,"explore/draft",{question:input.value});
      if(d.open)queryDialog(env,{...data,question:input.value},d);
    });
    saved.queries.forEach((row,i)=>{
      action(d,"load-"+i,()=>reopen(env,d,row.plan,row.name,["将按当前码本和案例重新计算，请核对筛选条件。"]));
      action(d,"remove-"+i,async()=>{
        if(await confirmAction("删除已保存的查询？","只删除这组条件。已经保存的快照、原句和赋码保留。","删除")){
          await writable(scope,cat,"explore/delete",{id:row.id,confirmed:true});d.close();env.refresh();
        }
      });
    });
  }
  function suggestions(env,task){
    const rows=task.audit.filter(x=>x.data.query);
    const d=newDialog("助手的查询建议",note("助手只给出草案。确认后由本机在当前项目内查询，结果不回传助手。")+
      rows.map((r,i)=>`<p>${esc(r.data.proposal)}</p>${btn("check-"+i,"核对条件","secondary")}`).join(""));
    rows.forEach((r,i)=>action(d,"check-"+i,()=>reopen(env,d,r.data.query,r.data.proposal,
        ["请特别核对本机查询的案例范围和授权给助手的材料范围。"])));
  }
  async function submit(env,d,parent,query){
    const plan={query,view:ctrl(d,"view").value,unit:ctrl(d,"query-unit").value};
    const save=ctrl(d,"save").value.trim();
    const p=await writable(env.scope,env.cat,"explore/preview",{plan});
    if(!d.open||!await confirmAction("执行这组查询？",[
      ["案例",p.cases.join("、")||"没有符合条件的案例"],["主列编码",p.columns.join("、")],
      ["筛选范围",p.scope],["查看方式",p.view+" · "+p.unit],["保存为",save],
      ["计数","仅使用有案例归属且有效的人工赋码。空白不代表否认。"]],"确认查询")||!d.open)return;
    const r=await writable(env.scope,env.cat,"explore/run",{ticket:p.ticket,confirmed:true,save,compact:true});
    if(!d.open)return;
    d.close();parent?.close();
    Object.assign(env,{query:r.plan.query,unit:r.plan.unit,chart:r.plan.view,detail:[],pin:null,last:null,page:0,scroll:0});
    if(save||env.mode!=="matrix")env.go("matrix");
    else{env.cat=window.ResearchComparison.ui.catalogMaps(r.catalog);env.matrix=r.result;matrixView(env);}
  }
  const viewMenu=env=>`<select class="qa-search" name="view" aria-label="按需可视化">${choices(views,env.chart||"matrix")}</select>`;
  function readingLine(m){
    return m.read_pending?.length?`<div class="qa-row ev-warn">有 ${m.read_pending.length} 份资料尚未登记通读，未计入。${btn("reading","核对通读范围")}</div>`:"";
  }
  function readings(env){
    if(env.matrix.compact)return window.MatrixFlow.full(env,readings);
    const {cat,scope,matrix:m}=env;
    const order=[...new Set([...(m.read_pending||[]),...m.rows.flatMap(r=>r.cells.flatMap(c=>c.evidence.map(v=>v.id))),...cat.items.map(x=>x.id)])];
    const seen=new Set(),items=[];
    for(const k of order){
      const item=cat.byItem.get(k);
      if(!item)continue;
      const id=item.source_id+item.edition+item.source_rev;
      if(!seen.has(id)){seen.add(id);items.push(item);}
    }
    const d=newDialog("人工通读记录",note("只在你确实检查过该版全文后登记。助手回执、摘录数量都不能证明全文已读。换版后需要重新核对。")+
      items.map((x,i)=>`<section class="qx-read"><b>${esc(x.title)}</b>
        ${note(window.EvidenceUI.editions[x.edition]||x.edition)}<div class="qa-row">${btn("open-"+i,"查看原句与出处")}${btn("read-"+i,"核对通读状态","secondary")}</div></section>`).join(""));
    items.forEach((x,i)=>{
      action(d,"open-"+i,()=>{d.close();window.Qualitative.itemDialog(scope,x.id,env.refresh,env.showEvidence);});
      action(d,"read-"+i,async()=>{
        const r=await writable(scope,cat,"explore/reading",{id:x.id});
        if(!d.open||!await confirmAction(r.complete?"该版已登记通读":"该版未登记通读",
          [ ["资料",r.title+" · "+r.edition],["确认",r.complete?"撤销后，依赖本项的查询将重新计算。":"我已通读这一版本，明白没有赋码不能说明受访者明确否认。"] ],
          r.complete?"撤销登记":"已通读本版"))return;
        await writable(scope,cat,"explore/reading",{id:x.id,complete:!r.complete,confirmed:true});
        d.close();env.refresh();
      });
    });
  }
  function bind(env){
    const {host}=env;
    action(host,"ask",()=>ask(env));
    action(host,"reading",()=>readings(env));
    action(host,"reads",()=>readings(env));
    ctrl(host,"view").onchange=e=>{
      env.chart=e.target.value;env.pin=null;
      if(env.chart!=="matrix"&&env.unit==="summary")env.unit="items";
      matrixView(env);ctrl(host,"view")?.focus();
    };
  }

  const pointName=(c,unit)=>c.empty?(c.empty==="未见该编码"?"未见":c.empty==="尚未关联摘录"?"无摘录":"未计入"):unit==="presence"?"有":String(c.counts[unit]);
  const value=(c,unit)=>unit==="presence"?Number(!!c.counts.items):c.counts[unit];
  const maximum=(m,unit)=>m.rows.reduce((v,r)=>r.cells.reduce((n,c)=>Math.max(n,value(c,unit)),v),1);
  function legend(m,unit){
    return m.matched+" / "+m.rows.length+" 个案例有命中 · "+counts(m.counts)+" · "+units[unit];
  }
  function drawBars(env){
    const {matrix:m,cat,unit}=env,max=maximum(m,unit);
    return m.rows.map((row,r)=>`<section class="qx-group"><h3>${esc(cat.byCase.get(row.case_id).name)}</h3>
      ${row.cells.map((c,i)=>`<button class="qx-bar" data-point="${r}-${i}" title="${esc(c.empty||counts(c.counts))}">
        <span>${esc(cat.paths.get(c.code_id))}</span><span class="qx-track"><span style="width:${100*value(c,unit)/max}%"></span></span>
        <b>${pointName(c,unit)}</b></button>`).join("")}</section>`).join("");
  }
  function drawHeat(env){
    const {cat,matrix:m,unit}=env,max=maximum(m,unit);
    // Split wide sheets rather than hiding columns beyond a scroll boundary.
    const groups=[];
    for(let i=0;i<m.columns.length;i+=4){
      const cols=m.columns.slice(i,i+4);
      groups.push(`<table class="qx-heat"><thead><tr><th>案例</th>${cols.map(id=>`<th>${esc(cat.paths.get(id))}</th>`).join("")}</tr></thead>
        <tbody>${m.rows.map((row,r)=>`<tr><th>${esc(cat.byCase.get(row.case_id).name)}</th>
        ${row.cells.slice(i,i+4).map((c,j)=>{
          const n=value(c,unit),intensity=n?1+Math.min(3,Math.floor(n*3/max)):0;
          return `<td><button data-point="${r}-${i+j}" data-level="${intensity}" aria-label="${esc(cat.byCase.get(row.case_id).name+" · "+cat.paths.get(c.code_id)+" · "+pointName(c,unit))}"
            title="${esc(c.empty||counts(c.counts))}">${pointName(c,unit)}</button></td>`;
        }).join("")}</tr>`).join("")}</tbody></table>`);
    }
    return groups.join("");
  }
  function pairView(env,box){
    const {cat,matrix:m}=env;
    // Pair comparable *assignments*, not two appearances of a single leaf
    // through parent rollups. A shared excerpt counts just once per pair.
    const byItem=new Map(),pairs=new Map();
    for(const row of m.rows)for(const c of row.cells)for(const hit of c.evidence){
      if(!byItem.has(hit.id))byItem.set(hit.id,new Map());
      byItem.get(hit.id).set(c.code_id,hit.codes);
    }
    for(const [id,cols] of byItem){
      for(const [a,aa] of cols)for(const [b,bb] of cols){
        if(a>=b||!aa.some(x=>bb.some(y=>x!==y)))continue;
        const key=a+"-"+b;
        if(!pairs.has(key))pairs.set(key,{a,b,ids:[]});
        pairs.get(key).ids.push(id);
      }
    }
    const rows=[...pairs.values()].sort((a,b)=>b.ids.length-a.ids.length);
    const name=x=>cat.paths.get(x.a)+" 与 "+cat.paths.get(x.b);
    box.innerHTML=note("仅按同一摘录内的不同赋码配对，跨案例去重。单个子码不会因向上汇总而与自己成对。共同出现不证明因果。")+
      (rows.map((x,i)=>`<details class="qx-pair"><summary>${esc(name(x))}　${x.ids.length} 条共现摘录</summary>
        ${btn("from-pair-"+i,"起草概念关系","secondary")}<div></div></details>`).join("")||note("没有同句共现。请至少选择两个可用编码，或检查是否只给一个子码赋过码。"));
    box.querySelectorAll(".qx-pair").forEach((el,i)=>{
      const x=rows[i];
      el.ontoggle=()=>{
        if(!el.open)return;
        const holder=el.querySelector("div");
        holder.innerHTML=cat.ordered(x.ids).map(k=>quote(cat.byItem.get(k))).join("");
        linkClicks(holder,env);
      };
      action(el,"from-pair-"+i,()=>window.DiagramUI.start(env,{title:name(x),kind:"concept",edges:[
        {left:"code:"+x.a,right:"code:"+x.b,relation:"相关",scope:"同一摘录中的不同赋码",refs:x.ids.map(id=>({id,role:"待核"}))}]}));
    });
  }
  function related(env){
    const result=new Map();
    for(const row of env.matrix.rows)for(const c of row.cells)for(const hit of c.evidence){
      if(!result.has(hit.id))result.set(hit.id,new Set());
      result.get(hit.id).add(env.cat.byCase.get(row.case_id).name+" · "+env.cat.paths.get(c.code_id));
    }
    return result;
  }
  async function timeline(env,container){
    const catalogue=await post(env.scope,"process");
    if(!container.isConnected)return;
    if(catalogue.serial!==env.cat.serial)throw new StudioProblem("项目记录已变化，请重新核对。");
    const hits=related(env);
    const events=catalogue.records.filter(r=>r.kind==="event"&&!r.archived&&!r.changed.length&&!r.missing.length&&!r.stale_events.length&&!r.inactive_cases.length&&r.claims.some(c=>hits.has(c.id)))
      .sort((a,b)=>(a.time.first??Infinity)-(b.time.first??Infinity));
    container.innerHTML=note("仅列与命中摘录直接关联的事件，按记录的最早日期排列。未知时间另列，先后不说明因果。")+
      (events.map(x=>`<section class="qx-time"><b>${esc(x.time.label)}${x.time.conflict?" · 时间有分歧":""}</b>
        <h3>${esc(x.title)}</h3>${x.claims.filter(c=>hits.has(c.id)).map(c=>quote(env.cat.byItem.get(c.id),[...hits.get(c.id)].join("、"))).join("")}</section>`).join("")||note("没有关联到当前结果的有效事件。可在事件时间线中关联这些原句。"));
    linkClicks(container,env);
  }
  function download(svg,name){
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([svg],{type:"image/svg+xml;charset=utf-8"}));
    link.download=name+".svg";document.body.append(link);
    link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  }
  const xml=s=>esc(String(s).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g,""));
  const short=(v,n)=>Array.from(v).length>n?Array.from(v).slice(0,n-1).join("")+"…":v;
  function chartSvg(env){
    const {cat,matrix:m,unit,chart}=env;
    const heat=chart==="heat",max=maximum(m,unit);
    let y=110;
    const text=(x,top,str,size=15)=>`<text x="${x}" y="${top}" font-size="${size}">${xml(str)}</text>`;
    const caption=describeQuery({...env,matrix:{...m,filters:{...m.filters,attributes:[],search:m.filters.search?{...m.filters.search,phrase:""}:null}}})+
      (m.filters.attributes.length||m.filters.search?.phrase?" · 部分条件隐去":"");
    let body=text(30,40,"案例与编码 · "+views[chart],22)+text(30,70,legend(m,unit))+text(30,94,short(caption,61),14);
    const names=m.rows.map((r,i)=>"案例 "+String(i+1).padStart(2,"0"));
    if(heat){
      for(let start=0;start<m.columns.length;start+=4){
        const cols=m.columns.slice(start,start+4);
        y+=36;
        cols.forEach((id,i)=>body+=text(200+i*188,y,short(cat.paths.get(id),11)));
        m.rows.forEach((row,r)=>{
          y+=39;body+=text(30,y,names[r]);
          row.cells.slice(start,start+4).forEach((c,i)=>{
            const n=value(c,unit);
            body+=`<rect x="${192+i*188}" y="${y-24}" width="184" height="35" fill="#00796b" opacity="${n?0.08+0.42*n/max:0}"/>`+
              text(202+i*188,y,pointName(c,unit));
          });
        });
      }
    }else m.rows.forEach((row,r)=>{
      y+=38;body+=text(30,y,names[r],17);
      for(const c of row.cells){
        y+=32;
        body+=text(30,y,short(cat.paths.get(c.code_id),20))+`<rect x="360" y="${y-12}" width="${460*value(c,unit)/max}" height="12" rx="3" fill="#117468"/>`+text(845,y,pointName(c,unit));
      }
    });
    y+=45;body+=text(30,y,"合计按所选范围去重。未见编码不能证明现象不存在。图中案例使用代号。",14);
    return `<svg xmlns="http://www.w3.org/2000/svg" width="980" height="${y+26}" viewBox="0 0 980 ${y+26}" font-family="sans-serif" fill="#252625"><rect width="100%" height="100%" fill="white"/>${body}</svg>`;
  }
  function show(env){
    const {matrix:m,host,cat,chart,unit}=env;
    const canDownload=["bar","heat"].includes(chart)&&m.rows.length;
    host.innerHTML=`<div class="ev-between"><div class="qa-row">
      ${viewMenu(env)}${["list","timeline","pairs"].includes(chart)?"":menuUnit(unit)}${btn("ask","组合查询","secondary")}${btn("filters","比较条件")}${btn("recalc","重新核对")}</div>
      ${canDownload?btn("download-plot","导出图表","secondary"):""}</div>
      <div class="qc-totals"><b>${legend(m,unit)}</b></div>${note(describeQuery(env))}
      ${readingLine(m)}
      <section class="qc-scroll qx-chart"></section>
      <div class="ev-note">${chart==="heat"?"颜色越深表示数值越大。":""}点选结果可以核对原句。合计按范围去重，未见编码不能证明现象不存在。</div>`;
    const box=host.querySelector(".qx-chart");
    if(!m.rows.length)box.innerHTML=note("当前条件没有匹配案例。请核对案例、属性或时期。");
    else if(chart==="pairs")pairView(env,box);
    else if(chart==="timeline"){
      box.innerHTML=note("正在核对事件与原句…");
      timeline(env,box).catch(e=>{if(box.isConnected)box.textContent=issueMessage(e);});
    }else if(chart==="list"){
      const matches=related(env);
      const items=cat.items.filter(x=>matches.has(x.id));
      if(!items.length)box.innerHTML=note("当前范围未命中。可切换到矩阵查看未计入原因。");
      else window.MatrixFlow.more(box,items,x=>quote(x,[...matches.get(x.id)].join("、")),root=>linkClicks(root,env));
    }else box.innerHTML=chart==="bar"?drawBars(env):drawHeat(env);
    box.querySelectorAll("[data-point]").forEach(el=>el.onclick=()=>{
      const [i,j]=el.dataset.point.split("-").map(Number);
      env.pointScroll=box.scrollTop;
      env.detail=[{case_id:m.rows[i].case_id,code_id:m.columns[j]}];
      detail(env);
    });
    box.scrollTop=env.pointScroll||0;
    bind(env);
    if(ctrl(host,"unit"))ctrl(host,"unit").onchange=e=>{env.unit=e.target.value;show(env);};
    action(host,"filters",()=>queryDialog(env));
    one(host,"recalc").onclick=()=>env.refresh();
    action(host,"download-plot",async()=>{
      if(!await confirmAction("导出当前图表？","图中使用案例代号，不附原句。编码名、筛选条件和标题中仍可能有身份线索。长标签会缩略，请核对后保存。","生成 SVG"))return;
      const fresh=m.compact?(await writable(env.scope,cat,"overview",env.query)).matrix:await writable(env.scope,cat,"matrix",env.query);
      if(!box.isConnected)return;
      if(m.compact?fresh.proof!==m.proof||fresh.signature!==m.signature:JSON.stringify(fresh.rows)!==JSON.stringify(m.rows))throw new StudioProblem("原句或计数已经变化，请点重新核对后再导出。");
      download(chartSvg(env),views[chart]);
    });
  }
  const menuUnit=unit=>`<select name="unit" class="qa-search" aria-label="统计口径">${choices(Object.fromEntries(Object.entries(units).filter(([k])=>k!=="summary")),unit)}</select>`;
  window.ExploreUI={ask,suggestions,extraFields,bindFields,readFields,draftIntro,submit,viewMenu,show,describe,readingLine,bind,download,xml,short};
})();
