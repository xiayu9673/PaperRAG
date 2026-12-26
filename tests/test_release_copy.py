"""Cross-check current instructions with the app, extension and release artifacts."""
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import unquote

from paper_rag import __version__
from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT
from scripts.pack_windows_lite import README_WIN_FULL_TXT, README_WIN_TEST_TXT

ROOT = Path(__file__).resolve().parents[1]
TAG = "v" + __version__


def read(path):
    return (ROOT / path).read_text(encoding="utf-8-sig")


def release_log():
    logs = list((ROOT / "docs").glob(f"CHANGELOG_*_{TAG}.md"))
    assert len(logs) == 1, f"Expected exactly one release log for {TAG}"
    return logs[0]


def test_release_version_and_public_links():
    readme = read("README.md")
    manifest = json.loads(read("browser_extension/manifest.json"))
    locked = tomllib.loads(read("uv.lock"))["package"]
    lock_ver = next(pkg["version"] for pkg in locked if pkg["name"] == "paper-rag")
    assert manifest["version"] == lock_ver == __version__
    assert release_log().name in readme and TAG in read(release_log())
    # The development branch documents new behavior, but its download links must all
    # target the same available public version, including the links in the install guide.
    public = re.search(r"\[下载 (v[\d.]+)\]\(https://github.com/xiayu9673/PaperRAG/releases/tag/\1\)", readme)[1]
    if "尚未发布" in read(release_log()):
        assert f"{TAG} 测试分支" in readme and public != TAG
        assert f"正式版 {public}" in read("安装与体验指南.md")
        assert f"releases/tag/{public}" in read(release_log())
    else:
        assert public == TAG
        for doc_path in ("README.md", "安装与体验指南.md", "USAGE.md"):
            doc_text = read(doc_path)
            for stale_dev in ("尚未发布", "本地开发中", "本地开发版", "独立开发分支", "测试分支"):
                assert stale_dev not in doc_text, (doc_path, stale_dev)
    assert f"releases/tag/{public}" in read("安装与体验指南.md")
    packages = {f"PaperRAG_{public}_{os}_{tier}.zip" for os in ("macOS", "Windows") for tier in ("Full", "Lite")}
    assert set(re.findall(rf"/releases/download/{re.escape(public)}/([^)\s]+)", readme)) == packages
    assert readme.count("/releases/download/") == 4
    for page in ("README.md", "USAGE.md", "安装与体验指南.md", "browser_extension/README.md",
                 "docs/PROJECT_CONTEXT.md", "docs/DESIGN_PRINCIPLES.md", release_log()):
        for target in re.findall(r"\]\(([^)]+)\)", read(page)):
            if "://" in target:
                continue
            path, _, fragment = unquote(target).partition("#")
            doc = (ROOT / page).parent / path if path else ROOT / page
            assert doc.is_file(), (page, target)
            if fragment:
                headings = re.findall(r"^#+ (.+)$", read(doc), re.M)
                anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                assert fragment in anchors, (page, target)


def test_workbench_and_plugin_instructions():
    workbench = read("src/paper_rag/web/app.js") + read("src/paper_rag/web/index.html")
    popup = read("browser_extension/popup/popup.html") + read("browser_extension/popup/popup.js")
    for phrase in ("重新加载", "万方", "维普", "Google Scholar", "保存网页快照", "下载离线网页"):
        for doc in (workbench, read("browser_extension/README.md")):
            assert phrase in doc, phrase
    for phrase in ("保存网页快照", "联网补齐延迟加载和跨站图片", "保存后自动同步，方便检索"):
        assert phrase in popup and phrase in read("browser_extension/README.md")
    for phrase in ("批量 AI 摘要", "复制接入指令", "手动复制配置", "核对起始页", "显示已补齐"):
        assert phrase in workbench and phrase in read("USAGE.md"), phrase
    for path in ("README.md", "安装与体验指南.md", "USAGE.md", "browser_extension/README.md",
                 "src/paper_rag/web/app.js", "browser_extension/popup/popup.html", release_log()):
        for stale in ("生成配对码", "输入配对码", "保存后自动后台向量化入库", "本机开发版", "暂缓发布", "老用户升级专用"):
            assert stale not in read(path), (path, stale)


