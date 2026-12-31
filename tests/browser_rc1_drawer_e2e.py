"""Keep unsaved Studio annotations across delayed receipts and project changes."""

from playwright.sync_api import expect

from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    loc = page.locator
    root = engine.config.primary_dir
    (root / "Other").mkdir()
    (root / "default" / "editing.md").write_text("合成正文 default editing.md", encoding="utf8")
    page.goto(base, wait_until="domcontentloaded")
    page.wait_for_function("!!state.overview")

    def open_file(name, project="default"):
        page.evaluate("args => openDocDrawer('primary', args[0], args[1], 'chunks')", [project, name])
        expect(loc("#btn-drawer-sync-now")).to_be_visible()

    open_file("editing.md")
    # Hold only delivery of the real receipt and an automatic reading-note save.
    # Studio remains editable while both operations are pending.
    page.evaluate("""() => {
        window.originalSubmit = SyncJobs.submit;
        SyncJobs.submit = async opts => {
            const result = await originalSubmit(opts);
            await new Promise(resolve => window.resumeSync = resolve);
            return result;
        };
        window.originalApi = api;
        api = async (url, opts, onPreview) => {
            if (url === "/api/annotations" && opts.method === "PUT" &&
                "reading_note" in JSON.parse(opts.body)) {
                await new Promise(resolve => window.resumeNote = resolve);
            }
            return originalApi(url, opts, onPreview);
        };
    }""")
    loc("#ann-year").fill("2032")
    loc("#ann-author").fill("合成作者组")
    loc("#btn-drawer-sync-now").click()
    page.wait_for_function("!!window.resumeSync")
    loc("#ann-tags").fill("待核对")
    loc("#ann-role").select_option("作者旧稿")
    loc("#ann-clean-status").select_option("needs_review")
    loc("#btn-drawer-fullscreen").click()
    loc('[data-pr-tfs="inspector"]').click()
    loc("#ann-reading-note").fill("阅读笔记仍在保存")
    page.keyboard.press("Escape")
    loc("#ann-note").fill("尚未提交的普通备注")
    page.wait_for_function("!!window.resumeNote")
    page.evaluate("() => { SyncJobs.submit = originalSubmit; resumeSync(); }")
    expect(loc("#drawer-tab-chunks")).to_contain_text("合成正文 default editing.md")
    expect(loc("#drawer-chunk-count")).to_have_text("1")
    for field, value in {
        "year": "2032", "author": "合成作者组", "tags": "待核对, 作者旧稿", "role": "作者旧稿",
        "clean-status": "needs_review", "note": "尚未提交的普通备注", "reading-note": "阅读笔记仍在保存",
    }.items():
        expect(loc("#ann-" + field)).to_have_value(value)
    assert not engine.studio_store.get_annotation("primary", "editing.md", "default")["note"]
    page.evaluate("() => { api = originalApi; resumeNote(); }")
    expect(loc("#reading-note-status")).to_have_text("已自动保存")
    loc("#btn-save-annotation").click()
    expect(loc("#reading-note-status")).to_have_text("已保存")
    saved = engine.studio_store.get_annotation("primary", "editing.md", "default")
    assert saved["note"] == "尚未提交的普通备注" and saved["reading_note"] == "阅读笔记仍在保存"
    assert "作者旧稿" in saved["tags"] and saved["clean_status"] == "needs_review"

    # The first project sync indexed all its files. Add new documents afterwards.
    def new_file(name):
        (root / "default" / name).write_text("新建合成正文 " + name, encoding="utf8")
        open_file(name)

    new_file("rejected.md")
    loc("#ann-note").fill("失败后继续修改")
    page.route("**/api/sync", lambda route: route.fulfill(status=400, json={"user_message": "模拟拒绝同步"}))
    with page.expect_response("**/api/sync"):
        loc("#btn-drawer-sync-now").click()
    expect(loc("#btn-drawer-sync-now")).to_be_enabled()
    expect(loc("#ann-note")).to_have_value("失败后继续修改")
    page.unroute("**/api/sync")

    new_file("switching.md")
    (root / "Other" / "switching.md").write_text("另一项目的同名文献", encoding="utf8")
    page.evaluate("""() => {
        SyncJobs.submit = () => new Promise(resolve => window.lateReceipt = resolve);
    }""")
    loc("#btn-drawer-sync-now").click()
    page.wait_for_function("!!window.lateReceipt")
    open_file("switching.md", "Other")
    loc("#ann-note").fill("只属于第二个项目")
    page.evaluate("""() => {
        SyncJobs.submit = originalSubmit;
        lateReceipt({task:{status:'done'}});
    }""")
    expect(loc("#ann-note")).to_have_value("只属于第二个项目")
    assert page.evaluate("state.drawerDoc.project") == "Other"
    expect(loc("#drawer-tab-preview")).to_contain_text("另一项目的同名文献")

    new_file("pristine.md")
    loc("#btn-drawer-sync-now").click()
    expect(loc("#drawer-tab-chunks")).to_contain_text("新建合成正文 pristine.md")
    assert page.evaluate("!!state.drawerDoc.doc_id")
    new_file("saving.md")
    page.evaluate("""() => {
        api = async (url, opts, onPreview) => {
            const value = await originalApi(url, opts, onPreview);
            if (url === "/api/annotations" && opts.method === "PUT" && "note" in JSON.parse(opts.body)) {
                await new Promise(resolve => window.finishSave = resolve);
            }
            return value;
        };
    }""")
    loc("#ann-note").fill("已交给后台的备注")
    loc("#btn-save-annotation").click()
    page.wait_for_function("!!window.finishSave")
    loc("#ann-note").fill("等回执时继续写的备注")
    loc("#btn-drawer-sync-now").click()
    expect(loc("#drawer-tab-chunks")).to_contain_text("新建合成正文 saving.md")
    expect(loc("#btn-save-annotation")).to_be_disabled()
    page.evaluate("() => { api = originalApi; finishSave(); }")
    expect(loc("#btn-save-annotation")).to_be_enabled()
    expect(loc("#ann-note")).to_have_value("等回执时继续写的备注")
    assert engine.studio_store.get_annotation("primary", "saving.md", "default")["note"] == "已交给后台的备注"
    assert not requests
    print("PASS: real sync preserves drafts and in-flight saves, rejected sync, stale project and clean reopen")


if __name__ == "__main__":
    main(exercise)
