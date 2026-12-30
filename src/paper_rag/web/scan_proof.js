/* PDF regions are in displayed-page coordinates. Keep quotations as exact source spans. */
(() => {
  "use strict";
  const cp = (s, i) => Array.from(s.slice(0,i)).length;
  const units = (s, i) => Array.from(s).slice(0,i).join("").length;
  const trackers = new WeakMap();
  function connect(host,img,field,regions,original,status,table=null) {
    trackers.get(host)?.();
    if (!img || !field || (!table && !regions?.length) || original!==field.value) return;
    const abort = new AbortController();
    const opts={signal:abort.signal};
    const sizes=()=> {
      const h=host.getBoundingClientRect(), b=img.getBoundingClientRect();
      const fit=Math.min(b.width/img.naturalWidth,b.height/img.naturalHeight);
      const w=img.naturalWidth*fit, height=img.naturalHeight*fit;
      return {w,height,x:b.left+(b.width-w)/2,y:b.top+(b.height-height)/2,h};
    };
    function draw(scroll=false){
      const marks=Array.from(host.querySelectorAll(".sp-mark"));
      if(!img.naturalWidth || field.value!==original || !host.isConnected){
        marks.forEach(m=>m.remove());
        return;
      }
      const a=cp(original,field.selectionStart),b=cp(original,field.selectionEnd);
      const view=sizes();
      const spans=table ? table.marks : regions.filter(r=>r.start < Math.max(a+1,b) && r.end > a);
      // Resize in place so a click or keyboard action cannot lose its target.
      marks.slice(spans.length).forEach(m=>m.remove());
      for(const [i,{box}] of spans.entries()){
        const mark=marks[i]||document.createElement("span");
        mark.className="sp-mark";
        Object.assign(mark.style,{
          left:(view.x-view.h.left+host.scrollLeft+box[0]*view.w)+"px",
          top:(view.y-view.h.top+host.scrollTop+box[1]*view.height)+"px",
          width:(box[2]-box[0])*view.w+"px",height:(box[3]-box[1])*view.height+"px"
        });
        if(!marks[i])host.append(mark);
      }
      if(scroll)host.querySelector(".sp-mark")?.scrollIntoView({block:"nearest",inline:"nearest"});
    }
    img.addEventListener("click",event=>{
      if(field.value!==original)return;
      const view=sizes();
      const x=(event.clientX-view.x)/view.w,y=(event.clientY-view.y)/view.height;
      const candidates=regions.filter(({box:b})=>b&&b[0]<=x&&x<=b[2]&&b[1]<=y&&y<=b[3]);
      if(candidates.length!==1){
        if(table&&status){status.textContent="这里没有唯一的候选格，请按行列或待核区域查看。";return;}
        if(status)status.textContent=candidates.length?"此处有重叠文字，请在右侧选取原句。":"此处没有可靠的文字区域。";
        return;
      }
      if(table){table.pick(candidates[0]);return;}
      const r=candidates[0];
      field.focus({preventScroll:true});
      field.setSelectionRange(units(original,r.start),units(original,r.end));
      if(status)status.textContent="已选中对应文字，请对照原图核实。";
      draw();
    },opts);
    const resize=new ResizeObserver(()=>draw());
    resize.observe(img);
    img.addEventListener("load",()=>draw(),opts);
    for(const event of ["select","click","keyup","input"])field.addEventListener(event,()=>draw(true),opts);
    host.classList.add("sp-mapped");
    trackers.set(host,()=>{
      abort.abort();
      resize.disconnect();
      host.classList.remove("sp-mapped");
      host.querySelectorAll(".sp-mark").forEach(m=>m.remove());
      trackers.delete(host);
    });
    draw(!!table);
  }
  const detach=host=>trackers.get(host)?.();
  function open(doc,initial=1,hint="",launcher){
    if(document.querySelector(".sp-dialog[open]"))return;
    const dialog=document.createElement("dialog");
    dialog.className="sp-dialog";
    dialog.setAttribute("aria-label","原图与引文核对");
    dialog.innerHTML=`
      <header><strong>原图与引文核对</strong><span title="${esc(doc.filename)}">${esc(doc.filename)}</span>
        <button type="button" class="icon-btn" data-id="close" aria-label="关闭原图核对">✕</button></header>
      <div class="sp-toolbar">
        <div><button type="button" class="btn btn-xs btn-secondary" data-id="prev">上一页</button>
          <label>PDF 第 <input type="number" data-id="page" min="1" aria-label="文件页码"> 页 <span data-id="count"></span></label>
          <button type="button" class="btn btn-xs btn-secondary" data-id="next">下一页</button>
          <button type="button" class="btn btn-xs btn-ghost" data-id="zoom">放大原页</button>
          <button type="button" class="btn btn-xs btn-secondary" data-id="tables" aria-pressed="false">查表与复算</button></div>
        <form><input data-id="query" maxlength="500" placeholder="从本页起查找连续三页" aria-label="查找跨页原句" required>
          <button class="btn btn-xs btn-secondary">查原句</button></form>
      </div>
      <div role="status" data-id="status"></div><div class="sp-candidates" data-id="matches"></div>
      <div class="sp-main">
        <div class="sp-image" tabindex="0" aria-label="原始 PDF 影印页"><img alt="原图"></div>
        <section>
          <div><select data-id="layer" aria-label="文字来源"></select><span data-id="precision"></span></div>
          <textarea data-id="text" aria-label="本页文字" readonly spellcheck="false"></textarea>
          <div><select data-id="role" aria-label="选文用途">${["原文","表头","行名","列名","年份","单位","脚注"].map(v=>"<option>"+v+"</option>").join("")}</select>
            <input data-id="printed" maxlength="16" placeholder="原书页（可选）" aria-label="原书页码">
            <button class="btn btn-sm btn-secondary" data-id="add">加入选文</button></div>
          <div data-id="parts"></div>
        </section>
        <section data-id="grid" hidden aria-label="原表定位和数值核对">
          <form><input data-id="terms" maxlength="200" aria-label="优先显示的表名或行列" placeholder="表名或行列词，空格分隔">
            <label>至第 <input data-id="last" type="number" aria-label="末页" required> 页</label>
            <button class="btn btn-xs btn-secondary">查表</button></form>
          <div class="sp-range">
            <p data-id="range"></p>
            <button type="button" class="btn btn-xs btn-secondary" data-id="regions" aria-expanded="false" aria-controls="sp-gaps" hidden></button>
          </div>
          <div class="sp-context" data-id="context" hidden></div>
          <div id="sp-gaps" data-id="gaps" aria-label="需核对的原表区域" hidden></div>
          <div data-id="cells" role="list" aria-label="行列候选"></div>
          <div data-id="selected" aria-label="已选格子"></div>
          <div class="sp-calc">
            <select data-id="op" aria-label="复算方式">
              <option value="difference">绝对差（后减前）</option><option value="change">相对变化率</option>
              <option value="sum">分项加总</option><option value="compare">核合计（最后选合计）</option></select>
            <select data-id="direction" aria-label="文中的方向"><option value="">文中方向（可选）</option>
              <option>上升</option><option>下降</option><option>持平</option></select>
            <button type="button" class="btn btn-xs btn-primary" data-id="calc">复算</button>
            <button type="button" class="btn btn-xs btn-ghost" data-id="clear">清空</button>
          </div>
          <output data-id="answer"></output>
        </section>
      </div>
      <footer><select aria-label="已保存引文" data-id="saved"></select>
        <button class="btn btn-xs btn-ghost" data-id="copy">复制原文及出处</button>
        <button class="btn btn-xs btn-ghost" data-id="revoke">撤销核验</button>
        <button class="btn btn-sm btn-primary" data-id="confirm">已逐页核对，保存引文</button></footer>`;
    document.body.append(dialog);
    const get=id=>dialog.querySelector('[data-id="'+id+'"]');
    const status=get("status"), field=get("text"),host=dialog.querySelector(".sp-image"),img=host.querySelector("img");
    const page=get("page"),layer=get("layer"),records=get("saved");
    const workspace=document.documentElement.dataset.library;
    let current, binding, pending=[], active="", seq=0, ready=false, saving=false;
    const live=()=>dialog.open && state.drawerDoc===doc && document.documentElement.dataset.library===workspace;
    const request=(action,extra={})=>api("/api/file/scan-proof",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({kb:doc.kb,project:doc.project||"",rel_path:doc.relative_path,
        doc_id:doc.doc_id,pdf_revision:doc.pdf_revision,action,binding,...extra})});
    const notify=s=>{status.textContent=s;};
    function action(fn){return async event=>{
      if(!live()){dialog.close();return;}
      if(saving)return;
      try {await fn(event);}catch(err){if(live())notify(issueMessage(err));}
    };}
    const selected=()=>current?.layers.find(x=>x.kind===layer.value);
    function controls(){
      get("tables").disabled=!ready||saving;
      get("regions").disabled=!ready||saving;
      get("prev").disabled=!current||current.page<=1||saving;
      get("next").disabled=!current||current.page>=current.total||saving;
      get("add").disabled=!ready||!selected()||saving;
      get("confirm").disabled=!ready||!pending.some(p=>p.role==="原文")||saving;
      get("copy").hidden=get("revoke").hidden=!active;
      get("copy").disabled=saving||!ready;
      page.disabled=saving;
      layer.disabled=!ready||saving;
      records.hidden=records.options.length<2;
      records.disabled=saving;
      dialog.querySelector('form button').disabled=!ready||saving;
    }
    function excerpt(part){
      const entry=selected();
      if(!entry || (part.revision!==entry.revision && part.revision!==entry.anchor))throw new Error("来源变动，请重新查找。");
      field.focus({preventScroll:true});
      field.setSelectionRange(units(entry.text,part.start),units(entry.text,part.end));
    }
    function choose(part){
      const entry=selected();
      field.value=entry?.text||"";
      field.placeholder="本页没有可核对的逐页文字，请回看原件或先按页补扫。";
      get("precision").textContent=entry?.regions.length?"点文字或图中区域互查":"仅定位到页";
      if(grid.hidden)connect(host,img,field,entry?.regions,entry?.text,status);
      else markCells();
      if(part)excerpt(part);
      controls();
    }
    function renderParts(){
      const list=get("parts");
      list.replaceChildren();
      const add=(part,i)=>{
        const row=document.createElement("div"),b=document.createElement("button");
        b.type="button";b.textContent="第 "+part.page+" 页 · "+part.role+"　"+part.text;
        b.title=b.textContent;
        b.onclick=action(()=>show(part.page,part));
        row.append(b);
        if(i>=0){
          const drop=document.createElement("button");
          drop.type="button";drop.textContent="移除";
          drop.onclick=action(()=>{pending.splice(i,1);renderParts();});
          row.append(drop);
        }
        list.append(row);
      };
      pending.forEach(add);
      controls();
      return add;
    }
    async function show(number,part=null){
      const version=++seq;
      ready=false;controls();
      detach(host);img.hidden=true;field.value="";layer.replaceChildren();
      notify("正在核对原件与文字版本…");
      const data=await request("page",{page:number});
      if(!live()||version!==seq)return;
      binding=data.binding;
      img.src="data:image/png;base64,"+data.image;
      await img.decode();
      if(!live()||version!==seq)return;
      img.hidden=false;current=data;
      host.scrollTop=host.scrollLeft=0;
      img.alt="PDF 第 "+number+" 页原图";
      page.value=number;page.max=data.total;get("count").textContent="/ "+data.total;
      get("printed").value=part?.printed||pending.find(p=>p.page===number)?.printed||"";
      layer.replaceChildren(...data.layers.map(x=>new Option(x.label,x.kind)));
      const key=part?.kind||data.layers.find(x=>hint&&x.text.includes(hint))?.kind||data.layers.find(x=>x.kind==="extra")?.kind;
      if(key)layer.value=key;
      records.replaceChildren(new Option("回看已核引文 · "+data.records.length,""),...data.records.map((x,i)=>
        new Option((i+1)+" · PDF 第 "+x.pages.join("、")+" 页"+(x.stale?"（待复核）":""),x.token)));
      records.value=active;
      ready=true;
      choose(part);
      if(!grid.hidden){
        setBounds();
        notify("点行列定位原图，选格后可复算。请核实原表口径，结果不会写入引文。");
        return;
      }
      if(!part && hint && field.value.includes(hint)){
        const pos=field.value.indexOf(hint);
        field.setSelectionRange(pos,pos+hint.length);
      }
      notify(data.uncertain?"部分识别稿只有页码范围或版本不明，未分配给单页。请对照原图。":
        "选中原文后加入选文。翻页可继续添加，表头、单位和脚注请分别标明。");
    }
    function move(n){
      get("matches").replaceChildren();
      if(!current)return show(initial);
      if(!Number.isInteger(n)||n<1||n>current.total){page.value=current.page;notify("请填写有效的 PDF 页码。");return;}
      target=null;context=null;
      return show(n);
    }
    get("prev").onclick=action(()=>move(current.page-1));
    get("next").onclick=action(()=>move(current.page+1));
    page.onchange=action(()=>move(page.valueAsNumber));
    page.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();page.blur();}};
    layer.onchange=()=>choose();
    get("zoom").onclick=e=>{e.target.textContent=host.classList.toggle("zoom")?"适合窗口":"放大原页";};
    get("query").value=hint.slice(0,500);
    dialog.querySelector("form").onsubmit=event=>{
      event.preventDefault();
      action(async()=>{
        const target=get("matches"),version=seq;
        target.replaceChildren();
        const results=await request("find",{page:current.page,last:Math.min(current.total,current.page+2),query:get("query").value});
        if(!live()||version!==seq)return;
        results.matches.forEach((parts,i)=>{
          const group=document.createElement("div");
          group.textContent="线索 "+(i+1);
          for(const part of parts){
            const b=document.createElement("button");
            b.className="btn btn-xs btn-secondary";b.type="button";
            b.textContent="第 "+part.page+" 页";
            b.onclick=action(()=>show(part.page,part));
            group.append(b);
          }
          target.append(group);
        });
        notify((results.matches.length?(results.more?"已列出前 50 处。":"")+"请点页码逐页核对，文字连续不代表语义相连。":"未找到连续原句，请按页或缩短文字核对。")+
          (results.unread.length?" 第 "+results.unread.join("、")+" 页有未覆盖内容。":""));
      })(event);
    };
    const grid=get("grid"),results=get("cells"),answer=get("answer"),last=get("last");
    const gapButton=get("regions"),gapList=get("gaps");
    let rows=[],picks=[],target=null,scope=null,gapCount=0,gapCursor=null;
    function setBounds(){
      last.min=current.page;
      last.max=Math.min(current.page+7,current.total);
      last.value=Math.max(current.page,Math.min(+last.max,scope?.last||current.page+2));
    }
    let context=null;
    function contextActions(){
      const bar=get("context");
      bar.replaceChildren();
      bar.hidden=true;
      if(!target || grid.hidden)return;
      const owner=target;
      function add(label,page,boxes,tip){
        if(!boxes?.length)return;
        const link=button(label, async()=>{
          if(target!==owner || !ready || grid.hidden)return;
          context=tip?{page,boxes,owner}:null;
          if(current.page!==page)await show(page);
          if(!live()||!ready||target!==owner||grid.hidden||current.page!==page)return;
          markCells();
          host.querySelector(".sp-mark")?.scrollIntoView({block:"nearest"});
          notify(tip||"已返回原位置，选格和引文保持不变。");
        });
        bar.append(link);
        bar.hidden=false;
      }
      if(context?.owner===owner){
        add("返回原位置",owner.page,[owner.box],null);
      }else if(owner.page===current.page){
        add("表题与单位",owner.page,owner.caption_boxes,"已标出能定位的表题、时间或单位，请核对适用范围。");
        add("核对单位",owner.page,(owner.unit_evidence||[]).map(e=>e.box).filter(Boolean),
          owner.warning||"请核对各处单位和分母。");
        add("查看表注",owner.page,owner.note_boxes,"请对照原页，确认注释适用于这一格。");
        const prev=owner.previous_hint;
        if(prev?.box)add("对照前页",prev.page,[prev.box],"这里只是前页线索。续表关系还未确认，请分别核对表头与单位。");
      }
    }
    function markCells(){
      if(context?.owner!==target)context=null;
      contextActions();
      const here=rows.filter(c=>c.page===current.page);
      const boxes=context?.page===current.page?context.boxes:target?.page===current.page?[target.box,target.label_box,...(target.context_boxes||[]),...(target.header_boxes||[])]:[];
      host.classList.toggle("sp-review-region",!!context||!!target?.reason&&target.page===current.page);
      connect(host,img,field,here,field.value,status,{
        marks:boxes.filter(Boolean).map(box=>({box})),
        pick:c=>{
          if(!gapList.hidden)showRegions(false);
          results.querySelector('[data-cell="'+c.id+'"]')?.click();
        }
      });
    }
    function tag(c){
      return "第 "+c.page+" 页 · "+(c.label||"第 "+c.row+" 行")+" · "+(c.header||"第 "+c.col+" 列")+
             "　"+(c.text||"空白")+(c.text&&c.unit&&!c.text.endsWith(c.unit)?" "+c.unit:"");
    }
    function button(text,run){
      const b=document.createElement("button");
      b.type="button"; b.textContent=text;
      b.className="btn btn-xs btn-secondary";b.onclick=action(run);
      return b;
    }
    function refresh(){
      answer.textContent="";
      get("selected").replaceChildren(...picks.map((c,i)=>{
        const b=button((i+1)+" · "+tag(c)+" ×",()=>{picks.splice(i,1);refresh();});
        b.title="移除 "+tag(c);return b;
      }));
      for(const b of results.querySelectorAll("[data-add]")){
        const on=picks.some(c=>c.id===b.dataset.add);
        b.textContent=on?"已选":"选格";b.setAttribute("aria-pressed",String(on));
      }
      const pair=["difference","change"].includes(get("op").value);
      get("direction").hidden=!pair;
      get("calc").disabled=picks.length<2||(pair&&picks.length!==2);
      get("clear").disabled=!picks.length;
    }
    async function focusCell(c){
      context=null;
      target=c;
      if(!ready||current.page!==c.page)await show(c.page);
      if(!ready||target!==c||!live()||grid.hidden)return;
      markCells();
      for(const b of results.querySelectorAll("[data-cell]")){
        b.setAttribute("aria-pressed",String(b.dataset.cell===c.id));
        if(b.dataset.cell===c.id)b.scrollIntoView({block:"nearest"});
      }
      const source={native:"原页",extra:"按页补扫",ocr:"识别稿"};
      notify([c.title||"表名待核",source[c.layer],c.date||"时点待核",c.value_kind==="text"?"文字格，仅供核对":c.unit||"单位待核",
              ...c.notes,c.warning,c.box?"":"仅能定位到页"].filter(Boolean).join(" · "));
    }
    function showRegions(open){
      gapList.hidden=!open;
      results.hidden=open;
      gapButton.setAttribute("aria-expanded",String(open));
      gapButton.textContent=open?"返回格子":"待核 "+gapCount+" 处";
      if(target && (open !== Boolean(target.reason))){target=null;markCells();}
    }
    function gapName(gap){
      const axis=(n,span)=>span>1?n+"–"+(n+span-1):String(n);
      const place=["第 "+gap.page+" 页",gap.title||(gap.table?"表格 "+gap.table:""),
        gap.row?"数据第 "+axis(gap.row,gap.rowspan)+" 行":"",gap.col?"第 "+axis(gap.col,gap.colspan)+" 列":""].filter(Boolean).join(" · ");
      return place+"　"+(gap.observed_text?"原格 "+gap.observed_text+" · ":"")+gap.reason;
    }
    function appendGaps(gaps){
      for(const gap of gaps){
        const link=button(gapName(gap),async()=>{
          context=null;
          target=gap;
          if(!ready||current.page!==gap.page)await show(gap.page);
          if(!live()||!ready||target!==gap||gapList.hidden)return;
          markCells();
          for(const b of gapList.querySelectorAll("[data-region]"))b.setAttribute("aria-pressed",String(b===link));
          for(const b of results.querySelectorAll("[data-cell]"))b.setAttribute("aria-pressed","false");
          const layer={native:"原页",extra:"按页补扫",ocr:"识别稿",oxr:"识别稿"}[gap.layer]||"";
          notify([layer,gap.reason,gap.note,gap.box?"请对照原图虚线区域。":"暂时只能定位到页，请核对本页原表。"].filter(Boolean).join(" · "));
        });
        link.dataset.region="";
        gapList.append(link);
      }
    }
    async function loadRegions(cursor=null){
      if(!ready)return;
      const version=seq;
      busy(true);notify("正在核对表格范围…");
      try{
        const data=await request("tables",{...scope,table_request:{coverage:true},cursor});
        if(!live()||version!==seq||grid.hidden)return;
        if(data.unresolved_count!==gapCount)throw new Error("待核范围已变，请重新查表。");
        if(!cursor)gapList.replaceChildren();
        gapList.querySelector("[data-more]")?.remove();
        appendGaps(data.unresolved_regions);
        gapCursor=data.next_cursor;
        if(gapCursor){
          const more=button("继续列出待核区域",()=>loadRegions(gapCursor));
          more.dataset.more="";gapList.append(more);
        }
        notify("点一处回看原图。没有标记的位置仍需自行确认。");
      }finally{busy(false);}
    }
    gapButton.onclick=action(async()=>{
      if(!gapList.hidden){
        showRegions(false);notify("已返回候选格，原有选格仍保留。");return;
      }
      showRegions(true);
      if(!gapList.childElementCount)await loadRegions();
      else notify("点一处回看原图。没有标记的位置仍需自行确认。");
    });
    async function findTables(cursor=null){
      if(!ready)return;
      if(!cursor){
        scope={page:current.page,last:last.valueAsNumber,table_request:{query:get("terms").value}};
        target=null;rows=[];picks=[];results.replaceChildren();get("range").textContent="";
        gapCount=0;gapCursor=null;gapList.replaceChildren();gapButton.hidden=true;showRegions(false);
        refresh();markCells();
      }
      const version=seq;
      busy(true);
      notify("正在按原页核对表格…");
      try{
        const data=await request("tables",{...scope,cursor});
        if(!live()||version!==seq||grid.hidden)return;
        if(!cursor){
          gapCount=data.unresolved_count??data.unresolved_pages.length;
          gapButton.hidden=!gapCount;
          if(gapCount&&data.unresolved_regions?.length===gapCount)appendGaps(data.unresolved_regions);
          showRegions(false);
        }
        results.querySelector("[data-more]")?.remove();
        rows.push(...data.cells);
        for(const c of data.cells){
          const row=document.createElement("div");row.setAttribute("role","listitem");
          const locate=button(tag(c),()=>focusCell(c));
          locate.dataset.cell=c.id;locate.title=c.title;
          const add=button("选格",async()=>{
            const i=picks.indexOf(c);
            if(i<0&&picks.length>=16){notify("每次最多选择 16 格，请分批核对。");return;}
            if(i<0)picks.push(c);else picks.splice(i,1);
            refresh();await focusCell(c);
          });
          if(c.value_kind==="text"){
            locate.title="文字格可回查原页，不参与复算";
            row.append(locate);
          }else{
            add.dataset.add=c.id;row.append(locate,add);
          }
          results.append(row);
        }
        if(data.next_cursor){
          const more=button("继续列出",()=>findTables(data.next_cursor));
          more.dataset.more="";results.append(more);
        }
        get("range").textContent="第 "+scope.page+"–"+scope.last+" 页 · 已列 "+rows.length+" / "+data.total+" 格"+
          (data.unresolved_pages.length?" · 第 "+data.unresolved_pages.join("、")+" 页仍需看原图":"");
        refresh();markCells();
        notify(!rows.length?"未识别出可靠行列，请回看原图或切回原文。":gapCount?
          "只列出可定位的格子。点「待核」回看问题区域，再核实分项是否齐全。":
          "点行列看原图，按计算顺序选格。仍可能有漏表，请核对原页。");
      }finally{busy(false);}
    }
    get("tables").onclick=action(async()=>{
      const active=grid.hidden;
      grid.hidden=!active;dialog.querySelector(".sp-main section").hidden=active;
      dialog.querySelector("footer").hidden=dialog.querySelector(".sp-toolbar form").hidden=active;
      get("matches").hidden=active;
      get("tables").textContent=active?"回到原文":"查表与复算";
      get("tables").setAttribute("aria-pressed",String(active));
      if(active){setBounds();await findTables();}
      else{context=null;target=null;rows=[];scope=null;host.classList.remove("sp-review-region");choose();notify("已返回原文，复算没有修改选文。");}
    });
    grid.querySelector("form").onsubmit=e=>{e.preventDefault();action(()=>findTables())(e);};
    get("clear").onclick=()=>{picks=[];refresh();};
    get("direction").onchange=get("op").onchange=refresh;
    get("calc").onclick=action(async()=>{
      const version=seq;
      const op=get("op").value,ids=picks.map(c=>c.id),direction=get("direction").hidden?"":get("direction").value;
      answer.textContent="";
      busy(true);
      grid.inert=true;
      try{
        const data=await request("tables",{...scope,table_request:{op,ids,direction}});
        if(!live()||version!==seq||grid.hidden)return;
        const r=data.calculation;
        answer.textContent=[r.formula+" "+r.unit,r.direction,r.direction_matches===false?"与文中方向不符，请复核":"",
          r.possible_rounding?"差额可能来自列示舍入，请对照底表":"",...r.conversion].filter(Boolean).join(" · ");
        answer.scrollIntoView({block:"nearest"});
        notify(gapCount?"所选页段仍有待核区域。计算仅覆盖已选格，请核对分项是否齐全。":
          "按原格列示值复算。请核对口径、分项层级与脚注后再引用。");
      }finally{grid.inert=false;busy(false);}
    });
    get("add").onclick=action(()=>{
      if(pending.length>=16){notify("每条引文最多选择 16 段，请分开保存。");return;}
      const source=selected(),a=cp(field.value,field.selectionStart),b=cp(field.value,field.selectionEnd);
      if(b-a>3000){notify("每段最多 3000 字，请缩短选文。");return;}
      if(!field.value.slice(field.selectionStart,field.selectionEnd).trim()){notify("请先在文字区选中原句，或点图中对应区域。");return;}
      const role=get("role").value;
      if(role==="原文"&&pending.some(p=>p.role==="原文"&&p.page===current.page)){notify("本页已有原文。请先移除再重新选择，或另存一条。");return;}
      active="";records.value="";
      pending.push({page:current.page,kind:source.kind,revision:source.revision,role,start:a,end:b,
        text:field.value.slice(field.selectionStart,field.selectionEnd),printed:get("printed").value.trim()});
      renderParts();notify("已加入选文，尚未保存。请核对页码、单位及上下文。");
    });
    function busy(value){saving=value;controls();}
    get("confirm").onclick=action(async()=>{
      busy(true);
      try{
        const response=await request("confirm",{parts:pending,confirmed:true});
        if(!live())return;
        pending=[];active=response.token;
        const append=renderParts();
        response.parts.forEach(p=>append(p,-1));
        await show(current.page);
        notify("已保存核对过的原文和出处。未对论文论点作出判断。");
      }finally{busy(false);}
    });
    records.onchange=action(async()=>{
      const token=records.value,version=++seq;
      if(!token){active="";renderParts();return;}
      if(pending.length){records.value=active;notify("请先保存或移除当前选文。");return;}
      active=token;renderParts();
      const saved=await request("review",{token});
      if(!live()||version!==seq)return;
      const append=renderParts();
      saved.parts.forEach(p=>append(p,-1));
      await show(saved.parts[0].page,saved.parts[0]);
    });
    get("copy").onclick=action(async()=>{
      const token=active;
      const data=await request("copy",{token});
      if(live()&&active===token)await copyPlainText(data.citation,"已复制原文及出处");
    });
    get("revoke").onclick=action(async()=>{
      const token=active;
      if(!await confirmAction("撤销这条引文的核验？","将移除这条核验记录，原件和其他引文均保留。","撤销核验")||!live()||token!==active)return;
      busy(true);
      try{
        await request("revoke",{token,confirmed:true});
        active=""; renderParts();await show(current.page);
        notify("已撤销这条引文的核验。");
      }finally{busy(false);}
    });
    const quit=action(async()=>{
      if(pending.length&&!await confirmAction("放弃未保存的选文？","已保存的出处不受影响。","放弃选文"))return;
      dialog.close();
    });
    dialog.oncancel=e=>{e.preventDefault();quit();};
    dialog.onkeydown=e=>e.stopPropagation();
    get("close").onclick=quit;
    dialog.onclose=()=>{++seq;detach(host);dialog.remove();launcher?.focus();};
    dialog.showModal();controls();
    action(()=>show(initial))();
  }
  window.ScanProof={open,connect,detach};
})();
