"""P1 tests for cross-platform installers, launchers, Full/Lite packaging, and release pipeline."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _create_clean_checkout(base: Path) -> Path:
    """Create a minimal clean CI checkout (NO config.toml, NO knowledge_base/)."""
    root = base / "repo"
    root.mkdir(parents=True)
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
        src = PROJECT_ROOT / fname
        if src.is_file():
            (root / fname).write_bytes(src.read_bytes())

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
        "docs/CHANGELOG_2026-12-09.md",
        "docs/CHANGELOG_2026-12-11.md",
    ):
        src = PROJECT_ROOT / rel
        if src.is_file():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
    return root


def _seed_mock_models_and_private_junk(root: Path, monkeypatch) -> tuple[dict[str, int], dict[str, int]]:
    """Populate small mock Qwen3 + BGE caches (with symlinks/blobs) plus private files that MUST be excluded."""
    from paper_rag import model_cache

    qwen_specs = {
        "config.json": 12,
        "tokenizer.json": 24,
        "onnx/model_int8.onnx": 64,
    }
    bge_specs = {
        "config.json": 10,
        "tokenizer.json": 20,
        "tokenizer_config.json": 14,
        "special_tokens_map.json": 16,
        "onnx/model_int8.onnx": 80,
    }
    monkeypatch.setattr(model_cache, "QWEN3_FILES", qwen_specs)
    monkeypatch.setattr(model_cache, "BGE_FILES", bge_specs)

    cache_dir = root / "knowledge_base" / ".cache"

    # Qwen3 mock cache + huggingface internal download cache that should be excluded
    qwen_dir = cache_dir / "qwen3-onnx"
    for rel, size in qwen_specs.items():
        p = qwen_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"q" * size)
    (qwen_dir / ".cache" / "huggingface").mkdir(parents=True, exist_ok=True)
    (qwen_dir / ".cache" / "huggingface" / "download.lock").write_text("junk", encoding="utf-8")

    # BGE mock cache with real blobs/ + symlinks inside snapshots/<rev>/ + .locks/
    rev = "a" * 40
    bge_repo = cache_dir / "fastembed" / "models--onnx-community--bge-reranker-v2-m3-ONNX"
    (bge_repo / "refs").mkdir(parents=True, exist_ok=True)
    (bge_repo / "refs" / "main").write_text(rev + "\n", encoding="ascii")
    blobs_dir = bge_repo / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    snap_dir = bge_repo / "snapshots" / rev
    meta: dict[str, dict[str, object]] = {}
    for idx, (rel, size) in enumerate(bge_specs.items()):
        blob_file = blobs_dir / f"blob_{idx}"
        blob_file.write_bytes(b"b" * size)
        snap_file = snap_dir / rel
        snap_file.parent.mkdir(parents=True, exist_ok=True)
        rel_target = os.path.relpath(blob_file, snap_file.parent)
        try:
            os.symlink(rel_target, snap_file)
        except OSError:
            snap_file.write_bytes(blob_file.read_bytes())
        meta[f"snapshots/{rev}/{rel}"] = {"size": size, "blob_id": f"blob_{idx}"}
    (bge_repo / "files_metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (cache_dir / "fastembed" / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n", encoding="ascii")
    (cache_dir / "fastembed" / ".locks").mkdir(parents=True, exist_ok=True)
    (cache_dir / "fastembed" / ".locks" / "tmp.lock").write_text("lock", encoding="ascii")

    # Private / unrelated files that MUST NEVER enter either Lite or Full zips
    (cache_dir / "fastembed" / "models--jinaai--unrelated" / "model.onnx").parent.mkdir(parents=True, exist_ok=True)
    (cache_dir / "fastembed" / "models--jinaai--unrelated" / "model.onnx").write_bytes(b"other")
    (cache_dir / "chrome_app_profile").mkdir(parents=True, exist_ok=True)
    (cache_dir / "chrome_app_profile" / "Cookies").write_bytes(b"secret-cookie")
    (cache_dir / "edge_chrome_app_profile").mkdir(parents=True, exist_ok=True)
    (cache_dir / "edge_chrome_app_profile" / "Cookies").write_bytes(b"secret-cookie")
    (root / "knowledge_base" / "theory").mkdir(parents=True, exist_ok=True)
    (root / "knowledge_base" / "theory" / "private_paper.pdf").write_bytes(b"%PDF-private")
    (root / "knowledge_base" / "primary" / "secret_proj").mkdir(parents=True, exist_ok=True)
    (root / "knowledge_base" / "primary" / "secret_proj" / "interview.md").write_text("机密访谈", encoding="utf-8")
    (root / "knowledge_base" / ".index").mkdir(parents=True, exist_ok=True)
    (root / "knowledge_base" / ".index" / "theory.db").write_bytes(b"sqlite")
    (root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    (root / ".venv" / "bin" / "python").write_bytes(b"bin")
    return qwen_specs, bge_specs


def test_config_example_toml_clean_and_valid() -> None:
    from paper_rag.config import load_config

    example_path = PROJECT_ROOT / "config.example.toml"
    assert example_path.is_file()
    raw = example_path.read_text(encoding="utf-8")
    assert re.search(r"/Users/[A-Za-z0-9._-]+/", raw) is None
    parsed = tomllib.loads(raw)
    assert parsed["oxr"]["api_key"] == ""
    assert parsed["llm"]["api_key"] == ""
    assert parsed["primary_projects"] == {}

    cfg = load_config(example_path)
    assert cfg.embedding.model_name == "Qwen/Qwen3-Embedding-0.6B"
    assert cfg.reranker.model_name == "BAAI/bge-reranker-v2-m3-int8"
    assert cfg.mounted_primary_projects == {}


@pytest.mark.parametrize("platform", ["macOS", "Windows"])
@pytest.mark.parametrize("edition", ["Lite", "Full"])
def test_upgrade_preserves_user_config(tmp_path: Path, monkeypatch, platform: str, edition: str) -> None:
    """Exercise a real overlay, then run the packaged installer's config step on its native OS."""
    from paper_rag.config import load_config
    from scripts.pack_macos_lite import build_macos_lite_zip
    from scripts.pack_windows_lite import build_windows_lite_zip

    repo = _create_clean_checkout(tmp_path)
    full = edition == "Full"
    if full:
        _seed_mock_models_and_private_junk(repo, monkeypatch)
    archive = tmp_path / "update.zip"
    if platform == "macOS":
        build_macos_lite_zip(archive, project_root=repo, include_models=full)
    else:
        build_windows_lite_zip(archive, project_root=repo, include_models=full, include_starter_files=True)

    # Keep even the deepest model snapshot below the Windows PowerShell 5.1 path limit.
    with tempfile.TemporaryDirectory(prefix="pr-") as temp:
        target = Path(temp) / "旧 安装"
        installed = target / f"PaperRAG_{platform}_{edition}"
        installed.mkdir(parents=True)
        cfg = installed / "config.toml"
        custom = (
            "# 保留注释及换行\r\n[paths]\r\ntheory_dir = '个人 文献'\r\n"
            "[primary_projects]\r\nfield = '../田野 记录'\r\n"
            "[llm]\r\napi_key = 'test-llm'\r\n[oxr]\r\napi_key = 'test-oxr'\r\n"
            "[reranker]\r\nenabled = false\r\n"
        ).encode("utf-8")
        cfg.write_bytes(custom)
        sample = installed / "knowledge_base" / "theory" / "old.md"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(b"old document")
        template = installed / "config.example.toml"
        template.write_bytes(b"old template")
        native_mac = platform == "macOS" and sys.platform == "darwin"
        native_win = platform == "Windows" and sys.platform == "win32"
        if native_mac:
            subprocess.run(["ditto", "-x", "-k", archive, target], check=True, timeout=45)
        elif native_win:
            # CI launches pytest from pwsh. Its Archive module uses a newer .NET API
            # than Windows PowerShell 5.1 provides, so load 5.1's own module.
            subprocess.run(
                [
                    "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; "
                    r'Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Archive\Microsoft.PowerShell.Archive.psd1"; '
                    "Expand-Archive -LiteralPath $env:PR_ZIP "
                    "-DestinationPath $env:PR_TARGET -Force",
                ],
                env={**os.environ, "PR_ZIP": str(archive), "PR_TARGET": str(target)},
                check=True, timeout=60,
            )
        else:
            with ZipFile(archive) as zf:
                zf.extractall(target)
        assert cfg.read_bytes() == custom
        assert sample.read_bytes() == b"old document"
        assert tomllib.loads(template.read_text(encoding="utf-8"))["primary_projects"] == {}
        loaded = load_config(cfg)
        assert loaded.mounted_primary_projects == {"field": (target / "田野 记录").resolve()}
        assert loaded.theory_dir == (installed / "个人 文献").resolve()
        assert (loaded.llm.api_key, loaded.oxr.api_key) == ("test-llm", "test-oxr")
        assert not loaded.reranker.enabled

        if native_mac or native_win:
            if native_mac:
                cmd = ["bash", "install.sh", "--init-config-only"]
            else:
                cmd = [
                    "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", "install.ps1", "-InitConfigOnly",
                ]
            subprocess.run(cmd, cwd=installed, check=True, timeout=20)
            assert cfg.read_bytes() == custom
            # Fresh install and repeated install must work without any network or desktop changes.
            cfg.unlink()
            subprocess.run(cmd, cwd=installed, check=True, timeout=20)
            assert cfg.read_bytes() == template.read_bytes()
            fresh = load_config(cfg)
            assert fresh.mounted_primary_projects == {}
            assert not fresh.llm.api_key and not fresh.oxr.api_key
            cfg.write_bytes(custom)
            template.unlink()
            subprocess.run(cmd, cwd=installed, check=True, timeout=20)
            assert cfg.read_bytes() == custom
            cfg.unlink()
            assert subprocess.run(cmd, cwd=installed, timeout=20).returncode != 0
            assert not cfg.exists()
            assert not (installed / ".venv").exists()


