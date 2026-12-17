"""End-to-end MV3 selection and recovery. No real publication requests."""
from collections import Counter
from urllib.parse import urlsplit

import pymupdf
from playwright.sync_api import expect

from tests.clipper_academic_cases import CQ, GS, WS

CNKI = "kns.cnki.net"


def _page(host, n, *, duplicates=False):
    rows = []
    for i in range(1, n + 1):
        if duplicates and i == 3:
            i = 1
        title = f"批量示例 {host} 第{i}篇"
        href = f"/paper/{i}?token=private"
        pdf = f"/item-{i}.pdf"
        if host == CNKI:
            button = '' if i == 2 else f'<a title="PDF下载" href="{pdf}">下载</a>'
            rows.append(f"""<tr><td><input type=checkbox {'checked' if i == 1 else ''}></td>
            <td class=name><a class=fz14 href="{href}">{title}</a></td>
            <td class=author><a>作者甲</a><a>作者乙</a></td>
            <td class=source><a>研究季刊</a></td><td class=date>2023-04-08</td>
            <td>{button}</td></tr>""")
        elif host == GS:
            link = f'<div class="gs_or_ggsm"><a href="{pdf}">[PDF] 全文</a></div>' if i != 2 else ""
            rows.append(f"""<div class="gs_r">{link}<div class="gs_ri">
            <h3 class=gs_rt><a href="{href}">{title}</a></h3><div class="gs_a">D Wang - Journal, 2020</div>
            <div class="gs_rs">Batch abstract fragment {i}</div></div></div>""")
        else:
            kind = "normal-list" if host == WS else "result-item"
            rows.append(f"""<div class="{kind}"><a class="title" href="{href}">{title}</a>
              <div class=authors><a>作者甲</a></div><span class="year">2024年</span>
              <a href="{pdf}">下载PDF</a></div>""")
    body = "".join(rows)
    if host == CNKI:
        body = f'<table class="result-table-list"><tbody>{body}</tbody></table>'
    return '<meta charset="utf-8"><title>检索结果</title><div class="result-list-container">'+body+'</div>'


