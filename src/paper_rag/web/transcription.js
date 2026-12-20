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
  const engineLabel=engine=>engine==="filetrans" ? "整段转写（Filetrans）" : "分片转写（Flash）";
  const modeLabel=mode=>mode==="both" ? "保留方言并区分说话人" : mode==="dialect" ? "保留方言原话" : "区分说话人";
  const clock=ms=>{
    const sec=Math.floor(ms/1000);
    return [Math.floor(sec/3600),Math.floor(sec/60)%60,sec%60].map(n=>String(n).padStart(2,"0")).join(":")
      + (ms%1000 ? "."+String(ms%1000).padStart(3,"0") : "");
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

  function open(project, resume=""){
    const info=state.overview?.primary?.projects?.find(p=>p.project===project);
    if(!info || info.read_only)return toast("请先选择可写的一手资料项目。","error");
    const paths=info.sub_kbs.map(s=>s.sub_kb).filter(p=>p && !policyFolder(p));
    const preferred=recommendedFolder("interview",paths);
    const folders=[...new Set([preferred,...paths])];
    let draft=null, chosen=null, plan=null, workspace="", sending=false;
    const back=document.activeElement;
    const release=()=>{
      const token=plan?.token;
      plan=null;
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
            chosen=jobFiles.get(p.job)?.project===project ? jobFiles.get(p.job).file : null;
            confirmPlan(plan.key_configured, p);
          }catch(err){
            if(!form.isConnected)return;
            frame(`<div class="modal-footer">${close}<button type="button" data-back class="btn btn-secondary">返回</button></div>`);
            fieldIssue(form,err);
            find("[data-back]").onclick=()=>{resume="";load();};
          }
        }
        async function load(){
          try {
            const data=await post("list",{project});
            if(!form.isConnected)return;
            workspace=workspace || data.workspace;
            const prior=data.pending.find(p=>p.job===resume);
            if(resume && !prior){
              resume="";
              chosen=null;
            }
            if(prior?.direct_resume && !data.active.length){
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
          const pending=data.pending.filter(p=>!data.active.some(a=>a.job===p.job));
          if(data.active.length){
            closeModal();showNotificationCenter(true);return;
          }
          if(prior && !folders.includes(prior.folder))folders.push(prior.folder);
          const engine=prior?.engine || draft?.engine || "flash";
          const folder=prior?.folder || draft?.folder || preferred;
          const mode=prior?.mode || draft?.mode || "dialect";
          const speakerCount=prior?.speaker_count ?? draft?.speaker_count ?? "";
          if(prior?.workspace)workspace=prior.workspace;
          frame(`
            ${prior?`<div class="rv-callout">${esc(prior.name)} · ${esc(pendingStatus(prior))}。请重新选择同一份录音，本机会核对文件内容。</div>`:
            pending.map((p,i)=>`<div class="asr-resume">
              <span>${esc(p.name)} · ${esc(pendingStatus(p))}</span>
              <button type="button" class="btn btn-xs btn-secondary" data-resume="${i}">${pendingActionLabel(p)}</button>
              <button type="button" class="btn btn-xs btn-ghost" data-drop="${i}">放弃进度</button></div>`).join("")}
            <label>本机录音
              <input name="recording" type="file" accept=".wav,.mp3,.m4a,audio/wav,audio/mpeg,audio/mp4" />
              <small data-file-name></small>
            </label>
            <div class="asr-grid">
              <label>转写模式<select name="engine" ${prior?"disabled":""}>
                <option value="flash">分片转写（Flash）</option>
                <option value="filetrans">整段转写（Filetrans）</option>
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
            <small data-mode></small>
            <label>千问业务空间 ID（华北 2 · 北京）
              <input name="workspace" required maxlength="63" autocomplete="off" spellcheck="false"
                placeholder="在千问 AI 平台查看业务空间 ID" value="${esc(workspace)}" />
            </label>
            <small data-prep-note></small>
            <div class="modal-footer">${close}${prior?'<button type="button" class="btn btn-secondary" data-other>另选录音</button>':""}${start("核对范围与费用")}</div>`);

          const engEl=form.elements.engine;
          const modeEl=form.elements.mode;
          const folderEl=form.elements.folder;
          const spWrap=find("[data-speaker-wrap]");
          const spInput=form.elements.speaker_count;
          engEl.value=engine;
          folderEl.value=folder;

          function syncModeOptions(preferredMode){
            const isLong=engEl.value==="filetrans";
            const options=isLong
              ? [["dialect","保留方言原话"],["speakers","区分说话人"],["both","保留方言并区分说话人"]]
              : [["dialect","保留方言原话"],["speakers","区分说话人"]];
            modeEl.innerHTML=options.map(([v,t])=>`<option value="${v}">${t}</option>`).join("");
            modeEl.value=options.some(([v])=>v===preferredMode) ? preferredMode : "dialect";
            syncHints();
          }
          function syncHints(){
            const isLong=engEl.value==="filetrans";
            const m=modeEl.value;
            const showCount=isLong && (m==="speakers" || m==="both");
            spWrap.hidden=!showCount;
            if(!showCount)spInput.value="";
            if(!chosen){
              find("[data-file-name]").textContent=isLong
                ? "MP3、M4A 或 WAV，最多 12 小时和 2 GB（超 1 GB 自动转 AAC 临时上传）"
                : "MP3、M4A 或 WAV，最多 4 小时和 512 MB";
            }
            find("[data-mode]").textContent=isLong
              ? (m==="dialect"
                ? "整段转写并保留方言表达，不标注说话人。"
                : m==="speakers"
                  ? "整段单声道区分说话人（编号整段一致，不推断真实身份）；超过 2 小时存在失败风险。"
                  : "同时发送保留方言与整段说话人分离参数；超过 2 小时存在失败风险，真实方言表现需回听核实。")
              : (m==="dialect"
                ? "优先保留方言表达，不自动标注说话人。"
                : "选择此项时无法同时保留方言设置。说话人编号只在各片段内有效，请回听核实。");
            find("[data-prep-note]").textContent=isLong
              ? "先在本机转成单声道并估算费用。下一步确认后才会临时上传副本并交千问异步转写。仅需本机回听请直接使用「关联录音」。"
              : "先在本机切片、估算费用。下一步确认后才会把录音发给千问。仅需本机回听可直接使用「关联录音」。";
          }
          syncModeOptions(mode);
          engEl.onchange=()=>syncModeOptions(modeEl.value);
          modeEl.onchange=syncHints;

          form.querySelectorAll("[data-resume]").forEach(btn=>btn.onclick=()=>{
            const p=pending[btn.dataset.resume];
            resume=p.job;chosen=null;
            if(p.direct_resume)openDirectResume(p);
            else load();
          });
          form.querySelectorAll("[data-drop]").forEach(btn=>btn.onclick=async()=>{
            const p=pending[btn.dataset.drop];
            try{
              if(await discardPending(p) && form.isConnected)load();
            }catch(e){fieldIssue(form,e);}
          });
          if(prior)find("[data-other]").onclick=()=>{resume="";chosen=null;draft=null;load();};
          const pick=form.elements.recording;
          if(chosen)find("[data-file-name]").textContent="已保留选择 · "+chosen.name;
          pick.onchange=()=>{
            chosen=pick.files[0] || null;
            find("[data-file-name]").textContent=chosen?formatBytes(chosen.size):"请重新选择本机录音。";
          };
          pick.focus();
          form.onsubmit=async e=>{
            e.preventDefault();
            const submit=find('[type="submit"]');
            if(submit.disabled)return;
            if(!chosen)return fieldIssue(form,new StudioProblem("请先选择一份本机录音。"));
            workspace=form.elements.workspace.value.trim();
            const chosenEngine=engEl.value;
            draft={
              engine:chosenEngine,
              mode:modeEl.value,
              folder:folderEl.value,
              speaker_count:spWrap.hidden ? "" : spInput.value.trim(),
            };
            const body=new FormData();
            for(const [k,v] of Object.entries({project,workspace,resume,...draft,recording:chosen}))body.append(k,v);
            const disabled=[...form.querySelectorAll("input:not(:disabled), select:not(:disabled),button:not([data-close])")];
            disabled.forEach(el=>el.disabled=true);
            submit.textContent=chosenEngine==="filetrans" ? "本机正在转为单声道并核对…" : "本机正在读取并切片…";
            try{
              plan=await api(`${base}preview?engine=${encodeURIComponent(chosenEngine)}`,{method:"POST",body});
              if(!form.isConnected)return release();
              confirmPlan(plan.key_configured, prior);
            }catch(err){
              disabled.forEach(el=>el.disabled=false);
              submit.textContent="核对范围与费用";
              fieldIssue(form,err);
            }
          };
        }
        function confirmPlan(configured, priorItem){
          const p=plan;
          const isLong=p.engine==="filetrans";
          const count=p.total-p.done;
          const span=clock(p.start_ms)+" – "+clock(p.duration_ms);
          const displayName=chosen?.name || p.name;
          const phase=p.remote_phase || "";
          const blocked=isLong && !p.can_start;
          const pollingOnly=isLong && p.done===0 && phase==="submitted";
          const uploadNeeded=isLong && p.done===0 && phase==="ready";
          const existingHtml=(p.existing && p.existing.length)
            ? `<div class="rv-callout"><strong>本项目已有同一录音的转录稿</strong>：${p.existing.map(x=>`${esc(x.name)}（${esc(engineLabel(x.engine))} · ${esc(modeLabel(x.mode))}）`).join("、")}。继续转写会另存一份新稿，不会覆盖原稿；对比完成后请留意不要将两份稿件重复计入研究资料。</div>`
            : (p.repeated && !pollingOnly && !blocked
              ? "<strong>最近已转写过同一份录音。再次发送会另存新稿，可能重复计费。</strong>" : "");
          const modeSummary=modeLabel(p.mode) + (p.speaker_count ? `（预计 ${p.speaker_count} 人）` : "");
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
            actionBlock=`<div class="rv-callout">将只查询已提交的原云端任务（北京 · ${esc(p.model)}），<strong>不重新上传录音，不新增提交费用</strong>。结果地址有效 ${p.result_ttl_hours || 24} 小时。${chosen?"":"原窗口未保留本机录音句柄，成稿后可在清洗页点击「关联录音」回听。"}</div>
              <label>千问 API Key
                <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                  placeholder="${configured?"留空使用后台已配置的密钥":"用于查询原任务，不写入资料库"}" />
              </label>`;
            submitLabel="继续查询结果";
          } else if(uploadNeeded){
            const compactNote=p.upload_container==="m4a"
              ? `已在本机压缩为单声道 AAC（${formatBytes(p.upload_bytes || 0)}）以满足 1 GB 临时上传限制。`
              : `已在本机转为无元数据单声道 WAV（${formatBytes(p.upload_bytes || 0)}）。`;
            actionBlock=`<div class="rv-callout">将把整段录音副本临时上传至阿里云北京地域私有临时存储（上限 1 GB，最长保存 ${p.temp_ttl_hours || 48} 小时），再交由千问（北京）· ${esc(p.model)} 异步转写（结果地址有效 ${p.result_ttl_hours || 24} 小时）。上传与结果下载不携带模型密钥，不发送文件名、项目资料和词表。请确认有权外发。</div>
              ${p.diarization_long_warning?'<div class="rv-callout"><strong>长录音说话人分离提醒</strong>：当前录音超过 2 小时且启用了整段说话人分离，云端存在超时或失败风险；如失败可改为关闭说话人分离或使用分片转写。</div>':""}
              <small>${esc(compactNote)}</small>
              <label>千问 API Key
                <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                  placeholder="${configured?"留空使用后台已配置的密钥":"仅本次任务使用，不写入资料库"}" />
              </label>`;
            submitLabel="确认上传并整段转写";
          } else {
            actionBlock=`<div class="rv-callout">将把${p.done?"剩余片段":"所选整份录音"}分片发送至千问（北京）· ${esc(p.model)}。不发送文件名、项目资料和词表。请确认有权外发。${resume || p.done?"未收到完整答复的请求可能已计费。":""}</div>
              <label>千问 API Key
                <input type="password" name="key" autocomplete="off" spellcheck="false" ${configured?"":"required"}
                  placeholder="${configured?"留空使用后台已配置的密钥":"仅本次任务使用，不写入资料库"}" />
              </label>`;
            submitLabel="确认发送并转写";
          }
          const showEstimate=!blocked && (uploadNeeded || (!isLong && count>0));
          const detailsLines=[
            esc(p.endpoint),
            "每百万输入、输出 Token 分别按 ¥0.8、¥2.7 估算，每秒假设输入 12–20、输出 2–10 Token。未扣除免费额度，实际费用可能超出估算范围，以服务账单为准。",
          ];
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
              ${showEstimate ? `<span>预估费用</span><b>约 ¥${p.estimate.map(n=>n===0?"<0.00001":n.toFixed(5)).join(" – ¥")}</b>` : ""}
            </div>
            ${existingHtml}
            ${actionBlock}
            ${(showEstimate || (isLong && p.remote_task_id)) ? `<details><summary>服务地址与估算依据</summary><small>${detailsLines.join("<br/>")}</small></details>` : ""}
            <div class="modal-footer">${close}<button type="button" class="btn btn-secondary" data-back>返回</button>
              ${blocked ? '<button type="button" class="btn btn-secondary" data-drop-current>放弃进度</button>' : start(submitLabel)}</div>`);
          find("[data-back]").onclick=()=>{release();resume="";load();};
          const dropBtn=find("[data-drop-current]");
          if(dropBtn){
            dropBtn.onclick=async()=>{
              try{
                const item=priorItem || {job:p.job,name:p.name,engine:p.engine,remote_phase:p.remote_phase,done:p.done};
                if(await discardPending(item)){
                  release();resume="";chosen=null;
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
              const mediaFile=chosen || (jobFiles.get(p.job)?.project===project ? jobFiles.get(p.job).file : null);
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
      const tag=JSON.stringify([t.meta.project,t.meta.job]);
      if(seen.has(tag) && !t.meta.path)state.tasks.dismissed.add(t.task_id);
      seen.add(tag);
      const record=files.get(t.task_id);
      if(record && t.meta.path)Object.assign(record,{path:t.meta.path,digest:t.meta.digest});
    }
  }
  function buttons(t){
    const running=t.status==="running";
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
    const {project,path,job}=t.meta;
    btn.disabled=true;
    try{
      if(t.status==="running"){
        await post("stop",{project,task_id:t.task_id});
        return await refreshTasksOnce();
      }
      showNotificationCenter(false);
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
      <span class="review-caption">用于千问分片转写与整段转写。与文字清洗的模型设置分开。</span>
      <label>业务空间 ID<input name="workspace" maxlength="63" autocomplete="off" required spellcheck="false" placeholder="千问 AI 平台的北京地域业务空间 ID"></label>
      <label>千问 API Key<input type="password" name="key" autocomplete="off" maxlength="512" required spellcheck="false" placeholder="输入同一业务空间的密钥"></label>
      <small>只保留在当前资料库的后台内存中，重启后台或切换资料库后清除。保存时不联网。开始转写前会单独确认录音范围和费用。</small>
      <div role="status">正在读取本机设置…</div>
      <div class="modal-footer">
        <button class="btn btn-ghost" type="button" data-clear hidden>清除本次密钥</button>
        <button class="btn btn-secondary" type="button" data-open>去录音转写</button>
        <button class="btn btn-primary" type="submit" disabled>保存到本次后台</button>
      </div></form>`;
    const form=pane.querySelector("form"),save=form.querySelector('[type="submit"]');
    const clear=form.querySelector("[data-clear]"),status=form.querySelector('[role="status"]');
    const go=form.querySelector("[data-open]");
    async function apply(body){
      save.disabled=clear.disabled=go.disabled=true;
      form.querySelector(".field-issue")?.remove();
      try{
        const data=await post(body?"configure":"settings",body || {});
        if(!form.isConnected)return;
        form.elements.workspace.value=data.workspace;
        form.elements.key.value="";
        form.elements.key.placeholder=data.key_configured?"已配置，填写新密钥可替换":"输入同一业务空间的密钥";
        clear.hidden=!data.session;
        status.textContent=data.session?"已保存至本次后台，尚未联网验证。":data.key_configured?"已设置后台环境密钥。":"尚未配置。也可以在转写确认页只为这次任务填写。";
      }catch(err){status.textContent="";fieldIssue(form,err);}
      finally{save.disabled=clear.disabled=go.disabled=false;}
    }
    form.onsubmit=e=>{
      e.preventDefault();
      apply({workspace:form.elements.workspace.value.trim(),key:form.elements.key.value});
    };
    clear.onclick=()=>apply({clear:true});
    go.onclick=()=>{
      if(form.elements.key.value)return fieldIssue(form,new StudioProblem("请先保存已填写的密钥，或清空输入框再继续。"));
      if(!state.overview?.primary?.projects?.some(p=>!p.read_only && p.project===state.selectedProject))
        return fieldIssue(form,new StudioProblem("请先在左侧一手资料库选择可写项目。"));
      closeModal();switchView("cleaning");open(state.selectedProject);
    };
    await apply();
  }
  window.TranscriptionUI={buttons,action,snapshot,settings,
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