def test_pack_macos_lite_and_full_in_clean_checkout(tmp_path: Path, monkeypatch) -> None:
    from paper_rag.model_cache import default_cache_status
    from scripts.pack_macos_lite import build_macos_lite_zip

    clean_root = _create_clean_checkout(tmp_path)
    assert not (clean_root / "config.toml").exists()
    assert not (clean_root / "knowledge_base").exists()

    # 1. A clean checkout must ship the template and starter guides only.
    lite_zip = tmp_path / "mac_lite.zip"
    res_lite = build_macos_lite_zip(lite_zip, project_root=clean_root)
    assert res_lite["mode"] == "lite"
    assert res_lite["archive_root"] == "PaperRAG_macOS_Lite"
    with ZipFile(lite_zip, "r") as zf:
        names = set(zf.namelist())
        assert "PaperRAG_macOS_Lite/config.toml" not in names
        assert "PaperRAG_macOS_Lite/config.example.toml" in names
        assert "PaperRAG_macOS_Lite/knowledge_base/theory/_README.md" in names
        assert "PaperRAG_macOS_Lite/knowledge_base/primary/_README.md" in names
        assert "PaperRAG_macOS_Lite/install.sh" in names
        assert "PaperRAG_macOS_Lite/双击安装.command" in names
        # Verify Unix executable bit and LF line endings
        sh_info = zf.getinfo("PaperRAG_macOS_Lite/install.sh")
        assert (sh_info.external_attr >> 16) & 0o777 == 0o755
        assert b"\r\n" not in zf.read("PaperRAG_macOS_Lite/install.sh")
        cfg_text = zf.read("PaperRAG_macOS_Lite/config.example.toml").decode("utf-8")
        assert re.search(r"/Users/[A-Za-z0-9._-]+/", cfg_text) is None
        assert tomllib.loads(cfg_text)["embedding"]["model_name"] == "Qwen/Qwen3-Embedding-0.6B"

    # 2. Full zip fails fast when models are absent
    with pytest.raises(RuntimeError, match="离线模型缓存不完整"):
        build_macos_lite_zip(tmp_path / "mac_full_fail.zip", project_root=clean_root, include_models=True)

    # 3. Full zip with mock validated models excludes private data, .venv, chrome_app_profile, blobs/
    _seed_mock_models_and_private_junk(clean_root, monkeypatch)
    full_zip = tmp_path / "mac_full.zip"
    res_full = build_macos_lite_zip(full_zip, project_root=clean_root, include_models=True)
    assert res_full["mode"] == "full"
    assert res_full["archive_root"] == "PaperRAG_macOS_Full"

    extract_dir = tmp_path / "extracted_mac_full"
    with ZipFile(full_zip, "r") as zf:
        names = zf.namelist()
        assert "PaperRAG_macOS_Full/config.toml" not in names
        assert "PaperRAG_macOS_Full/config.example.toml" in names
        assert any(n.endswith("knowledge_base/.cache/qwen3-onnx/onnx/model_int8.onnx") for n in names)
        assert any(
            "knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX/snapshots/" in n
            and n.endswith("onnx/model_int8.onnx")
            for n in names
        )
        forbidden = (
            ".venv/",
            "chrome_app_profile",
            "edge_chrome_app_profile",
            "private_paper.pdf",
            "interview.md",
            "theory.db",
            "models--jinaai--unrelated",
            "/blobs/",
            "/.locks/",
        )
        for entry in names:
            assert not any(bad in entry for bad in forbidden), f"Leaked entry in macOS Full zip: {entry}"
        readme_text = zf.read("PaperRAG_macOS_Full/必读_macOS体验与测试说明.txt").decode("utf-8")
        assert "完整离线版" in readme_text
        assert "首次安装仍可能需要联网" in readme_text and "跳过模型下载" in readme_text
        assert "PaperRAG_macOS_Full" in readme_text
        zf.extractall(extract_dir)

    extracted_cache = extract_dir / "PaperRAG_macOS_Full" / "knowledge_base" / ".cache"
    assert default_cache_status(extracted_cache) == {"qwen": True, "bge": True}


