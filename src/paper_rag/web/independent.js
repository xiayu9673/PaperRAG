/* Independent research rounds hand out sealed scopes, never the other readers' answers. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,stamp}=window.Qualitative.ui;
  const {options,pickItems}=window.ResearchComparison.ui;
  const {note,warn,download,codeList,payload}=window.ExchangeUI;
  const status=x=>x.closed?"已结束":x.revealed?"已揭盲":x.received===x.people?"待揭盲":"收集中";
  function create(ctx){
    const {env:{cat}}=ctx;
    const d=ctx.dialog("新建独立编码轮次",`<div class="qc-pair"><label>本机轮次名称<input name="title" maxlength="120" placeholder="如，代办角色第一轮"></label>
      <label>编码人数<select name="people">${options(Array.from({length:11},(_,i)=>String(i+2)),"2")}</select></label></div>
      <label>编码问题与规则<textarea name="question" maxlength="2000" rows="2" placeholder="这段经历中谁承担了办事成本？"></textarea></label>
      <b>共用码本</b><div class="qa-row">${codeList(cat)}</div>
      <b>独立编码的原句</b><div class="qc-source"></div>
      ${note("每个席位只收到本次问题、选定原句、编码名称及定义和纳入排除条件。不会提供示例、既有赋码、私人备忘、其他编码者答案和录音。") }`,
      btn("prepare-round","核对范围","primary"),true);
    window.ExchangeUI.bindCodes(d);
    const read=pickItems(d.querySelector(".qc-source"),cat,[],false);
    action(d,"prepare-round",async()=>{
      const spec={title:ctrl(d,"title").value.trim(),people:Number(ctrl(d,"people").value),question:ctrl(d,"question").value.trim(),items:read(),
        codes:[...d.querySelectorAll('[name="codes"]:checked')].map(x=>x.value)};
      if(!spec.title||!spec.question)throw new StudioProblem("请填写本轮名称和编码问题。");
      const v=await ctx.call("panel/preview",spec);
      if(!d.open||!await confirmAction("固定本轮材料与码本？",[["本轮名称",v.title],["范围",v.items+" 条原句，共 "+v.characters+" 字 · "+v.codes+" 个编码"],
        ["编码者",v.people+" 人，逐人下载不同文件。"],["请核对","原句或定义可能含身份线索。只分发获准材料。所有人交回终稿后才可揭盲，收齐前无法换人。文件本身没有加密。"]],"确认建立")||!d.open)return;
      const r=await ctx.call("panel/create",{ticket:v.ticket,confirmed:true});
      d.close();ctx.env.panelId=r.id;ctx.env.refresh();
    });
  }
  function collect(ctx,r){
    const d=ctx.dialog("收取独立终稿",`<label>编码者下载的终稿<input name="vote" type="file" accept=".json"></label>
      ${note("请通过可信渠道核实交回者。文件只能核对所属轮次、席位和内容格式，不能证明真人身份或独立性。重复提交不会覆盖。")}`,btn("verify-vote","核对终稿","primary"));
    action(d,"verify-vote",async()=>{
      const file=await payload(ctrl(d,"vote"),8);
      const args={id:r.id,rev:r.rev,payload:file};
      const p=await ctx.call("panel/check",args);
      if(!d.open||!await confirmAction("封存这一份终稿？",p.name+" 已处理 "+p.count+" 条。收取后不能覆盖，收齐前不会展示答案。","确认封存")||!d.open)return;
      await ctx.call("panel/accept",{...args,ticket:p.ticket,confirmed:true});
      d.close();ctx.env.exchangeNotice="已收取 "+p.name+" 的终稿";ctx.env.refresh();
    });
  }
  function reveal(ctx,r,main){
    const {stats,rows,labels,pairs}=r.comparison;
    const st=ctx.env.panelFilter||"全部";
    const num=rows.length-(stats["均未赋码"]||0)-(stats["存疑"]||0);
    const message=num?"完全一致 "+(stats["编码与范围一致"]||0)+" / "+num:"暂无可比较的赋码";
    const box=main.querySelector(".qs-compare");
    const statsText=o=>Object.entries(o).map(([k,n])=>k+" "+n).join(" · ");
    box.innerHTML=`<h3>裁决前的独立判断</h3><b>${message}</b>
      ${note(statsText(stats))}<details><summary>计数口径与两两比较</summary>
      ${note("按同一条原句内的编码和精确选区比较，均未赋码和存疑单列。数字只描述这批判断，不能说明研究结论是否正确。")}
      ${pairs.map(p=>note(p.left+" / "+p.right+"　"+statsText(p.counts))).join("")}</details>
      <div class="qa-row"><select class="qa-search" name="filter" aria-label="独立判断筛选">${options(["全部","仅分歧","待裁决",...Object.keys(stats)],st)}</select>
      ${btn("before","上一条")}<small role="status"></small>${btn("after","下一条")}</div><div class="qs-answer"></div>`;
    const target=box.querySelector(".qs-answer"),filter=ctrl(box,"filter");
    let current=[],index=0;
    function display(){
      const row=current[index];
      const info=box.querySelector("small");
      info.textContent=row?(index+1)+" / "+current.length:"0 条";
      one(box,"before").disabled=!row||!index;one(box,"after").disabled=!row||index>=current.length-1;
      if(!row){target.innerHTML=note("当前范围没有结果。");return;}
      ctx.env.panelKey=row.key;
      const choices=[],x=ctx.env.cat.byItem.get(row.item),last=row.history.at(-1);
      target.innerHTML=`<div class="qa-row"><h3>${esc(row.key+" · "+row.status)}</h3>${x?btn("source","回看原句"):""}</div>
        <blockquote class="qt-quote">${esc(x?.quote||"原摘录已删除")}</blockquote>
        <div class="qs-people">${row.answers.map(a=>`<section><b>${esc(a.name)}</b>
          ${a.state==="coded"?a.marks.map(m=>{
            const tag=labels[m.code];
            if(!choices.some(k=>k.code===m.code&&k.start===m.start&&k.stop===m.stop))choices.push(m);
            return `<div>${esc(tag)} · 第 ${m.start+1} 至 ${m.stop} 字</div>`;
          }).join(""):note(a.state==="none"?"无适用码":"存疑")}
          ${a.reason?note(a.reason):""}</section>`).join("")}</div>
        ${row.history.length?`<details><summary>裁决记录 · 最近${esc(last.decision)}</summary>
          ${row.history.map(h=>note(stamp(h.stamp)+" · "+h.decision+"　"+h.reason)).join("")}</details>`:""}
        ${!r.stale&&!r.closed?`<div class="qs-verdict">${last?.decision==="采纳"?btn("undo","撤回本轮采纳","secondary"):`
          <div class="qs-options"></div><label>裁决理由<textarea name="reason" rows="2" maxlength="2000" placeholder="为何采纳或保留分歧？"></textarea></label>
          <div class="qa-row">${btn("defer","暂缓")}${btn("keep","保留分歧")}${btn("skip","不赋码")}${choices.length?btn("adopt","确认采纳","primary"):""}</div>`}</div>`:""}`;
      action(target,"source",()=>window.Qualitative.itemDialog(ctx.env.scope,row.item,ctx.env.refresh,ctx.env.showEvidence));
      const holder=target.querySelector(".qs-options");
      if(holder&&choices.length){
        holder.textContent="正在核对选文…";
        const adopt=one(target,"adopt");adopt.disabled=true;
        ctx.call("item",{id:row.item}).then(result=>{
          if(!holder.isConnected)return;
          if(!result.proof.valid){holder.textContent="依据已变，请重新核对。";return;}
          const text=Array.from(result.item.exact);
          holder.innerHTML=`<b>选择采纳的编码与范围</b>${choices.map((m,i)=>`<label class="qa-check"><input name="adopt" type="checkbox" value="${i}">
             <span>${esc(labels[m.code])} · 第 ${m.start+1} 至 ${m.stop} 字　${esc(text.slice(m.start,m.stop).join(""))}</span></label>`).join("")}`;
          adopt.disabled=false;
        }).catch(e=>{if(holder.isConnected)holder.textContent=issueMessage(e);});
      }
      for(const [k,decision] of [["defer","暂缓"],["keep","保留分歧"],["skip","不赋码"],["adopt","采纳"],["undo","撤回"]]){
        action(target,k,async()=>{
          const reason=ctrl(target,"reason")?.value.trim()||"";
          const marks=[...target.querySelectorAll('[name="adopt"]:checked')].map(el=>choices[Number(el.value)]);
          if(k==="adopt"&&!marks.length)throw new StudioProblem("先勾选要采纳的编码和选区。");
          if(["adopt","keep"].includes(k)&&!reason)throw new StudioProblem("请写下裁决理由，便于之后回查。");
          if(["adopt","undo"].includes(k)&&!await confirmAction(decision+"本条判断？",k==="adopt"?"将所选编码写入项目。新选区会单独保存，已有判断不覆盖。":"只撤回本轮新增、后来未改动的赋码。摘录和原始回答保留。","确认"+decision))return;
          const v=await ctx.call("panel/decide",{id:r.id,rev:r.rev,item:row.key,decision,reason,marks,confirmed:true});
          if(filter.value==="待裁决"&&k!=="defer"&&current.length>1)
            ctx.env.panelKey=current[(index+1)%current.length].key;
          ctx.env.exchangeNotice=k==="adopt"?"本次新增 "+v.effects.length+" 处赋码，已有记录保留。":"已记录"+decision;
          ctx.env.refresh();
        });
      }
    }
    function reset(){
      ctx.env.panelFilter=filter.value;
      current=rows.filter(x=>filter.value==="全部"||filter.value===x.status||
        filter.value==="仅分歧"&&!["均未赋码","编码与范围一致"].includes(x.status)||
        filter.value==="待裁决"&&(!x.history.length||["暂缓","撤回"].includes(x.history.at(-1).decision)));
      index=Math.max(0,current.findIndex(x=>x.key===ctx.env.panelKey));display();
    }
    async function jump(by){
      if(box.querySelector('[aria-busy="true"]'))return;
      if((ctrl(target,"reason")?.value.trim()||target.querySelector('[name="adopt"]:checked'))&&
        !await confirmAction("切换裁决对象？","尚未提交的理由和勾选会丢失。","放弃并切换")){
        filter.value=ctx.env.panelFilter;return;
      }
      if(!by)reset();
      else if(current[index+by]){index+=by;display();}
    }
    filter.onchange=()=>jump(0);
    one(box,"before").onclick=()=>jump(-1);
    one(box,"after").onclick=()=>jump(1);
    window.MatrixFlow.shortcuts(box,"before","after");
    reset();
  }

  async function mount(ctx){
    const {env,page}=ctx;
    const data=await ctx.call("panel/list",{});
    if(!ctx.live())return;
    page.innerHTML=`<div class="qc-columns"><aside class="qc-index"><div>${btn("new-panel","＋ 新建轮次","primary")}</div>
      <div class="qc-list"></div></aside><article class="qc-main"></article></div>`;
    const list=page.querySelector(".qc-list"),main=page.querySelector(".qc-main");
    action(page,"new-panel",()=>{
      if(!env.cat.items.length||!env.cat.codes.some(x=>!x.category))throw new StudioProblem("请先保存待核原句，并至少建立一个可用编码。");
      create(ctx);
    });
    let seq=0;
    async function show(){
      const n=++seq;
      const selected=data.panels.find(x=>x.id===env.panelId)||data.panels[0];
      if(!selected){
        main.innerHTML=`<h2>独立判断，收齐再对读</h2>${note("选定相同的摘录和码本，为每人下载不同的离线编码页。编码者在各自浏览器独立判断，交还终稿后由你核对。")}${note("不需要登录或联网，软件不会自动分发材料。") }`;
        return;
      }
      env.panelId=selected.id;
      list.innerHTML=data.panels.map(x=>`<button data-round="${x.id}" class="qa-entry" aria-pressed="${x.id===selected.id}">
        <strong>${esc(x.title)}</strong><small class="ev-note">${status(x)} · ${x.received} / ${x.people} 人</small></button>`).join("");
      list.querySelectorAll("[data-round]").forEach(b=>b.onclick=()=>{
        env.panelId=b.dataset.round;env.panelKey=null;env.panelFilter="全部";show().catch(e=>{if(ctx.live())main.textContent=issueMessage(e);});
      });
      main.innerHTML=note("正在核对本轮原句和码本…");
      const r=await ctx.call("panel/detail",{id:selected.id});
      if(!ctx.live()||seq!==n)return;
      const available=!r.revealed&&!r.stale&&!r.closed;
      main.innerHTML=`<div class="ev-between"><h2>${esc(r.title)}</h2>
        ${r.closed?"":`<details class="qc-tools"><summary aria-label="更多操作">•••</summary>${btn("close-round","结束本轮")}</details>`}</div>
        ${note(status(r)+" · "+r.items+" 条原句 · "+r.codes+" 个编码 · "+r.characters+" 字")}
        <p>${esc(r.question)}</p>
        ${r.stale?warn("原件或码本版本已变化。本轮保留历史，不能继续收取或采纳。请另开一轮。"):""}
        <div class="ev-between"><b>已交回 ${r.received} / ${r.people} 人</b>${available?
          (r.received===r.people?btn("reveal","核对并揭盲","primary"):btn("collect","收取终稿","secondary")):""}</div>
        ${r.revealed?`<details><summary>各席位交回时间</summary>`:""}<div class="qs-seats">${r.people_list.map(x=>`<div class="ev-between"><span>${esc(x.name)}</span>
          ${x.stamp?note("已封存 · "+stamp(x.stamp)):available?btn("packet-"+x.slot,"下载独立编码页","secondary"):note("未交回")}</div>`).join("")}</div>${r.revealed?"</details>":""}
        ${available?note("每人使用自己的 HTML 文件，浏览器离线打开。请分别交还终稿 JSON 文件。未收齐时无法查看他人答案。"):""}<div class="qs-compare"></div>`;
      main.scrollTop=0;
      r.people_list.forEach(x=>action(main,"packet-"+x.slot,async()=>{
        if(!await confirmAction("下载"+x.name+"的独立编码页？","将写入本轮问题、选定文字和码本规则。文件未加密，只交给获准编码者。","确认下载"))return;
        await download(ctx,"panel/packet",{id:r.id,rev:r.rev,slot:x.slot},"coding.html");
      }));
      action(main,"collect",()=>collect(ctx,r));
      for(const [k,op,title,msg] of [["reveal","reveal","现在揭盲？","全部终稿已收齐。将显示逐条回答和差异，揭盲后不能更换原始终稿。"],
        ["close-round","close","结束本轮？","此操作不可恢复。本轮将停止交付、接收、揭盲和裁决。已发出的离线文件无法收回。"]]){
        action(main,k,async()=>{
          if(!await confirmAction(title,msg,"确认"))return;
          await ctx.call("panel/"+op,{id:r.id,rev:r.rev,confirmed:true});env.refresh();
        });
      }
      if(r.comparison)reveal(ctx,r,main);
    }
    await show();
  }
  window.IndependentUI={mount};
})();
