"""OPT-07 / OPT-08 tests for LaunchAgent PATH, official READMEs, macOS packaging, CI guardrails, and docs closure."""

from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _make_clean_repo(base: Path, *, with_example: bool = True, with_local_cfg: bool = False) -> Path:
    root = base / "clean_repo"
    root.mkdir(parents=True)
    top_files = [
        "install.sh",
        "双击安装.command",
        "install.ps1",
        "双击安装_Windows.bat",
        "README.md",
        "LICENSE",
        "USAGE.md",
        "安装与体验指南.md",
        "pyproject.toml",
        "uv.lock",
    ]
    if with_example:
        top_files.append("config.example.toml")
    for fname in top_files:
        src = PROJECT_ROOT / fname
        if src.is_file():
            (root / fname).write_bytes(src.read_bytes())

    if with_local_cfg:
        (root / "config.toml").write_text(
            '[paths]\ntheory_dir = "knowledge_base/theory"\n\n'
            '[oxr]\nbase_url = "https://free-oxr.somark.cn"\napi_key = "oxr-secret-key"\n\n'
            '[llm]\nprovider = "deepseek"\napi_key = "sk-secret-key"\n\n'
            '[primary_projects]\n'
            '# example = "/Users/alice/private/fieldwork"\n'
            'my_proj = "/Users/alice/private/actual_mount"\n',
            encoding="utf-8",
        )

    for rel in (
        "src/paper_rag/__init__.py",
        "src/paper_rag/cli.py",
        "src/paper_rag/web_server.py",
        "src/paper_rag/model_cache.py",
        "browser_extension/manifest.json",
        "scripts/build_macos_app.py",
        "scripts/build_windows_app.py",
        "scripts/build_extension_icons.py",
        "scripts/package_for_sharing.py",
        "docs/WINDOWS_TEST_GUIDE.md",
        "docs/CHANGELOG_2026-12-11.md",
    ):
        src = PROJECT_ROOT / rel
        if src.is_file():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
    return root


# ---------------------------------------------------------------------------
# OPT-07: LaunchAgent PATH, official researcher READMEs & pack_macos_lite tests
# ---------------------------------------------------------------------------


def test_opt07_launch_agent_plist_includes_homebrew_and_usr_local_path(tmp_path: Path, monkeypatch) -> None:
    from scripts import build_macos_app

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    plist_path = build_macos_app.install_launch_agent()
    assert plist_path.is_file()
    assert plist_path.parent == fake_home / "Library" / "LaunchAgents"

    plist_data = plistlib.loads(plist_path.read_bytes())
    env_vars = plist_data["EnvironmentVariables"]
    path_parts = env_vars["PATH"].split(":")

    assert "/opt/homebrew/bin" in path_parts
    assert "/usr/local/bin" in path_parts
    assert path_parts.index("/opt/homebrew/bin") < path_parts.index("/usr/local/bin")
    for required in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
        assert required in path_parts
    assert env_vars["HF_HUB_OFFLINE"] == "1"
    assert plist_data["ProcessType"] == "Interactive"


