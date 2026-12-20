/* A second read has a fresh scope. Only exact, separately previewed text leaves Studio. */
(() => {
  "use strict";
  const {action,btn,ctrl,one,post,stamp,locationLabel}=window.Qualitative.ui;
  const {newDialog,options,option,checks,checked,pickItems}=window.ResearchComparison.ui;
  const modes=["反例复核","漏码复核","分歧复核","边界复核","码本应用","分层抽查"];
  const base=(env,title,prompt,body,extras)=>{
    const d=newDialog(title,`<label>接收方名称<input name="recipient" maxlength="100" placeholder="请使用新的独立对话"></label>
      <label>本轮问题<textarea rows="2" maxlength="2000" name="question">${esc(prompt)}</textarea></label>
      ${body}
      <details><summary>可附加的补证 · 最多两条摘录</summary>
        <p class="ev-note">仅在明确需要时勾选。正文将和主句一起提供，按片预览。</p><div class="qc-source"></div></details>
      ${env.cat.codes.length?`<details><summary>选择项目码本</summary><div class="qa-row">
        ${checks(env.cat.codes.filter(x=>!x.category),"codes",[],x=>env.cat.paths.get(x.id))}</div>
        <small class="ev-note">勾选后只允许使用这些编码。将提供名称、定义、纳入与排除条件，不提供个人示例。</small></details>`:""}
      <p class="ev-note">选定的文字可能由云端模型处理。不会附上之前的判断或私人备忘。请在新对话中独立复核，工作台无法清除助手已有的对话记忆。</p>`,
      btn("focus-preview","预览授权范围","primary"),true);
    d.classList.add("qv-focus");
    const extra=pickItems(d.querySelector(".qc-source"),{...env.cat,items:extras},[],false);
    function authorize(payload){
      action(d,"focus-preview",async()=>{
        const recipient=ctrl(d,"recipient").value.trim(),question=ctrl(d,"question").value.trim();
        if(!recipient||!question)throw new StudioProblem("请填写接收方和本轮研究问题。");
        const args=payload();
        const codes=checked(d,"codes");
        args.focus.extras=extra();
        if(args.focus.extras.length>2)throw new StudioProblem("补证最多选两条，请保留最相关的原句。");
        const p=await post(env.scope,"ai/preview",{...args,codes,recipient,question});
        if(d.open)window.QualitativeAI.authorize(env,d,p);
      });
    }
    return {d,authorize};
  };
  function verify(env,arg,i){
    const p=arg.points[i],ids=p.refs.map(x=>x.id),items=ids.map(id=>env.cat.byItem.get(id));
    const {d,authorize}=base(env,"核验这一项判断",p.scope?"请检查判断在此范围内是否成立。"+p.scope:"请核对适用条件、例外和缺少的证据。",
      `<strong>${esc(p.text)}</strong>
      <div class="ev-note">只发送本项判断、上方问题、勾选的主句和补证。请核对问题中是否含有身份线索。</div>
      <div class="qv-pick">${checks(items,"key",ids,x=>x.title+" · "+locationLabel(x.location)+"　"+x.quote)}</div>`,
      env.cat.items.filter(x=>!ids.includes(x.id)));
    authorize(()=>{
      const selected=checked(d,"key");
      if(!selected.length)throw new StudioProblem("请至少选择一条主句。");
      return {focus:{argument:arg.id,rev:arg.rev,point:i,items:selected}};
    });
  }
  function review(env,t){
    const others=env.aiTasks.filter(x=>x.id!==t.id);
    const {d,authorize}=base(env,"定向复核",t.question,
      `<div class="qc-pair"><label>复核方式<select name="purpose">${options(modes,t.claim?"反例复核":"漏码复核")}</select></label>
      <label>对照另一轮<select name="other">${option("","不指定其他轮次")}${others.map(x=>option(x.id,x.recipient+" · "+stamp(x.stamp)+" · "+x.question)).join("")}</select></label></div>
      <label class="qv-claim">待检验命题<textarea name="claim" maxlength="1200" rows="2">${esc(t.claim||"")}</textarea></label>
      <p class="ev-note qv-advice"></p>
      <div class="qa-row"><select name="filter" class="qa-search" aria-label="筛选待核材料"></select>
        ${btn("pick-all","勾选筛选结果","secondary")}${btn("clear-focus","全部清空")}</div>
      <small class="qv-count" role="status"></small>
      <div class="qv-pick"></div>`,env.cat.items);
    const purpose=ctrl(d,"purpose"),filter=ctrl(d,"filter"),other=ctrl(d,"other");
    const msg=d.querySelector(".qv-count"),list=d.querySelector(".qv-pick"),selected=new Set();
    const labels=["全部可复核","优先核对","改口、限制或否定线索","归纳和比较均引用","其他分析引用","两轮有分歧","未编码","存疑或缺上下文","按来源抽查","已列反例","回交未齐或依据已变"];
    filter.innerHTML=options(labels);
    let rows=[],matching=[],rev,active=0;
    const count=()=>{msg.textContent="原范围 "+t.coverage.total+" 处 · 筛出 "+matching.length+" 处 · 已选 "+selected.size+" 处";};
    function draw(){
      matching=rows.filter(x=>filter.value===labels.at(-1)?!x.received:x.received&&(
        filter.value===labels[0]||filter.value===labels[1]&&x.priority||x.flags.includes(filter.value)));
      offset=0;drawPage();
    }
    let offset=0;
    function drawPage(){
      const all=matching;
      list.innerHTML=all.slice(offset,offset+80).map(x=>`<label class="qa-check"><input type="checkbox" value="${x.group}"
        ${x.received?"":"disabled"} ${selected.has(x.group)?"checked":""}><span><small>${esc([x.title,locationLabel(x.location),...x.flags].filter(Boolean).join(" · "))}</small>
        ${esc(x.text)}${x.length>170?"…":""}</span></label>`).join("")||'<p class="ev-note">没有符合当前条件的材料，可以改看全部可复核原句。</p>';
      if(offset||all.length>80){
        list.insertAdjacentHTML("beforeend",`<div class="qa-row">${offset?btn("prev","上一组"):""}${offset+80<all.length?btn("next","下一组"):""}</div>`);
        action(list,"prev",()=>{offset-=80;drawPage();});
        action(list,"next",()=>{offset+=80;drawPage();});
      }
      list.scrollTop=0;
      count();
    }
    function suggest(){
      const k=purpose.value;
      d.querySelector(".qv-claim").hidden=k!==modes[0];
      const conditions={
        "反例复核":["优先核对","优先展示归纳和比较都引用、含转折或限制线索且尚未列为反例的材料。请另查未编码和存疑项。"],
        "漏码复核":["未编码","未编码也可能与问题无关。可切换到存疑或缺上下文。"],
        "分歧复核":["两轮有分歧","先选对照轮次。只看同一选区可比较的分歧，按项目码归一后再核对。"],
        "边界复核":["存疑或缺上下文","建议勾选容易混淆的编码，另查主体、时间与适用范围。"],
        "码本应用":["全部可复核","请在下方选择本轮使用的项目码。不允许新增编码。"],
        "分层抽查":["按来源抽查","从每份含未编码材料的来源中固定抽一处。抽查不能代表整份访谈。"]
      };
      filter.value=conditions[k][0];
      d.querySelector(".qv-advice").textContent=conditions[k][1];
      selected.clear();draw();
    }
    async function load(){
      const marker=++active;
      list.innerHTML="";selected.clear();matching=[];
      msg.textContent="正在本机对齐原句、来源和回交…";
      one(d,"focus-preview").disabled=true;
      try{
        const data=await post(env.scope,"ai/focus",{task:t.id,other:other.value});
        if(!d.open||marker!==active)return;
        rows=data.rows;rev=data.rev;
        one(d,"focus-preview").disabled=false;
        suggest();
      }catch(e){
        if(!d.open||marker!==active)return;
        msg.textContent=issueMessage(e);
        list.innerHTML=btn("retry","重新读取","secondary");
        action(list,"retry",load);
      }
    }
    list.onchange=e=>{const g=Number(e.target.value);e.target.checked?selected.add(g):selected.delete(g);count();};
    one(d,"pick-all").onclick=()=>{matching.filter(x=>x.received).forEach(x=>selected.add(x.group));draw();};
    one(d,"clear-focus").onclick=()=>{selected.clear();draw();};
    other.onchange=load;purpose.onchange=suggest;filter.onchange=draw;
    authorize(()=>{
      if(!selected.size)throw new StudioProblem("请勾选本轮要单独复核的原句。");
      const args={focus:{kind:purpose.value,groups:[...selected],parent:t.id,rev}};
      if(purpose.value===modes[0]){
        args.goals=["verify"];args.claim=ctrl(d,"claim").value.trim();
        if(!args.claim)throw new StudioProblem("请先填写要检验的命题。");
      }
      return args;
    });
    load();
  }
  window.FocusUI={review,verify};
})();