def test_pack_windows_lite_starter_and_full_with_mock_models(tmp_path: Path, monkeypatch) -> None:
    from paper_rag.model_cache import default_cache_status
    from scripts.pack_windows_lite import build_windows_lite_zip

    clean_root = _create_clean_checkout(tmp_path)

    # 1. CI Lite with starter files includes the template and guides even without a local KB.
    ci_lite_zip = tmp_path / "win_ci_lite.zip"
    res_lite = build_windows_lite_zip(ci_lite_zip, project_root=clean_root, include_starter_files=True)
    assert res_lite["mode"] == "lite"
    assert res_lite["archive_root"] == "PaperRAG_Windows_Lite"
    with ZipFile(ci_lite_zip, "r") as zf:
        names = set(zf.namelist())
        assert "PaperRAG_Windows_Lite/config.toml" not in names
        assert "PaperRAG_Windows_Lite/config.example.toml" in names
        assert "PaperRAG_Windows_Lite/knowledge_base/theory/_README.md" in names
        assert "PaperRAG_Windows_Lite/knowledge_base/primary/_README.md" in names
        ps1_bytes = zf.read("PaperRAG_Windows_Lite/install.ps1")
        assert ps1_bytes.startswith(b"\xef\xbb\xbf")
        assert not ps1_bytes.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")

    # 2. Full zip fails fast when models are absent
    with pytest.raises(RuntimeError, match="离线模型缓存不完整"):
        build_windows_lite_zip(tmp_path / "win_full_fail.zip", project_root=clean_root, include_models=True)

    # 3. Full zip with mock validated models
    _seed_mock_models_and_private_junk(clean_root, monkeypatch)
    full_zip = tmp_path / "win_full.zip"
    res_full = build_windows_lite_zip(full_zip, project_root=clean_root, include_models=True)
    assert res_full["mode"] == "full"
    assert res_full["archive_root"] == "PaperRAG_Windows_Full"

    extract_dir = tmp_path / "extracted_win_full"
    with ZipFile(full_zip, "r") as zf:
        names = zf.namelist()
        assert "PaperRAG_Windows_Full/config.toml" not in names
        assert "PaperRAG_Windows_Full/config.example.toml" in names
        assert "PaperRAG_Windows_Full/knowledge_base/theory/_README.md" in names
        assert "PaperRAG_Windows_Full/knowledge_base/primary/_README.md" in names
        assert any(n.endswith("knowledge_base/.cache/qwen3-onnx/onnx/model_int8.onnx") for n in names)
        assert any(
            "knowledge_base/.cache/fastembed/models--onnx-community--bge-reranker-v2-m3-ONNX/snapshots/" in n
            and n.endswith("onnx/model_int8.onnx")
            for n in names
        )
        forbidden = (
            ".venv/",
            "chrome_app_profile",
            "edge_chrome_app_profile",
            "private_paper.pdf",
            "interview.md",
            "theory.db",
            "models--jinaai--unrelated",
            "/blobs/",
            "/.locks/",
            ".vbs",
        )
        for entry in names:
            assert not any(bad in entry for bad in forbidden), f"Leaked entry in Windows Full zip: {entry}"
        readme_text = zf.read("PaperRAG_Windows_Full/必读_Windows体验与测试说明.txt").decode("utf-8-sig")
        assert "完整离线版" in readme_text
        assert "首次安装仍可能需要联网" in readme_text and "跳过模型下载" in readme_text
        assert "PaperRAG_Windows_Full" in readme_text
        zf.extractall(extract_dir)

    extracted_cache = extract_dir / "PaperRAG_Windows_Full" / "knowledge_base" / ".cache"
    assert default_cache_status(extracted_cache) == {"qwen": True, "bge": True}


