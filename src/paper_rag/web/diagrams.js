/* Source-bound, versioned relationships. No external scripts or graph services. */
(() => {
  "use strict";
  const {action,btn,one,ctrl,post,stamp}=window.Qualitative.ui;
  const {option,options,newDialog,linkClicks,quote,writable}=window.ResearchComparison.ui;
  const {xml,short,download}=window.ExploreUI;
  const kinds={concept:"概念关系",mechanism:"机制图"};
  const tone={"待核假设":"#635e56","有依据":"#0f7069","存在反例":"#9f1239","证据不足":"#85430c"};
  const note=text=>`<p class="ev-note">${esc(text)}</p>`;
  const value=(root,k)=>ctrl(root,k).value.trim();
  const choices=(obj,id)=>Object.entries(obj).map(([k,v])=>option(k,v,id)).join("");
  const label=(r,e,meta)=>r.nodes[e.left].name+"  "+e.relation+(meta.undirected.includes(e.relation)?" — ":" → ")+r.nodes[e.right].name;
  function positions(r,compact){
    const vertices=Object.keys(r.nodes);
    const links=new Map(vertices.map(id=>[id,new Set()]));
    for(const e of r.edges){
      links.get(e.left).add(e.right);links.get(e.right).add(e.left);
    }
    const order=[...new Set(r.edges.flatMap(x=>[x.left,x.right]))];
    const levels=new Map();
    if(r.kind==="concept"){
      const middle=order.reduce((a,b)=>links.get(b).size>links.get(a).size?b:a);
      levels.set(middle,1);
      let n=0;
      for(const k of order)if(k!==middle)levels.set(k,n++%2?2:0);
    }else{
      for(const k of order)levels.set(k,0);
      const follows=new Map(order.map(k=>[k,[]]));
      const indegrees=new Map(order.map(k=>[k,0]));
      for(const e of r.edges){
        if(e.relation==="反馈")continue;
        follows.get(e.left).push(e.right);
        indegrees.set(e.right,indegrees.get(e.right)+1);
      }
      const roots=order.filter(k=>!indegrees.get(k));
      for(const k of roots)for(const j of follows.get(k)){
        levels.set(j,Math.max(levels.get(j),levels.get(k)+1));
        indegrees.set(j,indegrees.get(j)-1);
        if(!indegrees.get(j))roots.push(j);
      }
      let n=0;
      for(const k of order)if(indegrees.get(k))levels.set(k,n++);
    }
    const depth=Math.max(...levels.values())+1;
    const vertical=compact||depth>3;
    const stacks=[];
    for(let level=0;level<depth;level++){
      const ids=order.filter(k=>levels.get(k)===level);
      const max=vertical?(compact?1:3):ids.length;
      for(let i=0;i<ids.length;i+=max)stacks.push(ids.slice(i,i+max));
    }
    const spots=new Map(),width=compact?340:780,height=vertical?Math.max(stacks.length*144,185):Math.max(184,Math.max(...stacks.map(x=>x.length))*120+58);
    stacks.forEach((group,i)=>group.forEach((id,j)=>{
      const x=vertical?(group.length===1?width/2:106+(width-212)*j/(group.length-1)):105+(width-210)*i/Math.max(stacks.length-1,1);
      const y=vertical?72+i*144:(j+.5)*height/group.length;
      spots.set(id,{x,y});
    }));
    return {width,height,spots,vertical,w:compact?206:168,h:70};
  }
  function figure(r,meta,focus=-1,compact=false,file=false){
    const {width,height,spots,vertical,w,h}=positions(r,compact);
    const active=r.edges[focus];
    const head=file?68:0;
    const block=(str,x,y,size,color,weight=400)=>`<text x="${x}" y="${y}" text-anchor="middle" font-size="${size}" font-weight="${weight}" fill="${color}">${xml(str)}</text>`;
    const defs=[],links=[],badges=[],nodes=[];
    const occupied=[],seen=new Set();
    const levels=new Set([...spots.values()].map(p=>p.x)).size;
    const mark=(kind,id,caption)=>file?"":`role="button" tabindex="0" data-${kind}="${xml(id)}" aria-label="${xml(caption)}"`;
    r.edges.forEach((edge,i)=>{
      const a=spots.get(edge.left),b=spots.get(edge.right),dx=b.x-a.x,dy=b.y-a.y;
      const direction=meta.undirected.includes(edge.relation)?false:true;
      const relation=edge.relation;
      const selected=focus===i;
      const line=r.issue?tone["证据不足"]:tone[edge.decision],id="arrow"+i;
      defs.push(`<marker id="${id}" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto" markerUnits="userSpaceOnUse"><path d="M0,0 L8,4 L0,8 Z" fill="${line}"/></marker>`);
      let path,mx=(a.x+b.x)/2,my=(a.y+b.y)/2;
      const across=vertical?Math.abs(dy)>152:Math.abs(dx)>310&&levels>2;
      const key=JSON.stringify([edge.left,edge.right].sort());
      const parallel=seen.has(key);
      seen.add(key);
      if(across||edge.relation==="反馈"||parallel){
        // Turn inside the gap between rows/columns, never through a sibling node.
        if(vertical&&dy||!dx){
          mx=(a.x+b.x<width)?15:width-15;
          const t=Math.sign(dy);
          path=`M${a.x} ${a.y+t*h/2} V${a.y+t*51} H${mx} V${b.y-t*51} H${b.x} V${b.y-t*(h/2+3)}`;
        }else{
          my=a.y+b.y>=height?height-16:16;
          const t=Math.sign(dx);
          path=`M${a.x+t*w/2} ${a.y} H${a.x+t*(w/2+15)} V${my} H${b.x-t*(w/2+15)} V${b.y} H${b.x-t*(w/2+3)}`;
        }
      }else if(Math.abs(dx)>w && (!vertical||!dy)){
        const t=Math.sign(dx);
        path=`M${a.x+t*w/2} ${a.y} C${mx} ${a.y} ${mx} ${b.y} ${b.x-t*(w/2+3)} ${b.y}`;
      }else{
        const t=Math.sign(dy);
        path=`M${a.x} ${a.y+t*h/2} C${a.x} ${my} ${b.x} ${my} ${b.x} ${b.y-t*(h/2+3)}`;
      }
      links.push(`<path fill="none" stroke="${line}" stroke-width="${selected?2.8:1.6}" d="${path}" ${direction?`marker-end="url(#${id})"`:""} ${r.issue||["待核假设","证据不足"].includes(edge.decision)?'stroke-dasharray="5 4"':""}/>`);
      const bw=14+relation.length*14;
      mx=Math.min(width-bw/2-1,Math.max(bw/2+1,mx));
      let step=0;
      while(occupied.some(p=>Math.abs(p.x-mx)<bw&&Math.abs(p.y-my)<23)&&step++<7)my+=my+25<height?24:-48;
      occupied.push({x:mx,y:my});
      badges.push(`<g ${mark("edge",i,label(r,edge,meta))} class="qd-edge"><rect x="${mx-bw/2}" y="${my-11}" width="${bw}" height="22" rx="5" stroke="${line}" stroke-opacity="${selected?1:.28}" fill="white"/>
        ${block(relation,mx,my+4.7,13,line,600)}</g>`);
    });
    for(const [k,n] of Object.entries(r.nodes)){
      const {x,y}=spots.get(k);
      const on=active&&(k===active.left||k===active.right);
      const chars=Array.from(n.name),size=compact?12:10;
      const parts=n.kind==="code"?n.name.split(" / "):[];
      const split=chars.length>size&&chars.length<=size*2?Math.ceil(chars.length/2):size;
      const lines=parts.length>1?[short(parts.slice(0,-1).join(" / "),size-1)+" /",short(parts.at(-1),size)]:
        [chars.slice(0,split).join(""),short(chars.slice(split).join(""),size)].filter(Boolean);
      nodes.push(`<g class="qd-node" ${mark("node",k,n.name)}><title>${xml(n.name)}</title>
        <rect x="${x-w/2}" y="${y-h/2}" width="${w}" height="${h}" rx="8" fill="${on?"#eaf6f3":"#faf8f4"}" stroke="${on?"#0f766e":"#89827b"}" stroke-width="${on?1.6:1}"/>
        ${block(meta.types[n.kind],x,y-(lines.length>1?16:7),12,on?"#115d58":"#655f58")}
        ${lines.map((s,i)=>block(s,x,y+(lines.length>1?3:14)+i*19,15,"#242321",600)).join("")}</g>`);
    }
    const appendix=file?r.edges.map((e,i)=>block(short((i+1)+"　"+label(r,e,meta)+"　〔"+e.decision+"〕",47),width/2,height+22+i*24,14,"#3d3934")):[];
    const total=height+head+(file?appendix.length*24+30:0);
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${total}" width="${width}" height="${total}" font-family="sans-serif" aria-label="${xml(kinds[r.kind])}">
      <rect width="100%" height="100%" fill="white"/><defs>${defs.join("")}</defs>
      ${file?block(short(r.title,38),width/2,27,20,"#242321",700)+block("第 "+r.rev+" 版 · 虚线代表待核或证据不足，箭头方向不证明因果",width/2,52,13,"#57534e"):""}
      <g transform="translate(0 ${head})">${links.join("")}${nodes.join("")}${badges.join("")}${appendix.join("")}</g></svg>`;
  }
  function editor(env,meta,old=null,preset={}){
    const {cat,scope}=env,s=old||preset;
    const d=newDialog(old?"编辑关系与依据":"新建概念关系或机制图",`
      <div class="qc-pair"><label>图名<input name="title" maxlength="160" placeholder="如，申请人往返和家庭分工" value="${esc(s.title||"")}"></label>
        <label>图形<select name="kind">${choices(kinds,s.kind)}</select></label></div>
      ${note("逐条连接概念、事件或判断。上下位从上位指向下位，组成从部分指向整体。相关、相反和竞争解释不画方向。")}
      ${s.issue?`<p class="ev-warn">${esc(s.issue)}</p><label class="qa-check"><input name="reviewed" type="checkbox">已核对变更的节点和新依据</label>`:""}
      <div class="qd-edges"></div><div>${btn("add-edge","＋ 添加关系","secondary")}</div>`,btn("save-map","核对并保存","primary"),true);
    d.classList.add("qd-editor");
    const nodes=Object.entries(meta.nodes),root=d.querySelector(".qd-edges"),records=new Map();
    const local=new Set(Object.keys(s.nodes||{}).filter(k=>k.startsWith("term:")));
    function endpoint(k,t,token){
      const groups=Object.entries(meta.types).filter(([v])=>v!=="term").map(([kind,name])=>{
        const ns=nodes.filter(([,v])=>v.kind===kind);
        return ns.length?`<optgroup label="${name}">${ns.map(([id,v])=>option(id,v.name,token)).join("")}</optgroup>`:"";
      });
      return `<label>${t}<select name="${k}">${option("","选择已有节点")}${groups.join("")}
        ${[...local].map(id=>option(id,id.slice(5),token)).join("")}${option("custom","＋ 自拟概念")}</select>
        <input name="${k}-custom" maxlength="80" placeholder="填写概念名称" hidden></label>`;
    }
    function add(e={}){
      const row=document.createElement("section");
      row.className="qv-point";
      root.append(row);
      row.innerHTML=`<div class="qd-line">${endpoint("left","起点",e.left)}<label>关系<select name="relation">
          ${options(meta.roles,e.relation)}</select></label>${endpoint("right","终点",e.right)}</div>
        <div class="qv-role"><label>判断<select name="decision">${options(meta.decisions,e.decision)}</select></label>
        <label>适用条件<input name="scope" maxlength="1000" value="${esc(e.scope||"")}"></label></div>
        <label>机制说明或竞争解释<textarea name="why" maxlength="3000" rows="2" placeholder="哪一步可能发生，什么情况会推翻它？">${esc(e.why||"")}</textarea></label>
        <div class="qd-refs"></div>`;
      const read=window.ArgumentUI.selectRefs(env,row.querySelector(".qd-refs"),e.refs||[]);
      const footer=row.lastElementChild;
      footer.insertAdjacentHTML("beforeend",btn("remove-edge","移除此关系"));
      function target(k){
        const id=value(row,k);
        if(id==="custom"){
          const name=value(row,k+"-custom");
          if(name)return "term:"+name;
          return "";
        }
        return id;
      }
      for(const k of ["left","right"]){
        ctrl(row,k).onchange=()=>ctrl(row,k+"-custom").hidden=ctrl(row,k).value!=="custom";
      }
      records.set(row,()=>({left:target("left"),right:target("right"),relation:value(row,"relation"),
        scope:value(row,"scope"),why:value(row,"why"),decision:value(row,"decision"),refs:read()}));
      action(row,"remove-edge",async()=>{
        if(records.size===1)throw new StudioProblem("至少保留一条关系。");
        if(!await confirmAction("移除这条关系？","只修改当前草稿，保留原句和旧版。","移除"))return;
        records.delete(row);row.remove();
      });
      return row;
    }
    (s.edges||[{}]).forEach(add);
    action(d,"add-edge",()=>{
      const last=[...records.values()].at(-1)();
      for(const k of [last.left,last.right])if(k.startsWith("term:"))local.add(k);
      ctrl(add({left:last.right}),"left").focus();
    });
    action(d,"save-map",async()=>{
      const edges=[...records.values()].map(fn=>fn()),title=value(d,"title");
      if(!title||edges.some(e=>!e.left||!e.right||e.left===e.right))throw new StudioProblem("请填图名，每条关系须选择两个不同的节点。");
      const tested=edges.filter(e=>e.decision==="有依据").length;
      if(!await confirmAction("保存这张图？",[["图名",title],["涉及范围",edges.length+" 条关系，"+tested+" 条标为有依据。"],
        ["判断","图中方向由你提出。请逐条核对反例和适用条件，不能由共同出现推断因果。"]],"确认保存")||!d.open)return;
      const saved=await writable(scope,cat,"diagram/save",{title,kind:value(d,"kind"),id:old?.id,rev:old?.rev,edges,confirmed:true,reviewed:!!ctrl(d,"reviewed")?.checked});
      d.close();env.mapArchive=false;env.mapFilter="";env.go("diagram",saved.id);
    });
    ctrl(d,"title").focus();
  }

  async function start(env,preset){
    const data=await writable(env.scope,env.cat,"diagram/list",{});
    if(env.host.isConnected)editor(env,data,null,preset);
  }
  function mount(env,meta,add,signal){
    const {cat,host,scope}=env;
    let seq=0;
    host.innerHTML=`<div class="qc-columns qd-board"><aside class="qc-index">
      <input name="filter" class="qa-search" type="search" placeholder="查找图名" aria-label="查找图名" value="${esc(env.mapFilter||"")}">
      <label class="qa-check"><input type="checkbox" name="archive" ${env.mapArchive?"checked":""}>查看已归档</label>
      <div class="qc-list"></div></aside><article class="qc-main"></article></div>`;
    const list=host.querySelector(".qc-list"),main=host.querySelector(".qc-main");
    add.onclick=()=>editor(env,meta);
    async function show(){
      const version=++seq;
      const alive=()=>version===seq&&main.isConnected&&!signal.aborted;
      env.mapFilter=value(host,"filter");env.mapArchive=ctrl(host,"archive").checked;
      const rows=meta.diagrams.filter(x=>x.archived===env.mapArchive&&x.title.toLocaleLowerCase().includes(env.mapFilter.toLocaleLowerCase()));
      const target=rows.find(x=>x.id===env.chosen.diagram)||rows[0];
      list.innerHTML=rows.map(x=>`<button class="qa-entry" data-map="${x.id}" aria-pressed="${x===target}">
        <strong>${esc(x.title)}</strong><small class="ev-note">${kinds[x.kind]} · ${x.count} 条关系 · 第 ${x.rev} 版</small></button>`).join("");
      if(!target){
        main.innerHTML=note(meta.diagrams.length?"暂时没有匹配的图。":"点「新建图」，选择编码、事件、研究判断或自拟概念，再为关系标明依据和反例。也可以从矩阵格或近义概念对照开始。");
        return;
      }
      env.chosen.diagram=target.id;
      list.querySelectorAll("[data-map]").forEach(b=>b.onclick=()=>{env.chosen.diagram=b.dataset.map;env.mapSelection=0;show();});
      main.innerHTML='<p class="ev-note" role="status">正在核对节点和引文版本…</p>';
      try{
        const r=await post(scope,"diagram/detail",{id:target.id,serial:cat.serial},signal);
        if(!alive())return;
        main.innerHTML=`<div class="ev-between qd-title"><h2>${esc(r.title)}</h2>
            <div class="qa-row">${r.archived?"":btn("edit-map","编辑","secondary")}${btn("history-map","第 "+r.rev+" 版 ▾")}
            <details class="qc-tools"><summary aria-label="更多操作">•••</summary>${btn("archive-map",r.archived?"恢复使用":"归档")}</details></div></div>
          ${r.issue?`<p class="ev-warn">${esc(r.issue)} 当前仅供回看，已暂停导出。</p>`:""}
          <div class="qd-figure"></div>
          ${note("虚线为待核或证据不足。点节点查看相关判断，点连线标签回看原句。箭头表示研究判断。")}
          <div class="qa-row qd-actions">
           ${!r.issue&&!r.archived?btn("download-map","导出图形","secondary")+btn("map-results","预览关系与依据"):""}</div>
          <div class="qd-detail"></div>`;
        main.scrollTop=0;
        const graph=main.querySelector(".qd-figure"),below=main.querySelector(".qd-detail");
        let focus=Math.min(env.mapSelection||0,r.edges.length-1),node=null;
        function drawGraph(resize=false){
          // A width change only replaces the SVG. Keep the detail controls
          // and return keyboard focus to the same relationship or node.
          const active=resize&&graph.contains(document.activeElement)?document.activeElement:null;
          graph.innerHTML=figure(r,meta,focus,graph.clientWidth<510);
          graph.querySelectorAll("[data-edge],[data-node]").forEach(el=>{
            el.onclick=()=>{
              if(el.hasAttribute("data-edge")){focus=Number(el.dataset.edge);node=null;}
              else node=el.dataset.node===node?null:el.dataset.node;
              draw(true);
            };
            el.onkeydown=e=>{if(["Enter"," "].includes(e.key)){e.preventDefault();el.onclick();}};
            if(active && ["data-edge","data-node"].some(k=>active.hasAttribute(k)&&active.getAttribute(k)===el.getAttribute(k))){
              el.focus({preventScroll:true});
            }
          });
        }
        function draw(scroll=false){
          const filtered=r.edges.map((e,i)=>({e,i})).filter(({e})=>!node||[e.left,e.right].includes(node));
          if(!filtered.some(x=>x.i===focus))focus=filtered[0].i;
          env.mapSelection=focus;
          drawGraph();
          below.innerHTML=`<div class="qa-row">
            ${node?btn("reset","全部关系"):""}
            <select class="qa-search" aria-label="选择关系" name="edge">${filtered.map(({e,i})=>option(String(i),label(r,e,meta),String(focus))).join("")}</select></div>
            <section class="qd-reading"></section>`;
          ctrl(below,"edge").onchange=e=>{focus=Number(e.target.value);draw();ctrl(below,"edge").focus();};
          action(below,"reset",()=>{node=null;draw();});
          const row=r.edges[focus],detail=below.querySelector(".qd-reading");
          detail.innerHTML=`<div class="ev-between"><span class="qa-tag">${r.issue?"待重新核对":esc(row.decision)}</span></div>
          ${row.scope?note("适用条件　"+row.scope):""}${row.why?`<p>${esc(row.why)}</p>`:""}
          ${row.refs.map(x=>cat.byItem.has(x.id)?quote(cat.byItem.get(x.id),[x.role,x.reason].filter(Boolean).join(" · ")):note("原摘录已删除")).join("")||note("未附直接原句，不能据此证实关系。")}
          <div class="qa-row">${[row.left,row.right].map((k,i)=>["argument","event","contest"].includes(r.nodes[k].kind)?btn("jump-"+i,"查看"+(i?"终点":"起点")+"记录"):"").join("")}</div>`;
          [row.left,row.right].forEach((k,i)=>action(detail,"jump-"+i,()=>{
            const [kind,id]=k.split(":");env.go(kind,id);
          }));
          linkClicks(detail,env);
          if(scroll){ctrl(below,"edge").focus({preventScroll:true});below.scrollIntoView({block:"nearest"});}
        }
        draw();
        const observer=new ResizeObserver(()=>{
          if(!alive()){observer.disconnect();return;}
          const compact=graph.clientWidth<510;
          if((Number(graph.querySelector("svg")?.getAttribute("width"))===340)!==compact)drawGraph(true);
        });
        observer.observe(graph);signal.addEventListener("abort",()=>observer.disconnect(),{once:true});
        action(main,"edit-map",()=>editor(env,meta,r));
        action(main,"archive-map",async()=>{
          if(!await confirmAction(r.archived?"恢复使用？":"归档这张图？","保留原句和旧版。关联快照在再次导出前需复核。","确认"))return;
          await writable(scope,cat,"diagram/archive",{id:r.id,rev:r.rev,confirmed:true});
          env.mapArchive=!r.archived;env.refresh();
        });
        action(main,"history-map",async()=>{
          const history=await writable(scope,cat,"diagram/history",{id:r.id});
          if(!alive())return;
          newDialog("关系图版本",note("以下是当时的判断。请回到当前版本核对出处。")+
            history.versions.map(x=>`<details><summary>第 ${x.rev} 版 · ${esc(x.title)} · ${esc(stamp(x.stamp))}${x.archived?" · 已归档":""}</summary>
            ${x.edges.map(e=>`<p>${esc(label(x,e,meta))} · ${esc(e.decision)}</p>${note([e.scope,e.why,e.refs.length+" 条原句"].filter(Boolean).join(" · "))}`).join("")}</details>`).join(""),"",true);
        });
        action(main,"map-results",async()=>{
          const index=await post(scope,"process");
          if(!alive())return;
          if(index.serial!==cat.serial)throw new StudioProblem("图或依据已变化，请重新打开。");
          env.index=index;window.AnalysisFindings.configure(env,{diagrams:[r.id]});
        });
        action(main,"download-map",async()=>{
          if(!await confirmAction("导出图形？","仅包含图名、节点、关系和判断，不附原句。长标签会缩略，请核对图中文字是否含身份线索。","生成 SVG"))return;
          const latest=await writable(scope,cat,"diagram/detail",{id:r.id});
          if(!alive())return;
          if(latest.issue||latest.archived||latest.rev!==r.rev)throw new StudioProblem("依据已经变化，请重新核对后再导出。");
          download(figure(latest,meta,-1,false,true),kinds[r.kind]);
        });
      }catch(e){
        if(!alive())return;
        main.innerHTML=`<p class="ev-warn">${esc(issueMessage(e))}</p>${btn("retry-map","重新读取") }`;
        one(main,"retry-map").onclick=env.refresh;
      }
    }
    ctrl(host,"filter").oninput=ctrl(host,"archive").onchange=show;
    show();
  }
  window.DiagramUI={mount,start};
})();
