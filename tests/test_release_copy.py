"""Cross-check current instructions with the app, extension and release artifacts."""
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import unquote

import pytest

from paper_rag import __version__
from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT
from scripts.pack_windows_lite import README_WIN_FULL_TXT, README_WIN_TEST_TXT
from scripts.release_notes import release_log, render

ROOT = Path(__file__).resolve().parents[1]
TAG = "v" + __version__


def read(path):
    return (ROOT / path).read_text(encoding="utf-8-sig")


def test_release_version_and_public_links():
    log = release_log(ROOT, TAG)
    readme = read("README.md")
    manifest = json.loads(read("browser_extension/manifest.json"))
    locked = tomllib.loads(read("uv.lock"))["package"]
    lock_ver = next(pkg["version"] for pkg in locked if pkg["name"] == "paper-rag")
    assert manifest["version"] == lock_ver == __version__
    assert log.name in readme and TAG in read(log)
    # The development branch documents new behavior, but its download links must all
    # target the same available public version, including the links in the install guide.
    public = re.search(r"\[下载 (v[\d.]+)\]\(https://github.com/xiayu9673/PaperRAG/releases/tag/\1\)", readme)[1]
    if "尚未发布" in read(log):
        assert f"{TAG} 测试分支" in readme and public != TAG
        assert f"正式版 {public}" in read("安装与体验指南.md")
        assert f"releases/tag/{public}" in read(log)
    else:
        assert public == TAG
        for doc_path in ("README.md", "安装与体验指南.md", "USAGE.md"):
            doc_text = read(doc_path)
            for stale_dev in ("尚未发布", "本地开发中", "本地开发版", "独立开发分支", "测试分支"):
                assert stale_dev not in doc_text, (doc_path, stale_dev)
    assert f"releases/tag/{public}" in read("安装与体验指南.md")
    packages = {f"PaperRAG_{public}_{os}_{tier}.zip" for os in ("macOS", "Windows") for tier in ("Full", "Lite")}
    assert set(re.findall(rf"/releases/download/{re.escape(public)}/([^)\s]+)", readme)) == packages


def test_local_guide_links():
    log = release_log(ROOT, TAG)
    skill = ROOT / ".agents/skills/paper-rag-ui-design"
    for page in (skill / "SKILL.md", *skill.glob("references/*.md"),
                 "README.md", "USAGE.md", "安装与体验指南.md", "browser_extension/README.md",
                 "docs/PROJECT_CONTEXT.md", "docs/DESIGN_PRINCIPLES.md", "docs/ROADMAP.md", log):
        for target in re.findall(r"\]\(([^)]+)\)", read(page)):
            if "://" in target:
                continue
            path, _, fragment = unquote(target).partition("#")
            doc = (ROOT / page).parent / path if path else ROOT / page
            assert doc.is_file(), (page, target)
            if fragment:
                headings = re.findall(r"^#+ (.+)$", read(doc), re.M)
                anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                anchors.update(re.findall(r'<a (?:name|id)="([^"]+)"', read(doc)))
                assert fragment in anchors, (page, target)


def test_public_docs_are_safe_to_distribute():
    # Check the entire published history for leaked paths and keys, never for old headings or counts.
    docs = sorted((ROOT / "docs").glob("CHANGELOG_*.md"))
    assert docs and any(line.strip() and not line.lstrip().startswith("#") for line in read(docs[-1]).splitlines())
    for path in (*docs, "docs/PROJECT_CONTEXT.md", "docs/ROADMAP.md", "README.md", "USAGE.md",
                 "安装与体验指南.md", "browser_extension/README.md"):
        text = read(path)
        assert not re.search(r"/Users/[A-Za-z0-9._-]+|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+|sk-[A-Za-z0-9]{20,}", text), path
    for path in ("README.md", "USAGE.md", "安装与体验指南.md", "browser_extension/README.md",
                 "src/paper_rag/web/app.js", "browser_extension/popup/popup.html", release_log(ROOT, TAG)):
        text = read(path)
        for stale in ("生成配对码", "输入配对码", "保存后自动后台向量化入库", "本机开发版", "暂缓发布", "老用户升级专用"):
            assert stale not in text, (path, stale)


def test_clipper_offline_capture_and_consent():
    for asset in ("browser_extension/README.md", "browser_extension/popup/popup.html"):
        text = read(asset)
        assert "保存网页快照" in text and "联网补齐延迟加载和跨站图片" in text
    assert '"batch.js"' in read("browser_extension/background/service_worker.js")
    assert 'src="batch.js"' in read("browser_extension/popup/popup.html")
    assert "每批最多 20 篇" in read("browser_extension/manifest.json")