def exercise_batches(context, tab, popup, engine, worker, root):
    html, status, files = {}, {}, {}
    requests = Counter()
    held_pdf = []

    def respond(route):
        url = urlsplit(route.request.url)
        key = (url.hostname, url.path)
        requests[key] += 1
        if url.path.endswith(".pdf"):
            if status.get(key):
                route.fulfill(status=status[key], content_type="text/html", body="verification")
                return
            if key not in files:
                with pymupdf.open() as pdf:
                    pdf.new_page().insert_text((50, 50), "Batch document "+url.netloc+url.path)
                    files[key] = pdf.tobytes()
            if key == (CQ, "/item-1.pdf") and requests[key] == 1:
                # Pause while the first transfer is still in flight. Do not race
                # a click against the one-second gap between two fast fixtures.
                held_pdf.append(route)
                return
            route.fulfill(content_type="application/pdf", body=files[key])
        elif url.path == "/paper/2":
            assert not url.query
            route.fulfill(content_type="text/html; charset=utf-8", body=f"""
                <h1>批量示例 {url.netloc} 第2篇</h1>
                <a id="pdfDown" href="/item-2.pdf">下载PDF</a>""")
        else:
            route.fulfill(content_type="text/html; charset=utf-8", body=html[url.netloc])

    for host in (CNKI, WS, CQ, GS):
        context.route("https://"+host+"/**", respond)

    def open_page(host, n, duplicates=False):
        html[host] = _page(host, n, duplicates=duplicates)
        tab.goto(f"https://{host}/search?q=batch{n}")
        panel = popup()
        expect(panel.locator("#batch-list label")).to_have_count(n)
        panel.locator("#batch-all").click()
        return panel

    def done(panel, total):
        expect(panel.locator("#batch-status")).to_have_text(f"本批已结束 · {total} / {total}",timeout=45000)

    def close(panel):
        panel.locator("#batch-clear").click()
        expect(panel.locator("#batch-progress")).to_be_hidden()
        panel.close()

    # Stale target and result reordering must both fail before any network download.
    panel = open_page(CNKI, 2)
    missing = panel.evaluate("""async () => {
        const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
        return sendMessage({type:"CLIPPER_BATCH",payload:{action:"start",tabId:tab.id,
          mode:"pdf",target:{kb:"theory",sub_kb:"不再存在的子库"},selection:[{index:0}]}});
    }""")
    assert not missing["ok"] and "子库" in missing["error"]
    tab.locator(".fz14").first.evaluate("el=>el.textContent='已变化的检索结果'")
    panel.locator("#batch-pdfs").click()
    expect(panel.locator("#status-banner")).to_contain_text("列表已变化")
    panel.close()

    # Both the popup and worker cap a batch, including stale or hand-crafted messages.
    panel = open_page(CNKI, 21)
    expect(panel.locator("#batch-list input:checked")).to_have_count(20)
    expect(panel.locator("#batch-list input").last).to_be_disabled()
    rejected = panel.evaluate("""async()=>await sendMessage({type:"CLIPPER_BATCH",
        payload:{action:"start",selection:Array.from({length:21},(_,index)=>({index}))}})""")
    assert not rejected["ok"] and "20" in rejected["error"]
    panel.locator("#batch-list input").first.uncheck()
    panel.locator("#batch-list input").last.check()
    panel.locator("#batch-sync").uncheck()
    panel.locator("#batch-cards").click()
    done(panel, 20)
    expect(panel.locator("#batch-summary")).to_contain_text("题录 20")
    cards = [p.read_text(encoding="utf8") for p in engine.config.theory_dir.rglob("*.md")]
    cards = [c for c in cards if "批量示例 kns.cnki.net" in c]
    assert len(cards) == 20 and all("研究季刊" in c and "作者乙" in c and "private" not in c for c in cards)
    assert not any("第1篇" in c for c in cards) and any("第21篇" in c for c in cards)
    assert not any(k[1].endswith(".pdf") for k in requests)
    close(panel)
    print("PASS: CNKI 20 of 21, worker cap, no unselected titles, private URL fields or PDF requests",flush=True)

    status[CNKI, "/item-2.pdf"] = 403
    panel = open_page(CNKI,3)
    panel.locator("#batch-pdfs").click()
    expect(panel.locator("#batch-status")).to_contain_text("逐篇")
    panel.close()
    panel = popup()
    expect(panel.locator("#batch-status")).to_contain_text("已暂停")
    assert requests[CNKI, "/item-1.pdf"] == 1 and requests[CNKI, "/item-3.pdf"] == 0
    del status[CNKI, "/item-2.pdf"]
    panel.locator("#batch-resume").click()
    done(panel,3)
    expect(panel.locator("#batch-summary")).to_contain_text("PDF 3")
    assert requests[CNKI, "/item-1.pdf"] == 1 and requests[CNKI, "/item-2.pdf"] == 2
    assert requests[CNKI,"/paper/2"] == 2
    close(panel)
    print("PASS: popup reopen, selected detail lookup, verification pause and resume without redownload",flush=True)

    status[WS,"/item-2.pdf"] = 404
    panel = open_page(WS,3,True)
    panel.locator("#batch-pdfs").click()
    done(panel,3)
    expect(panel.locator("#batch-summary")).to_contain_text("重复 1 · 失败 1")
    del status[WS,"/item-2.pdf"]
    panel.locator("#batch-retry").click()
    done(panel,3)
    expect(panel.locator("#batch-summary")).to_contain_text("PDF 2")
    assert requests[WS, "/item-1.pdf"] == 1 and requests[WS,"/item-2.pdf"] == 2
    close(panel)
    panel = open_page(CQ,2)
    with context.expect_event("request", predicate=lambda req: req.url == f"https://{CQ}/item-1.pdf"):
        panel.locator("#batch-pdfs").click()
    panel.locator("#batch-pause").click()
    expect(panel.locator("#batch-status")).to_contain_text("本篇完成后暂停")
    assert len(held_pdf) == 1
    held_pdf.pop().fulfill(content_type="application/pdf", body=files[CQ, "/item-1.pdf"])
    expect(panel.locator("#batch-status")).to_contain_text("已暂停")
    expect(panel.locator("#batch-results [data-state=saved]")).to_have_count(1)
    assert requests[CQ,"/item-1.pdf"] == 1 and requests[CQ,"/item-2.pdf"] == 0
    panel.locator("#batch-resume").click()
    done(panel,2)
    expect(panel.locator("#batch-summary")).to_contain_text("PDF 2")
    close(panel)
    print("PASS: Wanfang duplicate and failure-only retry, VIP pause and continue",flush=True)

    panel = open_page(GS,2)
    panel.locator("#batch-pdfs").click()
    done(panel,2)
    expect(panel.locator("#batch-summary")).to_contain_text("PDF 1 · 题录 1")
    expect(panel.locator("#batch-results")).to_contain_text("未获取全文")
    close(panel)
    stored = {p.read_bytes():p for p in engine.config.theory_dir.rglob("*.pdf")}
    assert len(files) == 8 and all(pdf in stored for pdf in files.values())
    for (host,path),data in files.items():
        rel = stored[data].relative_to(engine.config.theory_dir).as_posix()
        note = engine.studio_store.get_annotation("theory", rel)
        assert host in note["title"] and path[-5] in note["title"] and "private" not in note.get("note","")
    panel = open_page(GS,2)
    panel.locator("#batch-pdfs").click()
    done(panel,2)
    expect(panel.locator("#batch-summary")).to_contain_text("重复 2")
    close(panel)
    print("PASS: Scholar PDF and card fallback, correct PDF attribution across all four sources, library dedup",flush=True)

    # Verify all 20 distinct full texts. Feed 21 rows so the last one must never be touched.
    panel = open_page(CQ, 21)
    panel.locator("#batch-sync").uncheck()
    panel.locator("#batch-pdfs").click()
    pause = panel.locator("#batch-pause")
    pause.evaluate("el => window.firstPauseButton = el")
    expect(panel.locator("#batch-results [data-state=duplicate]")).to_have_count(2,timeout=15000)
    assert pause.evaluate("el => window.firstPauseButton === el"), "Progress replaced the pause button"
    done(panel,20)
    expect(panel.locator("#batch-summary")).to_contain_text("PDF 18 · 题录 0 · 重复 2")
    assert requests[CQ,"/item-21.pdf"] == 0
    saved = {p.read_bytes() for p in engine.config.theory_dir.rglob("*.pdf")}
    assert all(files[CQ, f"/item-{i}.pdf"] in saved for i in range(1,21))
    close(panel)
    print("PASS: 20 sequential PDF transfers, including 2 recognized duplicates, 21st untouched",flush=True)

    # Mock only the browser downloads API. Studio reads a real PDF under the temporary root.
    downloads = root / "downloads"
    downloads.mkdir(exist_ok=True)
    source = downloads / "public-test.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((55, 45), "Authorized external PDF fixture")
        external = doc.tobytes()
        source.write_bytes(external)
    worker.evaluate("""filename=>{
        globalThis.restoreDownloads = {download:chrome.downloads.download, search:chrome.downloads.search};
        chrome.downloads.download = async opts=>{
          if (opts.url!=="https://publisher.example.test/full.pdf") throw Error("wrong PDF");
          return 789;
        };
        chrome.downloads.search = async query=>query.id===789 ? [{
          filename, id:789, state:"complete", exists:true, byExtensionId:chrome.runtime.id,
          danger:"safe",mime:"application/pdf", finalUrl:"https://publisher.example.test/full.pdf"
        }] : [];
        if (chrome.downloads.download===restoreDownloads.download) throw Error("could not isolate browser downloads");
    }""", str(source))
    try:
        html[GS] = _page(GS, 2).replace('href="/item-1.pdf"', 'href="https://publisher.example.test/full.pdf"')
        tab.goto(f"https://{GS}/search?q=publisher")
        panel = popup()
        panel.locator("#batch-list input").first.check()
        expect(panel.locator("#batch-external")).to_contain_text("publisher.example.test")
        panel.locator("#batch-pdfs").click()
        done(panel,1)
        expect(panel.locator("#batch-summary")).to_contain_text("PDF 1")
        assert any(p.read_bytes() == external for p in engine.config.theory_dir.rglob("*.pdf"))
        close(panel)
    finally:
        worker.evaluate("Object.assign(chrome.downloads, restoreDownloads); delete globalThis.restoreDownloads")
    print("PASS: selected cross-site Scholar download via simulated download manager and real Studio import",flush=True)