def test_four_guides_and_release_summary():
    workflow = read(".github/workflows/release.yml")
    for platform, launcher, full, lite in (
        ("macOS", "双击安装.command", README_MAC_FULL_TXT, README_MAC_TEST_TXT),
        ("Windows", "双击安装_Windows.bat", README_WIN_FULL_TXT, README_WIN_TEST_TXT),
    ):
        for edition, guide in (("Full", full), ("Lite", lite)):
            assert TAG in guide and f"PaperRAG_{platform}_{edition}" in guide
            assert launcher in guide
            assert "MCP 接入" in read("install.sh" if platform == "macOS" else "install.ps1")
            for phrase in ("保留", "config.toml", "knowledge_base", "重新加载", "无需配对码",
                           "批量 AI 摘要", "云端", "20 个工具", "16 个工具"):
                assert phrase in guide and phrase in workflow, phrase
            assert "扫描件离线 OCR/OXR" not in guide


def test_diagnosis_and_reading_copy():
    for text in (read("README.md"), read("USAGE.md"), read(release_log()),
                 read("src/paper_rag/web/app.js"), read(".github/workflows/release.yml"),
                 README_MAC_FULL_TXT, README_MAC_TEST_TXT, README_WIN_FULL_TXT, README_WIN_TEST_TXT):
        for feature in ("全面诊断", "快速诊断", "已有 AI 摘要", "手写备注", "复制原文及出处"):
            assert feature in text
    assert "Ollama" not in read("docs/PROJECT_CONTEXT.md")


def test_notification_center_copy_and_location():
    for text in (read("README.md"), read("USAGE.md"), read("安装与体验指南.md"),
                 read(release_log()), read(".github/workflows/release.yml"),
                 README_MAC_FULL_TXT, README_MAC_TEST_TXT, README_WIN_FULL_TXT, README_WIN_TEST_TXT):
        assert "通知中心" in text
        assert not any(label in text for label in ("右下角任务栏", "右下角任务坞", "右下角任务会"))
    html = read("src/paper_rag/web/index.html")
    assert 'id="review-jobs"' not in html
    for name in ("btn-notifications", "notification-center", "toast-container", "task-dock"):
        assert html.count(f'id="{name}"') == 1


def test_bulk_clipper_instructions_and_packaged_entry_points():
    for text in (read("README.md"), read("USAGE.md"), read("安装与体验指南.md"),
                 read("browser_extension/README.md"), read("src/paper_rag/web/app.js"),
                 read(".github/workflows/release.yml"), read(release_log()),
                 README_MAC_FULL_TXT, README_MAC_TEST_TXT, README_WIN_FULL_TXT, README_WIN_TEST_TXT):
        for phrase in ("知网", "万方", "维普", "Google Scholar", "20 篇"):
            assert phrase in text, phrase
    assert '"batch.js"' in read("browser_extension/background/service_worker.js")
    assert 'src="batch.js"' in read("browser_extension/popup/popup.html")
    assert "每批最多 20 篇" in read("browser_extension/manifest.json")


def test_v21_workbench_and_distribution_guidance():
    for text in (read("README.md"), read("USAGE.md"), read("安装与体验指南.md"), read(release_log()),
                 read(".github/workflows/release.yml"), README_MAC_FULL_TXT, README_MAC_TEST_TXT,
                 README_WIN_FULL_TXT, README_WIN_TEST_TXT):
        for term in ("打点校准", "SRT", "VTT", "JSON", "定位影印页", "Claude Code", "DeepSeek Harness", "confirmed"):
            assert term in text, term


def test_windows_window_choice_and_recovery_copy():
    for page in (read("README.md"), read("USAGE.md"), read("安装与体验指南.md"),
                 read(release_log()), read(".github/workflows/release.yml"),
                 README_WIN_FULL_TXT, README_WIN_TEST_TXT):
        for term in ("WebView2","-CompatBrowser","Edge","Chrome"):
            assert term in page, term
    for guide in (README_MAC_FULL_TXT,README_MAC_TEST_TXT):
        assert "-CompatBrowser" not in guide
