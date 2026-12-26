"""Real Studio manual coding. Only generated sources and a private browser profile."""

import os
import re
from pathlib import Path

from playwright.sync_api import expect

from tests.browser_menus import turn_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    (root.parent / "项目乙").mkdir()
    original = "说话人 1 00:01:02\n𠮷，几次？后来又去了几次？\n说话人 2 00:02:20\n补件后我又去了两趟。"
    (root / "代办.txt").write_text(original, "utf8")
    source = engine.config.theory_dir / "合成条文.md"
    source.write_text("# 办事细则\n\n原件齐全时可以代送，代送不等于不用跑。", "utf8")
    assert not engine.sync_primary().errors and not engine.sync_theory().errors
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def q(key):
        return loc('[data-qa="' + key + '"]')

    def code(name):
        return loc(".qa-node").filter(has_text=name)

    def check_width():
        assert not page.evaluate("""()=>[...document.querySelectorAll(
        '.main-canvas,.view.active,.qa-panels,.qa-catalog,.qa-right,#qa-tree,#qa-list,.ev-dialog[open],.ev-dialog-body,.drawer-tabs'
        )].some(e=>e.clientWidth>0 && e.scrollWidth>e.clientWidth+1)""")

    def shot(n):
        if where := os.getenv("QA_SHOTS"):
            page.screenshot(path=str(Path(where) / f"qa-{n}.png"))

    def confirm():
        loc("dialog.action-dialog [value=ok]").click()

    loc("#nav-cleaning").click()
    loc('#review-files [data-file="代办.txt"]').click()
    first = loc(".rv-turn").first
    first.hover()
    first.locator(".rv-body").evaluate("""el=>{
      const n=el.firstChild, start=n.textContent.lastIndexOf("几次");
      getSelection().setBaseAndExtent(n,start,n,start+2);
    }""")
    turn_action(first, "qualify")
    expect(loc("#ev-text")).to_have_value("𠮷，几次？后来又去了几次？")
    expect(loc("#ev-range")).to_contain_text("已选 2 字")
    assert loc("#ev-text").evaluate("e=>e.selectionStart===e.value.lastIndexOf('几次')")
    page.keyboard.press("Escape")
    turn = loc(".rv-turn").nth(1)
    turn.hover()
    turn_action(turn, "qualify")
    expect(loc("#ev-text")).to_have_value("补件后我又去了两趟。")
    loc("#ev-all").click()
    loc('.qa-picker [name="name"]').fill("补件")
    loc("#ev-save").click()
    expect(loc("#ev-save")).to_have_count(0)
    loc("#nav-evidence").click()
    expect(loc("#ev-message")).to_contain_text("1 条摘录")
    loc("#ev-qa").click()
    expect(code("补件")).to_be_visible()
    q("create").click()
    loc('.qa-dialog [name="name"]').fill("出行负担")
    loc('.qa-dialog [name="definition"]').fill("办事过程中本人或代办人承担的出行。")
    loc('.qa-dialog [name="state"]').select_option("active")
    q("save-code").click()
    expect(loc("#qa-top")).to_contain_text("出行负担")
    q("child").click()
    loc('.qa-dialog [name="name"]').fill("本人再次往返")
    q("save-code").click()
    expect(loc("#qa-top")).to_contain_text("出行负担 / 本人再次往返")
    code("全部摘录").click()
    loc(".qa-entry").first.click()
    expect(loc(".qa-quote")).to_contain_text("补件后")
    loc(".qa-choices label").filter(has_text="本人再次往返").click()
    loc(".qa-picker summary").click()
    loc('.qa-picker [name="memo"]').fill("需要核对是否为同一事项")
    q("assign").click()
    expect(loc(".qa-entry")).to_contain_text("本人再次往返")
    code("出行负担").first.click()
    expect(loc("#qa-status")).to_contain_text("1 条摘录")
    loc('[name="direct"]').check()
    expect(loc("#qa-status")).to_contain_text("0 条摘录")
    loc('[name="direct"]').uncheck()
    expect(loc(".qa-entry")).to_have_count(1)
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size({"width": w, "height": h})
        check_width()
        assert page.evaluate("""()=>{const b=document.querySelector('.sidebar-scroll');
          const a=document.querySelector('#btn-open-settings'),n=document.querySelector('#btn-notifications');
          return (innerHeight<820||b.scrollHeight<=b.clientHeight+1) && Math.abs(a.offsetWidth-n.offsetWidth)<=1}""")
        shot(w)
        loc(".qa-entry").first.focus()
        page.keyboard.press("Enter")
        expect(loc(".qa-quote")).to_be_visible()
        loc(".qa-context summary").click()
        expect(loc(".qa-context mark")).to_have_text("补件后我又去了两趟。")
        check_width()
        page.keyboard.press("Escape")
        expect(loc(".qa-entry").first).to_be_focused()
    print(
        "PASS: transcript coding, hierarchy, parent deduplication, context, keyboard and four widths"
    )
    code("本人再次往返").click()
    q("manage").click()
    q("edit-code").click()
    loc('.qa-dialog [name="definition"]').fill("补交后本人仍需前往窗口")
    q("save-code").click()
    expect(loc("dialog.action-dialog")).to_contain_text("1 条旧赋码")
    confirm()
    expect(code("待复核")).to_be_visible()
    code("待复核").click()
    loc(".qa-entry").first.click()
    pending = loc(".qa-mark").filter(has=loc("summary").filter(has_text="本人再次往返"))
    pending.locator("summary").click()
    expect(pending.locator("textarea")).to_have_value("需要核对是否为同一事项")
    pending.get_by_text("已按当前定义复核").click()
    expect(loc(".qa-actions")).to_contain_text("复核")
    loc(".qa-actions summary").click()
    shot("versions")
    q("source").click()
    expect(loc(".ev-reading mark")).to_have_text("补件后我又去了两趟。")
    loc("#ev-back").click()
    expect(loc("#qa-status")).to_contain_text("0 条摘录")
    code("全部摘录").click()
    expect(loc(".qa-entry")).to_have_count(1)
    code("补件").click()
    q("manage").click()
    loc(".qa-dialog summary").filter(has_text="合并或停用").click()
    loc('.qa-dialog [name="target"]').select_option(label="出行负担")
    q("merge").click()
    expect(loc("dialog.action-dialog")).to_contain_text("1 条转入待复核")
    confirm()
    expect(loc("#qa-top")).to_contain_text("已合并")
    q("manage").click()
    q("unmerge").click()
    confirm()
    expect(loc("#qa-top")).to_contain_text("暂定")
    q("manage").click()
    loc(".qa-dialog summary").filter(has_text="拆分为子码").click()
    loc('.qa-dialog [name="branches"]').fill("本人补件\n委托补件")
    q("split").click()
    expect(loc("dialog.action-dialog")).to_contain_text("逐句复核")
    confirm()
    expect(code("委托补件")).to_be_visible()
    expect(loc("#qa-top")).to_contain_text("1 条待复核")
    loc("#primary-project-select").select_option("项目乙")
    expect(loc("#qa-status")).to_contain_text("0 条摘录")
    expect(loc("#qa-workbench")).not_to_contain_text("出行负担")
    loc("#primary-project-select").select_option("default")
    expect(code("委托补件")).to_be_visible()
    print("PASS: version impact, per-sentence recheck, source return and scope switch")
    loc("#nav-search").click()
    loc("#search-kb-toggle [data-kb=theory]").click()
    loc("#search-exact").fill("原件齐全")
    loc("#btn-run-search").click()
    loc(".hit-open-btn").first.click()
    expect(loc(".matched-passage")).to_contain_text("代送")
    loc("#ev-code").click()
    expect(loc("#ev-text")).to_have_value(re.compile("原件齐全"))
    q("literal").click()
    expect(loc('.qa-picker [name="name"]')).to_have_value("原件齐全")
    loc("#ev-save").click()
    expect(loc("#ev-save")).to_have_count(0)
    page.keyboard.press("Escape")
    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    code("原件齐全").click()
    loc(".qa-entry").first.click()
    expect(loc(".qa-quote")).to_have_text("原件齐全")
    source.write_text("# 版本变化\n\n原件齐全时可以代送，代送不等于不用跑。", "utf8")
    q("source").click()
    expect(loc(".qa-dialog .ev-warn")).to_contain_text("旧摘录")
    expect(q("copy")).to_have_count(0)
    expect(q("assign")).to_have_count(0)
    page.keyboard.press("Escape")
    assert not requests
    print(
        "PASS: direct theory selection, in-vivo code and stale source refusal without AI requests"
    )

    # Seed enough real endpoints to test paging; two leaf names intentionally repeat.
    grouped = engine.config.theory_dir / "过程记录.txt"
    grouped.write_text(
        "\n\n".join(f"第{i:03d}处，窗口再次要求补件。" for i in range(53)), "utf8"
    )
    assert not engine.sync_theory().errors
    page.evaluate("""async()=>{
      const request=(name,data)=>api('/api/evidence/'+name,{method:'POST',
         headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
      const {project,space_id,generation}=await request('open',{project:'default'});
      const post=(name,data={})=>request(name,{project,space_id,generation,...data});
      const codes=[];
      for(const name of ['返工','时延']){
        const {id}=await post('qa/create',{name,serial:(await post('qa/book')).serial});
        const leaf=await post('qa/create',{parent_id:id,name:'再次补件',serial:(await post('qa/book')).serial});
        codes.push({id:leaf.id,rev:1});
      }
      for(let i=0;i<53;i++){
        const exact='第'+String(i).padStart(3,'0')+'处，窗口再次要求补件。';
        const {ticket,start,stop}=await post('prepare',{source_project:'',kb:'theory',rel_path:'过程记录.txt',hint:exact});
        await post('items',{ticket,start,stop,exact,coding:{serial:(await post('qa/book')).serial,codes}});
      }
    }""")
    q("back").click()
    loc("#ev-qa").click()
    code("返工").click()
    expect(loc(".qa-entry")).to_have_count(50)
    q("more").click()
    expect(loc(".qa-entry")).to_have_count(53)
    last = loc(".qa-entry").last
    expect(last).to_contain_text("返工 / 再次补件")
    expect(last).to_contain_text("时延 / 再次补件")
    last.click()
    expect(loc(".qa-quote")).to_contain_text("第000处")
    q("source").click()
    expect(loc(".ev-reading mark")).to_contain_text("第000处")
    with page.expect_response("**/api/evidence/qa/book"):
        loc("#ev-back").click()
    expect(loc(".qa-entry")).to_have_count(53)
    expect(last).to_be_in_viewport()
    assert not requests
    print("PASS: duplicated child names, 53 records and second-page scroll restore")


if __name__ == "__main__":
    main(exercise)
