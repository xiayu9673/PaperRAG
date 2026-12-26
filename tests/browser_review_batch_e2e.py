"""Real UI, disposable review records, no cloud or source-library changes."""
import os
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from paper_rag.review_core import ReviewCore
from tests.browser_menus import review_action
from tests.browser_research_e2e import main
from tests.test_review_batch import draft


def exercise(page, engine, base, requests):
    project = "default"
    core = ReviewCore(engine)
    for n in range(32):
        draft(core, f"模拟访谈 {n:02}.txt", f"临江大桥{n:02}", project=project, pending=n % 2 == 0)
    assert not engine.sync_primary().errors
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    expect(loc("#review-confirm")).to_be_visible()
    form = loc(".rv-publish")
    go = loc("#rv-publish-go")
    summary = loc(".rv-publish-summary")
    for w, h in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size({"width": w, "height": h})
        review_action(page, "publish")
        expect(go).to_have_text("确认发布 16 份")
        expect(loc("#rv-publish-all")).to_be_focused()
        page.keyboard.press("Space")
        expect(summary).to_contain_text("保留 16 条待核对")
        expect(go).to_have_text("确认发布 32 份")
        assert page.evaluate("""() => {
            const fits=s=>{const el=document.querySelector(s),r=el.getBoundingClientRect();
                return el.scrollWidth<=el.clientWidth+1 && r.top>=0 && r.bottom<=innerHeight+1;};
            const bar=document.querySelector('.sidebar');
            const [a,b]=Array.from(document.querySelectorAll('.footer-actions button'));
            return ['.modal-dialog','.rv-publish-list','#rv-publish-go','.sidebar','#view-cleaning'].every(fits)
                && bar.scrollHeight<=bar.clientHeight+1 && Math.abs(a.offsetWidth-b.offsetWidth)<=1
                && [a,b].every(el=>el.scrollWidth<=el.clientWidth+1);
        }"""), (w, h)
        if folder := os.getenv("PAPER_REVIEW_SHOTS"):
            page.screenshot(path=str(Path(folder) / f"publish-{w}.png"))
        page.keyboard.press("Escape")
        expect(loc("#review-more-btn")).to_be_focused()
        assert not core.published_keys()
    print("PASS four viewports, focus, safe defaults and cancel", flush=True)
    review_action(page, "publish")
    loc("#rv-publish-all").click()
    loc("#rv-publish-all").click()
    expect(go).to_be_disabled()
    loc("#rv-publish-all").click()
    # Pause the first request long enough to hide the dialog and stop scheduling.
    held = []
    page.route("**/api/review/publish_item", lambda route: held.append(route), times=1)
    go.click()
    form.get_by_text("收起", exact=True).click()
    loc("#btn-notifications").click()
    loc(".review-publish-open").click()
    loc("[data-stop]").click()
    assert len(held) == 1
    held[0].continue_()
    expect(summary).to_contain_text("未开始 31 份")
    assert len(core.published_keys()) == 1
    loc("[data-recheck]").click()
    expect(go).to_have_text("确认发布 16 份")
    loc("#rv-publish-all").click()
    expect(go).to_have_text("确认发布 31 份")
    original = engine.embedder.embed_documents

    def fail_once(texts, progress_cb=None):
        if any("临江大桥02" in t for t in texts):
            raise RuntimeError("simulated private detail")
        return original(texts)

    with patch.object(engine.embedder, "embed_documents", side_effect=fail_once):
        go.click()
        expect(summary).to_contain_text("已保存待补检索 1 份", timeout=30000)
        assert "simulated private detail" not in form.inner_text()
    before = core.published_keys()
    assert len(before) == 32
    loc("[data-repair]").click()
    expect(summary).to_contain_text("已发布且可检索 31 份")
    assert core.published_keys() == before
    loc("[data-recheck]").click()
    expect(form).to_contain_text("没有需要批量发布")
    expect(form.get_by_text("已发布，可检索", exact=True)).to_have_count(32)
    page.keyboard.press("Escape")
    hits = page.evaluate("""async () => (await api('/api/search',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({kb:'primary',project:'default',
      query:'临江大桥02',mode:'keyword',exact_phrase:'临江大桥02',rerank:false})})).hits""")
    assert hits and hits[0]["review_version"] == before[project, "模拟访谈 02.txt"]
    assert not requests
    print("PASS 32 saved and searchable, stop, resume, retry damaged index only, no cloud", flush=True)


if __name__ == "__main__":
    main(exercise)
