"""Release checks for transcript playback, review settings, scope switching and scan citations."""
import json
import re
import wave
from threading import Event
from pathlib import Path
import os

import pymupdf
from playwright.sync_api import expect
from tests.browser_menus import turn_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir/"default"
    p2 = engine.config.primary_dir/"第二项目"
    p2.mkdir()
    (p2/"材料.txt").write_text("访谈样本乙", encoding="utf8")
    source = root/"无时码.txt"
    raw = "问：开始时间是哪年？\n答：访谈样本甲在去年。\n问：之后呢？".encode()
    source.write_bytes(raw)
    (root/"字幕.srt").write_text("1\n00:00:02,000 --> 00:00:04,000\n甲：春季回访。\n", encoding="utf8")
    (root/"字幕.vtt").write_text("WEBVTT\n\n00:03.000 --> 00:06.000\n<v 乙>夏季回访。\n", encoding="utf8")
    (root/"访谈.json").write_text(json.dumps({"segments":[dict(start=1200,end=1204,text="新村水库访问")]}), encoding="utf8")
    (root/"聊天.json").write_text(json.dumps([dict(role="user",content="不应显示")]),encoding="utf8")
    pdf = engine.config.theory_dir/"水库档案.pdf"
    with pymupdf.open() as doc:
        for line in ("Westbank dam on a map, page one.", "Westbank dam archive in the field.", "Other records dated 1999."):
            doc.new_page().insert_text((30,50),line)
        doc.save(pdf)
    pdf.with_suffix(".oxr.md").write_text(
        "# 水库档案\n\n## [原书页码 p.30-32 | PDF p.1-3]\n\nWestbank dam archive in the field.",encoding="utf8")
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    audio = root.parent.parent/"回听.wav"
    with wave.open(str(audio),"wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(8000)
        w.writeframes(bytes([128])*8000*50)
    page.context.grant_permissions(["clipboard-write","clipboard-read"])
    loc = page.locator
    page.goto(base,wait_until="domcontentloaded")
    for width,height in [(1360,900),(1024,820),(940,820),(850,760)]:
        page.set_viewport_size({"width":width,"height":height})
        for view in ("dashboard","search","cleaning"):
            loc("#nav-"+view).click()
            expect(loc("#view-"+view)).to_be_visible()
            if view=="cleaning":
                expect(loc("#review-start")).to_be_enabled()
            sizes=page.evaluate("""() => {
              const box=s=>document.querySelector(s);
              const widths=Array.from(document.querySelectorAll('.footer-actions button'),e=>e.offsetWidth);
              const side=box('.sidebar-scroll');
              return {overflow:['.main-canvas','.view.active','.sidebar'].map(s=>box(s).scrollWidth-box(s).clientWidth),
                 side:side.scrollHeight-side.clientHeight, diff:Math.abs(widths[0]-widths[1]),
                 text:Array.from(document.querySelectorAll('.footer-control-label,.brand-title'),e=>e.scrollWidth-e.clientWidth)};
            }""")
            assert max(sizes["overflow"]+sizes["text"]+[sizes["diff"]])<=1, (view,width,sizes)
            if height>=820:
                assert sizes["side"]<=1,(view,width,sizes)
        loc("#btn-open-settings").focus()
        page.keyboard.press("Enter")
        expect(loc("#modal-body")).to_be_visible()
        for item in loc("[data-settings-tab]").all():
            item.click()
            assert loc("#modal-body").evaluate("e=>e.scrollWidth<=e.clientWidth+1"),width
        page.keyboard.press("Escape")
        expect(loc("#modal-body")).to_be_hidden()
    print("PASS: workbench and settings at 1360x900, 1024x820, 940x820, 850x760, keyboard open and close")
    page.set_viewport_size({"width":1360,"height":900})
    loc("#btn-open-settings").click()
    loc("[data-settings-tab=mcp]").click()
    loc("#review-agent-settings summary").click()
    expect(loc("#review-client option")).to_have_count(10)
    loc("#review-client").select_option("deepseek_harness")
    expect(loc("#review-agent-settings textarea")).to_have_value(re.compile("dsh-mcp-client"))
    loc("#review-client").select_option("claude")
    expect(loc("#review-agent-settings textarea")).to_have_value(re.compile("mcpServers"))
    page.keyboard.press("Escape")
    expect(loc("#review-files [data-file='聊天.json']")).to_have_count(0)
    for ext in ("srt","vtt"):
        expect(loc(f"#review-files [data-file='字幕.{ext}'] strong")).to_have_text(f"字幕.{ext}")
    for name,phrase in [("字幕.srt","春季回访"),("字幕.vtt","夏季回访"),("访谈.json","新村水库访问"),(source.name,"开始时间")]:
        loc(f"#review-files [data-file='{name}']").click()
        expect(loc(".rv-body").first).to_contain_text(phrase)
    loc("#review-audio-file").set_input_files(audio)
    expect(loc(".rv-est-play")).to_have_count(3)
    turn=loc(".rv-turn").nth(1)
    turn.hover()
    turn_action(turn, "copy")
    page.wait_for_function("async()=> (await navigator.clipboard.readText()).includes('访谈样本甲')")
    assert not re.search(r"\d+:\d+",page.evaluate("navigator.clipboard.readText()"))
    loc("#review-audio").evaluate("a=>{a.currentTime=17;}")
    page.wait_for_function("!document.getElementById('review-audio').seeking")
    turn_action(turn, "mark-here")
    expect(turn.locator("[data-play]")).to_contain_text("00:00:17")
    turn.hover()
    turn_action(turn, "copy")
    page.wait_for_function("async()=> (await navigator.clipboard.readText()).includes('00:00:17')")
    turn_action(turn, "time")
    loc("[data-clear-time]").click()
    expect(loc(".rv-est-play")).to_have_count(3)
    assert source.read_bytes()==raw
    if out:=os.getenv("PAPER_REVIEW_SHOTS"):
        page.screenshot(path=str(Path(out)/"estimated.png"))
    print("PASS: 10 assistant choices, YAML and JSON, SRT/VTT/JSON, estimated playback, anchor, citation, clearing")
    loc("#nav-search").click()
    loc("#search-kb-toggle [data-kb=primary]").click()
    loc("#search-project").select_option("default")
    loc("#search-exact").fill("访谈样本")
    loc("#btn-run-search").click()
    expect(loc("#search-results")).to_contain_text("访谈样本甲")
    loc("#search-project").select_option("")
    expect(loc("#search-results")).to_contain_text("访谈样本乙")
    expect(loc("#search-project")).to_have_value("")
    loc("#search-exact").fill("Westbank")
    loc("#search-kb-toggle [data-kb=theory]").click()
    expect(loc(".hit-card")).to_have_count(0)
    loc("#btn-run-search").click()
    loc(".hit-card").filter(has_text="批次范围").first.get_by_text("查看原文",exact=True).click()
    loc(".check-scan").click()
    expect(loc(".pdf-frame")).to_have_attribute("src",re.compile("#page=2$"))
    expect(loc(".scan-controls")).to_contain_text("本机推荐")
    expect(loc(".scan-controls input[name=printed]")).to_have_value("")
    expect(loc(".scan-pages")).to_be_visible()
    loc(".scan-controls textarea").fill("Westbank dam")
    loc(".scan-rematch").click()
    expect(loc(".scan-label")).to_contain_text("多页")
    expect(loc(".scan-controls .reading-notice")).to_contain_text("复用缓存 3 页")
    loc(".scan-pages").select_option("2")
    expect(loc(".pdf-frame")).to_have_attribute("src",re.compile("#page=2$"))
    loc(".scan-controls input[name=printed]").fill("31")
    loc(".scan-confirm").click()
    expect(loc(".scan-proof img")).to_be_visible()
    loc(".scan-proof [value=cancel]").click()
    expect(loc(".scan-controls textarea")).to_have_value("Westbank dam")
    loc(".scan-confirm").click()
    loc(".scan-proof [value=ok]").click()
    expect(loc(".checked-quote")).to_contain_text("原书第 31 页 · PDF 第 2 页 · 人工已核实")
    loc(".copy-quote").click()
    page.wait_for_function("async () => (await navigator.clipboard.readText()).includes('人工已核实')")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.splitlines()[0] == "Westbank dam" and "archive in" not in copied and "水库档案.pdf" in copied
    loc(".edit-quote").click()
    loc(".scan-controls input[name=printed]").fill("32")
    loc(".scan-confirm").click()
    loc(".scan-proof [value=ok]").click()
    expect(loc(".checked-quote")).to_contain_text("原书第 32 页")
    page.evaluate("openSettingsModal('reranker')")
    expect(loc("#scan-cache-info")).to_contain_text("已缓存 3 页")
    loc("#clear-scan-cache").click()
    loc(".action-dialog [value=ok]").click()
    expect(loc("#scan-cache-info")).to_contain_text("已缓存 0 页")
    page.evaluate("closeModal()")
    loc(".edit-quote").click()
    loc("#btn-drawer-return-hit").click()
    expect(loc(".matched-passage mark").first).to_contain_text("Westbank")
    expect(loc(".checked-quote")).to_contain_text("原书第 32 页")
    loc(".revoke-quote").click()
    loc(".action-dialog [value=ok]").click()
    expect(loc(".checked-quote")).to_have_count(0)
    print("PASS: exact quote, rendered page check, copy, edit, clear cache, verification retained and revocable")
    page.route("**/api/file/locate-page",lambda route: route.abort("failed"))
    loc(".check-scan").click()
    expect(loc(".pdf-frame")).to_have_attribute("src",re.compile("#page=1$"))
    loc("#btn-drawer-return-hit").click()
    expect(loc(".matched-passage mark").first).to_contain_text("Westbank")
    page.evaluate("closeDocDrawer()")
    exercise_live_search(page, engine)
    exercise_backup(page, engine)
    assert not requests
    print("PASS: project and library switching, matching a single PDF page and returning to the original hit")


def exercise_backup(page, engine):
    # A dedicated temporary default even if the machine has personal backups.
    from unittest.mock import patch
    from paper_rag import backup
    from paper_rag.config import load_config
    loc = page.locator
    home = engine.config.config_path.parent
    # Replace a synthetic source before backup, without an intervening sync.
    original = engine.config.theory_dir / "sample-edition.txt"
    original.write_text("First manuscript.", encoding="utf8")
    assert not engine.sync_theory().errors
    engine.studio_store.upsert_annotation(kb="theory", relative_path=original.name, note="First only")
    replacement = home / "other.txt"
    replacement.write_text("Second manuscript.", encoding="utf8")
    replacement.replace(original)
    with patch.object(backup, "default_folder", lambda: home / "backups"):
        page.set_viewport_size({"width":850,"height":760})
        loc("#btn-open-settings").click()
        loc("[data-settings-tab=backup]").click()
        expect(loc("#backup-files")).to_contain_text("此处还没有")
        loc("#backup-create").click()
        expect(loc("#backup-status")).to_contain_text("已保存并校验")
        loc("#backup-inspect").click()
        expect(loc("#backup-preview")).to_contain_text("完整备份")
        expect(loc("#backup-preview")).to_contain_text("份批注与当前文件不符，已单独保留")
        expect(loc("#backup-preview")).not_to_contain_text("First only")
        assert loc("#modal-body").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        loc("#backup-restore").click()
        loc(".action-dialog [value=cancel]").click()
        expect(loc("#backup-preview")).to_be_visible()
        loc("#backup-restore").click()
        with page.expect_navigation(wait_until="domcontentloaded"):
            loc(".action-dialog [value=ok]").click()
        assert load_config(engine.config.config_path).primary_dir != engine.config.primary_dir
        loc("#btn-open-settings").click()
        loc("[data-settings-tab=backup]").click()
        loc("#backup-previous").click()
        with page.expect_navigation(wait_until="domcontentloaded"):
            loc(".action-dialog [value=ok]").click()
        assert load_config(engine.config.config_path).primary_dir == engine.config.primary_dir
        loc("#btn-open-settings").click()
        loc("[data-settings-tab=backup]").click()
        loc("[name=backup-mode][value=light]").check()
        expect(loc("#backup-extra")).to_be_hidden()
        loc("#backup-create").click()
        expect(loc("#backup-status")).to_contain_text("已保存并校验")
        loc("#backup-inspect").click()
        expect(loc("#backup-preview")).to_contain_text("轻量备份")
        expect(loc("#backup-preview")).to_contain_text("找回原件并放回原位置")
        page.keyboard.press("Escape")
        expect(loc("#btn-open-settings")).to_be_focused()
    print("PASS: private backup, preview, cancel, restore, switch back and lightweight archive at 850 px")


def exercise_live_search(page, engine):
    for num in range(18):
        (engine.config.theory_dir / f"试验{num}.txt").write_text(
            f"检索流式预览。水渠修建在第{num}年。", encoding="utf8")
    assert not engine.sync_theory().errors
    release = Event()
    batches = []
    real = engine.reranker.score

    def delay(query, texts):
        batches.append(query)
        if query == "检索流式预览":
            assert release.wait(15)
        elif query == "水渠修建":
            raise RuntimeError("simulated model failure")
        return real(query, texts)

    engine.reranker.score = delay
    page.evaluate("state.overview.reranker.enabled = true")
    loc = page.locator
    field = loc("#search-query-input")
    try:
        loc("#search-exact").fill("")
        field.fill("检索流式预览")
        loc("#btn-run-search").click()
        expect(loc(".hit-card").first).to_be_visible()
        expect(loc("#btn-run-search")).to_be_disabled()
        field.fill("水渠修建")
        expect(loc(".hit-card")).to_have_count(0)
        expect(loc("#btn-run-search")).to_be_enabled()
        loc("#btn-run-search").click()
        expect(loc("#search-progress-bar")).to_contain_text("已保留初筛结果")
        expect(loc(".hit-card").first).to_be_visible()
    finally:
        release.set()
        engine.reranker.score = real
    field.fill("水渠修建")
    loc("#btn-run-search").click()
    expect(loc("#search-progress-bar")).to_contain_text("检索完成")
    expect(loc(".hit-card").first).to_contain_text("相关度")
    assert batches.count("检索流式预览") == 1, batches
    page.evaluate("openGlobalSearchPalette()")
    loc("#global-search-input").fill("Westbank")
    loc("#btn-gsearch-fulltext").click()
    expect(loc("#gsearch-progress-bar")).to_contain_text("已找到")
    expect(loc("#global-search-results")).to_contain_text("Westbank")
    page.keyboard.press("Escape")
    print("PASS: live preview before scoring, superseded search, failure, retry and global fulltext")


if __name__ == "__main__":
    main(exercise)
