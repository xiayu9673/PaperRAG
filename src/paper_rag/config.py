"""Configuration management for paper-rag."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import tomllib
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

from paper_rag.feedback import InputProblem

class MountConflict(InputProblem):
    """Ambiguous ownership must never reach index synchronization."""


def _identity(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _overlaps(a: Path, b: Path) -> bool:
    # Resolved, component-wise comparison avoids confusing names like study and study2.
    if a.is_relative_to(b) or b.is_relative_to(a):
        return True
    # Account for case-insensitive volumes and filesystem aliases on macOS as well.
    try:
        if a.exists() and b.exists():
            shorter, longer = sorted((a, b), key=lambda p: len(p.parts))
            return shorter.samefile(Path(*longer.parts[:len(shorter.parts)]))
    except OSError:
        pass
    return False


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
VALID_PROJECT_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-\u4e00-\u9fff]+$")
_CONFIG_WRITE_LOCK = threading.RLock()


@dataclass(frozen=True)
class ChunkingConfig:
    chunk_size: int
    chunk_overlap: int


@dataclass(frozen=True)
class EmbeddingConfig:
    model_name: str = "Qwen/Qwen3-Embedding-0.6B"
    idle_unload_seconds: int = 900


@dataclass(frozen=True)
class PrimaryPriorityConfig:
    enabled: bool = True
    policy_weight: float = 1.15
    fieldnotes_weight: float = 1.08
    cleaned_transcript_weight: float = 1.03
    raw_transcript_weight: float = 1.00


RESIDENCY_SECONDS = {"economy": 300, "balanced": 900, "writing30": 1800, "writing60": 3600}


@dataclass(frozen=True)
class ModelProfile:
    name: str = "configured"
    original_embedding: int = 900
    original_reranker: int = 900


@dataclass(frozen=True)
class RetrievalConfig:
    vector_weight: float = 0.65
    bm25_weight: float = 0.35
    rrf_k: int = 60
    primary_priority: PrimaryPriorityConfig = field(default_factory=PrimaryPriorityConfig)
    prefer_evidence: bool = True
    long_recall: str = "off"


@dataclass(frozen=True)
class RerankerConfig:
    enabled: bool = True
    model_name: str = "BAAI/bge-reranker-v2-m3-int8"
    candidate_multiplier: int = 3
    idle_unload_seconds: int = 900


@dataclass(frozen=True)
class OxrConfig:
    base_url: str = "https://free-oxr.somark.cn"
    api_key: str = ""
    batch_pages: int = 20
    timeout_seconds: int = 180


@dataclass(frozen=True)
class ParsingConfig:
    long_pdf_threshold_pages: int = 50
    pdf_batch_pages: int = 30
    auto_local_ocr_enabled: bool = True
    auto_local_ocr_max_pages: int = 30
    auto_local_ocr_min_scanned_ratio: float = 0.8
    auto_local_ocr_min_chars_per_page: int = 20


LLM_PRESETS = {
    "deepseek": {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "gemini": {"label": "Google Gemini 原生", "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": "gemini-3.1-flash-lite"},
    "anthropic": {"label": "Anthropic Claude 原生", "base_url": "https://api.anthropic.com/v1", "model": "claude-haiku-5-5"},
    "openai_compatible": {"label": "OpenAI 兼容接口", "base_url": "", "model": ""},
}


@dataclass(frozen=True)
class LlmConfig:
    provider: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"
    timeout_seconds: int = 120

    @property
    def is_configured(self) -> bool:
        return bool(
            self.base_url.strip() and self.api_key.strip() and self.model.strip()
        )


@dataclass
class RagConfig:
    config_path: Path
    theory_dir: Path
    primary_dir: Path
    index_dir: Path
    model_cache_dir: Path
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    theory_chunking: ChunkingConfig = field(
        default_factory=lambda: ChunkingConfig(chunk_size=750, chunk_overlap=120)
    )
    primary_chunking: ChunkingConfig = field(
        default_factory=lambda: ChunkingConfig(chunk_size=550, chunk_overlap=100)
    )
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    reranker: RerankerConfig = field(default_factory=RerankerConfig)
    oxr: OxrConfig = field(default_factory=OxrConfig)
    parsing: ParsingConfig = field(default_factory=ParsingConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)
    mounted_primary_projects: dict[str, Path] = field(default_factory=dict)
    model_profile: ModelProfile = field(default_factory=ModelProfile)

    @property
    def theory_db_path(self) -> Path:
        return self.index_dir / "theory.db"

    @property
    def primary_db_path(self) -> Path:
        return self.index_dir / "primary.db"

    @property
    def studio_db_path(self) -> Path:
        return self.index_dir / "studio.db"

    def ensure_directories(self) -> None:
        self.theory_dir.mkdir(parents=True, exist_ok=True)
        self.primary_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.model_cache_dir.mkdir(parents=True, exist_ok=True)

    def has_mounted_name(self, name: str) -> bool:
        key = _identity(name)
        return any(_identity(alias) == key for alias in self.mounted_primary_projects)

    def resolve_primary_projects(self) -> dict[str, Path]:
        """Validate new and legacy aliases without changing configuration or either index."""
        projects: dict[str, Path] = {}
        if self.primary_dir.is_dir():
            for child in sorted(self.primary_dir.iterdir()):
                if child.name.startswith((".", "_")) or not child.is_dir():
                    continue
                if child.is_symlink() or child.is_junction():
                    raise MountConflict(f"项目「{child.name}」是越界风险链接。请移出链接，改用只读挂载。")
                projects[child.name] = child.resolve()

        names = {_identity(name): name for name in projects}
        roots = ((self.primary_dir, "一手资料库"), (self.theory_dir, "理论文献库"),
                 (self.index_dir, "索引目录"), (self.model_cache_dir, "模型目录"))
        for name, path in self.mounted_primary_projects.items():
            key = _identity(name)
            if key in names:
                raise MountConflict(f"挂载名「{name}」与已有项目「{names[key]}」重名，请改用其他项目名。", "project")
            target = path.resolve()
            for root, label in roots:
                if _overlaps(target, root.resolve()):
                    owner = next((p for p, other in projects.items() if _overlaps(target, other)), label)
                    raise MountConflict(f"「{name}」和「{owner}」的资料夹重叠。请改选独立的文件夹。", "directory")
            for existing, folder in projects.items():
                if existing in self.mounted_primary_projects and _overlaps(target, folder):
                    raise MountConflict(f"「{name}」和「{existing}」指向相同或互相包含的文件夹。请只保留一份挂载。", "directory")
            projects[name] = target
            names[key] = name
        return dict(sorted(projects.items(), key=lambda kv: kv[0]))


def _resolve_path(raw: str, base_dir: Path) -> Path:
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = base_dir / p
    return p.resolve()


def discover_config_path(explicit: str | Path | None = None) -> Path:
    """Resolve config.toml path from argument, env var, cwd, or package root."""
    if explicit is not None:
        return Path(os.path.expanduser(str(explicit))).resolve()

    env_path = os.environ.get("PAPER_RAG_CONFIG")
    if env_path:
        return Path(os.path.expanduser(env_path)).resolve()

    cwd_candidate = Path.cwd() / "config.toml"
    if cwd_candidate.exists():
        return cwd_candidate.resolve()

    return (DEFAULT_PROJECT_ROOT / "config.toml").resolve()


def load_config(config_path: str | Path | None = None) -> RagConfig:
    """Load RagConfig from TOML file (falling back to defaults if absent)."""
    resolved_cfg = discover_config_path(config_path)
    base_dir = resolved_cfg.parent

    raw: dict = {}
    if resolved_cfg.exists():
        with resolved_cfg.open("rb") as f:
            raw = tomllib.load(f)

    paths = raw.get("paths", {})
    theory_dir = _resolve_path(paths.get("theory_dir", "knowledge_base/theory"), base_dir)
    primary_dir = _resolve_path(paths.get("primary_dir", "knowledge_base/primary"), base_dir)
    index_dir = _resolve_path(paths.get("index_dir", "knowledge_base/.index"), base_dir)
    model_cache_dir = _resolve_path(
        paths.get("model_cache_dir", "knowledge_base/.cache"), base_dir
    )

    emb = raw.get("embedding", {})
    embedding_cfg = EmbeddingConfig(
        model_name=str(emb.get("model_name", "Qwen/Qwen3-Embedding-0.6B")),
        idle_unload_seconds=int(emb.get("idle_unload_seconds", 900)),
    )

    chunking = raw.get("chunking", {})
    t_chunk = chunking.get("theory", {})
    p_chunk = chunking.get("primary", {})
    t_size = max(50, int(t_chunk.get("chunk_size", 750)))
    t_overlap = max(0, min(int(t_chunk.get("chunk_overlap", 120)), t_size - 1))
    theory_chunking = ChunkingConfig(
        chunk_size=t_size,
        chunk_overlap=t_overlap,
    )
    p_size = max(50, int(p_chunk.get("chunk_size", 550)))
    p_overlap = max(0, min(int(p_chunk.get("chunk_overlap", 100)), p_size - 1))
    primary_chunking = ChunkingConfig(
        chunk_size=p_size,
        chunk_overlap=p_overlap,
    )

    ret = raw.get("retrieval", {})
    pp_raw = ret.get("primary_priority", {})
    if not isinstance(pp_raw, dict):
        pp_raw = {}
    primary_priority_cfg = PrimaryPriorityConfig(
        enabled=bool(pp_raw.get("enabled", True)),
        policy_weight=max(0.0, float(pp_raw.get("policy_weight", 1.15))),
        fieldnotes_weight=max(0.0, float(pp_raw.get("fieldnotes_weight", 1.08))),
        cleaned_transcript_weight=max(
            0.0, float(pp_raw.get("cleaned_transcript_weight", 1.03))
        ),
        raw_transcript_weight=max(
            0.0, float(pp_raw.get("raw_transcript_weight", 1.00))
        ),
    )
    retrieval_cfg = RetrievalConfig(
        vector_weight=float(ret.get("vector_weight", 0.65)),
        bm25_weight=float(ret.get("bm25_weight", 0.35)),
        rrf_k=int(ret.get("rrf_k", 60)),
        primary_priority=primary_priority_cfg,
        prefer_evidence=ret.get("prefer_evidence", True) is True,
    )

    rr = raw.get("reranker", {})
    reranker_cfg = RerankerConfig(
        enabled=bool(rr.get("enabled", True)),
        model_name=str(rr.get("model_name", "BAAI/bge-reranker-v2-m3-int8")),
        candidate_multiplier=max(1, int(rr.get("candidate_multiplier", 3))),
        idle_unload_seconds=max(0, int(rr.get("idle_unload_seconds", 900))),
    )

    runtime = raw.get("performance", {})
    if not isinstance(runtime, dict):
        runtime = {}
    profile = runtime.get("residency", "configured")
    if not isinstance(profile, str) or profile not in RESIDENCY_SECONDS:
        profile = "configured"
    original = ModelProfile(profile, embedding_cfg.idle_unload_seconds, reranker_cfg.idle_unload_seconds)
    if profile != "configured":
        delay = RESIDENCY_SECONDS[profile]
        embedding_cfg = replace(embedding_cfg, idle_unload_seconds=delay)
        reranker_cfg = replace(reranker_cfg, idle_unload_seconds=delay)
    recall = runtime.get("long_recall", "off")
    if recall in ("chapters", "windows"):
        retrieval_cfg = replace(retrieval_cfg, long_recall=recall)

    oxr_raw = raw.get("oxr", {})
    oxr_cfg = OxrConfig(
        base_url=str(oxr_raw.get("base_url", "https://free-oxr.somark.cn")).strip()
        or "https://free-oxr.somark.cn",
        api_key=str(oxr_raw.get("api_key", "")).strip(),
        batch_pages=max(1, min(int(oxr_raw.get("batch_pages", 20)), 50)),
        timeout_seconds=max(30, int(oxr_raw.get("timeout_seconds", 180))),
    )

    parsing_raw = raw.get("parsing", {})
    raw_ratio = float(parsing_raw.get("auto_local_ocr_min_scanned_ratio", 0.8))
    parsing_cfg = ParsingConfig(
        long_pdf_threshold_pages=max(
            1, int(parsing_raw.get("long_pdf_threshold_pages", 50))
        ),
        pdf_batch_pages=max(5, int(parsing_raw.get("pdf_batch_pages", 30))),
        auto_local_ocr_enabled=bool(parsing_raw.get("auto_local_ocr_enabled", True)),
        auto_local_ocr_max_pages=max(
            0, min(int(parsing_raw.get("auto_local_ocr_max_pages", 30)), 200)
        ),
        auto_local_ocr_min_scanned_ratio=max(0.5, min(raw_ratio, 1.0)),
        auto_local_ocr_min_chars_per_page=max(
            5, min(int(parsing_raw.get("auto_local_ocr_min_chars_per_page", 20)), 200)
        ),
    )

    llm_raw = raw.get("llm", {})
    raw_provider = str(llm_raw.get("provider", "deepseek")).strip() or "deepseek"
    preset = LLM_PRESETS.get(raw_provider, LLM_PRESETS["openai_compatible"])
    default_llm_url = preset["base_url"]
    default_llm_model = preset["model"]
    llm_cfg = LlmConfig(
        provider=raw_provider,
        base_url=str(llm_raw.get("base_url", default_llm_url)).strip()
        or default_llm_url,
        api_key=str(llm_raw.get("api_key", "")).strip(),
        model=str(llm_raw.get("model", default_llm_model)).strip()
        or default_llm_model,
        timeout_seconds=max(15, int(llm_raw.get("timeout_seconds", 120))),
    )

    mounted_raw = raw.get("primary_projects", {})
    mounted_projects: dict[str, Path] = {}
    for proj_name, proj_path in mounted_raw.items():
        mounted_projects[str(proj_name)] = _resolve_path(str(proj_path), base_dir)

    return RagConfig(
        config_path=resolved_cfg,
        theory_dir=theory_dir,
        primary_dir=primary_dir,
        index_dir=index_dir,
        model_cache_dir=model_cache_dir,
        embedding=embedding_cfg,
        theory_chunking=theory_chunking,
        primary_chunking=primary_chunking,
        retrieval=retrieval_cfg,
        reranker=reranker_cfg,
        oxr=oxr_cfg,
        parsing=parsing_cfg,
        llm=llm_cfg,
        mounted_primary_projects=mounted_projects,
        model_profile=original,
    )


def validate_project_name(project_name: str) -> str:
    cleaned = project_name.strip()
    if cleaned.startswith("_"):
        raise InputProblem("项目名不能以下划线开头，请换个开头。", "project")
    if not cleaned or not VALID_PROJECT_NAME_RE.fullmatch(cleaned):
        raise InputProblem("项目名请使用中文、英文字母、数字、下划线或短横线，去掉空格和其他符号。", "project")
    return cleaned


def _format_toml_key(key: str) -> str:
    """Format a TOML table key, quoting non-ASCII keys cleanly for TOML 1.0."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    escaped = key.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