def test_installation_and_recovery_guidance():
    for platform, launcher, full, lite in (
        ("macOS", "双击安装.command", README_MAC_FULL_TXT, README_MAC_TEST_TXT),
        ("Windows", "双击安装_Windows.bat", README_WIN_FULL_TXT, README_WIN_TEST_TXT),
    ):
        assert "MCP 接入" in read("install.sh" if platform == "macOS" else "install.ps1")
        for edition, guide in (("Full", full), ("Lite", lite)):
            assert TAG in guide and f"PaperRAG_{platform}_{edition}" in guide
            assert launcher in guide and "保留" in guide and "重新加载" in guide
            assert ("-CompatBrowser" in guide) == (platform == "Windows")
            assert "扫描件离线 OCR/OXR" not in guide
            assert all(term in guide for term in ("上传", "授权", "费用"))
    install = read("安装与体验指南.md")
    assert all(term in install for term in ("WebView2", "-CompatBrowser", "Edge", "Chrome"))
    assert "paper-rag-qualitative" in read("USAGE.md")


def test_rendered_release_matches_archives_and_version():
    log = release_log(ROOT, TAG)
    notes = render(ROOT, TAG, "owner/PaperRAG")
    base = "https://github.com/owner/PaperRAG"
    assert f"{base}/blob/{TAG}/docs/{log.name}" in notes
    assert {url for url in re.findall(r"\]\(([^)]+)\)", notes) if url.endswith(".zip")} == {
        f"{base}/releases/download/{TAG}/PaperRAG_{TAG}_{platform}_{tier}.zip"
        for platform in ("macOS", "Windows") for tier in ("Lite", "Full")
    }
    for required in ("双击安装.command", "双击安装_Windows.bat", "config.toml", "knowledge_base",
                     "首次安装", "联网", "授权", "费用", "上传", "USAGE.md", "安装与体验指南.md"):
        assert required in notes


def test_release_accepts_short_fixes_without_copying_the_backlog(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "ROADMAP.md").write_text("后续研究", encoding="utf8")
    (docs / "CHANGELOG_2099-01-01.md").write_text("新的开发记录", encoding="utf8")
    log = docs / "CHANGELOG_2026-01-01_v1.2.3.md"
    log.write_text("# v1.2.3\n\n修正翻页。见[说明](../USAGE.md)。", encoding="utf8")
    notes = render(tmp_path, "v1.2.3", "sample/app")
    assert "修正翻页" in notes and "/blob/v1.2.3/USAGE.md" in notes
    assert "后续研究" not in notes and "新的开发记录" not in notes
    for invalid in ("# v1.2.3\n", "# v1.2.30\n\n版本不符"):
        log.write_text(invalid, encoding="utf8")
        with pytest.raises(ValueError):
            render(tmp_path, "v1.2.3", "sample/app")
    with pytest.raises(ValueError):
        release_log(tmp_path, "v1.2.4")
    (docs / "CHANGELOG_2026-02-01_v1.2.3.md").touch()
    with pytest.raises(ValueError):
        release_log(tmp_path, "v1.2.3")


def test_installed_guide_links_resolve_offline_or_lead_to_tracked_online_files(tmp_path):
    import posixpath
    from zipfile import ZipFile
    from scripts.pack_macos_lite import build_macos_lite_zip
    from scripts.pack_windows_lite import build_windows_lite_zip

    guides = [
        "README.md", "USAGE.md", "安装与体验指南.md", "browser_extension/README.md",
        release_log(ROOT, TAG).relative_to(ROOT).as_posix(),
    ]
    prefix = f"https://github.com/xiayu9673/PaperRAG/blob/{TAG}/"
    for platform, build in (("macOS", build_macos_lite_zip), ("Windows", build_windows_lite_zip)):
        file = tmp_path / (platform + ".zip")
        build(file, ROOT)
        with ZipFile(file) as bundle:
            members = set(bundle.namelist())
            for page in guides:
                entry = f"PaperRAG_{platform}_Lite/{page}"
                text = bundle.read(entry).decode("utf-8-sig")
                for link in re.findall(r"\]\(([^)]+)\)", text):
                    path = unquote(link.partition("#")[0])
                    if path.startswith(prefix):
                        assert (ROOT / path.removeprefix(prefix)).is_file(), (page, path)
                    elif path and "://" not in path:
                        assert posixpath.normpath(posixpath.join(posixpath.dirname(entry), path)) in members, (page, path)
