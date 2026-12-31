"""Search a synthetic mixed field folder and correct retrieval use without moving a file."""

from playwright.sync_api import expect

from tests.browser_research_e2e import main

FOLDER = "02_田野笔记"
RECORD = "通讯.md"
DRAFT = "水闸案例分析报告（个人精校版）.md"


def exercise(page, engine, base, requests):
    path = engine.config.primary_dir / "default" / FOLDER
    path.mkdir(exist_ok=True)
    (path / RECORD).write_text("水闸启用仍未确定。", encoding="utf8")
    (path / DRAFT).write_text("水闸启用日期已有定论。", encoding="utf8")
    assert not engine.sync_primary(project="default").errors
    engine.studio_store.upsert_annotation(
        kb="primary", project="default", relative_path=f"{FOLDER}/{DRAFT}", tags=["河道"]
    )
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    loc("#nav-search").click()
    loc("#search-kb-toggle [data-kb=primary]").click()
    scope = loc("#search-drafts")
    expect(scope).to_have_value("exclude")
    loc("#search-exact").fill("水闸启用")
    loc("#btn-run-search").click()
    hits = loc("#search-results .hit-card")
    expect(hits).to_have_count(1)
    expect(hits).to_contain_text("仍未确定")
    expect(loc("#search-progress-bar")).to_contain_text("已排除旧稿")
    scope.select_option("include")
    expect(hits).to_have_count(2)
    expect(hits.filter(has_text="已有定论")).to_contain_text("疑似作者旧稿")
    scope.select_option("only")
    expect(hits).to_have_count(1)
    expect(hits).to_contain_text("已有定论")
    loc(".hit-open-btn").click()
    role = loc("#ann-role")
    expect(role).to_be_visible()
    expect(role.locator("option:checked")).to_contain_text("疑似")
    role.select_option("原始资料")
    expect(loc("#ann-tags")).to_have_value("河道, 原始资料")
    with page.expect_response(
        lambda res: res.url.endswith("/api/annotations") and res.request.method == "PUT"
    ) as reply:
        loc("#btn-save-annotation").click()
    assert reply.value.ok
    loc("#btn-drawer-close").click()
    scope.select_option("exclude")
    expect(hits).to_have_count(2)
    loc("#search-kb-toggle [data-kb=theory]").click()
    expect(scope).to_be_hidden()
    loc("#search-kb-toggle [data-kb=primary]").click()
    expect(hits).to_have_count(2)
    hits.filter(has_text="已有定论").locator(".hit-open-btn").click()
    expect(role).to_have_value("原始资料")
    role.select_option("作者旧稿")
    expect(loc("#ann-tags")).to_have_value("河道, 作者旧稿")
    with page.expect_response(lambda res: res.url.endswith("/api/annotations")) as reply:
        loc("#btn-save-annotation").click()
    assert reply.value.ok
    loc("#btn-drawer-close").click()
    page.reload(wait_until="domcontentloaded")
    loc("#nav-search").click()
    loc("#search-kb-toggle [data-kb=primary]").click()
    loc("#search-exact").fill("已有定论")
    loc("#btn-run-search").click()
    expect(loc("#search-results")).to_contain_text("包含作者旧稿")
    scope.select_option("only")
    expect(hits).to_have_count(1)
    expect(hits).to_contain_text("作者旧稿 · 请另核原始证据")
    page.set_viewport_size(dict(width=520, height=800))
    expect(scope).to_be_visible()
    assert scope.evaluate("el => el.getBoundingClientRect().right <= innerWidth")
    assert (path / DRAFT).read_text(encoding="utf8") == "水闸启用日期已有定论。"
    assert not requests
    print("PASS: draft exclusion, include/only, persistent override, narrow window, no changes to source")


if __name__ == "__main__":
    main(exercise)
