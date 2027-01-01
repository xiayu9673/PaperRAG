"""Exercise the v2 Studio using only fabricated transcript/recording data."""
import os
from pathlib import Path
import wave
import re

import httpx
from unittest.mock import patch

from playwright.sync_api import expect
from tests.browser_menus import monitor_audio_transfers, review_action, turn_action
from tests.browser_research_e2e import main
from paper_rag.config import set_llm_config


def screenshot(page, name):
    if directory := os.environ.get("PAPER_REVIEW_SHOTS"):
        page.screenshot(path=str(Path(directory) / (name+".png")))


async def fake_reader(agent, port, prompt, ready, report, choice):
    ready.set_result("")
    auth = {"task_id": re.search(r"task_id=([a-zA-Z0-9_-]+)", prompt)[1], "session": "z"*40}
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
        async def call(tool, **payload):
            answer = await client.post("/api/review/bridge", json=dict(**auth, tool=tool, **payload))
            answer.raise_for_status()
            return answer.json()
        state = await call("claim_review_task", code=re.search(r"code=([a-zA-Z0-9_-]+)", prompt)[1])
        for n in range(state["total"]):
            batch = await call("get_review_batch")
            assert 'type="verify"' in batch["instructions"]
            seg = batch["segments"][0]
            items = [dict(segment_id=seg["segment_id"], type="verify", original=seg["text"], start=0,
                          target="corrected", suggestion="试点政策 施行时间", reason="政策时间")] if not n else []
            if not n:
                items.append(dict(segment_id=seg["segment_id"], type="listen", original=seg["text"],
                                  start=0, target="corrected", suggestion="回听开头的提问", reason="模拟回听建议"))
            await call("submit_review_proposals", batch_id=n+1, proposals=items)
        await call("finish_review_task")
        report({"input_tokens": 3210, "output_tokens": 123, "cache_tokens": 2000})


def check_notification_layout(page):
    loc = page.locator
    expect(loc("#review-jobs")).to_have_count(0)
    for selector in ("#task-dock", "#toast-container"):
        expect(loc("#notification-center "+selector)).to_have_count(1)
        expect(loc(selector)).to_be_hidden()
        assert loc(selector).evaluate("el => getComputedStyle(el).position !== 'fixed'")
    page.evaluate("document.fonts.ready")
    page.evaluate("""() => {
      toast("本机校对模拟出错", "error", 50);
      setClientTaskState("check-error", {title:"模拟上传失败", kind:"upload", status:"error",
        stage_label:"上传失败", error:"模拟错误", show_in_dock:true});
      toast("正常消息", "success", 50);
    }""")
    expect(loc("#notification-label")).to_have_text("需处理")
    for width in (850, 940, 1024, 1360):
        page.set_viewport_size({"width":width,"height":680})
        assert loc(".brand-title").evaluate("el=>el.scrollWidth<=el.clientWidth+1"),width
        assert loc(".notification-icon").evaluate("""el=>{
            const icon=el.getBoundingClientRect(), dot=getComputedStyle(el,"::after");
            const label=document.querySelector("#notification-label").getBoundingClientRect();
            return parseFloat(dot.width)>0 && icon.right-parseFloat(dot.right)<label.left;
        }"""),width
        buttons = loc(".footer-actions button")
        expect(buttons).to_have_count(2)
        boxes = buttons.evaluate_all("""buttons => buttons.map(b => {
          const r=b.getBoundingClientRect(), label=b.querySelector('.footer-control-label');
          const text=label.getBoundingClientRect();
          return {width:r.width,top:r.top,bottom:r.bottom,left:r.left,right:r.right,
            fits:label.scrollWidth<=label.clientWidth+1 && text.left>=r.left && text.right<=r.right
              && text.height<=r.height && b.scrollWidth<=b.clientWidth+1};
        })""")
        a,b=boxes
        assert abs(a["width"]-b["width"])<=1 and a["top"]==b["top"], (width,boxes)
        assert 0<=a["left"]<a["right"]<=b["left"]<b["right"]<=width and b["bottom"]<=680
        assert a["fits"] and b["fits"],(width,boxes)
        loc("#btn-notifications").click()
        panel=loc("#notification-center")
        expect(panel).to_be_visible()
        assert panel.evaluate("""el=>{
            const r=el.getBoundingClientRect(), feed=el.querySelector('.notification-feed');
            return r.left>=0 && r.top>=0 && r.right<=innerWidth &&
              r.bottom<=document.querySelector('#btn-notifications').getBoundingClientRect().top &&
              feed.scrollWidth<=feed.clientWidth+1;
        }""")
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
    loc("#btn-notifications").click()
    loc("#btn-task-clear").click()
    expect(loc("#toast-container .toast.error")).to_have_count(1)
    expect(loc("#toast-container .toast.success")).to_have_count(0)
    loc("[data-task-id=check-error] [data-dismiss-problem]").click()
    expect(loc("#notification-label")).to_have_text("需处理")
    loc(".toast.error button").click()
    expect(loc("#notification-label")).to_have_text("通知中心")
    page.keyboard.press("Escape")
    print("PASS: title, footer buttons and alert marker at 850/940/1024/1360, bulk clear preserves errors",flush=True)