def test_handover_never_replaces_config(tmp_path: Path, monkeypatch) -> None:
    from scripts import pack_windows_dev_handover as handover

    repo = _create_clean_checkout(tmp_path)
    _seed_mock_models_and_private_junk(repo, monkeypatch)
    (repo / "config.toml").write_text("private_setting = true", encoding="utf-8")
    monkeypatch.setattr(handover, "GLOBAL_RULE", tmp_path / "missing-rule.md")
    out = tmp_path / "handover.zip"
    handover.build_handover_zip(out, project_root=repo)
    with ZipFile(out) as zf:
        assert not any(Path(entry).name.lower() == "config.toml" for entry in zf.namelist())
        assert any(entry.endswith("onnx/model_int8.onnx") for entry in zf.namelist())


def test_release_requires_same_commit_cross_platform_checks() -> None:
    workflows = PROJECT_ROOT / ".github" / "workflows"
    release = yaml.safe_load((workflows / "release.yml").read_text(encoding="utf-8"))
    ci = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))
    publish = release["jobs"]["release"]
    needs = publish["needs"]
    dependencies = [needs] if isinstance(needs, str) else needs
    verify = next((release["jobs"][key] for key in dependencies
                   if release["jobs"][key].get("uses") == "./.github/workflows/ci.yml"), None)
    assert verify is not None, "The tagged commit must pass cross-platform CI before publishing"
    # Preserve the implicit success condition on dependencies.
    assert not re.search(r"\b(always|cancelled|failure)\s*\(", publish.get("if", ""), re.I)
    assert verify["with"]["release_candidate"] is True
    assert "workflow_call" in ci.get("on", ci.get(True, {}))  # PyYAML parses "on" as True
    checks = ci["jobs"]
    platforms = {"macos-latest", "windows-latest"}
    assert platforms <= set(checks["test"]["strategy"]["matrix"]["os"])
    win_export, mac, win_restore = (checks[k] for k in ("export-fixture", "test", "import-fixture"))
    assert win_export["runs-on"] == win_restore["runs-on"] == "windows-latest"
    assert "export-fixture" in mac["needs"] and "test" in win_restore["needs"]
    assert "inputs.release_candidate" in win_restore["if"]
    assert "needs.export-fixture.result == 'success'" in mac["if"]
    for sender, receiver, name in [(win_export, mac, "synthetic-windows-latest"),
                                   (mac, win_restore, "synthetic-macos-latest")]:
        for job, tool, stage in [(sender, "upload-artifact", "produce"),
                                 (receiver, "download-artifact", "consume")]:
            artifact, = [s for s in job["steps"] if tool in s.get("uses", "") and s["with"]["name"] == name]
            command, = [s for s in job["steps"] if "tests.portable_backup " + stage in s.get("run", "")]
            for step in (artifact, command):
                assert not step.get("continue-on-error")
                if job is mac:
                    assert "runner.os == 'macOS'" in step["if"]
                    assert "needs.export-fixture.result == 'success'" in step["if"]
            assert (job["steps"].index(command) < job["steps"].index(artifact)) == (stage == "produce")
    assert not any(checks[key].get("continue-on-error") for key in ("test", "export-fixture", "import-fixture"))
    assert "inputs.release_candidate" in checks["export-fixture"]["if"]
    assert any("pytest" in step.get("run", "") and not step.get("continue-on-error")
               for step in checks["test"]["steps"])