def test_opt07_pack_macos_lite_clean_fallback_permissions_and_privacy(tmp_path: Path) -> None:
    from scripts.pack_macos_lite import build_macos_lite_zip

    # 1. Clean repo without local config.toml -> falls back to config.example.toml
    repo = _make_clean_repo(tmp_path / "case1", with_example=True, with_local_cfg=False)
    assert not (repo / "config.toml").exists()

    # Inject CRLF into entry scripts to prove packer normalizes to LF
    (repo / "install.sh").write_bytes(
        (repo / "install.sh").read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
    )
    (repo / "双击安装.command").write_bytes(
        (repo / "双击安装.command").read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
    )

    # Plant private & junk files that MUST NEVER enter the macOS Lite archive
    (repo / "knowledge_base" / "theory").mkdir(parents=True)
    (repo / "knowledge_base" / "theory" / "private_paper.pdf").write_bytes(b"%PDF-1.7 private")
    (repo / "knowledge_base" / "primary" / "secret_proj").mkdir(parents=True)
    (repo / "knowledge_base" / "primary" / "secret_proj" / "interview.md").write_text("机密田野", encoding="utf-8")
    (repo / "knowledge_base" / ".index").mkdir(parents=True)
    (repo / "knowledge_base" / ".index" / "theory.db").write_bytes(b"sqlite")
    (repo / "knowledge_base" / ".cache" / "qwen3-onnx").mkdir(parents=True)
    (repo / "knowledge_base" / ".cache" / "qwen3-onnx" / "model.onnx").write_bytes(b"onnx")
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_bytes(b"bin")
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (repo / "src" / "paper_rag" / "debug.log").write_text("log", encoding="utf-8")
    (repo / "src" / "paper_rag" / ".DS_Store").write_bytes(b"ds")
    (repo / "src" / "paper_rag" / "bad.vbs").write_text("WScript.Echo 1\n", encoding="utf-8")
    (repo / "src" / "paper_rag" / "__pycache__").mkdir(parents=True)
    (repo / "src" / "paper_rag" / "__pycache__" / "mod.pyc").write_bytes(b"pyc")

    out_zip = tmp_path / "mac_lite.zip"
    res = build_macos_lite_zip(out_zip, project_root=repo, include_models=False)
    assert res["mode"] == "lite"
    assert res["archive_root"] == "PaperRAG_macOS_Lite"

    personal_rx = re.compile(r"/Users/([A-Za-z0-9._-]+)")
    with ZipFile(out_zip, "r") as zf:
        names = zf.namelist()
        name_set = set(names)
        for req in (
            "PaperRAG_macOS_Lite/config.example.toml",
            "PaperRAG_macOS_Lite/LICENSE",
            "PaperRAG_macOS_Lite/docs/CHANGELOG_2026-12-11.md",
            "PaperRAG_macOS_Lite/knowledge_base/theory/_README.md",
            "PaperRAG_macOS_Lite/knowledge_base/primary/_README.md",
            "PaperRAG_macOS_Lite/必读_macOS体验与测试说明.txt",
            "PaperRAG_macOS_Lite/install.sh",
            "PaperRAG_macOS_Lite/双击安装.command",
        ):
            assert req in name_set, f"Missing expected entry: {req}"

        # Executable permission bits (0o755) + Unix create_system + LF line endings
        for exe in ("PaperRAG_macOS_Lite/install.sh", "PaperRAG_macOS_Lite/双击安装.command"):
            info = zf.getinfo(exe)
            assert info.create_system == 3
            assert (info.external_attr >> 16) == (0o100000 | 0o755)
            assert b"\r\n" not in zf.read(exe)

        # Regular file permission bit (0o644)
        assert "PaperRAG_macOS_Lite/config.toml" not in name_set
        cfg_info = zf.getinfo("PaperRAG_macOS_Lite/config.example.toml")
        assert cfg_info.create_system == 3
        assert (cfg_info.external_attr >> 16) == (0o100000 | 0o644)

        # Zero privacy / junk leakage
        allowed_kb = {
            "PaperRAG_macOS_Lite/knowledge_base/theory/_README.md",
            "PaperRAG_macOS_Lite/knowledge_base/primary/_README.md",
        }
        forbidden_parts = (".venv/", ".git/", "knowledge_base/.index/", "knowledge_base/.cache/", "__pycache__", ".DS_Store")
        for entry in names:
            assert not any(bad in entry for bad in forbidden_parts), f"Forbidden entry: {entry}"
            assert not entry.lower().endswith((".vbs", ".log", ".pyc")), f"Forbidden suffix: {entry}"
            if entry.startswith(("PaperRAG_macOS_Lite/knowledge_base/theory/", "PaperRAG_macOS_Lite/knowledge_base/primary/")):
                assert entry in allowed_kb, f"Leaked KB document: {entry}"

        cfg_text = zf.read("PaperRAG_macOS_Lite/config.example.toml").decode("utf-8")
        assert not personal_rx.search(cfg_text)
        parsed_cfg = tomllib.loads(cfg_text)
        assert parsed_cfg["oxr"]["api_key"] == ""
        assert parsed_cfg["llm"]["api_key"] == ""
        assert parsed_cfg["primary_projects"] == {}

    # 2. A missing template must never cause user config to become a release default.
    repo2 = _make_clean_repo(tmp_path / "case2", with_example=False, with_local_cfg=True)
    zip2 = tmp_path / "mac_lite_dirty_cfg.zip"
    build_macos_lite_zip(zip2, project_root=repo2)
    with ZipFile(zip2, "r") as zf:
        assert "PaperRAG_macOS_Lite/config.toml" not in zf.namelist()
        cfg_text2 = zf.read("PaperRAG_macOS_Lite/config.example.toml").decode("utf-8")
        assert "oxr-secret-key" not in cfg_text2
        assert "sk-secret-key" not in cfg_text2
        assert "/Users/alice" not in cfg_text2
        assert "my_proj" not in cfg_text2
        parsed2 = tomllib.loads(cfg_text2)
        assert parsed2["oxr"]["api_key"] == ""
        assert parsed2["llm"]["api_key"] == ""
        assert parsed2["primary_projects"] == {}

    # 3. Fallback to built-in DEFAULT_CONFIG_TOML when neither config.example.toml nor config.toml exists
    repo3 = _make_clean_repo(tmp_path / "case3", with_example=False, with_local_cfg=False)
    zip3 = tmp_path / "mac_lite_default_cfg.zip"
    build_macos_lite_zip(zip3, project_root=repo3)
    with ZipFile(zip3, "r") as zf:
        cfg_text3 = zf.read("PaperRAG_macOS_Lite/config.example.toml").decode("utf-8")
        assert cfg_text3 == cfg_text2
        parsed3 = tomllib.loads(cfg_text3)
        assert parsed3["embedding"]["model_name"] == "Qwen/Qwen3-Embedding-0.6B"
        assert parsed3["primary_projects"] == {}