def exercise(page, engine, base, requests):
    project = engine.config.primary_dir / "default"
    sample = project / "访谈 03 · 河道维护.txt"
    sample.write_text(
        "说话人 1 00:00:01\n最早在哪个村试点？当时是谁在协调？\n"
        "说话人 2 00:00:05\n最早是在青何村。具体时间我记不太清，好像是前年雨季前后。\n"
        "说话人 1 00:00:14\n那时已经有了固定的排班表吗？\n"
        "说话人 2 00:00:20\n嗯。\n"
        "说话人 1 00:00:23\n那后来排班是怎么定下来的？\n"
        "说话人 2 00:00:28\n最初是水利站负责。后来，不对，是到第二年才交给村里的。", encoding="utf-8")
    raw = sample.read_bytes()
    assert not engine.sync_primary().errors
    set_llm_config(engine.config.config_path, provider="openai_compatible", model="demo",
                   base_url="https://example.test/v1", api_key="synthetic-demo")
    loc = page.locator
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.set_viewport_size({"width": 1440, "height": 886})
    bindings, uploads = monitor_audio_transfers(page, base)
    page.goto(base, wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    loc(f'#review-files [data-file="{sample.name}"]').click()
    expect(loc(".rv-turn")).to_have_count(6)
    loc("#review-glossary").click()
    loc("#review-canonical").fill("青河村")
    loc("#review-alias").fill("青何村")
    loc("#review-term-kind").select_option("地名")
    loc("#review-reason").fill("与本项目的试点公示核对")
    loc("#review-term-save").click()
    expect(loc(".rv-terms")).to_contain_text("青河村")
    page.keyboard.press("Escape")
    review_action(page, "start")
    expect(loc(".rv-options label")).to_have_text(["智能助手", "本机检查", "外部 API"])
    expect(loc("[name=review-method][value=local]")).to_be_checked()
    expect(loc("#review-preview")).to_have_text("开始检查")
    loc("[name=review-method][value=agent]").check()
    expect(loc("#review-agent")).to_be_visible()
    expect(loc("#review-preview")).to_have_text("预览清洗范围")
    loc("[name=review-method][value=api]").check()
    expect(loc("#review-price-info")).to_contain_text("单价")
    expect(loc("#review-preview")).to_be_disabled()
    loc("[name=review-method][value=local]").check()
    loc("#review-preview").click()
    expect(loc(".rv-diff")).to_contain_text("青河村")
    assert not requests
    # Exercise the real disk-backed File/Blob seek path for long recordings.
    recording = engine.config.config_path.parent / "合成访谈.wav"
    with wave.open(str(recording), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(1)
        wav.setframerate(8000)
        wav.writeframes(bytes([128])*8000*3650)
    loc("#review-audio-file").set_input_files(recording)
    audio = loc("#review-audio")
    expect(loc("#review-play")).to_be_visible()
    loc(".rv-turn [data-play]").nth(1).click()
    def playback_ready():
        page.wait_for_function("""() => {
            const a = document.querySelector('#review-audio');
            return !a.paused && !a.seeking && a.readyState >= 2 && a.currentTime > 5.1 && a.currentTime < 10;
        }""", polling=50)

    playback_ready()
    loc("#review-play").click()
    assert 4.8 <= audio.evaluate("el=>el.currentTime") < 10
    assert audio.evaluate("el=>el.src").startswith("blob:")
    loc("#review-rate").select_option("1.5")
    assert audio.evaluate("el=>el.playbackRate") == 1.5
    loc("#review-ahead").click()
    page.wait_for_function("() => !document.querySelector('#review-audio').seeking")
    assert 9.8 <= audio.evaluate("el=>el.currentTime") < 15
    loc("#review-back").click()
    page.wait_for_function("() => !document.querySelector('#review-audio').seeking")
    loc("#review-repeat").click()
    expect(loc("#review-repeat")).to_have_attribute("aria-pressed", "true")
    playback_ready()
    # Verify that the next turn is actually excluded, not just a toggled button.
    audio.evaluate("a => { a.currentTime = 13.93; }")
    playback_ready()
    loc("#review-repeat").click()
    loc("#review-play").click()
    assert len(bindings) == 1 and not uploads
    screenshot(page,"校对工作台")
    print("PASS: single-file scope, pricing gate, 60-minute WAV playback, seek, rate and loop with local binding only", flush=True)

    page.set_viewport_size({"width":1024,"height":768})
    loc(".rv-proposal").first.evaluate("""el=>{
        const note=el.querySelector(".rv-footnote")||document.createElement("div");
        note.className="rv-footnote";note.textContent="长篇政策出处".repeat(250);
        el.appendChild(note);
    }""")
    assert loc(".rv-proposal .rv-footnote").last.evaluate("e=>e.scrollHeight>e.clientHeight && e.clientHeight>0")
    expect(loc("#review-queue [data-decision=approved]")).to_be_in_viewport(ratio=1)
    screenshot(page,"长引用与核对操作")
    loc("#review-queue [data-decision=approved]").click()
    expect(loc("#review-queue")).to_be_hidden()
    loc("[data-view-mode=corrected]").click()
    expect(loc(".rv-body").nth(1)).to_contain_text("青河村")
    expect(loc(".rv-turn").nth(3).locator(".rv-body").first).to_have_text("嗯。")
    loc(".rv-turn [data-check]").nth(1).click()
    expect(loc(".rv-verified").first).to_be_visible()
    loc("#review-confirm").click()
    loc("dialog.action-dialog").get_by_text("确认使用校对稿").click()
    expect(loc("#review-confirm")).to_have_text("退回原稿")
    loc("#nav-search").click()
    loc('#search-kb-toggle [data-kb=primary]').click()
    loc("#search-exact").fill("青河村")
    loc("#btn-run-search").click()
    loc(".hit-card").get_by_text("查看校对稿").first.click()
    expect(loc(".matched-passage mark")).to_have_text("青河村")
    loc(".original-comparison summary").click()
    expect(loc(".original-comparison")).to_contain_text("青何村")
    loc(".copy-passage").click()
    page.wait_for_function("""async()=> {
        const text = await navigator.clipboard.readText();
        return text.includes('忠实校对稿') && text.includes('青河村');
    }""")
    loc(".copy-original").click()
    page.wait_for_function("""async()=> {
        const text = await navigator.clipboard.readText();
        return text.includes('原始转录稿') && text.includes('青何村');
    }""")
    screenshot(page,"检索与原稿对照")
    loc(".check-recording").click()
    expect(loc(".rv-turn.rv-active")).to_contain_text("青河村")
    expect(loc("#review-play")).to_be_visible()
    print("PASS: publish, corrected retrieval, both citations, exact turn and local recording restored", flush=True)
    check_notification_layout(page)
    page.set_viewport_size({"width": 1024,"height": 768})
    review_action(page, "history")
    loc("[data-record]").first.click()
    expect(loc(".rv-records")).to_contain_text("本机检查完成")
    page.keyboard.press("Escape")
    catalog=[dict(model="test-small",efforts=["low"],default="low"),
             dict(model="test-large",efforts=["medium","high"],default="medium")]
    with patch("paper_rag.review_agent._cli",return_value="mock"), patch(
            "paper_rag.review_agent.codex_models",return_value=catalog):
        review_action(page, "start")
        loc("[name=review-method][value=agent]").check()
        loc("#review-launch").check()
        expect(loc("#review-web")).not_to_be_checked()
        expect(loc("#review-effort")).to_have_value("low")
        loc("#review-model").select_option("test-large")
        expect(loc("#review-effort")).to_have_value("medium")
        loc("#review-effort").select_option("high")
        loc("#review-web").check()
        expect(loc("#review-queries")).to_be_empty()
        loc("#review-public summary").click()
        loc("#review-queries").fill("中华人民共和国民法典 施行日期")
        screenshot(page,"模型与联网核验")
        loc("#review-preview").click()
        expect(loc(".rv-preview")).to_contain_text("test-large")
        expect(loc(".rv-preview")).to_contain_text("test-large · 高")
        expect(loc(".rv-preview")).to_contain_text("民法典")
        assert not requests and not uploads
        page.keyboard.press("Escape")
    print("PASS: local execution log, linked Codex choices and explicit public-only preview, cancel without sending",flush=True)
    sent = []
    async def fake_search(q, choice, on_search, on_usage):
        sent.append(q)
        on_search()
        return dict(status="source", title="模拟政策公告", quote="测试短引", conclusion="待核对",
                    url="https://www.gov.cn/example")
    with patch("paper_rag.review_agent._cli",return_value="mock"), patch(
            "paper_rag.review_agent.codex_models",return_value=catalog), patch(
            "paper_rag.review_agent.launch",fake_reader), patch("paper_rag.review_web.verify",fake_search):
        review_action(page, "start")
        loc("[name=review-method][value=agent]").check()
        loc("#review-launch").check()
        loc("#review-web").check()
        loc("#review-preview").click()
        expect(loc(".rv-preview")).to_contain_text("仅识别候选")
        loc("#review-send").click()
        expect(loc("#review-history")).to_contain_text("待确认", timeout=12000)
        assert not sent
        # Use real task events and persisted job status from the simulated assistant.
        loc("#nav-dashboard").click()
        loc("#btn-notifications").click()
        receipt=loc("#notification-center .review-job")
        expect(receipt).to_have_count(1)
        expect(receipt).to_contain_text("新增 1 条建议")
        expect(receipt).to_contain_text("2/2 批")
        receipt.locator("summary").click()
        expect(receipt.locator("details .review-caption")).to_contain_text("输入 3210 / 输出 123 / 缓存 2000")
        page.keyboard.press("Escape")
        page.reload(wait_until="domcontentloaded")
        loc("#btn-notifications").click()
        expect(receipt).to_have_count(1)
        expect(receipt).to_contain_text("Codex")
        receipt.locator("summary").click()
        expect(receipt.locator("details .review-caption")).to_contain_text("输入 3210 / 输出 123 / 缓存 2000")
        expect(loc("#notification-label")).to_have_text("通知中心")
        screenshot(page,"通知中心用量回看")
        receipt.locator("[data-review-open]").click()
        expect(loc("#notification-center")).to_be_hidden()
        expect(loc("#review-history")).to_contain_text("待确认")
        print("PASS: review progress, proposals and reported usage survive navigation and reload without duplicate cards",flush=True)
        review_action(page, "history")
        loc("[data-record]").first.click()
        loc("[data-check-items]").click()
        expect(loc("[data-pick]")).not_to_be_checked()
        expect(loc(".rv-candidates")).to_contain_text("最早在哪个村")
        expect(loc("[data-web-preview]")).to_be_disabled()
        loc("[data-keywords]").fill("试点政策 实施范围")
        loc("[data-pick]").check()
        screenshot(page,"核验候选")
        loc("[data-web-preview]").click()
        expect(loc(".rv-web-terms")).to_have_text("试点政策 实施范围")
        assert "最早在哪个村" not in loc(".rv-form").inner_text() and not sent
        loc("[data-edit-queries]").click()
        expect(loc("[data-keywords]")).to_have_value("试点政策 实施范围")
        loc("[data-web-preview]").click()
        assert not sent
        loc("#review-search-send").click()
        expect(loc("#review-search-send")).to_have_count(0)
        page.wait_for_function("() => !document.querySelector('#review-history').textContent.includes('待确认')")
        review_action(page, "history")
        loc("[data-record]").first.click()
        expect(loc(".rv-records")).to_contain_text("模拟政策公告")
        assert sent == ["试点政策 实施范围"]
        page.keyboard.press("Escape")
    print("PASS: unfilled automatic discovery, local evidence, no search before separate approval, edited words only",flush=True)
    review_action(page, "start")
    loc("[name=review-method][value=agent]").check()
    loc("#review-agent").select_option("workbuddy")
    expect(loc("#review-launch")).to_be_disabled()
    loc("#review-preview").click()
    expect(loc(".rv-preview")).to_contain_text("WorkBuddy")
    expect(loc(".rv-form")).to_contain_text("不会发送原始录音")
    screenshot(page,"助手授权")
    loc("#review-send").click()
    expect(loc("#review-instruction")).to_be_visible()
    prompt = loc("#review-instruction").input_value()
    assert "claim_review_task" in prompt and "青河村" not in prompt and sample.name not in prompt
    page.keyboard.press("Escape")
    expect(loc("#notification-center")).to_be_hidden()
    loc("#btn-notifications").click()
    cards = loc("#notification-center .review-job")
    expect(cards.filter(has_text="Codex")).to_contain_text("已完成")
    card = cards.filter(has_text="WorkBuddy")
    expect(card).to_contain_text("WorkBuddy")
    # Clearing past notifications must leave the running grant and stored evidence intact.
    def evidence():
        response=page.request.post(base+"/api/review/job_history",headers={"Origin":base},data={"project":"default"})
        assert response.ok
        jobs=response.json()["jobs"]
        suggestions=engine.studio_store.list_cleaning_proposals(project="default",relative_path=sample.name)
        return [(j["id"],j["status"],j["added"]) for j in jobs],suggestions
    before=evidence()
    assert any(j[1]=="running" for j in before[0]) and any(j[1]=="done" and j[2] for j in before[0])
    assert any(r["status"]=="pending" and r["created_by"]=="agent" for r in before[1])
    expect(cards).to_have_count(2)
    expect(cards.first).to_contain_text("WorkBuddy")
    expect(loc("#review-jobs")).to_have_count(0)
    loc("#btn-task-clear").click()
    expect(cards).to_have_count(1)
    expect(card).to_contain_text("进行中")
    expect(loc("#toast-container .toast")).to_have_count(0)
    assert page.evaluate("async () => Boolean(await refreshTasksOnce())")
    expect(cards).to_have_count(1)
    assert evidence()==before
    card.locator("[data-stop]").click()
    expect(card).to_contain_text("已停止")
    assert any(j[1]=="stopped" for j in evidence()[0])
    assert evidence()[1]==before[1]
    print("PASS: clearing finished notifications preserves active tasks, pending suggestions and history, stop remains available",flush=True)
    page.keyboard.press("Escape")
    expect(loc("#notification-center")).to_be_hidden()
    assert len(bindings) == 1 and not requests and not uploads
    assert sample.read_bytes() == raw
    print("PASS: agent handoff, scope consent and immediate revocation without extra price prompts", flush=True)


def exercise_archive(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    source = root / "示例访谈.txt"
    raw = "说话人 1 00:00:01\n水利建设补贴是怎么定的？".encode()
    source.write_bytes(raw)
    policy = root / "03_政策与档案/文件/项目公告.md"
    policy.parent.mkdir(parents=True)
    policy.write_text("公告原件：水利建设补贴按项目申报，核对凭证。", encoding="utf-8")
    (root / "01_访谈转录").mkdir(exist_ok=True)
    assert not engine.sync_primary().errors
    page.goto(base, wait_until="domcontentloaded")
    loc=page.locator
    loc("#nav-cleaning").click()
    loc('#review-files [data-file="示例访谈.txt"]').click()
    expect(loc('#review-files [data-file*="政策与档案"]')).to_have_count(0)
    review_action(page, "classify")
    expect(loc('[name=target_sub_kb]')).to_have_value("01_访谈转录")
    loc("#btn-move-file-submit").click()
    expect(loc('#review-files [data-file="01_访谈转录/示例访谈.txt"]')).to_have_attribute("aria-pressed","true")
    assert (root/"01_访谈转录/示例访谈.txt").read_bytes()==raw and not source.exists()
    assert page.evaluate("prepareStudioReload()")
    page.reload(wait_until="domcontentloaded")
    expect(loc('#review-files [data-file="01_访谈转录/示例访谈.txt"]')).to_have_attribute("aria-pressed","true")
    assert page.evaluate("history.state") is None
    turn_action(loc(".rv-turn").first, "evidence")
    loc(".rv-form [name=query]").fill("水利建设补贴")
    loc(".rv-form [type=submit]").click()
    expect(loc(".rv-evidence article").first).to_contain_text("已核验 · 政策与档案")
    page.keyboard.press("Escape")
    review_action(page, "start")
    expect(loc(".batch-list")).not_to_contain_text("项目公告")
    expect(loc(".batch-list")).not_to_contain_text("01_访谈转录")
    expect(loc(".batch-list")).to_contain_text("访谈转录 / 示例访谈.txt")
    loc("[name=review-method][value=agent]").check()
    loc('#review-agent').select_option("workbuddy")
    expect(loc("[name=include_policy]")).not_to_be_checked()
    loc("[name=include_policy]").check()
    loc("#review-preview").click()
    expect(loc(".rv-policy-preview")).to_contain_text("核对凭证")
    loc(".rv-policy-preview summary").click()
    screenshot(page,"核对档案摘录")
    page.keyboard.press("Escape")
    loc("#review-glossary").click()
    with page.expect_file_chooser() as chooser:
        loc("#review-term-import").click()
    chooser.value.set_files([])
    page.keyboard.press("Escape")
    review_action(page, "import")
    note = dict(name="村务观察.md",mimeType="text/markdown",buffer="# 田野笔记\n现场观察。".encode())
    talk = dict(name="新访谈.txt",mimeType="text/plain",buffer=raw)
    loc("#review-upload").set_input_files([talk,note])
    expect(loc("[data-material-row]")).to_have_count(2)
    assert loc("[data-policy-note]").first.evaluate("""el=>{
        const ref=document.createElement("span"); ref.style.color="var(--warn)";
        el.appendChild(ref);const valid=getComputedStyle(ref).color===getComputedStyle(el).color;
        ref.remove();return valid;
    }""")
    expect(loc("[data-material-kind]").first).to_have_value("")
    expect(loc("#confirm-material-import")).to_be_disabled()
    expect(loc("[data-material-kind]").last).to_have_value("fieldnote")
    loc("[data-material-kind]").first.select_option("interview")
    expect(loc("#review-upload-folder")).to_have_value("01_访谈转录")
    expect(loc("#review-upload-folder")).not_to_contain_text("政策与档案")
    assert not (root/"02_田野笔记").exists()
    screenshot(page,"本机识别与确认")
    page.keyboard.press("Escape")
    assert not (root/"01_访谈转录/新访谈.txt").exists()
    review_action(page, "import")
    loc("#review-upload").set_input_files([talk,note])
    loc("[data-material-kind]").first.select_option("interview")
    loc("#confirm-material-import").click()
    expect(loc('#review-files [data-file="01_访谈转录/新访谈.txt"]')).to_have_attribute("aria-pressed","true")
    expect(loc('#review-files [data-file*="村务观察"]')).to_have_count(0)
    assert (root/"02_田野笔记/村务观察.md").read_bytes()==note["buffer"]
    loc('#primary-tree [data-sub="02_田野笔记"]').click()
    loc("#file-upload-input").set_input_files(dict(name="示例村案例分析报告.md", mimeType="text/markdown",
        buffer="治理如何转型？\n现状：修路。\n做法：集资。\n现状：路灯老旧。\n建议：维护。".encode()))
    expect(loc("[data-material-kind]")).to_have_value("report")
    expect(loc("[data-material-folder]")).to_have_value("02_田野笔记")
    loc("[data-material-kind]").select_option("other")
    expect(loc(".material-recommendation")).to_have_text("已手动选择「其他材料」")
    expect(loc("[data-material-reason]")).to_be_hidden()
    expect(loc("[data-material-folder]")).to_have_value("02_田野笔记")
    loc("[data-material-folder]").select_option("")
    loc("[data-material-kind]").select_option("fieldnote")
    expect(loc("[data-material-folder]")).to_have_value("")
    page.keyboard.press("Escape")
    assert not (root/"02_田野笔记/示例村案例分析报告.md").exists()
    loc('#primary-tree [data-sub=""]').click()
    loc("#file-upload-input").set_input_files(dict(name="对话.txt",mimeType="text/plain",
        buffer="说话人 1 00:00:01\n是哪天？\n说话人 2 00:00:06\n嗯，我记得是昨天。".encode()))
    expect(loc("[data-material-kind]")).to_have_value("interview")
    expect(loc("[data-material-folder]")).to_have_value("01_访谈转录")
    loc("[data-material-kind]").select_option("other")
    loc("#confirm-material-import").click()
    row=loc('tr[data-rel="对话.txt"]')
    expect(row).to_contain_text("其他材料")
    row.locator(".act-move").click()
    expect(loc("[name=material_kind]")).to_have_value("other")
    loc("[data-reclassify]").click()
    expect(loc("[name=material_kind]")).to_have_value("interview")
    expect(loc("[data-recognition]")).to_contain_text("递增时间码")
    loc("[name=target_sub_kb]").select_option("01_访谈转录")
    loc("#btn-move-file-submit").click()
    expect(loc('tr[data-rel="01_访谈转录/对话.txt"]')).to_contain_text("访谈转录")
    print("PASS: local detection, batch cancellation, explicit override and reclassification",flush=True)
    loc('#primary-tree [data-sub="__root__"]').click()
    expect(loc("#primary-upload-target")).to_have_count(0)
    expect(loc("#upload-dropzone")).to_be_visible()
    expect(loc(".act-classify")).to_have_count(0)
    loc(".act-move").first.click()
    expect(loc('[name=target_sub_kb]')).to_have_value("01_访谈转录")
    page.keyboard.press("Escape")
    loc('#primary-tree [data-sub="03_政策与档案"]').click()
    loc('tr[data-rel*="项目公告"]').first.click()
    expect(loc("#ann-clean-status")).to_be_disabled()
    expect(loc("#ann-clean-status")).to_have_value("verified")
    expect(loc("#btn-drawer-clean")).to_be_hidden()
    assert not requests
    print("PASS: interview destination, manual move, policy exclusion, local evidence priority and explicit preview",flush=True)


def exercise_edits(page, engine, base, requests):
    from paper_rag.review_core import ReviewCore
    root=engine.config.primary_dir/"default"
    first=root/"校对演示.txt"
    second=root/"其他访谈.txt"
    first.write_text("说话人 1 00:04:00\n在青何村还是青何村？\n说话人 2 00:05:00\n青何村。", encoding="utf8")
    second.write_text("采访者：您也去过青何村吗？", encoding="utf8")
    raw=[f.read_bytes() for f in (first,second)]
    assert not engine.sync_primary().errors
    core=ReviewCore(engine)
    def read(f):
        return core.handle("open",dict(project="default",rel_path=f.name))
    read(second)
    state=read(first)
    core.add_proposals("default",first.name,state["version"],[dict(segment_id=state["segments"][0]["id"],
        original="青何村",start=1,type="listen",target="corrected",suggestion="",reason="请核对地名")],"agent")
    loc=page.locator
    page.set_viewport_size({"width":1280,"height":830})
    page.goto(base,wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    loc('#review-files [data-file="校对演示.txt"]').click()
    expect(loc(".rv-diff")).to_contain_text("请先回听核实")
    loc("[data-direct-proposal]").click()
    expect(loc("#review-direct-text")).to_have_value("青何村")
    loc("#review-direct-text").fill("青河村")
    loc(".rv-form [data-save-term][value=project]").check()
    screenshot(page,"回听后直接修正")
    loc("#review-direct-next").click()
    expect(loc(".rv-body").first).to_have_text("在青河村还是青何村？")
    expect(loc(".rv-edit-saved")).to_contain_text("新增 1 条词条")
    loc("[data-repeat-saved]").click()
    expect(loc("#review-reach")).to_have_value("file")
    page.keyboard.press("Escape")
    loc("#review-toggle-queue").click()
    loc("#review-status").select_option("approved")
    loc("[data-same]").click()
    loc("#review-reach").select_option("project")
    loc("#review-direct-next").click()
    expect(loc("[data-match]")).to_have_count(4)
    expect(loc("[data-match]:disabled")).to_have_count(1)
    expect(loc("[data-match]:checked")).to_have_count(0)
    # Saved proper names require explicit choices even in manual cross-file reuse.
    expect(loc("[data-check-all]")).to_have_count(0)
    loc("[data-match]").nth(1).check()
    loc("[data-match]").nth(3).check()
    expect(loc("[data-picked]")).to_contain_text("已选 2 处 · 2 份")
    screenshot(page,"跨稿逐处预览")
    assert read(second)["segments"][0]["corrected"]=="您也去过青何村吗？"
    loc("#review-bulk-apply").click()
    expect(loc(".rv-edit-saved")).to_contain_text("已修改 2 份")
    assert read(second)["segments"][0]["corrected"]=="您也去过青河村吗？"
    assert read(first)["segments"][1]["corrected"]=="青何村。"
    loc("[data-undo-group]").click()
    loc("dialog.action-dialog").get_by_text("撤销修改",exact=True).click()
    expect(loc(".rv-edit-saved")).to_have_count(0)
    assert read(second)["pending"] == 0
    assert read(second)["segments"][0]["corrected"]=="您也去过青何村吗？"
    loc("#review-glossary").click()
    expect(loc(".rv-terms")).to_contain_text("本项目")
    loc("[data-reuse]").first.click()
    loc("#review-term-scope").select_option("global")
    loc("#review-term-save").click()
    expect(loc(".rv-terms")).to_contain_text("全局通用")
    loc("#review-term-filter").select_option("")
    expect(loc(".rv-terms [data-delete]")).to_have_count(2)
    screenshot(page,"分层词表")
    page.keyboard.press("Escape")
    # Select the second occurrence in a corrected view containing an earlier edit.
    loc('[data-view-mode="corrected"]').click()
    loc(".rv-body").first.evaluate("""el=>{
      const sel=getSelection(), i=el.textContent.lastIndexOf('青何村');
      if(i<0)throw Error('missing second match');
      const r=document.createRange();
      r.setStart(el.firstChild,i);r.setEnd(el.firstChild,i+3);
      sel.removeAllRanges();sel.addRange(r);
    }""")
    loc(".rv-edit-selection").click()
    loc("#review-direct-text").fill("青合古村")
    loc("#review-direct-next").click()
    expect(loc(".rv-body").first).to_have_text("在青河村还是青合古村？")
    loc(".rv-turn [data-direct]").first.click()
    loc("#review-direct-text").fill("去青河村还是青合古村？")
    loc("#review-direct-next").click()
    expect(loc(".rv-body").first).to_have_text("去青河村还是青合古村？")
    loc('[data-view-mode="original"]').click()
    expect(loc(".rv-body").first).to_have_text("在青何村还是青何村？")
    # Accept a modified assistant recommendation and save its *final* spelling only in this file.
    core.add_proposals("default",first.name,state["version"],[dict(segment_id=state["segments"][1]["id"],
        original="青何村",start=0,type="entity",target="corrected",suggestion="青河村",reason="模拟建议")],"agent")
    loc('#review-files [data-file="校对演示.txt"]').click()
    expect(loc(".rv-proposal")).to_contain_text("模拟建议")
    loc('#review-queue [data-save-term][value=file]').check()
    loc("[data-adjust]").click()
    expect(loc('.rv-form [data-save-term][value=file]')).to_be_checked()
    loc(".rv-form [name=suggestion]").fill("清河村")
    loc(".rv-form [type=submit]").click()
    expect(loc(".rv-form")).to_have_count(0)
    loc("#review-glossary").click()
    loc("#review-term-filter").select_option("file")
    expect(loc(".rv-terms")).to_contain_text("清河村")
    assert raw==[f.read_bytes() for f in (first,second)] and not requests
    print("PASS: direct listening correction, manual selection, project preview, selective approval, group undo and glossary reuse",flush=True)
    page.keyboard.press("Escape")
    loc('#primary-tree [data-sub=""]').click()
    row=loc('tr[data-rel="校对演示.txt"]')
    original_state=read(first)
    row.locator(".act-trash").click()
    dialog=loc("dialog.action-dialog")
    expect(dialog).to_contain_text("单稿词条")
    expect(dialog).to_contain_text("原项目原位置")
    dialog.locator("[value=cancel]").click()
    assert first.exists() and read(first)==original_state
    recovered=engine.config.config_path.parent/"temporary-trash.txt"
    def simulate_trash(path, **kwargs):
        return path.replace(recovered)
    with patch("paper_rag.web_server.move_to_macos_trash",simulate_trash):
        row.locator(".act-trash").click()
        with page.expect_response("**/api/file/trash") as response:
            dialog.locator("[value=ok]").click()
        assert response.value.ok
    expect(row).to_have_count(0)
    assert not first.exists() and recovered.read_bytes()==raw[0]
    recovered.replace(first)
    loc("#btn-sync-all").click()
    expect(row).to_be_visible(timeout=15000)
    assert read(first)==original_state
    assert any(t["scope"]=="file" and t["canonical"]=="清河村"
               for t in core.handle("terms",dict(project="default",rel_path=first.name))["terms"])
    print("PASS: transcript trash disclosure, cancel, restore original, sync and recover review history",flush=True)


if __name__ == "__main__":
    main(exercise)
    main(exercise_archive)
    main(exercise_edits)