def test_release_workflow_yaml_dual_editions() -> None:
    wf_path = PROJECT_ROOT / ".github" / "workflows" / "release.yml"
    wf_text = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(wf_text)
    steps = parsed["jobs"]["release"]["steps"]
    combined_run = "\n".join(str(s.get("run", "")) for s in steps)

    assert "uv run pytest -v" in combined_run
    assert "bash -n install.sh" in combined_run
    assert "PaperRAG_${TAG}_macOS_Lite.zip" in combined_run
    assert "PaperRAG_${TAG}_Windows_Lite.zip" in combined_run
    assert "paper_rag.cli --config config.toml warmup" in combined_run
    assert "src/paper_rag/model_cache.py" in combined_run
    assert "--include-models" in combined_run
    assert "PaperRAG_${TAG}_macOS_Full.zip" in combined_run
    assert "PaperRAG_${TAG}_Windows_Full.zip" in combined_run
    assert "scripts/release_notes.py" in combined_run
    assert "--notes-file" in combined_run


def test_build_macos_app_permission_fallback(tmp_path: Path, monkeypatch) -> None:
    from scripts import build_macos_app

    sys_apps = tmp_path / "SystemApps"
    sys_apps.mkdir()
    user_apps = tmp_path / "UserApps"
    desktop = tmp_path / "Desktop"
    desktop.mkdir()

    # Case 1: /Applications not writable -> resolve_applications_target falls back to ~/Applications
    real_access = os.access
    monkeypatch.setattr(
        os,
        "access",
        lambda p, mode: False if Path(p) == sys_apps else real_access(p, mode),
    )
    resolved = build_macos_app.resolve_applications_target(
        system_apps_dir=sys_apps, user_apps_dir=user_apps
    )
    assert resolved == user_apps / build_macos_app.APP_NAME
    assert user_apps.is_dir()

    # Case 2: /Applications passes access check but build_bundle raises PermissionError -> falls back & still builds Desktop
    monkeypatch.setattr(os, "access", lambda p, mode: True)
    built_targets: list[Path] = []

    def fake_build_bundle(target: Path) -> None:
        if target.parent == sys_apps:
            raise PermissionError("Operation not permitted")
        target.mkdir(parents=True, exist_ok=True)
        built_targets.append(target)

    monkeypatch.setattr(build_macos_app, "build_bundle", fake_build_bundle)
    installed = build_macos_app.install_app_bundles(
        system_apps_dir=sys_apps,
        user_apps_dir=user_apps,
        desktop_dir=desktop,
    )
    assert installed == [user_apps / build_macos_app.APP_NAME, desktop / build_macos_app.APP_NAME]
    assert built_targets == installed