def test_opt07_official_researcher_readmes_lite_and_full() -> None:
    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT
    from scripts.pack_windows_lite import README_WIN_FULL_TXT, README_WIN_TEST_TXT

    beta_phrases = ("内测", "帮忙测试", "测试缓存", "测试文件", "快速体验清单", "混合检索测试台")
    for label, text in (
        ("mac_lite", README_MAC_TEST_TXT),
        ("mac_full", README_MAC_FULL_TXT),
        ("win_lite", README_WIN_TEST_TXT),
        ("win_full", README_WIN_FULL_TXT),
    ):
        for bad in beta_phrases:
            assert bad not in text.lower() and bad not in text, f"[{label}] Beta/legacy wording found: {bad}"
        assert re.search(r"/Users/[A-Za-z0-9._-]+", text) is None, f"[{label}] Personal macOS path leaked"
        assert re.search(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+", text) is None, f"[{label}] Personal Windows path leaked"
        assert "1~2 分钟" not in text and "首次安装仍可能需要联网" in text
        assert "config.toml" in text and "knowledge_base" in text and "整夹替换" in text
        assert "文献与资料检索" in text, f"[{label}] Missing unified search page label"
        assert "Lite" in text and "Full" in text, f"[{label}] Must clearly distinguish Lite vs Full"

    assert "轻量版" in README_MAC_TEST_TXT and "完整离线版" in README_MAC_FULL_TXT
    assert "轻量版" in README_WIN_TEST_TXT and "完整离线版" in README_WIN_FULL_TXT
    assert "PaperRAG_macOS_Full" in README_MAC_FULL_TXT and "跳过模型下载" in README_MAC_FULL_TXT
    assert "PaperRAG_Windows_Full" in README_WIN_FULL_TXT and "跳过模型下载" in README_WIN_FULL_TXT


# ---------------------------------------------------------------------------
# OPT-08: CI packaging guardrails YAML & live execution
# ---------------------------------------------------------------------------


def test_opt08_ci_workflow_yaml_and_packaging_guardrails(tmp_path: Path) -> None:
    ci_path = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
    ci_text = ci_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(ci_text)

    assert "jobs" in parsed and "test" in parsed["jobs"]
    steps = parsed["jobs"]["test"]["steps"]
    pack_steps = [s for s in steps if "pack_macos_lite.py" in str(s.get("run", ""))]
    assert len(pack_steps) == 1, "Expected a dedicated dual-platform packaging guardrail step in ci.yml"

    step = pack_steps[0]
    assert step.get("shell") == "bash", "Cross-platform packaging step must specify shell: bash"
    run_script = str(step["run"])
    for marker in (
        "scripts/pack_macos_lite.py",
        "scripts/pack_windows_lite.py",
        "config.example.toml",
        "config.toml",
        "LICENSE",
        "CHANGELOG_",
        "/Users/",
        "knowledge_base/theory/",
        ".venv/",
        ".git/",
        ".vbs",
        "0o755",
        r"\r\n",
        r"\xef\xbb\xbf",
    ):
        assert marker in run_script, f"Missing CI guardrail check for: {marker}"

    # Execute the actual CLI packers against the real repo into tmp_path to verify end-to-end compliance
    mac_zip = tmp_path / "mac_ci_check.zip"
    win_zip = tmp_path / "win_ci_check.zip"
    subprocess.run([sys.executable, str(PROJECT_ROOT / "scripts" / "pack_macos_lite.py"), "-o", str(mac_zip)], check=True)
    subprocess.run([sys.executable, str(PROJECT_ROOT / "scripts" / "pack_windows_lite.py"), "-o", str(win_zip)], check=True)

    latest_changelog = sorted((PROJECT_ROOT / "docs").glob("CHANGELOG_*.md"))[-1].relative_to(PROJECT_ROOT).as_posix()
    personal_rx = re.compile(r"/Users/([A-Za-z0-9._-]+)")
    text_suffixes = {".toml", ".md", ".txt", ".sh", ".command", ".bat", ".ps1", ".py", ".js", ".html", ".css", ".json"}

    for zpath, root in ((mac_zip, "PaperRAG_macOS_Lite"), (win_zip, "PaperRAG_Windows_Lite")):
        with ZipFile(zpath, "r") as zf:
            names = zf.namelist()
            name_set = set(names)
            assert f"{root}/config.toml" not in name_set
            assert f"{root}/config.example.toml" in name_set
            assert f"{root}/LICENSE" in name_set
            assert f"{root}/{latest_changelog}" in name_set
            allowed_kb = {
                f"{root}/knowledge_base/theory/_README.md",
                f"{root}/knowledge_base/primary/_README.md",
            }
            for entry in names:
                assert not any(b in entry for b in (".venv/", ".git/", "knowledge_base/.index/", "knowledge_base/.cache/"))
                assert not entry.lower().endswith(".vbs")
                if entry.startswith((f"{root}/knowledge_base/theory/", f"{root}/knowledge_base/primary/")):
                    assert entry in allowed_kb, f"Real repo KB file leaked into {root}: {entry}"
                if Path(entry).suffix.lower() in text_suffixes:
                    txt = zf.read(entry).decode("utf-8-sig", errors="replace")
                    m = personal_rx.search(txt)
                    assert not m, f"Personal path leaked in {entry}: {m.group(0)}"

    with ZipFile(mac_zip, "r") as zf:
        for script_name in ("PaperRAG_macOS_Lite/install.sh", "PaperRAG_macOS_Lite/双击安装.command"):
            info = zf.getinfo(script_name)
            assert info.create_system == 3
            assert (info.external_attr >> 16) & 0o777 == 0o755
            assert b"\r\n" not in zf.read(script_name)

    with ZipFile(win_zip, "r") as zf:
        bat_raw = zf.read("PaperRAG_Windows_Lite/双击安装_Windows.bat")
        assert b"\r\n" in bat_raw
        assert b"\n" not in bat_raw.replace(b"\r\n", b"")
        ps1_raw = zf.read("PaperRAG_Windows_Lite/install.ps1")
        assert ps1_raw.startswith(b"\xef\xbb\xbf")
        assert not ps1_raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")


# ---------------------------------------------------------------------------
# Changelog & Project Context closure checks
# ---------------------------------------------------------------------------


def test_opt_docs_dec12_audit_and_project_context_closure() -> None:
    # These counts and resolved roadmap items belong to the v1.0.3 release only.
    changelog = (PROJECT_ROOT / "docs" / "CHANGELOG_2026-12-12.md").read_text(encoding="utf-8")
    for required_phrase in (
        "7 项 P0",
        "25 项 P1",
        "24 项 P2",
        "8 项体验与工程优化",
        "文献与资料检索",
        "Full",
        "Lite",
        "3 次自动断点续传重试",
    ):
        assert required_phrase in changelog, f"Missing expected changelog summary: {required_phrase}"

    roadmap_section = changelog.split("## 五、待后续更新内容（Roadmap）", 1)[1]
    assert "全面功能测试审计" in roadmap_section
    assert "已随 `v1.0.2` 落地" in roadmap_section
    assert "7. **全面审计修复" not in roadmap_section

    assert "/Users/" not in changelog
    assert re.search(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+", changelog) is None

    ctx = (PROJECT_ROOT / "docs" / "PROJECT_CONTEXT.md").read_text(encoding="utf-8")
    assert "/Users/" not in ctx
    assert re.search(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+", ctx) is None
    assert "test_opt_*.py" in ctx
    assert "v1.0.2" in ctx