_SECTION_HEADER_RE = re.compile(r"(?m)^[ \t]*\[[^\]]+\][ \t]*(?:#[^\r\n]*)?$")


def _toml_section_pattern(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?m)^[ \t]*\[{re.escape(name)}\][ \t]*(?:#[^\r\n]*)?$")


def _toml_key_pattern(key: str) -> re.Pattern[str]:
    esc_k = re.escape(key)
    return re.compile(rf"""(?m)^[ \t]*(?:{esc_k}|"{esc_k}"|'{esc_k}')[ \t]*=.*$""")


def _validate_and_write_toml(config_path: Path, new_text: str) -> None:
    """Verify TOML parses cleanly before atomically persisting to `config_path`."""
    tomllib.loads(new_text)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{config_path.name}.",
        suffix=".tmp",
        dir=str(config_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, config_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def add_mounted_primary_project(
    config_path: Path, project_name: str, target_dir: Path
) -> Path:
    """Register or update an external directory under `[primary_projects]` in config.toml."""
    proj = validate_project_name(project_name)
    resolved_target = target_dir.expanduser().resolve()
    if not resolved_target.exists() or not resolved_target.is_dir():
        raise FileNotFoundError("找不到这个文件夹。请检查硬盘连接，或重新选择文件夹。")

    with _CONFIG_WRITE_LOCK:
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        cfg = load_config(config_path)
        previous = cfg.mounted_primary_projects.get(proj)
        if previous is not None and previous.resolve() != resolved_target:
            raise MountConflict(f"「{proj}」已经挂载到其他文件夹，请换一个项目名。", "project")
        cfg.mounted_primary_projects[proj] = resolved_target
        cfg.resolve_primary_projects()
        escaped_path = _escape_toml_str(str(resolved_target))
        entry_line = f'{_format_toml_key(proj)} = "{escaped_path}"'

        section_re = _toml_section_pattern("primary_projects")
        key_re = _toml_key_pattern(proj)

        match = section_re.search(text)
        if match:
            start = match.end()
            next_sec = _SECTION_HEADER_RE.search(text[start:])
            end = start + next_sec.start() if next_sec else len(text)
            section_body = text[start:end]

            if key_re.search(section_body):
                new_body = key_re.sub(lambda _m: entry_line, section_body, count=1)
            else:
                suffix = "" if section_body.endswith("\n") else "\n"
                new_body = f"{section_body}{suffix}{entry_line}\n"
            new_text = text[:start] + new_body + text[end:]
        else:
            suffix = "\n\n" if text and not text.endswith("\n\n") else ""
            new_text = f"{text}{suffix}[primary_projects]\n{entry_line}\n"

        _validate_and_write_toml(config_path, new_text)
    return resolved_target


def rename_mounted_primary_project(
    config_path: Path, old_name: str, new_name: str
) -> Path:
    """Rename an external mount alias key inside `[primary_projects]` without touching disk."""
    old_proj = validate_project_name(old_name)
    new_proj = validate_project_name(new_name)
    with _CONFIG_WRITE_LOCK:
        cfg = load_config(config_path)
        if old_proj not in cfg.mounted_primary_projects:
            raise KeyError(f"未找到外部挂载项目：{old_proj!r}")
        if new_proj in cfg.mounted_primary_projects and new_proj != old_proj:
            raise FileExistsError(f"目标项目名称已存在：{new_proj!r}")

        target_dir = cfg.mounted_primary_projects.pop(old_proj)
        cfg.mounted_primary_projects[new_proj] = target_dir
        cfg.resolve_primary_projects()
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        escaped_path = _escape_toml_str(str(target_dir))
        entry_line = f'{_format_toml_key(new_proj)} = "{escaped_path}"'

        section_re = _toml_section_pattern("primary_projects")
        match = section_re.search(text)
        if not match:
            raise RuntimeError("config.toml 中未找到 [primary_projects] 配置节。")

        start = match.end()
        next_sec = _SECTION_HEADER_RE.search(text[start:])
        end = start + next_sec.start() if next_sec else len(text)
        section_body = text[start:end]

        key_re = _toml_key_pattern(old_proj)
        if not key_re.search(section_body):
            raise KeyError(f"config.toml [primary_projects] 中未找到条目：{old_proj!r}")

        new_body = key_re.sub(lambda _m: entry_line, section_body, count=1)
        _validate_and_write_toml(config_path, text[:start] + new_body + text[end:])
    return target_dir


def remove_mounted_primary_project(config_path: Path, project_name: str) -> Path:
    """Remove an external mount entry from `[primary_projects]` without touching disk."""
    proj = validate_project_name(project_name)
    with _CONFIG_WRITE_LOCK:
        cfg = load_config(config_path)
        if proj not in cfg.mounted_primary_projects:
            raise KeyError(f"未找到外部挂载项目：{proj!r}")

        target_dir = cfg.mounted_primary_projects[proj]
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""

        section_re = _toml_section_pattern("primary_projects")
        match = section_re.search(text)
        if not match:
            raise RuntimeError("config.toml 中未找到 [primary_projects] 配置节。")

        start = match.end()
        next_sec = _SECTION_HEADER_RE.search(text[start:])
        end = start + next_sec.start() if next_sec else len(text)
        section_body = text[start:end]

        esc_k = re.escape(proj)
        line_re = re.compile(rf"""(?m)^[ \t]*(?:{esc_k}|"{esc_k}"|'{esc_k}')[ \t]*=.*(?:\r?\n|$)""")
        if not line_re.search(section_body):
            raise KeyError(f"config.toml [primary_projects] 中未找到条目：{proj!r}")

        new_body = line_re.sub("", section_body, count=1)
        _validate_and_write_toml(config_path, text[:start] + new_body + text[end:])
    return target_dir


def set_reranker_enabled(config_path: Path, enabled: bool) -> bool:
    """Persist global reranker on/off flag in `[reranker]` section of config.toml."""
    val_str = "true" if enabled else "false"
    with _CONFIG_WRITE_LOCK:
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        section_re = _toml_section_pattern("reranker")
        key_re = re.compile(r"(?m)^[ \t]*enabled[ \t]*=.*$")
        entry_line = f"enabled = {val_str}"

        match = section_re.search(text)
        if match:
            start = match.end()
            next_sec = _SECTION_HEADER_RE.search(text[start:])
            end = start + next_sec.start() if next_sec else len(text)
            section_body = text[start:end]

            if key_re.search(section_body):
                new_body = key_re.sub(lambda _m: entry_line, section_body, count=1)
            else:
                suffix = "" if section_body.endswith("\n") else "\n"
                new_body = f"{section_body}{suffix}{entry_line}\n"
            new_text = text[:start] + new_body + text[end:]
        else:
            suffix = "\n\n" if text and not text.endswith("\n\n") else ""
            new_text = f"{text}{suffix}[reranker]\n{entry_line}\n"

        _validate_and_write_toml(config_path, new_text)
    return bool(enabled)


def mask_api_key(api_key: str) -> str:
    """Return a masked representation of an API key suitable for UI display."""
    cleaned = (api_key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) < 10:
        return "***"
    return f"{cleaned[:4]}***{cleaned[-4:]}"


def _escape_toml_str(val: str) -> str:
    out: list[str] = []
    for ch in str(val):
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def set_llm_config(
    config_path: Path,
    *,
    provider: str,
    base_url: str,
    api_key: str | None = None,
    clear_api_key: bool = False,
    model: str,
    timeout_seconds: int = 120,
) -> LlmConfig:
    """Persist `[llm]` API settings in config.toml while protecting keys across endpoint changes."""
    clean_provider = (provider or "").strip()
    if clean_provider not in LLM_PRESETS:
        raise ValueError("不支持该 AI 接口类型。")

    clean_url = (base_url or "").strip()
    clean_model = (model or "").strip()
    if not clean_url:
        raise ValueError("请填写 API Base URL。")
    if not clean_model:
        raise ValueError("请填写模型名称（Model）。")

    if isinstance(timeout_seconds, bool):
        raise ValueError("timeout_seconds 必须为有效整数。")
    try:
        raw_timeout = int(timeout_seconds if timeout_seconds not in (None, "") else 120)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("timeout_seconds 必须为有效整数。") from exc
    clean_timeout = max(15, min(raw_timeout, 600))

    with _CONFIG_WRITE_LOCK:
        existing = load_config(config_path).llm if config_path.exists() else LlmConfig()
        if clear_api_key:
            final_key = ""
        elif api_key is None:
            if (
                existing.api_key
                and (clean_provider != existing.provider
                     or clean_url.rstrip("/") != (existing.base_url or "").strip().rstrip("/"))
            ):
                raise InputProblem("服务已更改。请重新填写对应的密钥（API Key），或先清空原密钥。", "api_key")
            final_key = existing.api_key
        else:
            final_key = api_key.strip()

        section_block = "\n".join(
            [
                f'provider = "{_escape_toml_str(clean_provider)}"',
                f'base_url = "{_escape_toml_str(clean_url)}"',
                f'api_key = "{_escape_toml_str(final_key)}"',
                f'model = "{_escape_toml_str(clean_model)}"',
                f"timeout_seconds = {clean_timeout}",
            ]
        )

        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        section_re = _toml_section_pattern("llm")
        match = section_re.search(text)
        if match:
            start = match.end()
            next_sec = _SECTION_HEADER_RE.search(text[start:])
            end = start + next_sec.start() if next_sec else len(text)
            prefix = text[:start]
            if not prefix.endswith("\n"):
                prefix += "\n"
            suffix = text[end:]
            trailing_sep = "\n\n" if suffix and not suffix.startswith("\n") else ("\n" if suffix else "\n")
            new_text = f"{prefix}{section_block}{trailing_sep}{suffix.lstrip(chr(10))}" if suffix else f"{prefix}{section_block}\n"
        else:
            sep = "\n\n" if text and not text.endswith("\n\n") else ("\n" if text and not text.endswith("\n") else "")
            new_text = f"{text}{sep}[llm]\n{section_block}\n"

        _validate_and_write_toml(config_path, new_text)
    return LlmConfig(
        provider=clean_provider,
        base_url=clean_url,
        api_key=final_key,
        model=clean_model,
        timeout_seconds=clean_timeout,
    )


def set_performance(config_path: Path, changes: dict):
    """Only edit the explicitly requested overrides. Never overwrite a user's two idle timers."""
    allowed = {"residency": ("configured", *RESIDENCY_SECONDS), "long_recall": ("off", "chapters", "windows")}
    if (
        not isinstance(changes, dict)
        or not changes
        or not changes.keys() <= allowed.keys()
        or any(not isinstance(v, str) or v not in allowed[k] for k, v in changes.items())
    ):
        raise InputProblem("请选择当前版本支持的模型保留时长或长文查找方式。")
    with _CONFIG_WRITE_LOCK:
        original = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        text = original
        expected = tomllib.loads(text)
        section = expected.setdefault("performance", {})
        if not isinstance(section, dict):
            raise InputProblem("性能设置格式异常，原有设置未改动。")
        section.update(changes)
        for key, value in changes.items():
            match = _toml_section_pattern("performance").search(text)
            if not match:
                text = text.rstrip("\n") + "\n\n[performance]\n"
                match = _toml_section_pattern("performance").search(text)
            start = match.end()
            boundary = _SECTION_HEADER_RE.search(text, start)
            end = boundary.start() if boundary else len(text)
            region = text[start:end]
            pattern = _toml_key_pattern(key)
            line = f'{key} = "{value}"'
            if pattern.search(region):
                region = pattern.sub(lambda _: line, region, count=1)
            else:
                region += ("" if region.endswith("\n") else "\n") + line + "\n"
            text = text[:start] + region + text[end:]
        # A section-looking string inside another setting is not a table.
        if tomllib.loads(text) != expected:
            raise InputProblem("无法单独保存这项设置，原配置保留。请检查配置文件的性能设置段。")
        if original != text:
            _validate_and_write_toml(config_path, text)