def test_install_sh_syntax_health_check_and_orphan_boundary(tmp_path: Path) -> None:
    sh_path = PROJECT_ROOT / "install.sh"
    if sys.platform != "win32":
        res = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr

    sh_text = sh_path.read_text(encoding="utf-8")
    assert "stop_detached_project_backend" in sh_text
    assert "probe_project_health" in sh_text
    assert "CONFIG_MISMATCH" in sh_text
    assert "VERSION_MISMATCH" in sh_text
    assert "port_8765_in_use" in sh_text
    assert "ProxyHandler({})" in sh_text
    assert '$HOME/Applications/个人rag知识库.app' in sh_text

    # Verify boundary regex never matches sibling /Users/a/PaperRAG2 when targeting /Users/a/PaperRAG
    root = "/Users/a/PaperRAG"
    rx = re.compile(rf'(^|[\s"\'=]){re.escape(root)}([/\\"\'\s]|$)')
    assert rx.search('"/Users/a/PaperRAG/.venv/bin/paper-rag-studio" --config "/Users/a/PaperRAG/config.toml"')
    assert not rx.search('"/Users/a/PaperRAG2/.venv/bin/paper-rag-studio" --config "/Users/a/PaperRAG2/config.toml"')

    # Dry-run --check-only in an isolated clean temp copy on macOS (install.sh exits 1 on non-Darwin)
    if sys.platform == "darwin":
        clean_root = _create_clean_checkout(tmp_path)
        check_res = subprocess.run(
            ["bash", str(clean_root / "install.sh"), "--check-only"],
            cwd=str(clean_root),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert check_res.returncode == 0, check_res.stderr + check_res.stdout
        assert not (clean_root / "config.toml").exists()


def test_install_ps1_bom_retry_tls_noproxy_and_process_boundary() -> None:
    ps1_path = PROJECT_ROOT / "install.ps1"
    raw = ps1_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "install.ps1 must start with UTF-8 BOM"
    assert not raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"), "install.ps1 must not have duplicate BOM"

    text = raw.decode("utf-8-sig")
    # P1-25 TLS 1.2
    assert "[Net.SecurityProtocolType]::Tls12" in text
    # P1-25 proxy-bypassing health check compatible with PS 5.1
    assert "[System.Net.WebRequest]::Create" in text
    assert "$req.Proxy = $null" in text
    health_block = text.split("function Get-ProjectBackendHealth")[1].split("function Test-PathBoundaryMatch")[0]
    assert "Invoke-RestMethod" not in health_block
    # P1-25 uv python install exit code check
    py_block = text.split("uv 下载安装 Python 3.12")[1].split("Python 3.12 安装完成")[0]
    assert "$LASTEXITCODE -ne 0" in py_block
    # P1-25 Stop-ProjectBackend precision & ::1
    stop_block = text.split("function Stop-ProjectBackend")[1].split("function Find-Browser")[0]
    assert "paper-rag-studio.exe" in stop_block
    assert "Test-PathBoundaryMatch" in stop_block
    assert ".Contains($normRoot)" not in stop_block
    assert '"::1"' in stop_block
    assert text.count('"::1"') >= 2
    # Task A-2 Step 4 download timeout & 3-attempt retry with forced hf-mirror fallback
    assert '$env:HF_HUB_DOWNLOAD_TIMEOUT = "120"' in text
    assert '$env:HF_HUB_ETAG_TIMEOUT = "30"' in text
    assert '$env:HF_HUB_DISABLE_XET = "1"' in text
    assert "$maxAttempts = 3" in text
    assert '$env:HF_ENDPOINT = "https://hf-mirror.com"' in text
    assert "-m paper_rag.cli --config $cfgToml warmup" in text

    # Verify the exact Windows boundary regex prevents C:\PaperRAG from matching C:\PaperRAG2
    norm_root = r"c:\paperrag"
    win_rx = re.compile(rf'(?i)(^|[\s"\'=]){re.escape(norm_root)}([\\/"\'\s]|$)')
    assert win_rx.search(r'"C:\PaperRAG\.venv\Scripts\pythonw.exe" -m paper_rag.web_server --config "C:\PaperRAG\config.toml"')
    assert win_rx.search(r'python.exe -m paper_rag.web_server --config=C:\PaperRAG\config.toml')
    assert not win_rx.search(r'"C:\PaperRAG2\.venv\Scripts\pythonw.exe" -m paper_rag.web_server --config "C:\PaperRAG2\config.toml"')
    assert not win_rx.search(r'"C:\PaperRAG_old\.venv\Scripts\paper-rag-studio.exe"')


def test_build_windows_app_setproxy_and_known_folder_desktop(tmp_path: Path, monkeypatch) -> None:
    import ctypes
    from scripts import build_windows_app

    # 1. VBS health probe bypasses WinHTTP proxy via setProxy 1
    _, launcher_vbs = build_windows_app.write_windows_launchers(tmp_path)
    vbs_text = launcher_vbs.read_text(encoding="utf-16")
    assert "http.setProxy 1" in vbs_text
    assert vbs_text.index("http.setProxy 1") < vbs_text.index('http.open "GET"')

    # 2. Non-Windows fallback
    monkeypatch.setattr(build_windows_app.sys, "platform", "darwin")
    assert build_windows_app.resolve_windows_desktop_dir() == Path.home() / "Desktop"

    # 3. Mocked Windows SHGetKnownFolderPath returning OneDrive-redirected Desktop
    onedrive_desktop = r"C:\Users\demo\OneDrive\Desktop"
    fake_buf = ctypes.create_unicode_buffer(onedrive_desktop)
    freed: list[int] = []

    class _FakeFunc:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    def fake_sh_get(_rfid, _flags, _token, ppsz_ptr):
        ctypes.cast(ppsz_ptr, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(fake_buf)
        return 0

    def fake_co_free(ptr):
        freed.append(int(ptr))

    fake_windll = SimpleNamespace(
        shell32=SimpleNamespace(SHGetKnownFolderPath=_FakeFunc(fake_sh_get)),
        ole32=SimpleNamespace(CoTaskMemFree=_FakeFunc(fake_co_free)),
    )
    monkeypatch.setattr(build_windows_app.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)
    # wintypes may not be imported on macOS unless ctypes.wintypes exists; ensure DWORD/HANDLE exist
    import ctypes.wintypes as wt

    monkeypatch.setattr(wt, "DWORD", getattr(wt, "DWORD", ctypes.c_uint32), raising=False)
    monkeypatch.setattr(wt, "HANDLE", getattr(wt, "HANDLE", ctypes.c_void_p), raising=False)

    assert build_windows_app.resolve_windows_desktop_dir() == Path(onedrive_desktop)
    assert len(freed) == 1

    # 4. Mocked SHGetKnownFolderPath returning failure -> graceful fallback
    fake_windll_fail = SimpleNamespace(
        shell32=SimpleNamespace(SHGetKnownFolderPath=_FakeFunc(lambda *a: -2147024894)),
        ole32=SimpleNamespace(CoTaskMemFree=_FakeFunc(fake_co_free)),
    )
    monkeypatch.setattr(ctypes, "windll", fake_windll_fail, raising=False)
    assert build_windows_app.resolve_windows_desktop_dir() == Path.home() / "Desktop"
