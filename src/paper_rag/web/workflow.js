/* The grid only needs counts. Resolve the displayed page before showing excerpts.
   Only opaque position identifiers may survive a reload of this tab. */
(() => {
  "use strict";
  const {post,one,btn}=window.Qualitative.ui;
  const {catalogMaps,matrixView,detail}=window.ResearchComparison.ui;
  const inputs="input,textarea,select,[contenteditable=true]";
  const active=(env,stamp)=>env.host.isConnected&&env.mode==="matrix"&&env.loadId===stamp;
  function stop(env){
    env.loadId=(env.loadId||0)+1;
    env.running?.abort();env.running=null;
  }
  function failure(env,reason){
    const {host}=env;
    host.innerHTML=`<div class="qw-progress" role="status"><p>${esc(reason)}</p>
      <div class="qa-row">${btn("retry-screen","重新核对","secondary")}${btn("grid-reset","重置比较条件")}</div></div>`;
    one(host,"retry-screen").onclick=()=>{env.detail=[];env.refresh();};
    one(host,"grid-reset").onclick=()=>{
      Object.assign(env,{detail:[],query:{},pin:null,page:0,chart:"matrix",scroll:0});env.refresh();
    };
  }
  async function load(env,start,caption,show){
    stop(env);
    const controller=new AbortController(),stamp=env.loadId;
    env.running=controller;
    const {host}=env;
    host.innerHTML=`<div class="qw-progress" role="status"><span>${esc(caption)}</span>${btn("stop-screen","停止","secondary")}</div>`;
    const message=host.querySelector(".qw-progress span"),cancel=one(host,"stop-screen");
    cancel.hidden=true;
    const timer=setTimeout(()=>{if(active(env,stamp))cancel.hidden=false;},250);
    cancel.onclick=()=>{stop(env);failure(env,"已停止本次读取，原记录和比较条件已保留。");};
    try{
      const result=await start(controller.signal,frame=>{
        if(active(env,stamp))message.textContent=frame.step+"　"+frame.done+(frame.total?" / "+frame.total:"");
      });
      if(active(env,stamp))await show(result);
    }catch(e){
      if(active(env,stamp))failure(env,issueMessage(e));
    }finally{
      clearTimeout(timer);if(env.running===controller)env.running=null;
    }
  }
  async function stream(env,op,data,show){
    await load(env,async(signal,notify)=>{
      const reply=await api("/api/evidence/qa/"+op+"-stream",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({...env.scope,...data}),signal},notify);
      if(reply.error)throw new StudioProblem(reply.error);
      if(!reply.result)throw new StudioProblem("没有收到完整结果，请重新核对。");
      return reply.result;
    },op==="drill"?"正在核对本格出处…":"正在核对原句、归属和赋码…",show);
  }
  function screen(env,show){return stream(env,"overview",env.query,show);}
  function cells(env){
    const m=env.matrix,cat=env.cat;
    const targets=env.detail.map(x=>({...x,page:x.page||0}));
    return stream(env,"drill",{serial:cat.serial,ticket:m.screen,targets},data=>{
      const sliced=catalogMaps({...cat,items:data.items});
      detail(env,{cells:data.cells,cat:sliced});
    });
  }
  // Enumerating all matches is only necessary for explicit whole-result workflows.
  function full(env,then){
    const {scope,query,cat,matrix:m}=env;
    if(!m.compact)return then(env);
    return load(env,async signal=>{
      const result=await post(scope,"matrix",{...query,serial:cat.serial,proof:m.proof},signal);
      const fresh=await post(scope,"catalog",{},signal);
      if(fresh.serial!==cat.serial)throw new StudioProblem("项目已有变动，请重新核对。");
      return {result,cat:catalogMaps(fresh)};
    },"正在核对完整明细…",({result,cat})=>{
      env.cat=cat;env.matrix=result;
      matrixView(env);
      return then?.(env);
    });
  }
  function turn(env,panel,index,by){
    const x=env.detail[index];
    x.page=(x.page||0)+by;
    detail(env);
  }
  function bindPages(env,panels){
    panels.forEach(({cell},i)=>{
      if(!cell.pages||cell.pages===1)return;
      for(const [key,delta] of [["prev",-1],["next",1]]){
        const el=one(env.host,"cell-"+key+i);
        el.disabled=cell.page+delta<0||cell.page+delta>=cell.pages;
        el.onclick=()=>turn(env,cell,i,delta);
      }
    });
  }
  function pager(cell,i){
    if(!cell.pages||cell.pages===1)return "";
    return `<div class="qa-row qw-pager">${btn("cell-prev"+i,"上一页")}
      <span class="ev-note">第 ${cell.page+1} / ${cell.pages} 页 · 每类最多 50 条</span>${btn("cell-next"+i,"下一页")}</div>`;
  }
  function material(env,ref,cell,callback){
    if(!env.matrix.compact)return callback(cell);
    return full(env,()=>{
      const updated=env.matrix.rows.find(r=>r.case_id===ref.case_id)?.cells.find(v=>v.code_id===ref.code_id);
      if(!updated||updated.basis!==cell.basis){
        failure(env,"原句或编码有变化，请重新核对。");return;
      }
      return callback(updated);
    });
  }
  function more(root,rows,render,bind,limit=50,selected=0){
    let end=0;
    root.replaceChildren();
    function next(){
      root.querySelector("[data-page-more]")?.remove();
      const holder=document.createElement("div");
      const until=Math.max(end+limit,selected+1);
      holder.innerHTML=rows.slice(end,until).map((row,i)=>render(row,end+i)).join("");
      root.append(holder);bind(holder);end=until;
      if(end<rows.length){
        const el=document.createElement("button");el.type="button";el.dataset.pageMore="";
        el.className="btn btn-sm btn-secondary";el.textContent="继续查看 · 还有 "+(rows.length-end)+" 条";
        el.onclick=next;root.append(el);
      }
    }
    next();
  }
  // No quotations, filters, authorizations, labels or unfinished decisions.
  const place=scope=>"qa-position-"+scope.space_id+"-"+scope.generation;
  function position(scope,mode,id){
    try{
      if(mode){
        sessionStorage.setItem(place(scope),JSON.stringify([mode,id||""]));
        return;
      }
      const [tab,key]=JSON.parse(sessionStorage.getItem(place(scope))||"[]");
      if(typeof key==="string"&&/^(?:[0-9a-f]{32})?$/.test(key))return {tab,key};
    }catch{/* Browser storage may be disabled. */}
  }
  function shortcuts(root,prev,next){
    root.onkeydown=e=>{
      if(!e.altKey||e.metaKey||e.ctrlKey||e.shiftKey||e.isComposing||e.repeat||
         e.target.closest(inputs)||root.querySelector('[aria-busy="true"]'))return;
      const name=e.key==="ArrowDown"?next:e.key==="ArrowUp"?prev:null;
      if(name){e.preventDefault();one(root,name)?.click();}
    };
    for(const [name,key,hint] of [[prev,"ArrowUp","↑"],[next,"ArrowDown","↓"]]){
      const el=one(root,name);
      if(el){el.setAttribute("aria-keyshortcuts","Alt+"+key);el.title="Option / Alt + "+hint;}
    }
  }
  function navigation(env,tabs,labels){
    const {root,scope}=env,controls=root.querySelector(".header-actions");
    const list=[...tabs.querySelectorAll(":scope > button, :scope > .qc-more-wrap > .qc-more-btn")];
    const allPanels=[...tabs.querySelectorAll("button[data-panel]")];
    tabs.onkeydown=e=>{
      const i=list.indexOf(e.target);
      if(i<0||e.ctrlKey||e.altKey||e.metaKey)return;
      const j={Home:0,End:list.length-1,ArrowRight:(i+1)%list.length,ArrowLeft:(i+list.length-1)%list.length}[e.key];
      if(j!==undefined){e.preventDefault();list[j].focus();}
    };
    const last=position(scope);
    const canResume=last&&allPanels.some(b=>b.dataset.panel===last.tab)&&(last.tab!=="coding"||last.key);
    controls.insertAdjacentHTML("afterbegin",btn("steps","研究步骤")+(canResume?btn("continue","继续上次"):""));
    if(canResume){
      const go=one(controls,"continue");
      go.title="返回"+(last.tab==="coding"?"上次查看的原句":labels[last.tab]);
      go.onclick=()=>{
        go.remove();
        if(last.tab==="coding")window.Qualitative.itemDialog(scope,last.key,env.refresh,env.showEvidence);
        else env.go(last.tab,last.key);
      };
    }
    one(controls,"steps").onclick=()=>{
      const steps=[
        ["coding","从原句开始","选取一段原话，给它命名或选一个已有编码。可从「未编码」连续处理多句。"],
        ["case","把摘录归到案例","标清是谁的经历，区分亲历、被提及和对照材料。用研究备忘记录你的判断。"],
        ["matrix","比较不同案例","选择要比较的编码。点数字核对原句，同一条原句跨案例时总计只算一次。"],
        ["argument","检验自己的解释","查找相反陈述和解释的适用条件，回查时间线与机制图里的每条依据。"],
        ["output","保留本次判断","核对出处，再保存快照或导出成果。快照不会随之后的修改变化。"]
      ];
      const d=window.ResearchComparison.ui.newDialog("研究步骤",
        steps.map(([key,title,hint],i)=>`<div class="qw-step">${btn("step-"+key,(i+1)+"　"+title,"secondary")}
          <span>${esc(hint)}</span></div>`).join("")+
        '<p class="ev-note">可从任何一步开始。手工分析无需联网，AI 建议须由你逐条判断。方向键可在导航中移动，按回车进入。</p>',btn("ok","关闭"));
      one(d,"ok").onclick=()=>d.close();
      for(const [key] of steps)one(d,"step-"+key).onclick=()=>{d.close();env.go(key);};
    };
  }
  window.MatrixFlow={screen,cells,full,pager,bindPages,stop,material,more,shortcuts,navigation,position};
})();
