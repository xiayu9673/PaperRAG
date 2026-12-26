"""Origin and destination must not change while reading hidden views or waiting for IO."""
from playwright.sync_api import expect

from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    rel = "01_访谈转录/共同.txt"
    for name in ("甲", "乙"):
        engine.seed_primary_project_templates(name)
        (engine.config.primary_dir / name / rel).write_text("说话人 1：共同样本" + name + "独有。", encoding="utf8")
        engine.studio_store.upsert_annotation(kb="primary", project=name, relative_path=rel,
                                              note=name+"备注", tags=[name+"标签"], reading_note=name+"笔记")
    assert not engine.sync_primary().errors
    page.goto(base)
    loc = page.locator
    select = loc("#primary-project-select")
    select.select_option("甲")
    loc("#nav-search").click()
    loc("#search-kb-toggle [data-kb=primary]").click()
    loc("#search-project").select_option("甲")
    loc("#search-exact").fill("共同样本")
    loc("#btn-run-search").click()
    expect(loc(".hit-content").first).to_contain_text("甲独有")
    loc("#nav-dashboard").click()
    select.select_option("乙")
    loc("#nav-search").click()
    expect(loc("#search-project")).to_have_value("乙")
    expect(loc(".hit-content").first).to_contain_text("乙独有")
    expect(loc("#search-results")).not_to_contain_text("甲独有")
    loc("#search-project").select_option("")
    expect(loc("#search-results")).to_contain_text("甲独有")
    expect(loc("#search-results")).to_contain_text("乙独有")
    loc("#search-project").select_option("甲")
    expect(select).to_have_value("甲")
    print("PASS primary project tracks sidebar outside search; explicit all-project search retained")

    select.select_option("甲")
    loc("#nav-cleaning").click()
    expect(loc("#review-segments")).to_contain_text("甲独有")
    held = []
    page.route("**/api/review/list", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/review/list"):
        select.select_option("乙")
    expect(loc("#review-breadcrumb")).to_contain_text("乙")
    expect(loc("#review-segments")).not_to_contain_text("甲独有")
    expect(loc("#review-confirm")).to_have_count(0)
    held.pop().continue_()
    expect(loc("#review-segments")).to_contain_text("乙独有")
    print("PASS project switch clears transcript and actions during delayed read")

    select.select_option("甲")
    loc('.tree-item[data-kb=primary][data-sub=""]').click()
    row = loc("#file-table-body tr[data-rel]").first
    row.click()
    expect(loc("#ann-note")).to_have_value("甲备注")
    expect(loc("#ann-reading-note")).to_have_value("甲笔记")
    # Delay delivery only, so the first write is committed when the drawer closes.
    page.evaluate("""() => {
        const send = window.fetch;
        window.fetch = async (...args) => {
            const response = await send(...args);
            if (args[0] === '/api/annotations' && JSON.parse(args[1].body).project === '甲') {
                window.fetch = send;
                await new Promise(resolve => {window.deliverSave = resolve;});
            }
            return response;
        };
    }""")
    with page.expect_request("**/api/annotations") as save:
        loc("#btn-save-annotation").click()
    assert save.value.post_data_json["project"] == "甲"
    page.wait_for_function("!!window.deliverSave")
    page.keyboard.press("Escape")
    select.select_option("乙")
    expect(loc("#browser-breadcrumb")).to_contain_text("乙")
    page.route("**/api/file/preview?*", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/file/preview?*"):
        row.click()
    for key in ("ann-note", "ann-tags", "ann-reading-note"):
        expect(loc("#"+key)).to_have_value("")
        expect(loc("#"+key)).to_be_disabled()
    held.pop().continue_()
    expect(loc("#ann-note")).to_have_value("乙备注")
    expect(loc("#ann-tags")).to_have_value("乙标签")
    expect(loc("#ann-reading-note")).to_have_value("乙笔记")
    loc("#btn-drawer-fullscreen").click()
    loc('[data-pr-tfs="inspector"]').click()
    loc("#ann-reading-note").fill("新乙笔记")
    with page.expect_request("**/api/overview"):
        page.evaluate("window.deliverSave()")
    assert page.evaluate("state.readingNoteDirty && state.readingNoteLastSaved==='乙笔记'")
    expect(loc("#reading-note-status")).to_have_text("已自动保存")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    row.click()
    expect(loc("#ann-reading-note")).to_have_value("新乙笔记")
    page.keyboard.press("Escape")
    assert engine.studio_store.get_annotation("primary", rel, "甲")["reading_note"] == "甲笔记"
    print("PASS delayed save and same-path annotations, reading notes and tags")

    writes = []
    page.on("request", lambda r: writes.append(r.url) if "/api/file/" in r.url and r.method == "POST" else None)
    with page.expect_file_chooser() as picker:
        loc("#btn-pick-files").click()
    select.select_option("甲")
    expect(loc("#browser-breadcrumb")).to_contain_text("甲")
    picker.value.set_files({"name":"来自乙.txt", "mimeType":"text/plain", "buffer":"本次选择时属于乙".encode()})
    expect(loc("#material-import")).to_have_count(0)
    assert not writes
    # Hold a directory read just as a slow drag from Finder would.
    page.evaluate("""() => {
      const event = new Event('drop', {bubbles:true, cancelable:true});
      const item = {webkitGetAsEntry:()=>({isFile:true, name:'导入甲.pdf',
        file(resolve){window.finishRead=()=>resolve(new File(['test'],'导入甲.pdf'));}})};
      Object.defineProperty(event,'dataTransfer',{value:{items:[item]}});
      document.querySelector('#upload-dropzone').dispatchEvent(event);
    }""")
    select.select_option("乙")
    expect(loc("#browser-breadcrumb")).to_contain_text("乙")
    page.evaluate("window.finishRead()")
    expect(loc("#toast-container")).to_contain_text("导入位置已切换")
    assert not writes
    assert page.evaluate("getPrimaryProjectObj('已移除')") is None
    assert not requests
    print("PASS changed file chooser and drop destinations rejected before upload")


if __name__ == "__main__":
    main(exercise)
