"""Store a passive page facsimile alongside its searchable, versioned Markdown."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from paper_rag.feedback import InputProblem
from paper_rag.platform_utils import is_path_within
from paper_rag.ris_importer import sanitize_stem
from paper_rag.studio_db import StudioStore

MAX_REQUEST = 8 * 1024 * 1024
MAX_ARCHIVE = 12 * 1024 * 1024
PAGE_POLICY = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
TAGS = frozenset((
    "article section main header footer aside nav div p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd "
    "figure figcaption picture table caption thead tbody tfoot tr th td strong em b i u s "
    "mark small sub sup br hr span pre code blockquote time img"
).split())
BLOCKS = frozenset((
    "article section main header footer aside nav div p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd "
    "figure figcaption table caption tr br hr pre blockquote"
).split())
STYLE_KEYS = frozenset((
    "color background-color font-size font-weight font-style line-height text-align text-indent "
    "letter-spacing white-space text-decoration-line display flex-direction justify-content align-items "
    "gap padding-top padding-bottom padding-left padding-right margin-top margin-bottom margin-left "
    "margin-right border-bottom border-top"
).split())
SAFE_VALUE = re.compile(r"(?:[a-zA-Z0-9#.,% +-]|rgba?\([0-9.,% /]+\)){1,68}")
PRIVATE_KEY = re.compile(
    r"token|session|auth|cookie|passw|secret|signature|api.?key|^(sid|sign|code|ticket|key)$", re.I
)


def _public_url(raw: str) -> str:
    if not isinstance(raw, str) or len(raw) > 4096 or re.search(r"[\x00-\x20\\]", raw):
        raise InputProblem("网页地址不完整，请重新打开原文后再试。")
    parts = urlsplit(raw)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.hostname.rstrip(".") in {"localhost", "::1", "0.0.0.0"}
            or parts.hostname.startswith("127.")):
        raise InputProblem("请在浏览器打开公开文章的正文页再试。")
    query = "&".join(item for item in parts.query.split("&")
                     if not PRIVATE_KEY.search(unquote_plus(item.partition("=")[0])))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _line(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _render_tree(tree: dict) -> tuple[str, str, int]:
    # No source HTML, event handlers, links or raw CSS are accepted from the page.
    html: list[str] = []
    text: list[str] = []
    focus: list[str] = []
    count = chars = image_chars = missing = 0

    def walk(node: object, depth: int) -> None:
        nonlocal count, chars, image_chars, missing
        count += 1
        if count > 14000 or depth > 60:
            raise InputProblem("页面内容太多，未保存。请打开单篇文章后重试。")
        if isinstance(node, str):
            chars += len(node)
            if chars > 500000:
                raise InputProblem("正文过长，未保存。请打开单篇文章后重试。")
            html.append(escape(node))
            text.append(node)
            return
        if not isinstance(node, dict) or not isinstance(node.get("tag"), str) or node["tag"] not in TAGS:
            raise InputProblem("网页含有无法保存的内容。请切换到文章正文页再试。")
        tag = node["tag"]
        if tag == "img":
            alt = escape(_line(node.get("alt"), 200) or "图片")
            data = node.get("data", "")
            if not data:
                missing += 1
                html.append(f'<span class="missing">[未保存图片 · {alt}]</span>')
                return
            if not isinstance(data, str) or not re.fullmatch(r"data:image/jpeg;base64,[A-Za-z0-9+/]+={0,2}", data):
                raise InputProblem("这张图片无法离线保存。请关闭联网补图后重试。")
            image_chars += len(data)
            if image_chars > 3_000_000:
                raise InputProblem("图片太大，未保存快照。请关闭联网补图后重试。")
            width = node.get("width", 800)
            size = min(1600, max(1, width)) if type(width) is int else 800
            html.append(f'<img width="{size}" alt="{alt}" src="{data}">')
            return
        style, children = node.get("css", {}), node.get("children", [])
        if not isinstance(style, dict) or not isinstance(children, list):
            raise InputProblem("无法读取网页内容。请刷新文章页面后重试。")
        css = ";".join(
            f"{key}:{val}" for key, val in style.items()
            if key in STYLE_KEYS and isinstance(val, str) and len(val) <= 68 and SAFE_VALUE.fullmatch(val)
        )
        attrs = f' style="{escape(css)}"' if css else ""
        if tag in {"td", "th"}:
            for field in ("colspan", "rowspan"):
                num = node.get(field)
                if type(num) is int and 1 < num <= 100:
                    attrs += f' {field}="{num}"'
        html.append(f"<{tag}{attrs}>")
        if tag in BLOCKS:
            text.append("\n")
        start = len(text)
        for child in children:
            walk(child, depth + 1)
        if node.get("focus") is True and not focus:
            focus.extend(text[start:])
        if tag not in {"br", "hr"}:
            html.append(f"</{tag}>")
        if tag in BLOCKS:
            text.append("\n")
        elif tag in {"td", "th"}:
            text.append("\t")

    walk(tree, 0)
    lines = "".join(focus or text).splitlines()
    body = "\n\n".join(line.strip() for line in lines if line.strip())
    if len("".join(body.split())) < 20:
        raise InputProblem("没有读到足够的正文。请等页面加载完成，或打开单篇文章后再保存。")
    return "".join(html), body, missing


def save_snapshot(*, root: Path, dest_dir: Path, kb: str, project: str, studio_store: StudioStore,
                  snapshot: dict, metadata: dict) -> dict:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("tree"), dict):
        raise InputProblem("没有读到正文。请等待文章加载完成后重试。")
    url = _public_url(snapshot.get("url", ""))
    title = _line(metadata.get("title"), 300)
    if not title:
        raise InputProblem("请填写网页标题。")
    source = _line(metadata.get("journal"), 200) or urlsplit(url).hostname
    published = _line(metadata.get("published"), 80)
    captured = datetime.now(timezone.utc)
    stamp = captured.isoformat(timespec="milliseconds")
    view, body, missing = _render_tree(snapshot["tree"])
    info = [
        ("来源", source), ("发布时间", published or "未知"), ("采集时间", stamp), ("原始网址", url),
    ]
    saved_images = view.count("<img ")
    if missing or saved_images:
        info.append(("图片", f"已保存 {saved_images} 张" + (f"，{missing} 张图片未能离线保存" if missing else "")))
    details = "".join(f"<div>{key}　{escape(value)}</div>" for key, value in info)
    page = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{PAGE_POLICY}">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{escape(title)}</title><style>body{{margin:0;overflow-wrap:anywhere}}'
        'img{max-width:100%;height:auto}table{border-collapse:collapse}td,th{border:1px solid #bbb}'
        '.record{padding:1rem 5%;background:#f4f3ee;color:#344152;font:14px/1.7 sans-serif}'
        '.missing{color:#686868;font-size:90%}</style></head><body>'
        f'<div class="record"><strong>网页快照 · {escape(title)}</strong>{details}</div>'
        f'{view}</body></html>'
    ).encode()
    if len(page) > MAX_ARCHIVE:
        raise InputProblem("这份网页太大，未保存。请关闭联网补图，或打开单篇文章后再试。")
    digest = hashlib.sha256(page).hexdigest()
    # Keep active markup from becoming embedded resources in Markdown readers.
    def plain(value: str) -> str:
        return value.replace("<", "&lt;").replace("![", r"!\[")

    md = f"# {plain(title)}\n\n" + "\n".join(f"- {k}：{plain(v)}" for k, v in info)
    md += f"\n- 快照 SHA-256：{digest}\n\n## 网页正文\n\n{plain(body)}\n"
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not is_path_within(dest_dir, root):
        raise PermissionError("快照目录超出知识库。")
    stem = sanitize_stem(title, max_len=44)
    name = f"{captured:%Y%m%d-%H%M%S} {stem} {secrets.token_hex(5)}.snapshot.md"
    doc = dest_dir / name
    archive = doc.with_suffix(".html")
    rel = doc.relative_to(root).as_posix()
    created = []
    try:
        for path, data in ((archive, page), (doc, md.encode())):
            with path.open("xb") as out:
                created.append(path)
                out.write(data)
        raw_tags = metadata.get("keywords", [])
        tags = [_line(t, 60) for t in raw_tags[:32]] if isinstance(raw_tags, list) else []
        studio_store.upsert_annotation(
            kb=kb, project=project, relative_path=rel, title=title, author_or_role=source,
            year_or_date=published, tags=["网页快照", *tags], metadata_probed=True,
        )
    except Exception:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    return {"ok": True, "kind": "snapshot", "duplicate": False, "relative_path": rel,
            "filename": name, "title": title, "captured_at": stamp, "omitted_images": missing,
            "saved_images": saved_images, "sha256": digest}


def snapshot_companion(doc: Path) -> Path | None:
    if not doc.name.endswith(".snapshot.md"):
        return None
    page = doc.with_suffix(".html")
    return page if not page.is_symlink() and page.is_file() else None


def read_snapshot(doc: Path, root: Path) -> bytes:
    page = snapshot_companion(doc)
    if not page or not is_path_within(page, root) or not doc.is_file():
        raise FileNotFoundError("找不到关联的网页快照。")
    with doc.open("rb") as fh:
        header = fh.read(24576).decode("utf-8", errors="ignore")
    with page.open("rb") as fh:
        data = fh.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE or f"\n- 快照 SHA-256：{hashlib.sha256(data).hexdigest()}\n" not in header:
        raise InputProblem("快照校验失败，文件可能被修改，请核对原件。")
    return data
