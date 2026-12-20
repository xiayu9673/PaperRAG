/* Codebook changes are always previewed in the project database. No draft
   transcript, suggestion or decision is persisted by the browser. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,post,locationLabel,paths,stamp,editCode,manage,label,open,definitions}=window.Qualitative.ui;
  const {newDialog,option,options}=window.ResearchComparison.ui;
  const pages={book:"码本整理",near:"近义概念",compare:"一致性复核",log:"整理记录"};
  const ops={merge:"合并编码",archive:"停用编码",arrange:"调整层级与状态",map:"对应到项目码",
    distinct:"保留区别",unlink:"解除对应",undo:"撤销整理"};
  const choices=["同义","保留差异","采用左侧","采用右侧","均不采用","暂缓"];
  const same=["编码与范围一致","按项目码归一","双方均未编码"];
  const note=text=>`<p class="ev-note">${esc(text)}</p>`;
  const warn=text=>`<p class="ev-warn">${esc(text)}</p>`;
  const caution=tags=>tags?.length?warn("请对照原句核实"+tags.join("、")+"的差别。"):"";
  const quote=text=>`<blockquote class="qt-quote">${esc(text)}</blockquote>`;
  const search=()=>'<input class="qa-search" type="search" name="search" aria-label="查找编码和定义" placeholder="查找编码和定义">';
  const noMatch=()=>note("没有符合条件的记录。可更换筛选条件。");
  const question=t=>"任务 "+t.order+" · "+t.recipient+" · "+stamp(t.stamp)+" · "+t.question;
  function tasks(ctx,chosen,empty,exclude){
    return option("",empty,chosen)+ctx.data.tasks.filter(t=>t.id!==exclude)
      .map(t=>option(t.id,question(t),chosen)).join("");
  }
  function columns(ctx,left,main=""){
    ctx.panel.innerHTML=`<aside class="qc-index">${left}<div class="qc-list"></div></aside>
      <article class="qc-main">${main}</article>`;
    ctx.list=ctx.panel.querySelector(".qc-list");
    ctx.main=ctx.panel.querySelector(".qc-main");
  }
  function entry(id,title,hint,chosen){
    return `<button class="qa-entry" data-entry="${esc(id)}" aria-pressed="${id===chosen}">
      <strong>${esc(title)}</strong><small class="ev-note">${esc(hint)}</small></button>`;
  }
  function activate(ctx,show){
    ctx.list.querySelectorAll("[data-entry]").forEach(b=>b.onclick=()=>{
      ctx.list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed","false");
      b.setAttribute("aria-pressed","true");
      ctx.main.scrollTop=0;
      show(b.dataset.entry);
    });
  }
  function menu(ctx,exclude,current){
    return ctx.data.codes.filter(c=>open(c)&&!exclude.includes(c.id))
      .map(c=>option(c.id,ctx.names.get(c.id),current)).join("");
  }
  function editor(ctx){
    editCode(ctx.env.scope,ctx.data,null,null,id=>{
      ctx.s.focus=id;ctx.s.filter="";ctx.s.search="";ctx.env.refresh();
    });
  }
  function summary(p){
    const which=p.kind==="map"?"候选名称":"所选名称";
    let message="";
    if(p.kind==="merge")message="同一条摘录只计一次。新转入的赋码需逐处复核，原有决定留在历史中。";
    if(p.kind==="archive")message="原有记录保留，停用码不再供新赋码选用。";
    if(p.kind==="map")message="本项目中名称和定义均相同的建议将预选此码。仍需逐处采纳。项目对应关系独立保留，目标码改版后停用。";
    if(p.kind==="distinct")message="当前两种表述不再作为一对提示。仍可在整理记录中撤销。";
    if(p.kind==="undo")message="保留后续单独确认的赋码。原整理操作仍可查阅。";
    if(p.kind==="unlink")message="同名同定义的建议不再预选此码，已确认的赋码保留。";
    return [[which,p.names.join("、")],["目标编码",p.target],["上级",p.parent],["状态",p.state&&label(p.state)],
      ["涉及范围",p.steps?.length?p.steps.length+" 个编码涉及 "+p.unique+" 条不同摘录，其中 "+p.overlap+" 条有重合，"+p.pending+" 处需复核":p.kind==="map"?"所选任务中 "+p.unique+" 处建议":""],
      ["核对差异",p.cautions?.join("、")],["已有对应",p.kind==="map"&&p.before.length?("将更新 "+p.before.length+" 条对应关系"):""],
      ["理由",p.reason],["请注意",message]];
  }
  function organize(ctx,kind,selected,extra={}){
    const {data,env}=ctx;
    const target=kind==="merge"||kind==="map";
    const keepSelected=kind==="merge"&&selected.length>1;
    const start=selected.map(id=>ctx.pool?.get(id)?.name||ctx.names.get(id)||data.aliases.find(v=>v.alias===id)?.name);
    const d=newDialog(ops[kind],`<div class="modal-form">
      <p>${esc(start.join("、"))}</p>
      ${target?`<label>保留的项目码<select name="destination">
        ${option("","请选择目标编码")}${menu(ctx,keepSelected?[]:selected,keepSelected&&extra.pair&&selected.length===2?selected[1]:"")}</select></label>
        <div class="qt-rule"></div>`:""}
      ${kind==="arrange"?`<label>调整上级<select name="parent">${option("-","保持不变")}${option("","顶层")}${menu(ctx,selected)}</select></label>
        <label>调整状态<select name="state">${option("","保持不变")}${option("draft","暂定")}${option("active","正式")}</select></label>`:""}
      ${kind==="undo"?note("将撤销选中的整次操作。"):
        '<label>整理理由（可选）<textarea name="reason" maxlength="2000" rows="2" placeholder="哪些用法可以归在一起，哪些需要区分？"></textarea></label>'}
      </div>`,btn("preview","预览影响","primary"));
    const dest=ctrl(d,"destination");
    if(dest){
      dest.onchange=()=>{
        const c=data.codes.find(v=>v.id===dest.value);
        d.querySelector(".qt-rule").innerHTML=c?definitions(c)||note("该编码还没有定义。"):"";
      };
      dest.onchange();
    }
    action(d,"preview",async()=>{
      const body={kind,selected,serial:data.serial,reason:ctrl(d,"reason")?.value||""};
      if(extra.tasks?.length)body.tasks=extra.tasks;
      if(kind==="undo")body.operation=extra.id;
      if(target){
        if(!dest.value)throw new StudioProblem("请先选择要保留的项目码。");
        body.target=dest.value;
        body.selected=selected.filter(id=>id!==dest.value);
      }
      if(kind==="arrange"){
        if(ctrl(d,"state").value)body.state=ctrl(d,"state").value;
        if(ctrl(d,"parent").value!=="-")body.parent_id=ctrl(d,"parent").value;
      }
      const p=await ctx.call("prepare",body);
      if(!d.open||!ctx.live()||!await confirmAction("核对整理范围",summary(p),"确认"+ops[kind])||!d.open||!ctx.live())return;
      await ctx.call("apply",{ticket:p.ticket,confirmed:true});
      d.close();
      if(!ctx.live())return;
      ctx.s.selected=[];ctx.s.custom=null;ctx.s.pair=null;ctx.s.focus=p.dest||"";
      ctx.s.feedback=ops[kind]+"已完成"+(p.pending?"，有 "+p.pending+" 处赋码待复核。":"。");
      env.refresh();
    });
  }

  function sources(ctx,section,id,items){
    section.innerHTML=items.length?items.map((r,i)=>`<div>
      ${quote(r.quote)}<div class="qa-row"><small class="ev-note">${esc(r.title)} · ${esc(locationLabel(r.location))}</small>
      ${btn("source-"+id+"-"+i,"核对原句")}</div>${r.memo?note(r.memo):""}</div>`).join(""):note("暂无直接赋码。");
    items.forEach((r,i)=>one(section,"source-"+id+"-"+i).onclick=()=>ctx.source(r.item_id));
  }
  async function showQuotes(ctx,ids){
    const slots=ids.map(id=>ctx.main.querySelector('[data-examples="'+id+'"]'));
    try{
      const r=await ctx.call("quotes",{codes:ids});
      ids.forEach((id,i)=>{
        if(!slots[i]?.isConnected)return;
        sources(ctx,slots[i],id,r.items.filter(x=>x.code_id===id));
      });
    }catch(e){
      if(slots[0]?.isConnected)slots[0].innerHTML=warn(issueMessage(e))+btn("retry","重新读取");
      if(one(ctx.main,"retry"))one(ctx.main,"retry").onclick=()=>showQuotes(ctx,ids);
    }
  }
  const cite=id=>`<div data-examples="${id}">${note("正在读取摘录…")}</div>`;

  function book(ctx){
    const {s,data,names,panel}=ctx;
    const filters={"当前可用":open,"暂定码":c=>c.state==="draft","尚无赋码":c=>open(c)&&!c.count,
      "同名码":c=>open(c)&&c.duplicate,"待补定义或边界":c=>open(c)&&(!c.definition||!c.inclusion||!c.exclusion),
      "赋码待复核":c=>open(c)&&c.pending,"已停用或合并":c=>!open(c)};
    columns(ctx,`${search()}<select name="filter" aria-label="筛选编码">${options(Object.keys(filters),s.filter)}</select>
      <div class="qa-row"><small role="status" class="qt-total"></small>${btn("clear","清空勾选")}</div>`);
    const {main,list}=ctx;
    const chosen=new Set(s.selected||[]);
    const filter=ctrl(panel,"filter"),query=ctrl(panel,"search");
    query.value=s.search||"";
    const update=()=>{
      s.selected=[...chosen];
      panel.querySelector(".qt-total").textContent="已选 "+chosen.size+" 个";
      one(panel,"clear").hidden=!chosen.size;
      ctx.tools.innerHTML=chosen.size?btn("arrange","调整层级与状态","secondary")+btn("combine","合并到…","secondary")+btn("archive","停用"):
        btn("new","＋ 新建编码","primary");
      action(ctx.tools,"new",()=>editor(ctx));
      for(const [key,kind] of [["arrange","arrange"],["combine","merge"],["archive","archive"]])
        action(ctx.tools,key,()=>organize(ctx,kind,[...chosen]));
    };
    const show=id=>{
      s.focus=id;
      const c=data.codes.find(v=>v.id===id);
      if(!c){
        main.innerHTML=data.codes.length?noMatch():note("可以先新建编码，也可以在原句中选取文字，再从材料中命名。");
        return;
      }
      main.innerHTML=`<div class="qa-row qt-title"><h2>${esc(names.get(id))}</h2>${btn("manage","编辑与版本","secondary")}</div>
        ${note(label(c.state)+" · 第 "+c.rev+" 版 · 直接赋码 "+c.direct+" 条 · 含子码 "+c.count+" 条 · 待复核 "+c.pending+" 条")}
        ${c.merged_into?note("已并入 "+names.get(c.merged_into)):""}
        ${c.other_names?.length?note("也可用这些名称查找　"+c.other_names.join("、")):""}
        ${definitions(c)||note("还没有填写定义。建议补充适用条件和反例。")}
        <h3>直接赋码的原句</h3>${cite(id)}`;
      action(main,"manage",()=>manage(ctx.env.scope,data,c,next=>{s.focus=next||id;ctx.env.refresh();}));
      showQuotes(ctx,[id]);
    };
    const draw=()=>{
      s.filter=filter.value;s.search=query.value;
      const rows=data.codes.filter(c=>filters[s.filter](c)&&[names.get(c.id),c.definition,c.inclusion,c.exclusion,...(c.other_names||[])]
        .join(" ").toLocaleLowerCase().includes(s.search.trim().toLocaleLowerCase()));
      if(!rows.some(c=>c.id===s.focus))s.focus=rows[0]?.id;
      list.innerHTML=rows.map(c=>`<div class="qt-choice">
        ${open(c)?`<input aria-label="勾选 ${esc(names.get(c.id))}" type="checkbox" value="${c.id}" ${chosen.has(c.id)?"checked":""}>`:""}
        ${entry(c.id,names.get(c.id),label(c.state)+" · "+c.count+" 条"+(c.pending?" · 待复核 "+c.pending:""),s.focus)}</div>`).join("")||noMatch();
      list.onchange=e=>{
        const x=e.target;
        if(x.checked){chosen.add(x.value);x.parentElement.querySelector("button").click();}
        else chosen.delete(x.value);
        update();
      };
      activate(ctx,show);update();show(s.focus);
    };
    one(panel,"clear").onclick=()=>{chosen.clear();draw();};
    filter.onchange=query.oninput=draw;
    draw();
  }

  function near(ctx){
    const {s,data,panel}=ctx;
    const picked=(s.pool||[]).filter(k=>data.tasks.some(t=>t.id===k));
    ctx.tools.innerHTML=btn("semantic","本机语义查找","secondary")+btn("new","新建编码");
    action(ctx.tools,"new",()=>editor(ctx));
    columns(ctx,`<select aria-label="查找范围" name="pool">${tasks(ctx,picked[0],"项目码本")}</select>
      ${picked.length?`<select name="other" aria-label="同时查看另一轮">${tasks(ctx,picked[1],"仅看这次回交",picked[0])}</select>`:""}
      ${search()}<select name="relation" aria-label="按概念关系筛选">${option("","全部关系 · 同义优先")}${options(["可能同义","可能上下位","相关待辨","可能相反"])}</select><div class="qa-row qt-tabs">${btn("pairs","相近组合")}${btn("all","自行挑选")}</div>
      <small class="qt-total" role="status"></small>`);
    const {main,list}=ctx;
    const pick=ctrl(panel,"pool"),other=ctrl(panel,"other"),query=ctrl(panel,"search");
    pick.onchange=()=>{s.custom=null;s.pool=pick.value?[pick.value]:[];s.pair=null;ctx.env.refresh();};
    if(other)other.onchange=()=>{s.custom=null;s.pool=[pick.value,other.value].filter(Boolean);s.pair=null;ctx.env.refresh();};
    const message=panel.querySelector(".qt-total");
    const assistant=!!picked.length;
    function render(r){
      const get=id=>ctx.pool.get(id);
      ctx.pool=new Map(r.rows.map(x=>[x.id,x]));
      const title=x=>assistant?x.name:ctx.names.get(x.id);
      const chosen=new Set();
      const pairs=r.pairs.map(p=>({...p,id:p.left+"."+p.right}));
      let current=s.pair||"";
      let manual=!!(s.preselect||s.custom);
      for(const id of s.preselect||s.custom||[])if(ctx.pool.has(id))chosen.add(id);
      s.preselect=null;
      function select(ids,pair){
        const rows=ids.map(get);
        if(!pair)s.custom=ids;
        const actions=ids.length?`<div class="qa-row">
          ${assistant?btn("map","对应到项目码","primary"):
            (ids.length>1?btn("merge","预览合并",pair&&pair.relation!=="可能同义"?"secondary":"primary"):"")}
          ${ids.length===2?btn("apart","保留区别"):""}${ids.length===2&&!assistant?btn("diagram","记录关系"):""}
          ${!pair?btn("reset","重选"):""}</div>`:"";
        main.innerHTML=`<div class="qa-row qt-title"><h2>${pair?"对照名称和原句":"已选 "+ids.length+" 个名称"}</h2>${actions}</div>
          ${pair?note(pair.relation+"　"+pair.reasons.join(" · ")+"。仅供查找，合并前请核对主体、时间与用法。"):""}
          ${caution(pair?.caution)}
          ${assistant?note("只整理本项目的候选名称。相同名称和定义可预选同一个码，每处原句仍须单独采纳。"):""}
          <div class="qt-panes">${rows.map(x=>`<section><h3>${esc(title(x))}</h3>${definitions(x)||note("尚未填写定义")}
            ${x.mapped?note("已对应到 "+ctx.names.get(x.mapped)):""}
            ${assistant?note("共 "+x.count+" 处，展示前 "+x.examples.length+" 处")+
            x.examples.map((e,i)=>quote(e.quote)+btn("view-"+x.id+"-"+i,"核对原句")).join(""):cite(x.id)}</section>`).join("")}</div>`;
        if(!assistant&&ids.length)showQuotes(ctx,ids);
        if(assistant)for(const x of rows)x.examples.forEach((e,i)=>{
          action(main,"view-"+x.id+"-"+i,async()=>{
            const v=await post(ctx.env.scope,"ai/source",{task:e.task,unit:e.unit},ctx.signal);
            if(ctx.live())newDialog("核对原句",note(v.title+" · "+locationLabel(v.location))+quote(v.text));
          });
        });
        action(main,"diagram",()=>window.DiagramUI.start(ctx.env,{title:rows.map(r=>r.name).join("与"),kind:"concept",
          edges:[{left:"code:"+ids[0],right:"code:"+ids[1],relation:"相关"}]}));
        action(main,"apart",()=>organize(ctx,"distinct",ids,{tasks:picked}));
        action(main,"merge",()=>organize(ctx,"merge",ids,{pair:true}));
        action(main,"map",()=>{
          if(!data.codes.some(open))throw new StudioProblem("请先新建一个本项目的编码，再选择对应关系。");
          organize(ctx,"map",ids,{tasks:picked});
        });
        action(main,"reset",()=>{chosen.clear();draw();});
      }
      function choose(id){
        current=s.pair=id;
        const p=pairs.find(x=>x.id===id);
        if(p)select([p.left,p.right],p);
        else main.innerHTML=note("未找到相近组合。可以自行挑选名称，或使用已装好的本机模型查找。");
      }
      function draw(){
        const needle=query.value.trim().toLocaleLowerCase();
        const hit=x=>(title(x)+" "+x.definition).toLocaleLowerCase().includes(needle);
        const rel=ctrl(panel,"relation");rel.hidden=manual;rel.onchange=draw;
        const matches=pairs.filter(p=>(!rel.value||p.relation===rel.value)&&(hit(get(p.left))||hit(get(p.right))));
        message.textContent=(r.method==="semantic"?"本机语义与文字":"本机文字与原句")+" · "+r.rows.length+" 个名称"+
          (r.more?" · 仅列前 "+pairs.length+" 组":" · "+pairs.length+" 组")+(r.ignored?" · 已区分 "+r.ignored+" 组":"");
        one(panel,"pairs").setAttribute("aria-pressed",String(!manual));
        one(panel,"all").setAttribute("aria-pressed",String(manual));
        if(manual){
          list.innerHTML=r.rows.filter(hit).map(x=>`<label class="qt-choice"><input type="checkbox" value="${x.id}"
            ${chosen.has(x.id)?"checked":""}><span>${esc(title(x))}<small>${esc(x.definition)}</small></span></label>`).join("")||noMatch();
          list.onchange=e=>{
            const x=e.target;
            x.checked?chosen.add(x.value):chosen.delete(x.value);
            select([...chosen]);
          };
          select([...chosen]);
        }else{
          if(!matches.some(x=>x.id===current))current=matches[0]?.id;
          list.innerHTML=matches.map(x=>entry(x.id,title(get(x.left))+" / "+title(get(x.right)),
            x.relation+" · "+(x.caution.length?"需核实"+x.caution[0]:x.reasons.join(" · ")),current)).join("")||noMatch();
          activate(ctx,choose);choose(current);
        }
      }
      one(panel,"all").onclick=()=>{manual=true;draw();};
      one(panel,"pairs").onclick=()=>{s.custom=null;manual=false;draw();};
      query.oninput=draw;
      draw();
    }
    async function load(semantic){
      message.textContent=semantic?"正在用本机模型查找…":"正在查找相近用语…";
      const b=one(ctx.tools,"semantic");
      b.disabled=true;
      try{
        const r=await ctx.call("near",{tasks:picked,semantic});
        if(!ctx.live())return;
        if(r.serial!==data.serial)throw new StudioProblem("项目记录已更新，请重新读取。");
        render(r);
        if(r.fallback)ctx.feedback.textContent="本机语义模型暂不可用。已保留文字和共用原句的结果，没有联网下载。";
      }catch(e){ctx.error(e);}finally{b.disabled=false;}
    }
    action(ctx.tools,"semantic",()=>load(true));
    load(false);
  }

  function excerpt(x,row){
    const chars=Array.from(row.text),a=x.start-row.offset,b=x.stop-row.offset;
    if(a<0||b>chars.length||chars.slice(a,b).join("")!==x.quote)return quote(x.quote);
    if(a===0&&b===chars.length)return "";
    const before=chars.slice(Math.max(a-18,0),a).join(""),after=chars.slice(b,b+18).join("");
    return `<blockquote class="qt-quote">${a>18?"…":""}${esc(before)}<mark>${esc(x.quote)}</mark>${esc(after)}${chars.length>b+18?"…":""}</blockquote>`;
  }
  function side(which,part,row,key){
    if(!part)return `<section><h3>${which}</h3>${note("没有对应选区")}</section>`;
    return `<section><h3>${which}</h3>${part.state==="完成"?"":note(part.state)}
      ${part.codes.map((x,i)=>`<p><strong>${esc(x.name)}</strong>${x.target?" → "+esc(x.target):""}</p>
        ${x.definition?note(x.definition):""}${excerpt(x,row)}${x.reason?note(x.reason):""}
        ${x.candidate?btn("review-"+key+"-"+i,"核对这条建议"):""}`).join("")}
      ${part.notes.map(x=>note(({none:"未编码",uncertain:"存疑",needs_context:"需要上下文"})[x.outcome]+" · "+x.reason)).join("")}
      </section>`;
  }

  function compare(ctx){
    const {s,data,panel}=ctx;
    const available=data.tasks.map(t=>t.id);
    if(!available.includes(s.left))s.left=available[0];
    if(s.left===s.right||!(s.right==="manual"||available.includes(s.right)))s.right=available.find(id=>id!==s.left)||"manual";
    if(!s.left){
      columns(ctx,note("本项目还没有助手任务。"),note("有回交后，可比较两轮独立判断，或与当前人工赋码对照。"));
      return;
    }
    ctx.tools.innerHTML=btn("recheck","重新核对","secondary");
    const dropdown=(key,caption,html)=>`<label>${caption}<select name="${key}">${html}</select></label>`;
    const menu=(v,ignore)=>data.tasks.filter(t=>t.id!==ignore).map(t=>option(t.id,question(t),v)).join("");
    columns(ctx,dropdown("left","第一轮",menu(s.left))+dropdown("right","对照",
      option("manual","当前人工赋码",s.right)+menu(s.right,s.left))+
      '<select name="status" aria-label="筛选复核状态"></select><small role="status" class="qt-total">正在对齐原句…</small>');
    const {list,main}=ctx;
    const pair={left:s.left,right:s.right};
    for(const key of ["left","right"])ctrl(panel,key).onchange=()=>{
      s[key]=ctrl(panel,key).value;s.status="";s.anchor=null;ctx.env.refresh();
    };
    one(ctx.tools,"recheck").onclick=()=>ctx.env.refresh();
    main.innerHTML=note("正在本机核对资料版本、位置和回交…");
    ctx.call("compare",pair).then(r=>{
      if(!ctx.live())return;
      const filter=ctrl(panel,"status");
      const extra=r.manual?"人工一侧包括已采纳的建议，尚未赋码不作否定判断。":"两轮相同也不能说明解释成立。";
      const overlap=r.union-r.common;
      const reminder=(!r.same_question||!r.same_rules)?warn("研究问题、阶段或码本版本不同，数字只用于定位差异。"):"";
      const count=`<div class="qt-count">
        <b>可比较 ${r.comparable} / ${r.union} 处</b>${r.positive?`<span>原始一致 ${r.exact} / ${r.positive}</span><span>归一后一致 ${r.mapped} / ${r.positive}</span>`:"<span>还没有可比较的赋码</span>"}
        <details><summary>计数口径</summary>
        ${note("同一版本、位置和选区重合 "+r.common+" 处，范围不同 "+overlap+" 处。已复核 "+r.reviewed+" 处。")}
        ${r.both?note("双方都编码的 "+r.both+" 处中，有 "+r.same_names+" 处名称相同。只看名称会忽略定义和引文范围。"):""}
        ${note("一致数只看至少一方编码的可比原句，连同引文范围逐一对照。原始口径要求名称与定义或项目码及版本相同。归一时仅使用已确认的项目对应关系。双方均未编码 "+(r.counts["双方均未编码"]||0)+" 处，另计。"+extra)}
        ${note(Object.entries(r.counts).map(([k,v])=>k+" "+v).join(" · "))}
        ${[pair.left,pair.right].map(id=>data.tasks.find(t=>t.id===id)).filter(Boolean).map(t=>note(question(t))).join("")}
        </details></div>${reminder}`;
      const mismatch=x=>x.comparable&&!same.includes(x.status);
      const filters={"所有原句":()=>true,"仅看分歧":mismatch,"分歧待复核":x=>mismatch(x)&&!x.reviewed,
        "不可比较":x=>!x.comparable,"已复核":x=>x.reviewed,"依据已变":x=>x.needs_review};
      filter.innerHTML=options([...Object.keys(filters),...Object.keys(r.counts)],s.status);
      let matching=[];
      function show(key){
        s.anchor=key;
        const x=r.rows.find(y=>y.anchor===key);
        if(!x){main.innerHTML=count+noMatch();return;}
        const prior=x.history.at(-1);
        const at=matching.indexOf(x);
        const find=by=>{
          for(let j=at+by;j>=0&&j<matching.length;j+=by){
            if(mismatch(matching[j])&&!matching[j].reviewed)return matching[j];
          }
        };
        const nav=`<div class="qw-actions">${btn("prev-difference","上一处分歧")}
          <span class="qw-position">${at+1} / ${matching.length}</span>${btn("next-difference","下一处分歧")}</div>`;
        main.innerHTML=count+nav+`<div class="qa-row qt-title"><h2>${esc(x.status)}</h2>
           ${x.item?btn("source","回看摘录"):""}</div>
          ${note(x.title+" · "+(window.EvidenceUI.editions[x.edition]||x.edition)+" · "+(locationLabel(x.location)||"第 "+x.position+" 段"))}
          ${x.text?quote(x.text):warn("原句暂时无法核对，请先检查来源。")}
          <div class="qt-panes">${side("左侧 · 第一轮",x.left,x,"left")}${side(r.manual?"右侧 · 人工赋码":"右侧 · 对照轮",x.right,x,"right")}</div>
          ${x.needs_review?warn("原来的判断依据已变，旧决定保留在记录中。"):""}
          ${prior?`<details><summary>历次复核 · ${x.history.length} 次 · 最近${esc(prior.decision)}</summary>
          ${x.history.map(h=>note(stamp(h.stamp)+" · "+h.decision+"　"+h.reason)).join("")}</details>`:""}
          ${x.comparable?`<div class="qa-row qt-decide"><select name="decision" aria-label="复核判断">
           ${option("","选择判断")}${options(choices)}</select>
           <input name="reason" aria-label="判断依据" maxlength="2000" placeholder="记录判断依据（可选）">
           ${btn("save","记录判断","primary")}</div>
           ${note("这里只记录复核意见。正式赋码需在原句或助手回交中确认。")}`:note("本处未计入一致数。核对范围、来源及回交后可重新比较。")}
          <div class="qa-row">${btn("left-task","查看第一轮") }${r.manual?"":btn("right-task","查看对照轮")}
          ${x.comparable&&[x.left,x.right].some(v=>v.codes.some(c=>c.alias))?btn("match","整理这里的名称"):""}</div>`;
        for(const [key,by] of [["prev-difference",-1],["next-difference",1]]){
          const b=one(main,key),target=find(by);
          b.disabled=!target;
          b.onclick=async()=>{
            if(!target||main.querySelector('[aria-busy="true"]'))return;
            if((ctrl(main,"decision")?.value||ctrl(main,"reason")?.value.trim())&&
                !await confirmAction("切换分歧？","当前复核意见尚未保存。","放弃并切换"))return;
            s.anchor=target.anchor;draw();main.scrollTop=0;
            one(main,key)?.focus({preventScroll:true});
          };
        }
        window.MatrixFlow.shortcuts(main,"prev-difference","next-difference");
        for(const k of ["left","right"])x[k]?.codes.forEach((c,i)=>{
          action(main,"review-"+k+"-"+i,async()=>{
            const t=await post(ctx.env.scope,"ai/detail",{task:pair[k]},ctx.signal);
            const candidate=t.candidates.find(v=>v.id===c.candidate);
            if(!candidate)throw new StudioProblem("这条建议有变化，请重新核对。");
            if(ctx.live()&&s.anchor===key)window.QualitativeAI.human(ctx.env,t,candidate);
          });
        });
        action(main,"source",()=>ctx.source(x.item));
        for(const k of ["left","right"])action(main,k+"-task",()=>ctx.env.go("ai",pair[k]));
        action(main,"match",()=>{
          const ids=[...new Set([x.left,x.right].flatMap(v=>v.codes.map(c=>c.alias)).filter(Boolean))];
          s.pool=[pair.left,pair.right].filter(v=>v!=="manual");s.mode="near";s.preselect=ids;ctx.env.refresh();
        });
        action(main,"save",async()=>{
          const decision=ctrl(main,"decision").value;
          if(!decision)throw new StudioProblem("请先选择本处的复核判断。");
          await ctx.call("resolve",{...pair,anchor:key,basis:x.basis,rev:x.history.length,
            decision,reason:ctrl(main,"reason").value.trim()});
          if(ctx.live()){s.feedback="已记录“"+decision+"”，原始回交和赋码均未改动。";ctx.env.refresh();}
        });
      }
      function draw(){
        s.status=filter.value;
        const rows=matching=r.rows.filter(filters[s.status]||(x=>x.status===s.status));
        if(!rows.some(x=>x.anchor===s.anchor))s.anchor=(rows.find(x=>mismatch(x)&&!x.reviewed)||rows[0])?.anchor;
        panel.querySelector(".qt-total").textContent="显示 "+rows.length+" 处 · 分歧待复核 "+r.rows.filter(x=>mismatch(x)&&!x.reviewed).length+" 处";
        if(rows.length)window.MatrixFlow.more(list,rows,x=>entry(x.anchor,x.status+(x.needs_review?" · 依据已变":x.reviewed?" · 已复核":""),
          x.text?.slice(0,40)||x.title,s.anchor),()=>activate(ctx,show),50,rows.findIndex(x=>x.anchor===s.anchor));
        else list.innerHTML=noMatch();
        show(s.anchor);
        list.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:"nearest"});
      }
      filter.onchange=draw;
      draw();
    }).catch(ctx.error);
  }

  function log(ctx){
    const {data,s}=ctx;
    columns(ctx,"<h2>整理记录</h2>");
    const {main,list}=ctx;
    const first="aliases";
    if(!data.history.some(h=>h.id===s.log)&&s.log!==first)s.log=data.history[0]?.id||first;
    list.innerHTML=entry(first,"候选名称与项目码",data.aliases.length+" 条对应",s.log)+
      data.history.map(h=>entry(h.id,ops[h.kind]+(h.undone?" · 已撤销":""),h.names.join("、"),s.log)).join("");
    function show(id){
      s.log=id;
      if(id===first){
        main.innerHTML="<h2>本项目的对应关系</h2>"+note("只对名称与定义均相同的建议预选。目标编码改版后，请重新核对。")+
          data.aliases.map((v,i)=>`<section class="qt-alias"><strong>${esc(v.name)} → ${esc(ctx.names.get(v.code_id))}</strong>
          ${note(v.definition)}${v.valid?"":warn("目标已变化，暂不再预选。")}${btn("unlink-"+i,"解除对应")}</section>`).join("");
        data.aliases.forEach((v,i)=>action(main,"unlink-"+i,()=>organize(ctx,"unlink",[v.alias])));
        return;
      }
      const h=data.history.find(v=>v.id===id);
      main.innerHTML=`<h2>${ops[h.kind]}</h2>${note(stamp(h.stamp))}
        ${summary(h).filter(([,v])=>v).map(([title,text])=>`<p><b>${esc(title)}</b>　${esc(text)}</p>`).join("")}
        ${h.mappings?.map(x=>note(x.name+" · "+x.definition)).join("")||""}
        ${h.undone?note("已于 "+stamp(h.undone)+" 撤销"):btn("undo","撤销本次整理","secondary")}`;
      action(main,"undo",()=>organize(ctx,"undo",[],{id}));
    }
    activate(ctx,show);show(s.log);
  }

  function mount(env,data,signal){
    const {host,tidy:s,scope}=env;
    // Local display order distinguishes two replies from the same assistant
    // even in a narrow window. Only immutable task IDs are sent to the server.
    data.tasks.forEach((t,i)=>{t.order=data.tasks.length-i;});
    host.innerHTML=`<div class="qt-bar"><nav class="qc-nav" aria-label="整理与复核">
      ${Object.entries(pages).map(([k,v])=>`<button data-tidy="${k}" aria-pressed="${s.mode===k}">${v}</button>`).join("")}
      </nav><div class="qa-row qt-tools"></div></div>
      <span role="status" class="ev-note qt-info">${esc(s.feedback||"")}</span>
      <div class="qc-columns qt-panel"></div>`;
    s.feedback="";
    const panel=host.querySelector(".qt-panel");
    const live=()=>panel.isConnected&&!signal.aborted&&!host.hidden;
    const ctx={data,s,env,panel,signal,live,names:paths(data.codes),tools:host.querySelector(".qt-tools"),
      feedback:host.querySelector(".qt-info"),
      call:(key,body)=>post(scope,"tidy/"+key,body,signal),
      source:id=>window.Qualitative.itemDialog(scope,id,()=>env.refresh(),env.showEvidence),
      error:e=>{
        if(!live())return;
        panel.innerHTML=`<div class="qc-main" role="alert">${warn(issueMessage(e))}${btn("retry","重新读取")}</div>`;
        one(panel,"retry").onclick=()=>env.refresh();
      }};
    const exit=one(env.root.querySelector("header"),"exit");
    exit.textContent=s.origin==="ai"?"← 返回助手任务":"← 返回编码";
    exit.onclick=()=>env.go(s.origin||"coding");
    for(const b of host.querySelectorAll("[data-tidy]"))b.onclick=()=>{
      s.mode=b.dataset.tidy;env.refresh();
    };
    ({book,near,compare,log})[s.mode](ctx);
  }
  window.CodeTidy={mount};
})();
