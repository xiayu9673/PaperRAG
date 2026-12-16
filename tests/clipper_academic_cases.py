"""Article and result-page fixtures, intercepted locally for the Chromium MV3 check."""

import re
import time

import pymupdf
from playwright.sync_api import expect

WF = "d.wanfangdata.com.cn"
WS = "s.wanfangdata.com.cn"
CQ = "www.cqvip.com"
CLASSIC = "qikan.cqvip.com"
GS = "scholar.google.com"
ACADEMIC_HOSTS = [WF, WS, CQ, CLASSIC, GS]


def exercise_academic(context, tab, popup, engine):
    markup = ""
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 45), "Public policy and civic participation")
        pdf = doc.tobytes()

    def respond(route):
        if route.request.url.endswith("/record.pdf"):
            route.fulfill(content_type="application/pdf", body=pdf)
        else:
            route.fulfill(content_type="text/html; charset=utf-8", body=markup)

    for host in ACADEMIC_HOSTS:
        context.route(f"https://{host}/**", respond)

    def open_paper(host, path, html):
        nonlocal markup
        markup = "<!doctype html><meta charset=utf-8><title>数据库页</title>" + html
        tab.goto(f"https://{host}/{path}")
        panel = popup()
        expect(panel.locator("#conn-text")).to_have_text("已连接")
        return panel

    def check(panel, **fields):
        for key, value in fields.items():
            expect(panel.locator("#field-" + key)).to_have_value(value)

    def save_card(panel, query):
        panel.locator("#btn-save-card").click()
        expect(panel.locator("#status-banner")).to_contain_text(re.compile("已保存(?:题录|摘要)卡"))
        files = [p for p in engine.config.theory_dir.rglob("*.md") if query in p.read_text(encoding="utf-8")]
        assert len(files) == 1, query
        return files[0].read_text(encoding="utf-8")

    p = open_paper(WF, "periodical/test?token=discard", """
        <div class="periodicalContent">
        <div class="detailTitleCN">水利合作社的集体行动<span class="miner">智能研读</span></div>
        <div class="detailList">
         <div class="author detailTitle"><span class="itemUrl"><a>章甲<sup>1</sup></a><a>李乙</a></span></div>
         <div class="list publishData"><div class="item">年，卷(期)：</div><span>2023, 12(4)</span></div>
         <div class="list keyword"><div class="item">关键词：</div><div><a>灌区</a><a>水利合作</a></div></div>
         <div class="list summary"><span class="item">摘要：</span><span>小型农田水利的合作机制。</span></div>
         <div class="list"><span class="item">页数：</span><span>9 (33-41)</span></div>
         <div class="doiStyle"><a>10.1234/abcd.03</a></div>
        <a class="periodicalName">基层研究</a>
        <aside class="recommend"><a href="/not-this.pdf">下载PDF</a></aside>
         <a href="/record.pdf">下载PDF</a>
        </div></div><div class="recommend"><a href="/wrong.pdf">下载PDF</a></div>""")
    expect(p.locator("#page-kind-pill")).to_contain_text("万方")
    check(p, title="水利合作社的集体行动", authors="章甲, 李乙", journal="基层研究", year="2023",
          volume="12", issue="4", pages="33-41", keywords="灌区, 水利合作",
          abstract="小型农田水利的合作机制。", doi="10.1234/abcd.03")
    p.locator("#btn-save-direct").click()
    expect(p.locator("#status-banner")).to_contain_text("已保存")
    files = list(engine.config.theory_dir.rglob("*.pdf"))
    assert len(files) == 1 and files[0].read_bytes() == pdf
    note = engine.studio_store.get_annotation("theory", files[0].relative_to(engine.config.theory_dir).as_posix())["note"]
    assert "Vol.12(4):33-41" in note and "10.1234/abcd.03" in note
    assert "https://d.wanfangdata.com.cn/periodical/test" in note and "token=" not in note
    p.close()
    p = open_paper(WS, "paper?q=test", """
        <div class="result-list-container">
          <div class="normal-list"><a class="title" href="/periodical/one">文献一</a></div>
          <div class="normal-list"><a class="title" href="https://d.wanfangdata.com.cn/thesis/two">平台治理</a>
          <div class="author"><a>周甲</a></div><span class="year">2022年</span></div>
        </div>""")
    p.locator("#field-record").select_option("1")
    check(p, title="平台治理", authors="周甲", year="2022")
    p.close()
    p = open_paper(WF, "thesis/two", """
        <div class="detailTitleCN">平台治理</div>
        <div class="detailOrganization">示例大学</div><div class="thesisYear">学位年度 2022</div>
        <div class="author detailTitle"><div class="itemUrl"><a>周甲</a></div></div>""")
    check(p, title="平台治理", journal="示例大学", year="2022", authors="周甲")
    p.close()
    p = open_paper(WF, "conference/three", """
        <div class="detailTitleCN">跨镇议事机制</div>
        <div class="mettingCorpus"><span class="itemUrl">地方政策年会论文集</span></div>
        <div class="meetingDate"><span class="itemUrl">2025-11-23</span></div>
        <a href="#read">PDF下载</a>""")
    check(p, title="跨镇议事机制", journal="地方政策年会论文集", year="2025", pages="")
    expect(p.locator("#btn-save-direct")).not_to_be_visible()
    expect(p.locator("#btn-arm-handover")).to_be_visible()
    p.close()
    print("PASS: Wanfang detail, list, thesis, volume/issue/pages and direct PDF", flush=True)

    p = open_paper(CLASSIC, "Qikan/Article/Detail?id=17", """
      <div class="article-main">
        <div class="article-title"><h1>街道治理与协商 <span class="pre-view">认领</span></h1><em>Title</em></div>
        <div class="article-source"><a href="javascript:void(0)">下载PDF</a></div>
        <div class="article-detail">
         <div class="abstract"><span class="label">摘要</span><span class="abstract">治理…展开更多</span>
           <span class="abstract" hidden>街道治理中的协商取决于具体情境。收起</span><em>English</em></div>
         <div class="author"><span class="label">作者</span><span><span><a>李甲</a></span><span>黄乙</span></span><em>Li</em></div>
         <div class="journal"><span class="label">出处</span><span class="from">
           <a>《城市研究》</a><span>CSSCI</span><span class="vol">2024年第3期101-112,共12页</span></span></div>
         <div class="subject"><span class="label">关键词</span><span><a>街道</a></span><span><a>协商</a></span></div>
        </div>
      </div>""")
    check(p, title="街道治理与协商", authors="李甲, 黄乙", year="2024", journal="城市研究",
          issue="3", pages="101-112", abstract="街道治理中的协商取决于具体情境。", keywords="街道, 协商")
    expect(p.locator("#btn-save-direct")).not_to_be_visible()
    expect(p.locator("#btn-arm-handover")).to_be_visible()
    card = save_card(p, "街道治理与协商")
    assert "101-112" in card and "2024" in card and "协商取决于具体情境" in card and "认领" not in card
    p.close()
    p = open_paper(CQ, "journal/a/a/2026", """
      <div class="p-info"><div class="collect-tag"><span>社会观察</span></div></div>
      <div class="change-y-p"><span>2026年4期</span></div>
      <ul class="ml-ul Journal"><li><div><a class="title-name" href="/doc/journal/222?sign=private&amp;expireTime=15">组织与行动</a></div>
      <div class="author-name"><div><p class="one-wrap"><a><span>孙甲</span></a><span><span>王乙</span></span></p></div>
      <div class="no-wrap">76-89</div></div></li></ul>""")
    check(p, title="组织与行动", authors="孙甲, 王乙", journal="社会观察", year="2026", issue="4", pages="76-89")
    expect(p.locator("#record-link")).to_have_attribute("href", "https://www.cqvip.com/doc/journal/222")
    p.close()
    p = open_paper(CQ, "search?k=example", """
      <div class="content-arrange"><div class="xy-start b-c-fff item"><div class="c">
        <div class="searchTitle"><span>1.</span><span><a class="title" href="/doc/journal/223?sign=secret">数字<em>治理</em>研究</a></span><span>认领</span></div>
        <div class="firstLine">
          <span class="author authorTag"><span>【期刊论文】</span><span class="dotCss">•</span><span class="auto-grow">
            <span class="a-name"><span>何甲 <sup>1</sup></span></span><span class="a-name"><span>孙乙 2</span></span>
          </span></span>
          <a><span class="hoverSource">《<em>治理</em>研究》</span></a>
          <span class="f-c-d71"><span>2024年第9期 81 - 86， 共6页</span></span>
        </div>
        <div class="author"><a class="organ-name">[1] 示例大学</a></div>
        <div class="abstract"><span>摘要：</span><span class="abstr">数字<em>治理</em>研究片段</span><span>摘要译文</span></div>
        <div class="six-wrap"><span>关键词:</span><span><span class="select_hover">数字治理</span>；<span class="select_hover">协同</span></span></div>
      </div></div></div>""")
    check(p, title="数字治理研究", authors="何甲, 孙乙", journal="治理研究", year="2024", issue="9",
          pages="81-86", keywords="数字治理, 协同", abstract="数字治理研究片段")
    expect(p.locator("#record-link")).to_have_attribute("href", "https://www.cqvip.com/doc/journal/223")
    p.close()
    p = open_paper(CQ, "doc/journal/222", """
      <h1>村务公开和信任</h1>
      <div class="horizontalData-f"><div class="horizontalData-name">作者：</div><div class="horizontalData-content"><a>郑甲</a></div></div>
      <div class="mainContainerDataList-item"><div class="Container-item-title">关键词</div><span>信任；协商</span></div>
      <div class="mainContainerDataList-item"><div class="Container-item-title">出处</div><span>《社会观察》2025年第2期</span></div>""")
    check(p, title="村务公开和信任", authors="郑甲", journal="社会观察", year="2025", issue="2", keywords="信任, 协商")
    p.close()
    print("PASS: VIP classic detail, journal issue, mixed authors, search rows and current detail", flush=True)

    p = open_paper(GS, "scholar?q=local", """
      <div id="gs_res_ccl_mid">
        <div class="gs_r gs_or"><div class="gs_ggs"><div class="gs_or_ggsm"><a href="javascript:void(0)">[PDF]</a>
        <a href="https://example.test/one.pdf">[PDF] example</a></div></div>
        <div class="gs_ri"><h3 class="gs_rt"><span>[图书]</span><a href="https://example.test/first">First record</a></h3>
        <div class="gs_a">A Tester - 1990 - Publisher</div><div class="gs_rs">first snippet</div></div></div>
        <div class="gs_r gs_or"><div class="gs_or_ggsm"><a href="https://example.test/second">[HTML] read</a></div>
        <div class="gs_ri"><h3 class="gs_rt"><a href="https://example.test/doi/abs/10.9999/demo2?token=private">Second <b>record</b></a></h3>
        <div class="gs_a"><a>T Wang</a>, <a>P Hu</a> - Policy Review, 2021 - example.test</div>
        <div class="gs_rs">Collective monitoring in delta towns…</div>
        <div class="gs_fl"><a href="/scholar?cites=1234">被引用次数：1999</a></div></div></div>
        <div class="gs_r"><div class="gs_ri"><h3 class="gs_rt">[引用] 无链接文献</h3>
        <div class="gs_a">王乙 - 乡村治理, 2013</div></div></div>
      </div>""")
    choose = p.locator("#field-record")
    expect(choose).to_be_visible()
    expect(p.locator("#clipper-form")).not_to_be_visible()
    choose.select_option("0")
    check(p, title="First record", year="1990", journal="")
    expect(p.locator("#btn-save-direct")).to_be_visible()
    choose.select_option("2")
    check(p, title="无链接文献", authors="王乙", year="2013")
    expect(p.locator("#record-link")).not_to_be_visible()
    choose.select_option("1")
    check(p, title="Second record", authors="T Wang, P Hu", journal="Policy Review", year="2021", doi="10.9999/demo2")
    expect(p.locator("#btn-save-direct")).not_to_be_visible()
    expect(p.locator("#btn-save-snapshot")).not_to_be_visible()
    p.locator("#citation-details summary").click()
    p.locator("#field-pages").fill("13-29")
    card = save_card(p, "Second record")
    assert "检索片段" in card and "## 摘要" not in card and "delta towns" in card and "13-29" in card
    assert "private" not in card and "first snippet" not in card and "First record" not in card
    p.close()
    p = open_paper(GS, "citations?user=test", """
      <table><tr class="gsc_a_tr"><td class="gsc_a_t"><a class="gsc_a_at" href="/citations?view_op=view_citation">Rural policy</a>
      <div class="gs_gray">T Wang, P Hu</div><div class="gs_gray">Journal of Rural Policy</div></td>
      <td class="gsc_a_y"><span>2011</span></td></tr></table>""")
    check(p, title="Rural policy", authors="T Wang, P Hu", year="2011", journal="Journal of Rural Policy")
    p.close()
    p = open_paper(GS, "citations?view_op=view_citation", """
      <div id="gsc_oci_title_wrapper"><div id="gsc_oci_title_gg"><a href="https://example.test/file">example 中的 [PDF]</a></div>
        <div id="gsc_oci_title"><a href="https://example.test/paper">State capacity</a></div>
      </div>
      <div id="gsc_oci_table">
        <div class="gsc_oci_field">作者</div><div class="gsc_oci_value">Yi Sun, Pei Hu</div>
        <div class="gsc_oci_field">发表日期</div><div class="gsc_oci_value">2022/05</div>
        <div class="gsc_oci_field">期刊</div><div class="gsc_oci_value">State Review</div>
        <div class="gsc_oci_field">简介</div><div class="gsc_oci_value">State capability in the countryside</div>
      </div>""")
    check(p, title="State capacity", authors="Yi Sun, Pei Hu", year="2022", journal="State Review",
          abstract="State capability in the countryside")
    expect(p.locator("#btn-save-direct")).to_be_visible()
    p.close()
    for host, path in ((WF, "verify"), (CQ, "login"), (GS, "sorry/index")):
        p = open_paper(host, path, '<meta name="citation_title" content="should never be saved">')
        expect(p.locator("#status-banner")).to_contain_text("验证页面")
        expect(p.locator("#clipper-form")).not_to_be_visible()
        p.close()
    for _ in range(100):
        if engine.search_theory("monitoring", exact_phrase="delta towns", rerank=False):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("Scholar card did not reach the search index")
    print("PASS: Scholar result isolation, profile, citation, snippet labelling, verification screens and card indexing", flush=True)
