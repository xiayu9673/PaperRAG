"""Offline bibliography decisions in the real Studio UI, using only synthetic PDFs."""
import json
import os
from pathlib import Path

from playwright.sync_api import expect

from tests import browser_research_e2e as harness
from tests.test_v28_journal_index import make

TOPIC = "01_核心理论"
A, B = f"{TOPIC}/样刊甲.pdf", f"{TOPIC}/样刊乙.pdf"
TITLE = "港口治理与地方合作"
SUFFIX = "的制度基础"
PRIVATE = "本机私有合成备忘"
RIS = f"""TY  - JOUR
TI  - {TITLE}
AU  - 张岚
AU  - 李川
PY  - 2025
VL  - 17
SP  - 43
EP  - 99
N1  - {PRIVATE}
L1  - https://synthetic.invalid/no-files.pdf
ER  -

TY  - JOUR
TI  - {TITLE}{SUFFIX}
AU  - 张岚
AU  - 李川
PY  - 2024
ER  -
"""


def exercise(page, engine, base, requests):
    loc = page.locator
    path_a, path_b = (engine.config.theory_dir / rel for rel in (A, B))
    make(path_a)
    make(path_b, variant=SUFFIX)
    originals = [p.read_bytes() for p in (path_a, path_b)]
    assert not engine.sync_theory().errors
    engine.studio_store.upsert_annotation(kb="theory", relative_path=A, note=PRIVATE)
    calls, external = [], []

    def log(req):
        if req.url.startswith(base + "/api/bibliography/"):
            assert req.headers.get("x-paperrag-library")
            calls.append((req.url.rsplit("/", 1)[-1], req.post_data_json))
        elif req.url.startswith(("http:", "https:")) and not req.url.startswith(base + "/"):
            external.append(req.url)

    def load(name, text):
        with page.expect_file_chooser() as event:
            loc("#bib-pick").click()
        event.value.set_files(dict(name=name, mimeType="text/plain", buffer=text.encode()))
        expect(loc("#bib-source")).to_contain_text(name)

    def select_doc(rel):
        loc(f'#bib-list button[title="{rel}"]').click()
        expect(loc("#bib-detail")).to_contain_text(rel)

    def choice(key, mode=None):
        pick = loc(f'#bib-detail [data-field="{key}"] select')
        if mode is not None:
            pick.select_option(mode)
        return pick

    def apply():
        loc("#bib-preview").click()
        loc(".bib-secondary .btn-primary").click()
        expect(loc("#bib-message")).to_contain_text("已保存")

    def download(fmt, only=False):
        loc("#bib-export").click()
        loc(".bib-form summary").click()
        expect(loc(".bib-form details")).to_contain_text(A)
        expect(loc(".bib-form details")).to_contain_text(B)
        loc("#bib-format").select_option(fmt)
        if only:
            loc("#bib-confirmed").check()
        with page.expect_download() as event:
            loc(".bib-secondary .btn-primary").click()
        raw = event.value.path().read_text(encoding="utf-8-sig")
        assert all(word not in raw for word in (PRIVATE, "样刊甲.pdf", TOPIC, "synthetic.invalid"))
        return raw

    def layout():
        sizes = [(1360, 900), (850, 760), (640, 700)]
        for w, h in sizes:
            page.set_viewport_size(dict(width=w, height=h))
            assert page.evaluate("""() => [...document.querySelectorAll(
                '.bibliography,#bib-controls,#bib-body,#bib-detail,.bib-field,.bib-index,#bib-list,.bibliography footer'
            )].every(e => e.scrollWidth <= e.clientWidth + 1 &&
                (e.matches('.bib-field') || e.getBoundingClientRect().bottom <= innerHeight + 1))"""), w
            if folder := os.getenv("BIBLIOGRAPHY_SHOTS"):
                page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                page.screenshot(path=str(Path(folder) / f"compare-{w}.png"))
        page.set_viewport_size(dict(width=1024, height=800))

    page.on("request", log)
    page.goto(base, wait_until="domcontentloaded")
    loc('.tree-item[data-kb="primary"][data-sub=""]').click()
    expect(loc("#btn-bibliography")).to_be_hidden()
    loc(f'.tree-item[data-kb="theory"][data-sub="{TOPIC}"]').click()
    loc("#btn-ris-import").click()
    expect(loc("#modal-ris-form")).to_be_visible()
    page.keyboard.press("Escape")
    loc("#btn-bibliography").click()
    expect(loc(".bib-doc")).to_have_count(2)
    assert calls[0][1] == {"kb": "theory", "topic": TOPIC}
    expect(loc("#bib-export")).to_be_disabled()
    expect(loc("#bib-preview")).to_be_disabled()
    loc("#bib-file").set_input_files(dict(name="错误.json", mimeType="application/json", buffer=b"["))
    expect(loc("#bib-message.bib-warn")).to_be_visible()
    expect(loc(".bib-doc")).to_have_count(2)
    select_doc(A)
    imprint = loc("#bib-detail [data-bib-imprint]")
    expect(imprint).to_contain_text("刊年候选 2025")
    expect(imprint).to_contain_text("网络首发 2024-12-03")
    expect(imprint).to_contain_text("收稿 2022-10-01")
    expect(imprint).to_contain_text("整期版")
    expect(choice("year")).to_have_value("")
    unsafe = "<img src=x onerror=alert(1)>"
    load("同名.json", json.dumps([{"title": TITLE, "container-title": v} for v in (unsafe, "示例刊")]))
    loc("#bib-match").select_option("1")
    expect(loc("#bib-detail")).to_contain_text(unsafe)
    expect(loc("#bib-detail img")).to_have_count(0)
    choice("venue", "external")
    loc("#bib-match").select_option("2")
    loc(".action-dialog [value=ok]").click()
    expect(choice("venue")).to_have_value("")
    expect(loc("#bib-preview")).to_be_disabled()
    load("期刊.bib", "@article{item, title={" + TITLE + "}, volume={17}}")
    expect(loc('[data-field="volume"]')).to_contain_text("17")
    load("样本.ris", RIS)
    expect(loc("#bib-list")).to_contain_text("已匹配")
    expect(loc("#bib-list")).to_contain_text("待辨认")
    expect(loc('[data-field="journal_page_range"]')).to_contain_text("有冲突")
    layout()

    # The batch suggestion never writes. Identity conflicts and hand edits are excluded.
    loc("#bib-search").fill("样刊甲")
    loc("#bib-all").check()
    loc("#bib-search").fill("")
    choice("volume", "manual")
    volume = loc('[data-field="volume"] input')
    volume.fill("第23卷")
    loc("#bib-all").check()
    loc("#bib-safe").click()
    expect(choice("title")).to_have_value("safe")
    expect(choice("journal_page_range")).to_have_value("")
    expect(volume).to_have_value("第23卷")
    choice("journal_page_range", "suggested")
    choice("author", "current")
    select_doc(B)
    expect(choice("year")).to_have_value("")
    expect(choice("title")).to_have_value("")
    choice("year", "external")
    choice("venue", "clear")
    select_doc(A)
    expect(volume).to_have_value("第23卷")
    page.keyboard.press("Escape")
    loc(".action-dialog [value=cancel]").click()
    loc("#bib-preview").click()
    expect(loc(".bib-secondary section")).to_have_count(2)
    expect(loc(".bib-secondary")).to_contain_text("23")
    expect(loc(".bib-secondary")).not_to_contain_text("第23卷")
    loc(".bib-secondary .btn-secondary").click()
    assert not any(action in ("apply", "undo") for action, _ in calls)
    assert not page.evaluate("""() => JSON.stringify(localStorage).includes('第23卷')""")
    # Release the session to simulate expiry. Refreshing the same evidence keeps decisions.
    expired = next(body["preview_id"] for action, body in reversed(calls) if action == "plan")
    page.evaluate("""preview_id => api('/api/bibliography/close', {
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kb:'theory',preview_id})
    })""", expired)
    loc("#bib-preview").click()
    expect(loc("#bib-message.bib-warn")).to_be_visible()
    loc("#bib-reload").click()
    expect(loc("#bib-message")).to_contain_text("保留 2 篇")
    expect(volume).to_have_value("第23卷")
    # Reject one write before it reaches the server. Reopening the preview keeps the edits.
    page.route("**/api/bibliography/apply", lambda route: route.fulfill(
        status=409, json={"user_message": "本次模拟未写入，请重试。"}), times=1)
    loc("#bib-preview").click()
    loc(".bib-secondary .btn-primary").click()
    expect(loc("#bib-message")).to_contain_text("本次模拟未写入")
    expect(volume).to_have_value("第23卷")
    apply()
    expect(loc("#bib-message")).to_contain_text("2 篇")
    expect(loc('[data-field="volume"]')).to_contain_text("已核")
    # B's accepted year now agrees with the file. Its untouched title and author are still eligible.
    check_b = loc(f'#bib-list .bib-doc:has(button[title="{B}"]) input')
    check_b.uncheck()
    expect(loc("#bib-safe")).to_be_disabled()
    check_b.check()
    expect(loc("#bib-safe")).to_contain_text("（2）")
    assert "TY  -" in download("ris")
    verified = json.loads(download("csl", only=True))
    assert len(verified) == 1 and verified[0]["volume"] == "23" and verified[0]["page"] == "43-45"
    assert "container-title" not in verified[0] and "DOI" not in verified[0]
    expect(loc("#bib-message")).to_contain_text("跳过 1 篇")
    assert "@" in download("bibtex") and TITLE in download("csv")
    select_doc(B)
    expect(loc('[data-field="venue"]')).to_contain_text("已留空")
    loc("#bib-undo").click()
    loc(".action-dialog [value=cancel]").click()
    expect(loc('[data-field="venue"]')).to_contain_text("已留空")
    loc("#bib-undo").click()
    loc(".action-dialog [value=ok]").click()
    expect(loc("#bib-message")).to_contain_text("已撤销 2 篇")
    expect(loc('[data-field="venue"]')).to_contain_text("管理世界")
    loc("#bib-close").click()
    expect(loc("#btn-bibliography")).to_be_focused()

    # Single-document review must not reset unfinished annotations or the reading position.
    loc(f'tr[data-rel="{A}"]').click()
    loc("#ann-note").fill("尚未保存的备忘")
    page.wait_for_function("PaperReader.getReadingState().ready")
    position = page.evaluate("PaperReader.getCurrentPage()")
    loc("#btn-drawer-bibliography").click()
    expect(loc(".bib-doc")).to_have_count(1)
    assert next(body for action, body in reversed(calls) if action == "preview")["relative_paths"] == [A]
    choice("year", "manual")
    loc("#bib-preview").click()
    expect(loc("#bib-message")).to_contain_text("请填写年份")
    loc('[data-field="year"] input').fill("2023")
    apply()
    expect(loc("#ann-year")).to_have_value("2023")
    choice("year", "reset")
    apply()
    expect(loc("#ann-year")).to_have_value("2025")
    # A concurrent correction must not inherit an earlier editing decision.
    choice("volume", "manual")
    volume.fill("16")
    engine.studio_store.upsert_annotation(kb="theory", relative_path=A, author_or_role="合成署名")
    loc("#bib-reload").click()
    loc(".action-dialog [value=cancel]").click()
    expect(volume).to_have_value("16")
    loc("#bib-reload").click()
    loc(".action-dialog [value=ok]").click()
    expect(choice("volume")).to_have_value("")
    expect(loc('[data-field="author"]')).to_contain_text("合成署名")
    with page.expect_request("**/api/bibliography/close"):
        page.keyboard.press("Escape")
    expect(loc("#btn-drawer-bibliography")).to_be_focused()
    expect(loc("#ann-note")).to_have_value("尚未保存的备忘")
    assert position == page.evaluate("PaperReader.getCurrentPage()")
    assert engine.studio_store.get_annotation("theory", A)["note"] == PRIVATE
    assert originals == [p.read_bytes() for p in (path_a, path_b)]
    assert not requests and not external
    print("PASS: local bibliography comparison, field decisions, retry, export, undo, narrow layouts and drawer")


if __name__ == "__main__":
    harness.main(exercise)
