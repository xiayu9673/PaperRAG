"""Configuration management for paper-rag."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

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
class RetrievalConfig:
    vector_weight: float = 0.65
    bm25_weight: float = 0.35
    rrf_k: int = 60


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


@dataclass(frozen=True)
class LlmConfig:
    provider: str = "deepseek"  # "deepseek" | "openai_compatible"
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

    def resolve_primary_projects(self) -> dict[str, Path]:
        """Return mapping of project_name -> absolute directory path.

        Discovers direct subdirectories inside `primary_dir` and overlays any
        external directories explicitly mounted under `[primary_projects]`.
        """
        projects: dict[str, Path] = {}
        if self.primary_dir.exists():
            for child in sorted(self.primary_dir.iterdir()):
                if not child.is_dir():
                    continue
                if child.name.startswith(".") or child.name.startswith("_"):
                    continue
                projects[child.name] = child.resolve()

        for name, path in self.mounted_primary_projects.items():
            projects[name] = path.resolve()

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
    retrieval_cfg = RetrievalConfig(
        vector_weight=float(ret.get("vector_weight", 0.65)),
        bm25_weight=float(ret.get("bm25_weight", 0.35)),
        rrf_k=int(ret.get("rrf_k", 60)),
    )

    rr = raw.get("reranker", {})
    reranker_cfg = RerankerConfig(
        enabled=bool(rr.get("enabled", True)),
        model_name=str(rr.get("model_name", "BAAI/bge-reranker-v2-m3-int8")),
        candidate_multiplier=max(1, int(rr.get("candidate_multiplier", 3))),
        idle_unload_seconds=max(0, int(rr.get("idle_unload_seconds", 900))),
    )

    oxr_raw = raw.get("oxr", {})
    oxr_cfg = OxrConfig(
        base_url=str(oxr_raw.get("base_url", "https://free-oxr.somark.cn")).strip()
        or "https://free-oxr.somark.cn",
        api_key=str(oxr_raw.get("api_key", "")).strip(),
        batch_pages=max(1, min(int(oxr_raw.get("batch_pages", 20)), 50)),
        timeout_seconds=max(30, int(oxr_raw.get("timeout_seconds", 180))),
    )

    parsing_raw = raw.get("parsing", {})
    parsing_cfg = ParsingConfig(
        long_pdf_threshold_pages=max(
            1, int(parsing_raw.get("long_pdf_threshold_pages", 50))
        ),
        pdf_batch_pages=max(5, int(parsing_raw.get("pdf_batch_pages", 30))),
    )

    llm_raw = raw.get("llm", {})
    raw_provider = str(llm_raw.get("provider", "deepseek")).strip() or "deepseek"
    if raw_provider not in ("deepseek", "openai_compatible"):
        raw_provider = "openai_compatible"
    default_llm_url = (
        "https://api.deepseek.com/v1" if raw_provider == "deepseek" else ""
    )
    default_llm_model = "deepseek-chat" if raw_provider == "deepseek" else ""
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
    )


def validate_project_name(project_name: str) -> str:
    cleaned = project_name.strip()
    if not cleaned or cleaned.startswith("_") or not VALID_PROJECT_NAME_RE.match(cleaned):
        raise ValueError(
            f"Invalid project name {project_name!r}. "
            "Use letters, digits, Chinese characters, '-' or '_' (cannot start with '_')."
        )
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
        raise FileNotFoundError(f"Directory does not exist: {resolved_target}")

    with _CONFIG_WRITE_LOCK:
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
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

        target_dir = cfg.mounted_primary_projects[old_proj]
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
    if clean_provider not in ("deepseek", "openai_compatible"):
        raise ValueError("仅支持 deepseek 或 openai_compatible 接口类型。")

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
                and clean_url.rstrip("/") != (existing.base_url or "").strip().rstrip("/")
            ):
                raise ValueError("更换接口地址时请重新填写 API Key，或先清空原密钥。")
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
