"""P2 tests for P2-21 ~ P2-24: installers, macOS app builder, packaging, release gate, pyproject, and docs."""

from __future__ import annotations

import ast
import importlib.metadata
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ---------------------------------------------------------------------------
# P2-21: install.sh
# ---------------------------------------------------------------------------


def test_p2_21_install_sh_syntax_unknown_arg_and_fallbacks(tmp_path: Path) -> None:
    sh_path = PROJECT_ROOT / "install.sh"
    sh_text = sh_path.read_text(encoding="utf-8")

    # 1. Static checks for non-blocking Chrome install & uv python mirror fallback (all OSes)
    assert "if ! install_chrome; then" in sh_text
    assert "UV_PYTHON_INSTALL_MIRROR=" in sh_text
    assert 'python find ">=3.12"' in sh_text
    assert "[ ! -t 0 ]" in sh_text

    if sys.platform == "win32":
        return

    res = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    # 2. Unknown argument must fail fast instead of silently running full installation
    bad_arg = subprocess.run(
        ["bash", str(sh_path), "--definitely-unknown-flag"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert bad_arg.returncode != 0
    assert "未知参数" in bad_arg.stderr

    # 3. Dynamic check: ensure_xcode_clt skips immediately in non-interactive terminal (no infinite loop)
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_xcode = fake_bin / "xcode-select"
    fake_xcode.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    fake_xcode.chmod(0o755)

    # Extract function definitions from install.sh up to echo banner
    fn_block = sh_text.split('echo "================================================================"')[0]
    test_clt_script = tmp_path / "test_clt.sh"
    test_clt_script.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f'PATH="{fake_bin}:/usr/bin:/bin"\n'
        "CHECK_ONLY=0\n"
        'log()  { printf "[LOG] %s\\n" "$*"; }\n'
        'ok()   { printf "[OK] %s\\n" "$*"; }\n'
        'warn() { printf "[WARN] %s\\n" "$*"; }\n'
        'err()  { printf "[ERR] %s\\n" "$*" >&2; }\n'
        + fn_block[fn_block.index("ensure_xcode_clt()") :]
        + "\nensure_xcode_clt\n",
        encoding="utf-8",
    )
    clt_res = subprocess.run(
        ["bash", str(test_clt_script)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert clt_res.returncode == 0, clt_res.stderr + clt_res.stdout
    assert "非交互终端" in clt_res.stdout

    # 4. Dynamic check: model_cache_status falls back to `uv python find ">=3.12"` when no .venv / system py3.12
    fake_uv_bin = tmp_path / "fake_uv_bin"
    fake_uv_bin.mkdir()
    fake_uv = fake_uv_bin / "uv"
    fake_uv.write_text(
        f'#!/usr/bin/env bash\nif [ "$1" = "python" ] && [ "$2" = "find" ]; then echo "{sys.executable}"; exit 0; fi\nexit 1\n',
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)

    # Minimal project copy without .venv
    mini_proj = tmp_path / "mini_proj"
    (mini_proj / "src" / "paper_rag").mkdir(parents=True)
    for fname in ("config.py", "model_cache.py"):
        shutil.copy2(PROJECT_ROOT / "src" / "paper_rag" / fname, mini_proj / "src" / "paper_rag" / fname)
    shutil.copy2(PROJECT_ROOT / "config.example.toml", mini_proj / "config.example.toml")

    # Extract find_uv + model_cache_status from install.sh
    find_uv_src = sh_text[sh_text.index("find_uv()") : sh_text.index("check_python_312_plus()")]
    mcs_start = sh_text.index("model_cache_status()")
    mcs_end = sh_text.index('if [ "$CHECK_ONLY" -eq 1 ]; then', mcs_start)
    mcs_src = sh_text[mcs_start:mcs_end]

    # Seed tiny sentinel in mini_proj's model_cache.py to prove uv-found python actually ran it
    (mini_proj / "src" / "paper_rag" / "model_cache.py").write_text(
        'import json; print(json.dumps({"qwen": True, "bge": True}))\n',
        encoding="utf-8",
    )
    test_mcs = tmp_path / "test_mcs.sh"
    test_mcs.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f'PROJECT_DIR="{mini_proj}"\n'
        f'PATH="{fake_uv_bin}:/bin"\n'  # /bin has no python3.12, forcing uv fallback
        f'UV_BIN="{fake_uv}"\n'
        + find_uv_src
        + "\n"
        + mcs_src
        + "\nmodel_cache_status\n",
        encoding="utf-8",
    )
    mcs_res = subprocess.run(["bash", str(test_mcs)], capture_output=True, text=True, timeout=10)
    assert mcs_res.returncode == 0, mcs_res.stderr
    assert mcs_res.stdout.strip() == "1 1"


# ---------------------------------------------------------------------------
# P2-22: build_macos_app.py + install.ps1
# ---------------------------------------------------------------------------


def test_p2_22_build_macos_app_shlex_quote_and_plistlib_version(tmp_path: Path, monkeypatch) -> None:
    import paper_rag
    from scripts import build_macos_app

    real_run = subprocess.run
    tricky_root = tmp_path / "Work $HOME `uname` Dir"
    tricky_root.mkdir(parents=True)
    monkeypatch.setattr(build_macos_app, "PROJECT_ROOT", tricky_root)
    monkeypatch.setattr(build_macos_app, "_generate_icns", lambda dest: dest.write_bytes(b"icns"))
    monkeypatch.setattr(
        build_macos_app.subprocess,
        "run",
        lambda cmd, *a, **kw: None if cmd and cmd[0] == "codesign" else real_run(cmd, *a, **kw),
    )

    app_dir = tmp_path / "个人rag知识库.app"
    build_macos_app.build_bundle(app_dir)

    # 1. Info.plist parsed via plistlib reflects paper_rag.__version__ (never hardcoded 0.2.0)
    plist_bytes = (app_dir / "Contents" / "Info.plist").read_bytes()
    plist_data = plistlib.loads(plist_bytes)
    assert plist_data["CFBundleVersion"] == paper_rag.__version__
    assert plist_data["CFBundleShortVersionString"] == paper_rag.__version__
    assert plist_data["CFBundleVersion"] != "0.2.0"

    # 2. Launcher script exists and preserves literal $HOME & backticks without expansion
    launcher = app_dir / "Contents" / "MacOS" / "PaperRAGStudio"
    assert launcher.is_file()
    script_text = launcher.read_text(encoding="utf-8")
    assign_lines = [
        line
        for line in script_text.splitlines()
        if line.startswith(("STUDIO_BIN=", "CONFIG_PATH=", "LOG_FILE=", "APP_PROFILE_DIR="))
    ]
    assert len(assign_lines) == 4
    if sys.platform != "win32":
        assert launcher.stat().st_mode & stat.S_IXUSR
        syntax = real_run(["bash", "-n", str(launcher)], capture_output=True, text=True)
        assert syntax.returncode == 0, syntax.stderr
        probe_cmd = "\n".join(assign_lines) + '\nprintf "%s\\n%s\\n%s\\n%s\\n" "$STUDIO_BIN" "$CONFIG_PATH" "$LOG_FILE" "$APP_PROFILE_DIR"\n'
        eval_res = real_run(["bash", "-c", probe_cmd], capture_output=True, text=True)
        assert eval_res.returncode == 0, eval_res.stderr
        evaluated = eval_res.stdout.splitlines()
        assert evaluated == [
            str(tricky_root / ".venv" / "bin" / "paper-rag-studio"),
            str(tricky_root / "config.toml"),
            str(tricky_root / "knowledge_base" / ".index" / "studio.log"),
            str(tricky_root / "knowledge_base" / ".cache" / "chrome_app_profile"),
        ]


def test_p2_22_install_ps1_single_bom_uac_arm64_and_cleanup() -> None:
    ps1_path = PROJECT_ROOT / "install.ps1"
    raw = ps1_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "install.ps1 must start with UTF-8 BOM"
    assert not raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"), "install.ps1 must not have duplicate BOM"

    text = raw.decode("utf-8-sig")
    # PowerShell treats Unicode curly quotes (“ ” ‘ ’) as string delimiters!
    for ch in ("\u201c", "\u201d", "\u2018", "\u2019", "\u201e", "\u201f"):
        assert ch not in text, f"install.ps1 contains PowerShell-breaking curly quote {ch!r}"
    vc_block = text.split("Step 1:")[1].split("Step 2:")[0]
    assert "PROCESSOR_ARCHITECTURE" in vc_block
    assert "[System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture" in vc_block
    assert "vc_redist.arm64.exe" in vc_block
    assert "vc_redist.x64.exe" in vc_block
    assert "[System.ComponentModel.Win32Exception]" in vc_block
    assert "NativeErrorCode -eq 1223" in vc_block
    assert "finally" in vc_block
    assert "Remove-Item -Path $vcInstaller" in vc_block


# ---------------------------------------------------------------------------
# P2-23: Dynamic changelogs, release.yml gate, .gitattributes, package_for_sharing, pyproject.toml
# ---------------------------------------------------------------------------


def test_p2_23_dynamic_changelogs_in_both_packers(tmp_path: Path) -> None:
    from scripts.pack_macos_lite import build_macos_lite_zip
    from scripts.pack_windows_dev_handover import handover_readme
    from scripts.pack_windows_lite import build_windows_lite_zip

    root = tmp_path / "repo"
    root.mkdir()
    for fname in (
        "config.example.toml",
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
    ):
        shutil.copy2(PROJECT_ROOT / fname, root / fname)
    for rel in ("src/paper_rag/__init__.py", "browser_extension/manifest.json", "docs/WINDOWS_TEST_GUIDE.md"):
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROJECT_ROOT / rel, dst)

    (root / "docs" / "CHANGELOG_2026-12-09.md").write_text("# 12-09\n", encoding="utf-8")
    (root / "docs" / "CHANGELOG_2099-01-01.md").write_text("# Future dynamic changelog\n", encoding="utf-8")
    assert "docs/CHANGELOG_2099-01-01.md" in handover_readme(root, "2099-01-02")

    mac_zip = tmp_path / "mac.zip"
    win_zip = tmp_path / "win.zip"
    build_macos_lite_zip(mac_zip, project_root=root)
    build_windows_lite_zip(win_zip, project_root=root)

    with ZipFile(mac_zip) as zf:
        mac_changelogs = [n for n in zf.namelist() if "docs/CHANGELOG_" in n]
        assert mac_changelogs == [
            "PaperRAG_macOS_Lite/docs/CHANGELOG_2026-12-09.md",
            "PaperRAG_macOS_Lite/docs/CHANGELOG_2099-01-01.md",
        ]

    with ZipFile(win_zip) as zf:
        win_changelogs = [n for n in zf.namelist() if "docs/CHANGELOG_" in n]
        assert win_changelogs == [
            "PaperRAG_Windows_Lite/docs/CHANGELOG_2026-12-09.md",
            "PaperRAG_Windows_Lite/docs/CHANGELOG_2099-01-01.md",
        ]


def test_p2_23_release_yml_version_gate_and_gitattributes() -> None:
    # 1. release.yml YAML & version consistency gate
    wf_text = (PROJECT_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    parsed = yaml.safe_load(wf_text)
    steps = parsed["jobs"]["release"]["steps"]
    combined = "\n".join(str(s.get("run", "")) for s in steps)
    assert "bash -n install.sh" in combined
    assert "pyproject.toml" in combined
    assert "src/paper_rag/__init__.py" in combined
    assert "browser_extension/manifest.json" in combined
    assert "GITHUB_REF_NAME" in combined

    # Verify current repository manifests are consistent and valid semver
    pyproject_ver = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    init_text = (PROJECT_ROOT / "src" / "paper_rag" / "__init__.py").read_text(encoding="utf-8")
    init_ver = re.search(r'^__version__\s*=\s*"([^"]+)"', init_text, re.MULTILINE).group(1)
    manifest_ver = json.loads((PROJECT_ROOT / "browser_extension" / "manifest.json").read_text(encoding="utf-8"))["version"]
    assert pyproject_ver == init_ver == manifest_ver
    assert re.fullmatch(r"\d+\.\d+\.\d+", pyproject_ver)

    # 2. .gitattributes rules
    gitattr_path = PROJECT_ROOT / ".gitattributes"
    assert gitattr_path.is_file()
    ga_lines = {line.strip() for line in gitattr_path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.strip().startswith("#")}
    for expected_rule in (
        "*.sh text eol=lf",
        "*.command text eol=lf",
        "*.bat text eol=crlf",
        "*.ps1 text eol=crlf",
        "*.py text eol=lf",
    ):
        assert expected_rule in ga_lines, f"Missing .gitattributes rule: {expected_rule}"


@pytest.mark.parametrize("mode", ["lite", "with-models"])
def test_p2_23_package_for_sharing_permissions_and_exclusions(tmp_path: Path, mode: str) -> None:
    from scripts.package_for_sharing import build_package

    root = tmp_path / "repo"
    (root / "src" / "paper_rag").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    (root / "browser_extension").mkdir(parents=True)
    (root / "README.md").write_text("# README\n", encoding="utf-8")
    (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (root / "config.example.toml").write_text('[oxr]\napi_key = "secret"\n', encoding="utf-8")
    (root / "install.sh").write_bytes(b"#!/usr/bin/env bash\r\necho ok\r\n")
    (root / "双击安装.command").write_bytes(b"#!/usr/bin/env bash\r\necho ok\r\n")
    (root / "src" / "paper_rag" / "__init__.py").write_text('__version__ = "1.0.1"\n', encoding="utf-8")
    (root / "browser_extension" / "manifest.json").write_text('{"version": "1.0.1"}\n', encoding="utf-8")
    # Junk files that MUST be excluded
    (root / "scripts" / "start_backend_hidden.vbs").write_text("WScript.Echo 1\n", encoding="utf-8")
    (root / "scripts" / "debug.log").write_text("log\n", encoding="utf-8")
    (root / "scripts" / "partial.tmp").write_text("tmp\n", encoding="utf-8")
    (root / "scripts" / "ok.py").write_text("print('ok')\n", encoding="utf-8")

    out_zip = tmp_path / "share.zip"
    (root / "config.toml").write_text("private_setting = true", encoding="utf-8")
    count, size_bytes = build_package(mode=mode, output_path=out_zip, project_root=root)
    assert count > 0 and size_bytes > 0

    with ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        assert "PaperRAG/LICENSE" in names
        assert "PaperRAG/config.toml" not in names
        assert zf.namelist().count("PaperRAG/config.example.toml") == 1
        assert "PaperRAG/browser_extension/manifest.json" in names
        assert "PaperRAG/scripts/ok.py" in names
        assert not any(n.endswith((".vbs", ".log", ".tmp")) for n in names), f"Unexpected junk in share zip: {names}"

        for exe_name in ("PaperRAG/install.sh", "PaperRAG/双击安装.command"):
            info = zf.getinfo(exe_name)
            assert info.create_system == 3
            assert info.compress_type == ZIP_DEFLATED
            assert (info.external_attr >> 16) == (0o100000 | 0o755)
            assert b"\r\n" not in zf.read(exe_name)

        cfg = zf.read("PaperRAG/config.example.toml").decode("utf-8")
        assert "private_setting" not in cfg
        assert 'api_key = ""' in cfg


def test_p2_23_pyproject_declares_direct_runtime_imports() -> None:
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    raw_deps = pyproject["project"]["dependencies"]
    declared = {re.split(r"[<>=!~;\s\[]", d, maxsplit=1)[0].strip().lower().replace("_", "-") for d in raw_deps}

    stdlib = set(sys.stdlib_module_names)
    direct_imports: set[str] = set()
    for py in sorted((PROJECT_ROOT / "src" / "paper_rag").rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    direct_imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                direct_imports.add(node.module.split(".")[0])

    # Exclude stdlib, own package, script-mode local `config`, and Windows-only optional extra `rapidocr_onnxruntime`
    runtime_third_party = sorted(
        m for m in direct_imports if m not in stdlib and m not in {"paper_rag", "config", "rapidocr_onnxruntime"}
    )
    pkg_to_dist = importlib.metadata.packages_distributions()
    missing = []
    for mod in runtime_third_party:
        dists = [d.lower().replace("_", "-") for d in pkg_to_dist.get(mod, [])]
        if not any(d in declared for d in dists):
            missing.append((mod, dists))
    assert not missing, f"Undeclared direct runtime imports in pyproject.toml: {missing}"

    uv_bin = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    if Path(uv_bin).is_file():
        res = subprocess.run(
            [uv_bin, "lock", "--offline", "--check"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert res.returncode == 0, res.stderr + res.stdout


# ---------------------------------------------------------------------------
# P2-24: User docs consistency & CHANGELOG sanitization
# ---------------------------------------------------------------------------


def test_p2_24_docs_consistency_and_changelog_compliance() -> None:
    from scripts.pack_windows_dev_handover import handover_readme

    usage = (PROJECT_ROOT / "USAGE.md").read_text(encoding="utf-8")
    assert "⛓" not in usage
    assert "精读状态" not in usage
    assert "paper-rag.exe" in usage
    assert r"\.venv\Scripts\paper-rag.exe" in usage

    guide = (PROJECT_ROOT / "安装与体验指南.md").read_text(encoding="utf-8")
    assert "Ctrl+K" in guide
    assert "paper-rag-mcp.exe" in guide
    assert r"\\.venv\\Scripts\\paper-rag-mcp.exe" in guide

    handover = handover_readme(PROJECT_ROOT, "2026-12-16")
    assert "第 4 步" in handover
    assert "第 5 步" not in handover
    assert "studio.log" in handover
    latest_changelog_path = sorted((PROJECT_ROOT / "docs").glob("CHANGELOG_*.md"))[-1]
    assert latest_changelog_path.name in handover

    changelog = latest_changelog_path.read_text(encoding="utf-8")
    required = (
        "## 一、新功能与核心能力升级",
        "## 二、界面与交互精简",
        "## 三、稳定性与问题修复",
        "## 四、快速验收清单",
        "## 五、待后续更新内容（Roadmap）",
    )
    sections = re.split(r"(?m)^(## [^\n]+)$", changelog)
    assert tuple(sections[1::2]) == required
    for heading, body in zip(sections[1::2], sections[2::2], strict=True):
        assert body.strip(" \t\n-"), f"Empty CHANGELOG section: {heading}"
    assert "/Users/" not in changelog
    assert re.search(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+", changelog) is None
    assert not re.search(r"sk-[A-Za-z0-9]{20,}", changelog)
