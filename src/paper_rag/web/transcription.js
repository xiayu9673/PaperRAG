/* Separate, explicit voice disclosure. Keep the File only in this browser session. */
(() => {
  "use strict";
  const base="/api/transcription/";
  const post=(action, data)=>api(base+action, {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
  });
  const entry=$("review-transcribe");
  const files=new Map();
  const jobFiles=new Map();
  const engineLabel=engine=>engine==="filetrans" ? "整段转写（Filetrans）" : engine==="qwen4" ? "分片转写（千问 4 ASR）" : "分片转写（Flash）";
  const modeLabel=mode=>mode==="both" ? "保留方言并区分说话人" : mode==="dialect" ? "保留方言原话" : "区分说话人";
  const estimateText=est=>{
    if(!est || !est.length)return "¥0.00000";
    const [lo,hi]=est;
    return Number(lo)===Number(hi) ? "约 ¥"+cny(lo) : "约 ¥"+est.map(cny).join(" – ¥");
  };
  const scenePicker=(options={},locked=false)=>`<label>录音场景
    <select name="acoustic_scene" ${locked?"disabled":""}>
      <option value="far_field">远场 · 桌面或会议录音</option>
      <option value="near_field" ${options.acoustic_scene==="near_field"?"selected":""}>近场 · 贴近麦克风</option>
    </select></label>`;
  const contextNotice=p=>p.engine==="qwen4"
    ? (p.acoustic_scene==="near_field"?"按近场录音处理。":"按远场录音处理。")+
      (p.carry_context?"从第二片起，另附同一录音上一片转写末尾最多 320 字，续转时也会附带。":"不附上一片文字。")
    : "";
  const estimateBasis=engine=>engine==="qwen4"
    ? "按完整音频时长（含静音）计费，北京地域参考单价 ¥0.0002/秒（约 ¥0.72/小时）。热词与上下文增强不计费，未扣除免费额度，最终以千问账单为准。"
    : "每百万输入、输出 Token 分别按 ¥0.8、¥2.7 估算，每秒假设输入 12–20、输出 2–10 Token。未扣除免费额度，实际费用可能超出估算范围，以服务账单为准。";
  const HY_ENGINES=[
    {value:"16k_zh_large", note:"大模型版 · 推荐"},
    {value:"16k_zh_en_2.0", note:"中英与多方言大模型"},
    {value:"16k_zh", note:"通用中文 · 免费包可用"},
  ];
  function hyEngineFull(value, note){
    return note ? `${value}（${note}）` : value;
  }
  function renderHyEngineSelect(name, current){
    const cur=String(current || "16k_zh_large").trim() || "16k_zh_large";
    const list=HY_ENGINES.some(e=>e.value===cur) ? HY_ENGINES : [...HY_ENGINES, {value:cur, note:"当前配置"}];
    const active=list.find(e=>e.value===cur) || list[0];
    return `<select name="${name}" data-hy-engine-select title="${esc(hyEngineFull(active.value, active.note))}">${list.map(e=>`<option value="${esc(e.value)}" data-short="${esc(e.value)}" data-full="${esc(hyEngineFull(e.value, e.note))}"${e.value===cur?" selected":""}>${esc(e.value)}</option>`).join("")}</select>`;
  }
  function wireHyEngineSelect(root){
    root.querySelectorAll("select[data-hy-engine-select]").forEach(sel=>{
      if(sel.dataset.hyWired)return;
      sel.dataset.hyWired="1";
      const expand=()=>{for(const o of sel.options)o.textContent=o.dataset.full || o.value;};
      const collapse=()=>{
        for(const o of sel.options)o.textContent=o.dataset.short || o.value;
        const cur=sel.selectedOptions?.[0];
        sel.title=cur?.dataset?.full || sel.value;
      };
      sel.addEventListener("pointerdown", expand);
      sel.addEventListener("keydown", e=>{
        if(e.key===" " || e.key==="ArrowDown" || e.key==="ArrowUp" || e.key==="Enter")expand();
        else if(e.key==="Escape")collapse();
      });
      sel.addEventListener("keyup", e=>{if(e.key==="Escape")collapse();});
      sel.addEventListener("change", collapse);
      sel.addEventListener("blur", collapse);
      collapse();
    });
  }
  const cny=n=>n===0 ? "<0.00001" : Number(n).toFixed(5);
  const clock=ms=>{
    const sec=Math.floor(ms/1000);
    return [Math.floor(sec/3600),Math.floor(sec/60)%60,sec%60].map(n=>String(n).padStart(2,"0")).join(":")
      + (ms%1000 ? "."+String(ms%1000).padStart(3,"0") : "");
  };
  const parseClockMs=raw=>{
    const text=String(raw || "").trim().replace(/：/g,":").replace(/,/g,".");
    if(!text)return null;
    if(/^\d+(?:\.\d+)?$/.test(text))return Math.round(Number(text)*1000);
    const parts=text.split(":");
    if(parts.length<2 || parts.length>3)return null;
    const nums=parts.map(Number);
    if(nums.some(n=>!Number.isFinite(n) || n<0))return null;
    const [h,m,s]=parts.length===3 ? nums : [0,nums[0],nums[1]];
    if(m>=60 || s>=60)return null;
    return Math.round((h*3600+m*60+s)*1000);
  };
  const pendingStatus=p=>{
    if(p.engine==="filetrans"){
      if(p.done>0)return "整段 · 已取回文字待保存";
      if(p.remote_phase==="submitted")return "整段 · 云端已受理，待查询结果";
      if(p.remote_phase==="uncertain")return "整段 · 提交结果不明（已暂停重发）";
      if(p.remote_phase==="failed")return "整段 · 云端未完成或已过期";
      return "整段 · 尚未提交";
    }
    return `分片 · 已保存 ${p.done}/${p.total} 片`;
  };
  const pendingActionLabel=p=>{
    if(p.engine==="filetrans"){
      if(p.done>0)return "保存访谈稿";
      if(p.remote_phase==="submitted")return "继续查询结果";
      if(p.remote_phase==="uncertain")return "核查状态";
      if(p.remote_phase==="failed")return "查看说明";
    }
    return "继续转写";
  };

  function renderHotwordPicker(glossary, selected=[]){
    if(!glossary || !glossary.length)return "";
    const chosen=new Set(selected);
    return `<details class="asr-hotwords" data-hotwords>
      <summary data-hw-summary>附带本项目热词（已选 ${chosen.size} / ${glossary.length} 个）</summary>
      <div class="asr-hotwords-box">
        <div class="asr-hotwords-bar">
          <button type="button" class="btn btn-xs btn-secondary" data-hw-all>全选本项目专名</button>
          <button type="button" class="btn btn-xs btn-ghost" data-hw-clear>清空</button>
          <small>仅发送本次勾选词条，不发送未勾选词表或全局词表。</small>
        </div>
        <div class="asr-hotwords-list">
          ${glossary.map(g=>`<label class="asr-hotword-item"><input type="checkbox" name="hotword" value="${esc(g.term)}" ${chosen.has(g.term)?"checked":""} />${esc(g.term)}</label>`).join("")}
        </div>
      </div>
    </details>`;
  }

  function wireHotwordPicker(container, total){
    const box=container.querySelector("[data-hotwords]");
    if(!box)return ()=>[];
    const summary=box.querySelector("[data-hw-summary]");
    const boxes=()=>[...box.querySelectorAll('input[name="hotword"]')];
    const read=()=>boxes().filter(b=>b.checked).map(b=>b.value);
    const update=()=>{summary.textContent=`附带本项目热词（已选 ${read().length} / ${total} 个）`;};
    box.addEventListener("change", update);
    box.querySelector("[data-hw-all]").onclick=()=>{boxes().forEach(b=>b.checked=true);update();};
    box.querySelector("[data-hw-clear]").onclick=()=>{boxes().forEach(b=>b.checked=false);update();};
    update();
    return read;
  }

  function renderUsageSummary(data){
    if(!data || (!data.total_runs && !(data.active_risks||[]).length)){
      return "<small>当前项目尚无语音转写用量记录。</small>";
    }
    const risks=(data.active_risks||[]).map(r=>`<div class="rv-callout"><strong>重复计费提醒</strong>：${esc(r.name)} · ${esc(r.reason)}</div>`).join("");
    const models=(data.by_model||[]).map(m=>`<div class="asr-usage-row">
      <span><strong>${esc(m.model)}</strong> · ${m.runs} 次 · ${m.requests_sent} 请求</span>
      <span>预计 ${m.estimate_low===m.estimate_high ? `¥${cny(m.estimate_low)}` : `¥${cny(m.estimate_low)}–¥${cny(m.estimate_high)}`}${m.has_reported ? (m.model==="qwen-audio-4-asr" ? ` · 回报 ${m.duration || 0} 秒（约 ¥${cny(m.reported_cny)}）` : ` · 回报 ${m.total_tokens} Token（约 ¥${cny(m.reported_cny)}）`) : ""}</span>
    </div>`).join("");
    const recs=(data.by_recording||[]).slice(0,12).map(r=>`<div class="asr-usage-row">
      <span>${esc(r.name)} · ${r.runs} 次整稿${r.segment_runs ? ` / ${r.segment_runs} 次局部` : ""}${r.risks.length ? " · 有风险" : ""}</span>
      <span>预计 ${r.estimate_low===r.estimate_high ? `¥${cny(r.estimate_low)}` : `¥${cny(r.estimate_low)}–¥${cny(r.estimate_high)}`}${r.has_reported ? ` · 约 ¥${cny(r.reported_cny)}` : ""}</span>
      ${r.risks.length ? `<small>${esc(r.risks.join(" "))}</small>` : ""}
    </div>`).join("");
    return `<div class="asr-usage-box">
      ${risks}
      ${models ? `<strong>按模型汇总</strong>${models}` : ""}
      ${recs ? `<strong>按录音核对</strong>${recs}` : ""}
      <small>千问 3.1 按北京地域每百万输入 ¥0.8 / 输出 ¥2.7 换算，千问 4 ASR 按 ¥0.0002/秒换算。未扣除免费额度或折扣，最终以千问账单为准。</small>
    </div>`;
  }

  function hotwordsDisclosure(words){
    if(!words || !words.length)return "不发送项目词表。";
    const head=words.slice(0,8).join("、") + (words.length>8 ? ` 等 ${words.length} 个` : "");
    return `附带获准发送的 ${words.length} 个项目热词（${head}）。`;
  }

  function open(project, resume="", resumeBatch=""){
    const info=state.overview?.primary?.projects?.find(p=>p.project===project);
    if(!info || info.read_only)return toast("请先选择可写的一手资料项目。","error");
    const paths=info.sub_kbs.map(s=>s.sub_kb).filter(p=>p && !policyFolder(p));
    const preferred=recommendedFolder("interview",paths);
    const folders=[...new Set([preferred,...paths])];
    let draft=null, chosen=[], chosenDir="", plan=null, batchPlan=null, workspace="", sending=false;
    const back=document.activeElement;
    const release=()=>{
      const token=plan?.token || batchPlan?.token;
      plan=null;batchPlan=null;
      if(token && !sending)post("cancel-preview",{token}).catch(()=>{});
    };
    openModal("录音转写 · "+formatProjectName(project),
      '<form id="recording-form" class="modal-form rv-form" autocomplete="off"><div role="status">正在读取本机转写进度…</div></form>',
      root=>{
        const form=root.querySelector("form");
        const find=selector=>form.querySelector(selector);
        const close='<button type="button" class="btn btn-ghost" data-close>关闭</button>';
        const start=title=>`<button type="submit" class="btn btn-primary">${title}</button>`;
        function frame(html){
          form.innerHTML=html;
          root.scrollTop=0;
          find("[data-close]").onclick=closeModal;
        }
        async function openDirectResume(p){
          frame('<div role="status">正在核对已保存的整段进度…</div><div class="modal-footer">'+close+'</div>');
          try{
            plan=await post("resume-preview",{project,job:p.job});
            if(!form.isConnected)return release();
            const kept=jobFiles.get(p.job)?.project===project ? jobFiles.get(p.job).file : null;
            chosen=kept ? [kept] : [];
            confirmPlan(plan.key_configured, p);
          }catch(err){
            if(!form.isConnected)return;
            frame(`<div class="modal-footer">${close}<button type="button" data-back class="btn btn-secondary">返回</button></div>`);
            fieldIssue(form,err);
            find("[data-back]").onclick=()=>{resume="";load();};
          }
        }
        async function openBatchResume(bid){
          frame('<div role="status">正在核对批量任务剩余项…</div><div class="modal-footer">'+close+'</div>');
          try{
            batchPlan=await post("batch-resume-preview",{project,batch_id:bid});
            if(!form.isConnected)return release();
            confirmBatchPlan(batchPlan.key_configured);
          }catch(err){
            if(!form.isConnected)return;
            frame(`<div class="modal-footer">${close}<button type="button" data-back class="btn btn-secondary">返回</button></div>`);
            fieldIssue(form,err);
            find("[data-back]").onclick=()=>{resumeBatch="";load();};
          }
        }
        async function load(){
          try {
            const data=await post("list",{project});
            if(!form.isConnected)return;
            workspace=workspace || data.workspace;
            const activeJobs=new Set((data.active||[]).map(a=>a.job).filter(Boolean));
            const activeBatches=new Set((data.active||[]).map(a=>a.batch_id).filter(Boolean));
            if(resumeBatch && !activeBatches.has(resumeBatch)){
              const bid=resumeBatch;resumeBatch="";
              if((data.batches||[]).some(b=>b.batch_id===bid))return openBatchResume(bid);
            }
            const prior=data.pending.find(p=>p.job===resume && !activeJobs.has(p.job));
            if(resume && !prior){
              resume="";
              chosen=[];
            }
            if(prior?.direct_resume && !activeJobs.has(prior.job)){
              return openDirectResume(prior);
            }
            display(data,prior);
          } catch(error) {
            if(!form.isConnected)return;
            frame(`<div class="modal-footer">${close}<button type="button" data-again class="btn btn-secondary">重试</button></div>`);
            fieldIssue(form,error);
            find("[data-again]").onclick=load;
          }
        }
        async function discardPending(p){
          const extra=p.engine==="filetrans"
            ? (p.remote_phase==="submitted" || p.remote_phase==="uncertain"
              ? "将移除本机保存的云端任务记录。本机不会取消云端任务或免单，请确认已在千问平台核实后再放弃。"
              : "将移除本机保存的整段进度，原录音和已保存访谈稿不变。")
            : `将移除「${p.name}」已返回的 ${p.done} 片转写结果。录音和已保存的访谈稿不变，重新发送可能计费。`;
          if(!await confirmAction("放弃这份转写进度",extra,"放弃进度"))return false;
          await post("discard",{project,job:p.job,confirmed:true});
          dismiss(project,p.job);
          jobFiles.delete(p.job);
          return true;
        }
        function display(data,prior){
          const activeJobs=new Set((data.active||[]).map(a=>a.job).filter(Boolean));
          const activeBatches=new Set((data.active||[]).map(a=>a.batch_id).filter(Boolean));
          const pending=data.pending.filter(p=>!activeJobs.has(p.job));
          const batches=(data.batches || []).filter(b=>!activeBatches.has(b.batch_id));
          const busyCount=Number(data.queue_busy_count ?? data.active.length ?? 0);
          const queueBanner=busyCount>0
            ? `<div class="rv-callout">当前有 ${busyCount} 项转写正在进行或排队中。现在提交的新录音将自动排入通知中心按顺序执行。</div>`
            : "";
          if(prior && !folders.includes(prior.folder))folders.push(prior.folder);
          const engine=prior?.engine || draft?.engine || "filetrans";
          const folder=prior?.folder || draft?.folder || preferred;
          const mode=prior?.mode || draft?.mode || "speakers";
          const speakerCount=prior?.speaker_count ?? draft?.speaker_count ?? "";
          const clipOptions=prior || draft || {};
          const allHotwords=(data.glossary || []).map(g=>g.term);
          const selectedHotwords=prior ? (prior.hotwords || []) : (draft?.hotwords ?? allHotwords);
          if(prior?.workspace)workspace=prior.workspace;
          const showUsage=(data.usage_runs || 0)>0 || (data.usage_risks || 0)>0;
          frame(`
            ${queueBanner}
            ${prior?`<div class="rv-callout">${esc(prior.name)} · ${esc(pendingStatus(prior))}。请重新选择同一份录音，本机会核对文件内容。</div>`:
            [
              ...batches.map((b,i)=>`<div class="asr-resume">
                <span>批量任务 · 已完成 ${b.done}/${b.total} 份（剩余 ${b.remaining} 份${b.failed?` · 失败 ${b.failed} 份`:""}）</span>
                <button type="button" class="btn btn-xs btn-secondary" data-batch-resume="${i}">继续未完成项</button>
                <button type="button" class="btn btn-xs btn-ghost" data-batch-drop="${i}">放弃任务</button></div>`),
              ...pending.map((p,i)=>`<div class="asr-resume">
                <span>${esc(p.name)} · ${esc(pendingStatus(p))}</span>
                <button type="button" class="btn btn-xs btn-secondary" data-resume="${i}">${pendingActionLabel(p)}</button>
                <button type="button" class="btn btn-xs btn-ghost" data-drop="${i}">放弃进度</button></div>`),
            ].join("")}
            <div class="asr-source">
              <label for="asr-recording">本机录音${prior ? "" : "（可多选或整夹导入）"}</label>
              <div class="asr-pick-row">
                <input id="asr-recording" name="recording" type="file" ${prior?"":"multiple"} accept=".wav,.mp3,.m4a,audio/wav,audio/mpeg,audio/mp4" />
                <button type="button" class="btn btn-xs btn-secondary" data-pick-files hidden>改选录音文件…</button>
                ${prior ? "" : '<button type="button" class="btn btn-xs btn-secondary" data-pick-folder>选择文件夹…</button>'}
              </div>
              <small data-file-name role="status"></small>
            </div>
            <div class="asr-grid">
              <label>转写模式<select name="engine" ${prior?"disabled":""}>
                <option value="filetrans">整段转写（Filetrans）</option>
                <option value="qwen4">分片转写（千问 4 ASR）</option>
                <option value="flash">分片转写（Flash）</option>
              </select></label>
              <label>转写方式<select name="mode" ${prior?"disabled":""}></select></label>
            </div>
            <div class="asr-grid">
              <label>访谈稿保存到<select name="folder" ${prior?"disabled":""}>
                ${folders.map(p=>`<option value="${esc(p)}">${esc(formatSubKbName(p))}${paths.includes(p)?"":"（新建）"}</option>`).join("")}
              </select></label>
              <label data-speaker-wrap hidden>预计说话人数（选填）
                <input name="speaker_count" type="number" min="2" max="100" step="1" inputmode="numeric"
                  placeholder="留空自动识别（2–100）" value="${esc(String(speakerCount))}" ${prior?"disabled":""} />
              </label>
            </div>
            <div data-qwen4 hidden>
              ${scenePicker(clipOptions,!!prior)}
              <label class="asr-hotword-item"><input type="checkbox" name="carry_context" ${clipOptions.carry_context===false?"":"checked"} ${prior?"disabled":""}/>
                附带同一录音上一片的末尾文字，最多 320 字</label>
            </div>
            <small data-mode></small>
            ${prior ? (selectedHotwords.length ? `<small>本次续转沿用原任务热词：${esc(selectedHotwords.join("、"))}</small>` : "") : renderHotwordPicker(data.glossary, selectedHotwords)}
            <label>千问业务空间 ID / 北京接入地址（选填）
              <input name="workspace" maxlength="128" autocomplete="off" spellcheck="false"
                placeholder="留空直连北京域名，或填空间 ID" title="留空直连北京标准域名；也可填 llm-/ws- 空间 ID 或官方地址" value="${esc(workspace)}" />
            </label>
            <small data-prep-note></small>
            ${showUsage ? `<details data-usage><summary>费用与用量核对（${data.usage_runs} 次记录${data.usage_risks?` · ${data.usage_risks} 项风险`:""}）</summary><div data-usage-body><small>正在读取本机用量记录…</small></div></details>` : ""}
            <div class="modal-footer">${close}${prior?'<button type="button" class="btn btn-secondary" data-other>另选录音</button>':""}${start("核对范围与费用")}</div>`);

          const engEl=form.elements.engine;
          const modeEl=form.elements.mode;
          const folderEl=form.elements.folder;
          const spWrap=find("[data-speaker-wrap]");
          const spInput=form.elements.speaker_count;
          engEl.value=engine;
          folderEl.value=folder;
          const getHotwords=prior ? ()=>selectedHotwords : wireHotwordPicker(form, (data.glossary||[]).length);

          const usageDetails=find("[data-usage]");
          if(usageDetails){
            let loadedUsage=false;
            usageDetails.ontoggle=async()=>{
              if(!usageDetails.open || loadedUsage)return;
              loadedUsage=true;
              try{
                const summary=await post("usage",{project});
                if(form.isConnected)find("[data-usage-body]").innerHTML=renderUsageSummary(summary);
              }catch(err){
                loadedUsage=false;
                if(form.isConnected)find("[data-usage-body]").innerHTML=`<small>${esc(issueMessage(err))}</small>`;
              }
            };
          }

          const pick=form.elements.recording;
          const pickFiles=find("[data-pick-files]");
          const folderBtn=find("[data-pick-folder]");
          function syncFileHint(){
            const isLong=engEl.value==="filetrans";
            // The system file input cannot show a folder or a selection retained after Back.
            pick.hidden=!!chosenDir || (chosen.length>0 && !pick.files.length);
            pickFiles.hidden=!pick.hidden;
            if(chosenDir){
              find("[data-file-name]").textContent="已选文件夹 · "+chosenDir;
            } else if(chosen.length===1){
              find("[data-file-name]").textContent=`${chosen[0].name} · ${formatBytes(chosen[0].size)}`;
            } else if(chosen.length>1){
              const totalSize=chosen.reduce((s,f)=>s+f.size,0);
              find("[data-file-name]").textContent=`已选 ${chosen.length} 份录音 · 共 ${formatBytes(totalSize)}`;
            } else {
              find("[data-file-name]").textContent=isLong
                ? "MP3、M4A 或 WAV，最多 12 小时和 2 GB（超 1 GB 自动转 AAC 临时上传）"
                : "MP3、M4A 或 WAV，最多 4 小时和 512 MB";
            }
          }
          function syncModeOptions(preferredMode){
            const isLong=engEl.value==="filetrans";
            const isV4=engEl.value==="qwen4";
            const options=(isLong || isV4)
              ? [["speakers","区分说话人"],["both","保留方言并区分说话人"],["dialect","保留方言原话"]]
              : [["speakers","区分说话人"],["dialect","保留方言原话"]];
            modeEl.innerHTML=options.map(([v,t])=>`<option value="${v}">${t}</option>`).join("");
            modeEl.value=options.some(([v])=>v===preferredMode) ? preferredMode : "speakers";
            syncHints();
          }
          function syncHints(){
            const isLong=engEl.value==="filetrans";
            const isV4=engEl.value==="qwen4";
            const m=modeEl.value;
            find("[data-qwen4]").hidden=!isV4;
            const showCount=isLong && (m==="speakers" || m==="both");
            spWrap.hidden=!showCount;
            if(!showCount)spInput.value="";
            syncFileHint();
            find("[data-mode]").textContent=isLong
              ? (m==="dialect"
                ? "整段转写并保留方言表达，不标注说话人。"
                : m==="speakers"
                  ? "整段单声道区分说话人（编号整段一致）；超过 2 小时存在失败风险。"
                  : "同时发送保留方言与整段说话人分离参数；超过 2 小时存在失败风险，真实方言表现需回听核实。")
              : isV4
                ? (m==="dialect"
                  ? "千问 4 ASR 尽量保留方言原话，不标注说话人。"
                  : m==="speakers"
                    ? "千问 4 ASR 区分说话人。编号只在各片段内有效，请回听核实。"
                    : "千问 4 ASR 同时保留方言与区分说话人。编号只在各片段内有效，请回听核实。")
                : (m==="dialect"
                  ? "优先保留方言表达，不自动标注说话人。"
                  : "选择此项时无法同时保留方言设置。说话人编号只在各片段内有效，请回听核实。");
            find("[data-prep-note]").textContent=isLong
              ? "先在本机转成单声道并估算费用。下一步确认后才会临时上传副本并交千问异步转写。仅需本机回听请直接使用「关联录音」。"
              : isV4
                ? "先在本机切片（每片 ≤ 220 秒）并按时长估算费用。下一步确认后才会把录音和所选内容发送给千问 4 ASR。"
                : "先在本机切片、估算费用。下一步确认后才会把录音发给千问。仅需本机回听可直接使用「关联录音」。";
          }
          syncModeOptions(mode);
          engEl.onchange=()=>syncModeOptions(modeEl.value);
          modeEl.onchange=syncHints;

          form.querySelectorAll("[data-batch-resume]").forEach(btn=>btn.onclick=()=>{
            openBatchResume(batches[btn.dataset.batchResume].batch_id);
          });
          form.querySelectorAll("[data-batch-drop]").forEach(btn=>btn.onclick=async()=>{
            const b=batches[btn.dataset.batchDrop];
            if(!await confirmAction("放弃批量转写任务",`将移除本机保存的批量任务清单（已完成 ${b.done}/${b.total} 份，已成稿的访谈和单份云端记录不变）。`,"放弃任务"))return;
            try{
              await post("batch-discard",{project,batch_id:b.batch_id,confirmed:true});
              if(form.isConnected)load();
            }catch(e){fieldIssue(form,e);}
          });
          form.querySelectorAll("[data-resume]").forEach(btn=>btn.onclick=()=>{
            const p=pending[btn.dataset.resume];
            resume=p.job;chosen=[];chosenDir="";
            if(p.direct_resume)openDirectResume(p);
            else load();
          });
          form.querySelectorAll("[data-drop]").forEach(btn=>btn.onclick=async()=>{
            const p=pending[btn.dataset.drop];
            try{
              if(await discardPending(p) && form.isConnected)load();
            }catch(e){fieldIssue(form,e);}
          });
          if(prior)find("[data-other]").onclick=()=>{resume="";chosen=[];chosenDir="";draft=null;load();};

          pickFiles.onclick=()=>pick.click();
          if(folderBtn){
            folderBtn.onclick=async()=>{
              const submit=find('[type="submit"]');
              folderBtn.disabled=pick.disabled=pickFiles.disabled=submit.disabled=true;
              folderBtn.textContent="正在选择…";
              try{
                // Use the shared native chooser, including on a backend still busy indexing.
                const res=await api("/api/system/pick-directory",{
                  method:"POST",headers:{"Content-Type":"application/json"},
                  body:JSON.stringify({prompt:"选择包含访谈录音的文件夹",initial_dir:chosenDir})
                });
                if(folderBtn.isConnected && !res.cancelled && res.directory){
                  chosenDir=res.directory;chosen=[];pick.value="";
                  find(".field-issue")?.remove();
                  syncFileHint();
                }
              }catch(err){
                if(folderBtn.isConnected)fieldIssue(form,
                  err.message===uncertainMessage ? err :
                    new StudioProblem("未能打开录音文件夹。请重试「选择文件夹」，也可以直接多选录音文件。"));
              }
              finally{
                folderBtn.disabled=pick.disabled=pickFiles.disabled=submit.disabled=false;
                folderBtn.textContent="选择文件夹…";
                if(folderBtn.isConnected)folderBtn.focus();
              }
            };
          }
          pick.onchange=()=>{
            if(!pick.files.length && chosenDir)return;
            chosen=[...pick.files];
            chosenDir="";
            find(".field-issue")?.remove();
            syncFileHint();
          };
          (pick.hidden ? pickFiles : pick).focus();
          form.onsubmit=async e=>{
            e.preventDefault();
            const submit=find('[type="submit"]');
            if(submit.disabled)return;
            if(!chosenDir && !chosen.length)return fieldIssue(form,new StudioProblem("请先选择录音文件或录音文件夹。"));
            workspace=form.elements.workspace.value.trim();
            const chosenEngine=engEl.value;
            const hotwords=getHotwords();
            const clipFields=chosenEngine==="qwen4" ? {acoustic_scene:form.elements.acoustic_scene.value,
              carry_context:form.elements.carry_context.checked} : {};
            draft={
              ...clipFields,
              engine:chosenEngine,
              mode:modeEl.value,
              folder:folderEl.value,
              speaker_count:spWrap.hidden ? "" : spInput.value.trim(),
              hotwords,
            };
            const disabled=[...form.querySelectorAll("input:not(:disabled), select:not(:disabled), button:not([data-close])")];
            disabled.forEach(el=>el.disabled=true);
            const isBatch=!!chosenDir || chosen.length>1;
            submit.textContent=isBatch ? "本机正在扫描并估算批量录音…" : (chosenEngine==="filetrans" ? "本机正在转为单声道并核对…" : "本机正在读取并切片…");
            try{
              if(chosenDir){
                batchPlan=await post("folder-preview",{project,source_dir:chosenDir,workspace,...draft});
                if(!form.isConnected)return release();
                confirmBatchPlan(batchPlan.key_configured);
              } else if(chosen.length>1){
                const body=new FormData();
                for(const [k,v] of Object.entries({project,workspace,...draft,hotwords:JSON.stringify(hotwords)}))body.append(k,v);
                for(const f of chosen)body.append("recording",f);
                batchPlan=await api(`${base}batch-preview?engine=${encodeURIComponent(chosenEngine)}`,{method:"POST",body});
                if(!form.isConnected)return release();
                confirmBatchPlan(batchPlan.key_configured);
              } else {
                const body=new FormData();
                for(const [k,v] of Object.entries({project,workspace,resume,...draft,hotwords:JSON.stringify(hotwords),recording:chosen[0]}))body.append(k,v);
                plan=await api(`${base}preview?engine=${encodeURIComponent(chosenEngine)}`,{method:"POST",body});
                if(!form.isConnected)return release();
                confirmPlan(plan.key_configured, prior);
              }
            }catch(err){
              disabled.forEach(el=>el.disabled=false);
              submit.textContent="核对范围与费用";
              fieldIssue(form,err);
            }
          };
        }
        function confirmBatchPlan(configured){
          const b=batchPlan;
          const modeSummary=modeLabel(b.mode) + (b.speaker_count ? `（预计 ${b.speaker_count} 人）` : "");
          const localOnly=b.recovery_count>0 && b.recovery_count===b.runnable_count;
          const rows=b.items.map(it=>{
            const tag=it.status==="done" ? "已完成" : it.status==="recover" ? "已保存，仅补同步" :
              it.status==="duplicate" ? it.error : it.status==="skipped" ? `跳过：${it.error}` : it.status==="uncertain" ? "待核实（已锁定）" : `${clock(it.duration_ms)}${it.existing_count ? " · 已有同音稿" : ""}`;
            return `<div class="asr-batch-row"><span>${esc(it.name)}</span><small>${esc(tag)}</small></div>`;
          }).join("");
          frame(`<strong>批量转写 · ${b.total_files} 份录音${b.source_dir?"（文件夹）":""}</strong>
            <div class="asr-summary">
              <span>保存至</span><b>${esc(formatProjectName(project))} / ${esc(formatSubKbName(b.folder))}</b>
              <span>转写模式</span><b>${esc(engineLabel(b.engine))} · ${esc(modeSummary)}</b>
              <span>本次执行</span><b>${b.runnable_count} 份${b.done_count?` · 已完成 ${b.done_count} 份`:""}${b.skipped_count?` · 跳过 ${b.skipped_count} 份`:""}</b>
              ${b.runnable_count>1&&!localOnly&&b.can_start?`<span>同时转写</span>
                <select class="select-sm" name="parallelism" aria-label="同时转写上限">
                  <option value="1">逐份处理（默认）</option>
                  <option value="2">最多 2 份</option>${b.runnable_count>=3?'<option value="3">最多 3 份</option>':""}
                </select>`:""}
              ${b.runnable_count ? `<span>合计范围</span><b>${clock(b.total_duration_ms)} · ${b.total_requests} 次请求</b>
              <span>预估费用</span><b>${b.total_requests ? estimateText(b.estimate) : "无新增转写费用"}</b>` : ""}
            </div>
            <div class="asr-batch-list">${rows}</div>
            ${b.batch_duplicate_count ? `<div class="rv-callout">本批已跳过 ${b.batch_duplicate_count} 份内容相同的录音。若需另存版本，请单独选择。</div>` : ""}
            ${b.recovery_count ? `<div class="rv-callout">${b.recovery_count} 份已有成稿，仅在本机核对并同步，不重复发送。</div>` : ""}
            ${b.duplicate_count ? `<div class="rv-callout">其中 ${b.duplicate_count} 份录音在项目内已有转录稿。继续转写将另存新稿不覆盖旧稿，对比后请勿重复计入研究资料。</div>` : ""}
            ${b.will_queue ? `<div class="rv-callout">当前有转写任务正在进行，确认后本批录音将排入通知中心按顺序执行，等待期间可随时取消排队。</div>` : ""}
            ${b.total_requests ? `<div class="rv-callout">待转写录音将发送至千问（北京）· ${esc(b.model)}。${contextNotice(b)}${esc(hotwordsDisclosure(b.hotwords))}不发送文件名和无关资料。每份录音按序处理，繁忙时放慢。可在通知中心暂停，已发请求可能计费。</div>` : ""}
            ${b.needs_key ? `<label>千问 API Key
              <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                placeholder="${configured?"留空使用后台已配置的密钥":"仅本次批量任务使用，不写入资料库"}" />
            </label>` : ""}
            <details><summary>服务地址与估算依据</summary>
              <small>${esc(b.endpoint)}<br/>${esc(estimateBasis(b.engine))}</small>
            </details>
            <div class="modal-footer">${close}<button type="button" class="btn btn-secondary" data-back>返回</button>
              ${b.can_start ? start(localOnly ? "确认补同步" : b.will_queue ? `确认并加入队列（${b.runnable_count} 份）` : `确认批量转写（${b.runnable_count} 份）`) : ""}</div>`);
          find("[data-back]").onclick=()=>{release();load();};
          (form.elements.key || find("[data-back]")).focus();
          form.onsubmit=async e=>{
            e.preventDefault();
            if(sending || !batchPlan || !b.can_start)return;
            sending=true;
            const btn=find('[type="submit"]'),orig=btn.textContent;
            btn.disabled=find("[data-back]").disabled=true;
            btn.textContent="正在启动批量任务…";
            try{
              const width=Number(form.elements.parallelism?.value||1);
              await post("batch-start",{token:b.token,project,key:form.elements.key?.value || "",confirmed:true,
                ...(width>1?{parallelism:width}:{})});
              batchPlan=null;
              if(form.isConnected){closeModal();showNotificationCenter(true);}
              await refreshTasksOnce();
            }catch(err){
              if(form.isConnected){
                btn.textContent=orig;
                btn.disabled=find("[data-back]").disabled=false;
                fieldIssue(form,err);
              }
            }finally{sending=false;}
          };
        }
        function confirmPlan(configured, priorItem){
          const p=plan;
          const isLong=p.engine==="filetrans";
          const count=p.total-p.done;
          const span=clock(p.start_ms)+" – "+clock(p.duration_ms);
          const displayName=chosen[0]?.name || p.name;
          const phase=p.remote_phase || "";
          const blocked=isLong && !p.can_start;
          const pollingOnly=isLong && p.done===0 && phase==="submitted";
          const uploadNeeded=isLong && p.done===0 && phase==="ready";
          const existingHtml=(p.existing && p.existing.length)
            ? `<div class="rv-callout"><strong>本项目已有同一录音的转录稿</strong>：${p.existing.map(x=>`${esc(x.name)}（${esc(engineLabel(x.engine))} · ${esc(modeLabel(x.mode))}）`).join("、")}。继续转写会另存一份新稿，不会覆盖原稿；对比完成后请留意不要将两份稿件重复计入研究资料。</div>`
            : (p.repeated && !pollingOnly && !blocked
              ? "<strong>最近已转写过同一份录音。再次发送会另存新稿，可能重复计费。</strong>" : "");
          const modeSummary=modeLabel(p.mode) + (p.speaker_count ? `（预计 ${p.speaker_count} 人）` : "");
          const hwNote=hotwordsDisclosure(p.hotwords);
          let actionBlock="";
          let submitLabel="";
          if(blocked){
            actionBlock=phase==="uncertain"
              ? `<div class="rv-callout">未能确认云端是否已受理本次整段转写。为避免重复计费，本机已暂停重发。请先到千问平台核实任务与账单；确认无误后，再点「放弃进度」重新提交。</div>`
              : `<div class="rv-callout">云端整段转写失败或结果已过期。请先到千问平台核对任务状态与账单，确认后再点「放弃进度」重新发送。</div>`;
          } else if(p.done>=p.total){
            actionBlock="<p>全部转写文字已取回本机。这次只在本机保存访谈稿并同步，无需再次联网。</p>";
            submitLabel="保存访谈稿";
          } else if(pollingOnly){
            actionBlock=`<div class="rv-callout">将只查询已提交的原云端任务（北京 · ${esc(p.model)}），<strong>不重新上传录音，不新增提交费用</strong>。结果地址有效 ${p.result_ttl_hours || 24} 小时。${chosen.length?"":"原录音已保留本机回听绑定，成稿后会自动关联回听。"}</div>
              <label>千问 API Key
                <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                  placeholder="${configured?"留空使用后台已配置的密钥":"用于查询原任务，不写入资料库"}" />
              </label>`;
            submitLabel="继续查询结果";
          } else if(uploadNeeded){
            const compactNote=p.upload_container==="m4a"
              ? `已在本机压缩为单声道 AAC（${formatBytes(p.upload_bytes || 0)}）以满足 1 GB 临时上传限制。`
              : `已在本机转为无元数据单声道 WAV（${formatBytes(p.upload_bytes || 0)}）。`;
            actionBlock=`<div class="rv-callout">将把整段录音副本临时上传至阿里云北京地域私有临时存储（上限 1 GB，最长保存 ${p.temp_ttl_hours || 48} 小时），再交由千问（北京）· ${esc(p.model)} 异步转写（结果地址有效 ${p.result_ttl_hours || 24} 小时）。上传与结果下载不携带模型密钥，不发送文件名和项目资料。${esc(hwNote)}请确认有权外发。</div>
              ${p.diarization_long_warning?'<div class="rv-callout"><strong>长录音说话人分离提醒</strong>：当前录音超过 2 小时且启用了整段说话人分离，云端存在超时或失败风险；如失败可改为关闭说话人分离或使用分片转写。</div>':""}
              <small>${esc(compactNote)}</small>
              <label>千问 API Key
                <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                  placeholder="${configured?"留空使用后台已配置的密钥":"仅本次任务使用，不写入资料库"}" />
              </label>`;
            submitLabel="确认上传并整段转写";
          } else {
            actionBlock=`<div class="rv-callout">将把${p.done?"剩余片段":"所选整份录音"}分片发送至千问（北京）· ${esc(p.model)}。${contextNotice(p)}不发送文件名和无关资料。${esc(hwNote)}请确认有权外发。${resume || p.done?"未收到完整答复的请求可能已计费。":""}</div>
              <label>千问 API Key
                <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                  placeholder="${configured?"留空使用后台已配置的密钥":"仅本次任务使用，不写入资料库"}" />
              </label>`;
            submitLabel="确认发送并转写";
          }
          const showEstimate=!blocked && (uploadNeeded || (!isLong && count>0));
          const detailsLines=[
            esc(p.endpoint),
            esc(estimateBasis(p.engine)),
          ];
          if(p.hotwords && p.hotwords.length){
            detailsLines.push("获准发送的项目热词：" + esc(p.hotwords.join("、")));
          }
          if(isLong && p.remote_task_id){
            detailsLines.push("云端任务编号（供平台核对）：" + esc(p.remote_task_id));
          }
          frame(`<strong>${esc(displayName)}</strong>
            <div class="asr-summary">
              <span>保存至</span><b>${esc(formatProjectName(project))} / ${esc(formatSubKbName(p.folder))}</b>
              <span>转写模式</span><b>${esc(engineLabel(p.engine))} · ${esc(modeSummary)}</b>
              <span>录音范围</span><b>${isLong ? `整段 ${clock(p.duration_ms)}` : `${p.done} / ${p.total} 片`}</b>
              ${!isLong && count ? `<span>本次发送</span><b>${span} · ${count} 次请求</b>` : ""}
              ${pollingOnly ? `<span>当前进度</span><b>已提交云端，仅查询结果</b>` : ""}
              ${showEstimate ? `<span>预估费用</span><b>${estimateText(p.estimate)}</b>` : ""}
            </div>
            ${existingHtml}
            ${p.will_queue && !blocked ? `<div class="rv-callout">当前有转写任务正在进行，确认后将排入通知中心按顺序执行，等待期间可随时取消排队。</div>` : ""}
            ${actionBlock}
            ${(showEstimate || (isLong && p.remote_task_id) || (p.hotwords && p.hotwords.length)) ? `<details><summary>服务地址与估算依据</summary><small>${detailsLines.join("<br/>")}</small></details>` : ""}
            <div class="modal-footer">${close}<button type="button" class="btn btn-secondary" data-back>返回</button>
              ${blocked ? '<button type="button" class="btn btn-secondary" data-drop-current>放弃进度</button>' : start(p.will_queue ? "确认并加入队列" : submitLabel)}</div>`);
          find("[data-back]").onclick=()=>{release();resume="";load();};
          const dropBtn=find("[data-drop-current]");
          if(dropBtn){
            dropBtn.onclick=async()=>{
              try{
                const item=priorItem || {job:p.job,name:p.name,engine:p.engine,remote_phase:p.remote_phase,done:p.done};
                if(await discardPending(item)){
                  release();resume="";chosen=[];
                  if(form.isConnected)load();
                }
              }catch(err){fieldIssue(form,err);}
            };
          }
          (form.elements.key || find("[data-back]")).focus();
          form.onsubmit=async e=>{
            e.preventDefault();
            if(sending || !plan || blocked)return;
            sending=true;
            const btn=find('[type="submit"]'),orig=btn.textContent;
            btn.disabled=find("[data-back]").disabled=true;
            btn.textContent=pollingOnly ? "正在恢复查询…" : "正在提交…";
            try{
              const response=await post("start",{token:p.token,project,key:form.elements.key?.value || "",confirmed:true});
              const mediaFile=chosen[0] || (jobFiles.get(p.job)?.project===project ? jobFiles.get(p.job).file : null);
              if(mediaFile){
                files.set(response.task_id,{file:mediaFile,project});
                jobFiles.set(response.job,{file:mediaFile,project});
                while(files.size>12)files.delete(files.keys().next().value);
                while(jobFiles.size>12)jobFiles.delete(jobFiles.keys().next().value);
              }
              plan=null;
              if(form.isConnected){closeModal();showNotificationCenter(true);}
              await refreshTasksOnce();
            }catch(err){
              if(form.isConnected){
                btn.textContent=orig;
                btn.disabled=find("[data-back]").disabled=false;
                fieldIssue(form,err);
              }
            }finally{sending=false;}
          };
        }
        load();
      },{onClose:()=>{
        release();
        (back?.isConnected && back.offsetWidth ? back : entry).focus();
      }});
  }

  function retranscribe({project, relPath, segment, file, useBoundAudio=false, duration, contextBefore="", contextAfter="", onApplyProposal, onAddListenNote}){
    const startSec=segment.start!=null ? segment.start : 0;
    const endSec=segment.end!=null && segment.end>startSec
      ? segment.end
      : Math.min(Number.isFinite(duration) && duration>0 ? duration : startSec+15, startSec+15);
    let segPlan=null, ccPlan=null, checkToken="", assistToken="", sending=false, activeTab="qwen";
    const release=()=>{
      for(const tok of [segPlan?.token, ccPlan?.token, checkToken, assistToken]){
        if(tok && !sending)post("cancel-preview",{token:tok}).catch(()=>{});
      }
      segPlan=null;ccPlan=null;checkToken="";assistToken="";
    };
    openModal(`局部重转与多模型核验 · ${segment.location}`,
      '<form id="segment-asr-form" class="modal-form rv-form" autocomplete="off"><div role="status">正在读取项目词表与设置…</div></form>',
      root=>{
        const form=root.querySelector("form");
        const find=selector=>form.querySelector(selector);
        const close='<button type="button" class="btn btn-ghost" data-close>关闭</button>';
        function frame(html){
          form.innerHTML=html;
          root.scrollTop=0;
          find("[data-close]").onclick=closeModal;
        }
        function tabBar(data){
          return `<div class="asr-tabs" role="group" aria-label="核验方式">
            <button type="button" class="btn btn-xs btn-secondary" data-seg-tab="qwen" aria-pressed="${activeTab==="qwen"}">千问局部重转</button>
            <button type="button" class="btn btn-xs btn-secondary" data-seg-tab="crosscheck" aria-pressed="${activeTab==="crosscheck"}">多模型交叉核验（混元 / 豆包）</button>
          </div>`;
        }
        function bindTabs(data){
          form.querySelectorAll("[data-seg-tab]").forEach(btn=>btn.onclick=()=>{
            const next=btn.dataset.segTab;
            if(next===activeTab)return;
            release();
            activeTab=next;
            if(activeTab==="qwen")showRangeForm(data);
            else showCrossCheckForm(data);
          });
        }
        async function setup(){
          try{
            const data=await post("list",{project});
            if(!form.isConnected)return;
            showRangeForm(data);
          }catch(err){
            if(!form.isConnected)return;
            frame(`<div class="modal-footer">${close}</div>`);
            fieldIssue(form,err);
          }
        }
        function showRangeForm(data){
          frame(`
            ${tabBar(data)}
            <div class="rv-sample">${esc(segment.original)}</div>
            <div class="asr-grid">
              <label>开始时间<input name="start" required value="${esc(clock(Math.round(startSec*1000)))}" placeholder="00:00:00" /></label>
              <label>结束时间<input name="end" required value="${esc(clock(Math.round(endSec*1000)))}" placeholder="00:00:15" /></label>
            </div>
            <div class="asr-grid">
              <label>千问模型<select name="engine">
                <option value="flash">千问 3.1 Flash（qwen-audio-3.1-asr-flash）</option>
                <option value="qwen4">千问 4 ASR（qwen-audio-4-asr）</option>
              </select></label>
              <label>识别方式<select name="mode"></select></label>
              <div data-qwen4 hidden>${scenePicker()}</div>
            </div>
            <label>千问业务空间 ID（选填）<input name="workspace" maxlength="128" autocomplete="off" spellcheck="false"
              placeholder="留空直连北京域名，或填空间 ID" title="留空直连北京标准域名，或填 llm-/ws- 空间 ID" value="${esc(data.workspace || "")}" /></label>
            ${renderHotwordPicker(data.glossary, (data.glossary || []).map(g=>g.term))}
            <small>只截取所选时间段（最多 220 秒）发送给千问重新识别。结果仅用于对照，不会自动改写原稿。</small>
            <div class="modal-footer">${close}<button type="submit" class="btn btn-primary">核对时段与费用</button></div>`);
          bindTabs(data);
          const segEngEl=form.elements.engine;
          const segModeEl=form.elements.mode;
          const syncSegModes=preferred=>{
            find("[data-qwen4]").hidden=segEngEl.value!=="qwen4";
            const opts=segEngEl.value==="qwen4"
              ? [["both","保留方言并区分说话人"],["speakers","区分说话人"],["dialect","保留方言原话"]]
              : [["speakers","区分说话人"],["dialect","保留方言原话"]];
            segModeEl.innerHTML=opts.map(([v,t])=>`<option value="${v}">${t}</option>`).join("");
            segModeEl.value=opts.some(([v])=>v===preferred) ? preferred : opts[0][0];
          };
          syncSegModes("speakers");
          segEngEl.onchange=()=>syncSegModes(segModeEl.value);
          const getHotwords=wireHotwordPicker(form, (data.glossary||[]).length);
          form.onsubmit=async e=>{
            e.preventDefault();
            const sMs=parseClockMs(form.elements.start.value);
            const eMs=parseClockMs(form.elements.end.value);
            if(sMs==null || eMs==null || eMs<=sMs)return fieldIssue(form,new StudioProblem("请填写有效的起止时间（如 00:01:12），结束时间须晚于开始时间。"));
            const btn=find('[type="submit"]');
            btn.disabled=true;btn.textContent="正在截取时段并估算…";
            const body=new FormData();
            body.append("project",project);
            body.append("rel_path",relPath);
            body.append("segment_id",segment.id);
            body.append("start_ms",String(sMs));
            body.append("end_ms",String(eMs));
            body.append("engine",segEngEl.value);
            if(segEngEl.value==="qwen4")body.append("acoustic_scene",form.elements.acoustic_scene.value);
            body.append("mode",segModeEl.value);
            body.append("workspace",form.elements.workspace.value.trim());
            body.append("hotwords",JSON.stringify(getHotwords()));
            if(file) body.append("recording",file);
            else if(useBoundAudio) body.append("use_bound_audio","1");
            try{
              segPlan=await api(base+"segment-preview",{method:"POST",body});
              if(!form.isConnected)return release();
              showConfirm(data);
            }catch(err){
              btn.disabled=false;btn.textContent="核对时段与费用";
              fieldIssue(form,err);
            }
          };
        }
        function showCrossCheckForm(data){
          frame(`
            ${tabBar(data)}
            <div class="rv-sample">${esc(segment.original)}</div>
            <div class="asr-grid">
              <label>开始时间<input name="start" required value="${esc(clock(Math.round(startSec*1000)))}" placeholder="00:00:00" /></label>
              <label>结束时间<input name="end" required value="${esc(clock(Math.round(endSec*1000)))}" placeholder="00:00:15" /></label>
            </div>
            <div class="asr-compare-box">
              <label class="asr-hotword-item"><input type="checkbox" name="provider" value="hunyuan" />单独授权 腾讯混元 Hy ASR 3.0（≤ 150 秒 / 5 MB）</label>
              <label class="asr-hotword-item"><input type="checkbox" name="provider" value="doubao" />单独授权 豆包录音文件识别 2.0（≤ 220 秒 / 10 MB）</label>
              <label class="asr-hotword-item"><input type="checkbox" name="speakers" />请求核验模型返回说话人标签（如支持）</label>
            </div>
            <small>各核验模型独立授权，不继承千问转写或文字清洗授权。结果仅用于时间/发言人对齐与差异定位，禁止按模型票数自动改稿。</small>
            <div class="modal-footer">${close}<button type="submit" class="btn btn-primary">核对核验范围</button></div>`);
          bindTabs(data);
          form.onsubmit=async e=>{
            e.preventDefault();
            const sMs=parseClockMs(form.elements.start.value);
            const eMs=parseClockMs(form.elements.end.value);
            if(sMs==null || eMs==null || eMs<=sMs)return fieldIssue(form,new StudioProblem("请填写有效的起止时间（如 00:01:12），结束时间须晚于开始时间。"));
            const providers=[...form.querySelectorAll('input[name="provider"]:checked')].map(el=>el.value);
            if(!providers.length)return fieldIssue(form,new StudioProblem("请至少勾选一个核验模型（混元 Hy ASR 3.0 或豆包 2.0）。"));
            const btn=find('[type="submit"]');
            btn.disabled=true;btn.textContent="正在截取核验片段…";
            const body=new FormData();
            body.append("project",project);
            body.append("rel_path",relPath);
            body.append("segment_id",segment.id);
            body.append("start_ms",String(sMs));
            body.append("end_ms",String(eMs));
            body.append("baseline_text",segment.original || "");
            body.append("baseline_speaker",segment.speaker || "");
            body.append("providers",JSON.stringify(providers));
            body.append("speakers",form.elements.speakers.checked ? "1" : "0");
            if(file) body.append("recording",file);
            else if(useBoundAudio) body.append("use_bound_audio","1");
            try{
              ccPlan=await api(base+"crosscheck-preview",{method:"POST",body});
              if(!form.isConnected)return release();
              showCrossCheckConfirm(data);
            }catch(err){
              btn.disabled=false;btn.textContent="核对核验范围";
              fieldIssue(form,err);
            }
          };
        }
        function showCrossCheckConfirm(data){
          const p=ccPlan;
          const rangeLabel=`${clock(p.start_ms)} – ${clock(p.end_ms)}`;
          const provBlocks=p.providers.map(pr=>{
            if(pr.id==="hunyuan"){
              return `<div class="asr-compare-card">
                <strong>${esc(pr.label)}（${esc(pr.model)}）</strong>
                <span>${esc(pr.endpoint)}</span>
                <div class="asr-grid">
                  <label>腾讯云 SecretId<input name="hunyuan_id" autocomplete="off" spellcheck="false" ${pr.configured?"":"required"} placeholder="${pr.configured?"留空使用后台已配置密钥":"AKID 开头的腾讯云 SecretId"}" /></label>
                  <label>腾讯云 SecretKey<input type="password" name="hunyuan_key" autocomplete="off" spellcheck="false" ${pr.configured?"":"required"} placeholder="${pr.configured?"留空使用后台已配置密钥":"仅本次核验使用"}" /></label>
                  <label>引擎型号${renderHyEngineSelect("hunyuan_engine", pr.engine_model || pr.model || "16k_zh_large")}</label>
                </div>
              </div>`;
            }
            return `<div class="asr-compare-card">
              <strong>${esc(pr.label)}（${esc(pr.model)}）</strong>
              <span>${esc(pr.endpoint)}</span>
              <div class="asr-grid">
                <label>豆包语音 API Key<input type="password" name="doubao_key" autocomplete="off" spellcheck="false" ${pr.configured?"":"required"} placeholder="${pr.configured?"留空使用后台已配置密钥":"仅本次核验使用"}" /></label>
                <label>资源 ID<input name="doubao_resource" autocomplete="off" spellcheck="false" value="${esc(pr.resource_id || "volc.seedasr.auc")}" /></label>
              </div>
            </div>`;
          }).join("");
          frame(`
            <div class="asr-summary">
              <span>核验时段</span><b>${esc(segment.location)} · ${esc(rangeLabel)}</b>
              <span>核验模型</span><b>${esc(p.providers.map(x=>x.label).join("、"))}</b>
            </div>
            <div class="rv-callout">仅发送 ${esc(rangeLabel)} 这一段音频至上述获准服务，各自独立计费（以各云平台账单为准）。${esc(p.policy_notice)}</div>
            <div class="asr-compare-box">${provBlocks}</div>
            <div class="modal-footer">${close}<button type="button" class="btn btn-secondary" data-back>返回</button>
              <button type="submit" class="btn btn-primary">确认外发并交叉核验</button></div>`);
          wireHyEngineSelect(form);
          find("[data-back]").onclick=()=>{release();showCrossCheckForm(data);};
          form.onsubmit=async e=>{
            e.preventDefault();
            if(sending || !ccPlan)return;
            sending=true;
            const btn=find('[type="submit"]');
            btn.disabled=find("[data-back]").disabled=true;
            btn.textContent="正在跨模型核验…";
            try{
              const res=await post("crosscheck-start",{
                project,
                token:p.token,
                confirmed:true,
                authorized_providers:p.providers.map(x=>x.id),
                hunyuan_id:form.elements.hunyuan_id?.value || "",
                hunyuan_key:form.elements.hunyuan_key?.value || "",
                hunyuan_engine:form.elements.hunyuan_engine?.value || "",
                doubao_key:form.elements.doubao_key?.value || "",
                doubao_resource:form.elements.doubao_resource?.value || "",
              });
              ccPlan=null;
              checkToken=res.check_token;
              if(!form.isConnected)return;
              showCrossCheckResult(res, rangeLabel, data);
            }catch(err){
              if(form.isConnected){
                btn.disabled=find("[data-back]").disabled=false;
                btn.textContent="确认外发并交叉核验";
                fieldIssue(form,err);
              }
            }finally{sending=false;}
          };
        }
        function showCrossCheckResult(res, rangeLabel, data){
          const r=res.report;
          const errHtml=(res.errors||[]).map(e=>`<div class="rv-callout">${esc(e.label)} 未返回结果：${esc(e.error)}</div>`).join("");
          const cards=r.models.map(m=>{
            const d=m.diagnostics;
            const flags=[
              d.has_punctuation ? "含原始标点" : "无标点原话（已保留）",
              d.has_speakers ? "含说话人" : "无说话人",
              d.has_boundaries ? `断句 ${d.turn_count} 处` : "未断句",
              d.has_timestamps ? "含时间戳" : "无时间戳",
            ];
            const spansHtml=m.diff.kind==="substantive"
              ? `<div class="asr-diff-spans"><strong>实质分歧位置</strong>：${m.diff.spans.map(s=>`「${esc(s.base || "∅")}」vs「${esc(s.other || "∅")}」`).join("；")}${m.diff.risk_flags.length?`<small>风险提示：${esc(m.diff.risk_flags.join("、"))}</small>`:""}</div>`
              : "";
            return `<div class="asr-compare-card">
              <span><strong>${esc(m.label)}</strong> · ${esc(m.diff.label)}${m.speaker_diverged?" · 说话人切分存在差异":""}</span>
              <div>${esc(m.raw_text)}</div>
              <div class="asr-diag-row">${flags.map(f=>`<span>${esc(f)}</span>`).join("")}</div>
              ${spansHtml}
            </div>`;
          }).join("");
          const timelineRows=r.aligned_rows.map(row=>{
            const ts=row.start_ms!=null ? `${clock(row.start_ms)}–${clock(row.end_ms || row.start_ms)}` : "无时间码";
            return `<div class="asr-batch-row"><span><strong>${esc(row.label)}</strong>${row.speaker?` · ${esc(row.speaker)}`:""} · ${esc(ts)}</span><div>${esc(row.text)}</div></div>`;
          }).join("");
          const hasCtx=Boolean(contextBefore || contextAfter);
          frame(`
            <div class="rv-callout">${esc(r.policy_notice)}</div>
            ${errHtml}
            <div class="asr-compare-box">
              <div class="asr-compare-card"><span>当前原稿（保持不变）</span><div>${esc(r.baseline.text)}</div></div>
              ${cards}
            </div>
            <details><summary>按时间与发言人对齐（${r.aligned_rows.length} 条）</summary><div class="asr-batch-list">${timelineRows}</div></details>
            <div class="asr-compare-card" data-assist-area>
              <span>智能助手差异复核（可选，仅发送获准差异原句，不自动改稿）</span>
              ${hasCtx ? '<label class="asr-hotword-item"><input type="checkbox" name="include_context" />附带前后各 1 句上下文</label>' : ""}
              <div class="asr-verifier-actions">
                <button type="button" class="btn btn-xs btn-secondary" data-assist-preview>预览发送给智能助手的差异内容</button>
              </div>
              <div data-assist-body></div>
            </div>
            <label>研究者回听后最终确认的文字（仅采纳时提交为待核对建议，原稿不变）
              <textarea name="verified_text" rows="2">${esc(r.baseline.text)}</textarea>
            </label>
            <div class="modal-footer">${close}
              <button type="button" class="btn btn-secondary" data-cc-note>存为回听旁注</button>
              <button type="button" class="btn btn-primary" data-cc-apply>采纳为修改建议</button>
            </div>`);
          const assistBody=find("[data-assist-body]");
          const assistBtn=find("[data-assist-preview]");
          assistBtn.onclick=async()=>{
            assistBtn.disabled=true;
            try{
              const inc=Boolean(form.elements.include_context?.checked);
              const ap=await post("crosscheck-assist-preview",{
                project,
                check_token:checkToken,
                include_context:inc,
                context_before:inc ? contextBefore : "",
                context_after:inc ? contextAfter : "",
              });
              assistToken=ap.assist_token;
              if(!form.isConnected)return;
              assistBody.innerHTML=`<pre class="asr-pre">${esc(ap.authorized_text)}</pre>
                <small>${ap.llm_configured ? `将仅把以上文本发送给已配置的 ${esc(ap.llm_provider)} / ${esc(ap.llm_model)}。不发送整篇访谈和音频。` : "尚未在「扩展与设置 → AI 模型接口」配置可用助手。"}</small>
                ${ap.llm_configured ? '<div class="asr-verifier-actions"><button type="button" class="btn btn-xs btn-primary" data-assist-run>确认发送差异给智能助手</button></div>' : ""}`;
              const runBtn=assistBody.querySelector("[data-assist-run]");
              if(runBtn){
                runBtn.onclick=async()=>{
                  runBtn.disabled=true;runBtn.textContent="助手正在核对分歧…";
                  try{
                    const ans=await post("crosscheck-assist-run",{project,assist_token:assistToken,confirmed:true});
                    assistToken="";
                    if(!form.isConnected)return;
                    assistBody.innerHTML=`<div class="asr-pre">${esc(ans.advice)}</div><small>以上提示来自 ${esc(ans.model)}，请结合原音回听自行决定最终文字。</small>`;
                  }catch(err){
                    runBtn.disabled=false;runBtn.textContent="确认发送差异给智能助手";
                    fieldIssue(form,err);
                  }
                };
              }
            }catch(err){fieldIssue(form,err);}
            finally{assistBtn.disabled=false;}
          };
          const modelNames=r.models.map(m=>m.label).join(" / ");
          find("[data-cc-note]").onclick=()=>{
            const summary=r.models.map(m=>`${m.label}（${m.diff.label}）：${m.raw_text}`).join("；");
            onAddListenNote(summary, rangeLabel, {model:modelNames, crosscheck:true}, form);
          };
          find("[data-cc-apply]").onclick=()=>{
            const finalText=(form.elements.verified_text.value || "").trim();
            if(!finalText)return fieldIssue(form,new StudioProblem("请填写经回听确认后的文字。"));
            onApplyProposal(finalText, rangeLabel, {model:modelNames, crosscheck:true}, form);
          };
        }
        function showConfirm(data){
          const p=segPlan;
          const rangeLabel=`${clock(p.start_ms)} – ${clock(p.end_ms)}`;
          frame(`
            <div class="asr-summary">
              <span>目标位置</span><b>${esc(segment.location)} · ${esc(rangeLabel)}</b>
              <span>发送方式</span><b>${esc(engineLabel(p.engine))} · ${esc(modeLabel(p.mode))} · 1 次请求</b>
              <span>预估费用</span><b>${estimateText(p.estimate)}</b>
            </div>
            <div class="rv-callout">仅发送 ${esc(rangeLabel)} 这一段录音至千问（北京）· ${esc(p.model)}。${esc(hotwordsDisclosure(p.hotwords))}${contextNotice(p)}原稿保持不变。</div>
            <details><summary>服务地址与估算依据</summary><small>${esc(p.endpoint)}<br/>${esc(estimateBasis(p.engine))}</small></details>
            <label>千问 API Key
              <input type="password" name="key" autocomplete="off" spellcheck="false" ${p.key_configured?"":"required"}
                placeholder="${p.key_configured?"留空使用后台已配置的密钥":"仅本次重转使用，不写入资料库"}" />
            </label>
            <div class="modal-footer">${close}<button type="button" class="btn btn-secondary" data-back>返回</button>
              <button type="submit" class="btn btn-primary">确认局部重转</button></div>`);
          find("[data-back]").onclick=()=>{release();showRangeForm(data);};
          (form.elements.key || find('[type="submit"]')).focus();
          form.onsubmit=async e=>{
            e.preventDefault();
            if(sending || !segPlan)return;
            sending=true;
            const btn=find('[type="submit"]');
            btn.disabled=find("[data-back]").disabled=true;
            btn.textContent="正在重新识别…";
            try{
              const res=await post("segment-start",{project,token:p.token,key:form.elements.key?.value || "",confirmed:true});
              segPlan=null;
              if(!form.isConnected)return;
              showResult(res, rangeLabel);
            }catch(err){
              if(form.isConnected){
                btn.disabled=find("[data-back]").disabled=false;
                btn.textContent="确认局部重转";
                fieldIssue(form,err);
              }
            }finally{sending=false;}
          };
        }
        function showResult(res, rangeLabel){
          const newText=(res.text || "").trim();
          const usageNote=res.model==="qwen-audio-4-asr" && res.usage?.duration!=null
            ? `回报 ${res.usage.duration} 秒${res.reported_cny!=null ? `（约 ¥${cny(res.reported_cny)}）` : ""}`
            : res.usage?.total_tokens
              ? `回报 ${res.usage.total_tokens} Token${res.reported_cny!=null ? `（约 ¥${cny(res.reported_cny)}）` : ""}`
              : estimateText(res.estimate);
          frame(`
            <div class="asr-compare-box">
              <div class="asr-compare-card"><span>当前原稿（保持不变）</span><div>${esc(segment.original)}</div></div>
              <div class="asr-compare-card"><span>局部重转结果（${esc(rangeLabel)} · ${esc(usageNote)}）</span><div>${esc(newText || "未识别到文字")}</div></div>
            </div>
            <small>请结合原音回听自行判断。采纳为修改建议后需在待核对列表确认，原始转录稿始终保留。</small>
            <div class="modal-footer">${close}
              ${newText ? '<button type="button" class="btn btn-secondary" data-note>存为回听旁注</button><button type="button" class="btn btn-primary" data-apply>采纳为修改建议</button>' : ""}
            </div>`);
          const noteBtn=find("[data-note]");
          if(noteBtn)noteBtn.onclick=()=>onAddListenNote(newText, rangeLabel, res, form);
          const applyBtn=find("[data-apply]");
          if(applyBtn)applyBtn.onclick=()=>onApplyProposal(newText, rangeLabel, res, form);
        }
        setup();
      },{onClose:release});
  }

  function dismiss(project,job){
    for(const t of state.tasks.recent){
      if(t.kind==="transcription" && t.meta.project===project && t.meta.job===job && !t.meta.path){
        state.tasks.dismissed.add(t.task_id);
        files.delete(t.task_id);
      }
    }
    renderTaskDock();
  }
  function snapshot(active,recent){
    const seen=new Set();
    for(const t of [...active,...recent]){
      if(t.kind!=="transcription")continue;
      if(t.meta.batch)continue;
      const tag=JSON.stringify([t.meta.project,t.meta.job]);
      if(seen.has(tag) && !t.meta.path)state.tasks.dismissed.add(t.task_id);
      seen.add(tag);
      const record=files.get(t.task_id);
      if(record && t.meta.audio_bound===false)files.delete(t.task_id);
      else if(record && t.meta.path)Object.assign(record,{path:t.meta.path,digest:t.meta.digest});
    }
  }
  function buttons(t){
    const running=t.status==="running";
    const queued=running && (t.stage==="queued" || Boolean(t.meta?.queued));
    if(queued){
      return '<button type="button" data-transcription class="btn btn-xs btn-secondary">取消排队</button>';
    }
    if(t.status==="stopped" && t.meta?.cancelled_from_queue && !t.meta?.has_pending){
      return "";
    }
    if(t.meta.batch){
      if(running){
        if(t.meta.stopping)return "";
        return '<button type="button" data-transcription class="btn btn-xs btn-secondary">暂停批量任务</button>';
      }
      if(t.meta.path && !t.meta.failed_count && !t.meta.paused_count){
        return '<button type="button" data-transcription class="btn btn-xs btn-secondary">打开最近成稿</button>';
      }
      return '<button type="button" data-transcription class="btn btn-xs btn-secondary">继续未完成项</button>';
    }
    if(running){
      if(t.meta.stopping)return "";
      if(t.meta.engine==="filetrans"){
        if(t.meta.remote_phase==="uncertain")return "";
        const stopLabel=t.meta.remote_phase==="ready" ? "停止上传" : "暂停查询";
        return `<button type="button" data-transcription class="btn btn-xs btn-secondary">${stopLabel}</button>`;
      }
      return `<button type="button" data-transcription class="btn btn-xs btn-secondary">停止后续请求</button>`;
    }
    if(t.meta.path){
      if(t.meta.audio_bound===false)return '<button type="button" data-transcription class="btn btn-xs btn-secondary">打开访谈稿</button>';
      return `<button type="button" data-transcription class="btn btn-xs btn-secondary">打开访谈稿回听</button>`;
    }
    let resumeLabel="继续转写";
    if(t.meta.engine==="filetrans"){
      if(t.meta.remote_phase==="submitted")resumeLabel="继续查询结果";
      else if(t.meta.remote_phase==="uncertain" || t.meta.remote_phase==="failed")resumeLabel="查看进度";
    }
    return `<button type="button" data-transcription class="btn btn-xs btn-secondary">${resumeLabel}</button>`;
  }
  async function action(t,btn){
    const {project,path,job,batch,batch_id}=t.meta;
    btn.disabled=true;
    try{
      if(t.status==="running"){
        await post("stop",{project,task_id:t.task_id});
        return await refreshTasksOnce();
      }
      showNotificationCenter(false);
      if(batch && (!path || t.meta.failed_count || t.meta.paused_count)){
        return open(project,"",batch_id);
      }
      if(!path)return open(project,job);
      await refreshOverview();
      if(!state.overview.primary.projects.some(p=>p.project===project))return toast("项目已移走或改名，请在一手资料库重新选择。","error");
      window.openReview(project,path);
    }catch(error){toast(issueMessage(error),"error");}
    finally{btn.disabled=false;}
  }
  entry.onclick=()=>open(state.selectedProject);
  async function settings(root){
    const pane=root.querySelector('[data-settings-pane="transcription"]');
    if(!pane || pane.childElementCount)return;
    pane.innerHTML=`<form id="asr-settings" class="modal-form rv-form" autocomplete="off">
      <strong>千问语音转录 · 华北 2（北京）</strong>
      <span class="review-caption">整段转写使用 Filetrans，分片和局部重转可选千问 4 ASR 或 Flash。与文字清洗的模型设置分开。</span>
      <label>业务空间 ID / 接入地址（选填）<input name="workspace" maxlength="128" autocomplete="off" spellcheck="false" placeholder="留空直连北京域名，或填空间 ID" title="留空直连北京标准域名；也可填 llm-/ws- 空间 ID 或官方地址"></label>
      <label>千问 API Key<input type="password" name="key" autocomplete="off" maxlength="512" spellcheck="false" placeholder="sk- 开头的千问北京地域 API Key"></label>
      <small>默认保存在本机系统钥匙串/安全凭据库中（重启软件不丢失），不写入资料库配置与备份包，可随时清除。保存时不联网，开始转写前会单独确认录音范围、热词和费用。</small>
      <div role="status">正在读取本机设置…</div>
      <div data-settings-usage></div>
      <details data-verifier-settings>
        <summary>多模型交叉核验独立密钥（混元 Hy ASR 3.0 / 豆包 2.0，按需配置）</summary>
        <div class="asr-verifier-pane">
          <div class="asr-verifier-block">
            <strong>腾讯混元 Hy ASR 3.0</strong>
            <div class="asr-grid">
              <label>SecretId<input name="hy_id" autocomplete="off" spellcheck="false" placeholder="AKID 开头的腾讯云 SecretId" /></label>
              <label>SecretKey<input type="password" name="hy_key" autocomplete="off" spellcheck="false" placeholder="配对的腾讯云 SecretKey" /></label>
              <label>引擎型号${renderHyEngineSelect("hy_engine", "16k_zh_large")}</label>
            </div>
            <div class="asr-verifier-actions">
              <button class="btn btn-xs btn-secondary" type="button" data-hy-save>保存混元密钥</button>
              <button class="btn btn-xs btn-ghost" type="button" data-hy-clear hidden>清除混元密钥</button>
              <small data-hy-status></small>
            </div>
          </div>
          <div class="asr-verifier-block">
            <strong>豆包录音文件识别 2.0</strong>
            <div class="asr-grid">
              <label>API Key<input type="password" name="db_key" autocomplete="off" spellcheck="false" placeholder="火山引擎 X-Api-Key" /></label>
              <label>资源 ID<input name="db_res" autocomplete="off" spellcheck="false" placeholder="volc.seedasr.auc" /></label>
            </div>
            <div class="asr-verifier-actions">
              <button class="btn btn-xs btn-secondary" type="button" data-db-save>保存豆包密钥</button>
              <button class="btn btn-xs btn-ghost" type="button" data-db-clear hidden>清除豆包密钥</button>
              <small data-db-status></small>
            </div>
          </div>
        </div>
      </details>
      <details class="settings-card asr-guide" data-asr-guide>
        <summary class="settings-card-title">配置教程与密钥获取指南（千问 / 腾讯云 / 豆包）</summary>
        <p class="asr-guide-lead">只需配置<strong>千问 API Key</strong> 即可完成录音转写；腾讯云与豆包仅用于「多模型交叉核验」，按需配置即可。</p>
        <section>
          <h4>一、阿里云千问（主转写 · 必填）</h4>
          <ol class="settings-steps">
            <li>打开 <a href="https://bailian.console.aliyun.com/" target="_blank" rel="noopener noreferrer">阿里云百炼控制台</a>，确认右上角地域为<strong>华北 2（北京）</strong>。</li>
            <li>在「API-KEY」页面新建并复制 <code>sk-</code> 开头的密钥，填入上方「千问 API Key」。</li>
            <li>「业务空间 ID / 接入地址」<strong>默认留空即可</strong>（直连北京标准域名）；仅使用专属业务空间时填 <code>llm-</code> / <code>ws-</code> 开头 ID，不要填纯数字账号 ID。</li>
            <li>点击底栏<strong>「保存配置」</strong>。</li>
          </ol>
        </section>
        <section>
          <h4>二、腾讯云语音识别 / 混元 Hy ASR（交叉核验 · 选填）</h4>
          <ol class="settings-steps">
            <li>打开 <a href="https://console.cloud.tencent.com/asr" target="_blank" rel="noopener noreferrer">腾讯云语音识别控制台</a> 开通「录音文件识别」；新用户可免费领取 10 小时免费资源包（可保持后付费关闭）。</li>
            <li>打开 <a href="https://console.cloud.tencent.com/cam/capi" target="_blank" rel="noopener noreferrer">腾讯云 API 密钥管理</a>，新建并复制 <code>AKID</code> 开头的 <code>SecretId</code> 与同行配对的 <code>SecretKey</code>（不要填纯数字 AppId）。</li>
            <li>引擎型号选择：仅用免费资源包且关闭后付费请选 <code>16k_zh</code>；已开通后付费或大模型资源包可选 <code>16k_zh_large</code> 或 <code>16k_zh_en_2.0</code>。</li>
            <li>点击<strong>「保存混元密钥」</strong>或底栏<strong>「保存配置」</strong>；日后单独切换引擎型号时，留空密钥直接重选再保存即可。</li>
          </ol>
        </section>
        <section>
          <h4>三、火山引擎豆包录音文件识别 2.0（交叉核验 · 选填）</h4>
          <ol class="settings-steps">
            <li>打开 <a href="https://console.volcengine.com/speech/app" target="_blank" rel="noopener noreferrer">火山引擎豆包语音控制台</a>，创建应用并开通「豆包录音文件识别大模型 2.0」。</li>
            <li>在应用凭证页复制 <code>X-Api-Key</code> 填入「API Key」；「资源 ID」保持默认 <code>volc.seedasr.auc</code> 即可。</li>
            <li>点击<strong>「保存豆包密钥」</strong>或底栏<strong>「保存配置」</strong>。</li>
          </ol>
        </section>
        <section>
          <h4>存储安全与计费提醒</h4>
          <p>密钥保存在本机系统钥匙串 / Windows 安全凭据中，重启软件不丢失，可随时一键清除。保存时不联网、不扣费；每次实际外发转写前都会先展示范围与费用估算，经你确认后才执行。</p>
        </section>
      </details>
      <div class="modal-footer">
        <button class="btn btn-ghost" type="button" data-clear hidden>清除已存密钥</button>
        <button class="btn btn-ghost" type="button" data-check-usage>核对费用与用量</button>
        <button class="btn btn-secondary" type="button" data-open>去录音转写</button>
        <button class="btn btn-primary" type="submit" disabled>保存配置</button>
      </div></form>`;
    const form=pane.querySelector("form"),save=form.querySelector('[type="submit"]');
    const clear=form.querySelector("[data-clear]"),status=form.querySelector('[role="status"]');
    const go=form.querySelector("[data-open]"),usageBtn=form.querySelector("[data-check-usage]");
    const usageBox=form.querySelector("[data-settings-usage]");
    const hySave=form.querySelector("[data-hy-save]"),hyClear=form.querySelector("[data-hy-clear]"),hyStatus=form.querySelector("[data-hy-status]");
    const dbSave=form.querySelector("[data-db-save]"),dbClear=form.querySelector("[data-db-clear]"),dbStatus=form.querySelector("[data-db-status]");
    const verifierDetails=form.querySelector("[data-verifier-settings]");
    wireHyEngineSelect(form);
    let current=null;
    const settingsFieldMap={hunyuan_id:"hy_id",hunyuan_key:"hy_key",hunyuan_engine:"hy_engine",doubao_key:"db_key",doubao_resource:"db_res"};
    function setBusy(busy){
      save.disabled=clear.disabled=go.disabled=hySave.disabled=hyClear.disabled=dbSave.disabled=dbClear.disabled=busy;
    }
    function syncView(data, scope="all"){
      current=data;
      const storeLabel=data.storage_label || "本机钥匙串";
      if(scope==="all" || scope==="qwen"){
        form.elements.workspace.value=data.workspace;
        form.elements.key.value="";
      }
      form.elements.key.placeholder=data.session?"已保存，留空可只改接入地址；填新密钥可替换":data.key_configured?"已配置后台环境密钥，填写新密钥可覆盖":"sk- 开头的千问北京地域 API Key";
      clear.hidden=!data.session;
      status.textContent=data.persisted?`已保存至${storeLabel}（重启不丢失），尚未联网验证。`:data.session?"已保存至本次后台，尚未联网验证。":data.key_configured?"已设置后台环境密钥。":"尚未配置。也可以在转写确认页只为这次任务填写。";
      const hy=data.hunyuan || {};
      hyClear.hidden=!hy.session;
      const hyEng=hy.engine_model || "16k_zh_large";
      if(![...form.elements.hy_engine.options].some(o=>o.value===hyEng)){
        const opt=document.createElement("option");
        opt.value=hyEng;
        opt.dataset.short=hyEng;
        opt.dataset.full=`${hyEng}（当前配置）`;
        opt.textContent=hyEng;
        form.elements.hy_engine.appendChild(opt);
      }
      if(scope==="all" || scope==="hunyuan"){
        form.elements.hy_engine.value=hyEng;
        for(const o of form.elements.hy_engine.options)o.textContent=o.dataset.short || o.value;
        const activeHyOpt=form.elements.hy_engine.selectedOptions?.[0];
        form.elements.hy_engine.title=activeHyOpt?.dataset?.full || hyEng;
        if(scope==="hunyuan"){form.elements.hy_id.value="";form.elements.hy_key.value="";}
      }
      form.elements.hy_id.placeholder=hy.session?`已保存（${hy.secret_id_hint || "本机"}），留空可只改引擎`:"AKID 开头的腾讯云 SecretId";
      form.elements.hy_key.placeholder=hy.session?"已保存，留空保留原密钥":"配对的腾讯云 SecretKey";
      hyStatus.textContent=hy.persisted?`已保存至${storeLabel}（${hy.secret_id_hint || "本机"} · ${hyEng}）`:hy.session?`已保存至本次后台（${hy.secret_id_hint || "内存"} · ${hyEng}）`:hy.configured?"已读取后台环境变量。":"未配置（核验时也可临时填写）。";
      const db=data.doubao || {};
      dbClear.hidden=!db.session;
      if(scope==="all" || scope==="doubao"){
        form.elements.db_res.value=db.resource_id || "volc.seedasr.auc";
        if(scope==="doubao")form.elements.db_key.value="";
      }
      form.elements.db_key.placeholder=db.session?"已保存，留空可只改资源 ID":"火山引擎 X-Api-Key";
      dbStatus.textContent=db.persisted?`已保存至${storeLabel}（${db.resource_id || "volc.seedasr.auc"}）`:db.session?`已保存至本次后台（${db.resource_id || "volc.seedasr.auc"}）`:db.configured?"已读取后台环境变量。":"未配置（核验时也可临时填写）。";
    }
    function showSaveError(err, provider){
      if(err && err.field && settingsFieldMap[err.field])err.field=settingsFieldMap[err.field];
      if((provider==="hunyuan" || provider==="doubao") && verifierDetails)verifierDetails.open=true;
      if(!provider || provider==="qwen")status.textContent="";
      fieldIssue(form,err);
    }
    async function apply(body){
      setBusy(true);
      form.querySelector(".field-issue")?.remove();
      const scope=body?(body.provider || "qwen"):"all";
      try{
        const data=await post(body?"configure":"settings",body || {});
        if(!form.isConnected)return false;
        syncView(data, scope);
        return true;
      }catch(err){
        showSaveError(err, body?(body.provider || "qwen"):"qwen");
        return false;
      }finally{setBusy(false);}
    }
    hySave.onclick=()=>apply({provider:"hunyuan",secret_id:form.elements.hy_id.value,secret_key:form.elements.hy_key.value,engine_model:form.elements.hy_engine.value});
    hyClear.onclick=()=>apply({provider:"hunyuan",clear:true});
    dbSave.onclick=()=>apply({provider:"doubao",api_key:form.elements.db_key.value,resource_id:form.elements.db_res.value});
    dbClear.onclick=()=>apply({provider:"doubao",clear:true});
    usageBtn.onclick=async()=>{
      const proj=state.selectedProject;
      if(!state.overview?.primary?.projects?.some(p=>!p.read_only && p.project===proj))
        return fieldIssue(form,new StudioProblem("请先在左侧一手资料库选择可写项目后再核对用量。"));
      usageBtn.disabled=true;
      try{
        const data=await post("usage",{project:proj});
        if(form.isConnected)usageBox.innerHTML=renderUsageSummary(data);
      }catch(err){fieldIssue(form,err);}
      finally{usageBtn.disabled=false;}
    };
    form.onsubmit=async e=>{
      e.preventDefault();
      const qwSpace=form.elements.workspace.value.trim(), qwKey=form.elements.key.value.trim();
      const hyId=form.elements.hy_id.value.trim(), hyKey=form.elements.hy_key.value.trim(), hyEng=form.elements.hy_engine.value;
      const dbKey=form.elements.db_key.value.trim(), dbRes=form.elements.db_res.value.trim();
      const tasks=[];
      const qwChanged=Boolean(qwKey) || (current?.session && qwSpace!==(current.workspace || "")) || (!current?.session && Boolean(qwSpace));
      const hyChanged=Boolean(hyId || hyKey) || (current?.hunyuan?.session && hyEng!==(current.hunyuan.engine_model || "16k_zh_large"));
      const dbChanged=Boolean(dbKey) || (current?.doubao?.session && dbRes!==(current.doubao.resource_id || "volc.seedasr.auc"));
      if(qwChanged)tasks.push({provider:"qwen",body:{provider:"qwen",workspace:qwSpace,key:form.elements.key.value}});
      if(hyChanged)tasks.push({provider:"hunyuan",body:{provider:"hunyuan",secret_id:form.elements.hy_id.value,secret_key:form.elements.hy_key.value,engine_model:hyEng}});
      if(dbChanged)tasks.push({provider:"doubao",body:{provider:"doubao",api_key:form.elements.db_key.value,resource_id:dbRes}});
      if(!tasks.length){
        if(!current?.session && !current?.hunyuan?.session && !current?.doubao?.session){
          await apply({provider:"qwen",workspace:qwSpace,key:""});
        }else{
          toast("当前配置已是最新，无需重复保存。","info");
        }
        return;
      }
      setBusy(true);
      form.querySelector(".field-issue")?.remove();
      let savedCount=0;
      try{
        for(const item of tasks){
          const data=await post("configure", item.body);
          if(!form.isConnected)return;
          syncView(data, item.provider);
          savedCount+=1;
        }
        if(savedCount>1 || tasks[0].provider!=="qwen")toast("已保存语音转录配置。","success");
      }catch(err){
        const failed=tasks[savedCount]?.provider || "qwen";
        showSaveError(err, failed);
      }finally{setBusy(false);}
    };
    clear.onclick=()=>apply({clear:true});
    go.onclick=()=>{
      if(form.elements.key.value || form.elements.hy_id.value || form.elements.hy_key.value || form.elements.db_key.value)
        return fieldIssue(form,new StudioProblem("请先保存已填写的密钥，或清空输入框再继续。"));
      if(!state.overview?.primary?.projects?.some(p=>!p.read_only && p.project===state.selectedProject))
        return fieldIssue(form,new StudioProblem("请先在左侧一手资料库选择可写项目。"));
      closeModal();switchView("cleaning");open(state.selectedProject);
    };
    await apply();
  }
  window.TranscriptionUI={buttons,action,snapshot,settings,retranscribe,
    takeFile(project,path,digest){
      for(const [id,r] of files)if(r.project===project && r.path===path && digest && digest===r.digest){
        files.delete(id);
        return r.file;
      }
    },
    forget(project){
      for(const [id,r] of files)if(r.project===project)files.delete(id);
      for(const [job,r] of jobFiles)if(r.project===project)jobFiles.delete(job);
    }
  };
})();
