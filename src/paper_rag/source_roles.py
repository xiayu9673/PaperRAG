"""Research role is separate from the edition and the material's physical location.

Only the researcher's explicit tags are persisted. Name hints are evaluated
locally at query time, never written back to files, reviews or annotations.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import PurePosixPath

from .feedback import InputProblem
from .studio_db import PRIMARY_OUTPUT_SUBKB, is_policy_path

DRAFT = "作者旧稿"
INCLUDE = "原始资料"
LABELS = {"marked": "作者旧稿", "name": "疑似作者旧稿（按名称）"}
NOTICE = "已排除作者旧稿、阶段学术成果及按名称识别的疑似稿件。可传 exclude_drafts=false 一并检索。"

# A date, a person's name, an ordinary report, or a generic “稿” is not
# sufficient. Never guess authorship from the words of the document itself.
_FOLDER = re.compile(
    r"^(?:\d+[_ .-]*)?(?:作者旧稿|论文草稿|论文旧稿|论文写作稿|阶段学术成果|阶段成稿(?:与分析报告)?|案例成稿|写作草稿|作者文稿|working[ _-]drafts?)$",
    re.I,
)
_NAME = re.compile(
    r"(?:论文|学位论文|文章|稿件|案例(?:分析)?|案例分析报告|研究报告|调研报告|分析报告|书稿|参赛作品)"
    r"[_ .·（(-]*(?:初稿|草稿|二稿|三稿|终稿|定稿|修订稿|修改稿|投稿稿|送审稿|旧稿|成稿|精校版|个人精校|写作稿)"
    r"|案例分析报告(?:$|[（( _.-])|(?:作者旧稿|论文写作稿|个人精校版)"
    r"|(?:^|[ _（(【《.-])(?:旧稿|论文稿|论文初稿|论文定稿|working[ _-]draft|manuscript[ _-]draft)(?:$|[ _）)】》.-])",
    re.I,
)


def output_folder(names):
    """Resolve only the project's top-level output template, never a fuzzy file match."""
    aliases = {"阶段学术成果", "阶段成稿与分析报告"}
    found = [
        name for name in names
        if re.sub(r"^\d+[_ .-]*", "", unicodedata.normalize("NFKC", name)) in aliases
    ]
    return min(found, key=lambda name: (name != PRIMARY_OUTPUT_SUBKB, name), default="")


def original_path(rel):
    if rel.lower().endswith((".ocr.md", ".oxr.md")):
        return rel[:-7] + ".pdf"
    return rel


def basis(rel, annotation):
    """Empty means no draft signal, not a claim of independent evidence."""
    tags = annotation.get("tags", ())
    if DRAFT in tags:
        return "marked"
    kind = annotation.get("material_kind")
    rel = original_path(rel)
    if (
        INCLUDE in tags
        or kind in ("interview", "minutes", "policy", "fieldnote", "fieldnotes")
        or is_policy_path(rel)
    ):
        return ""
    path = PurePosixPath(unicodedata.normalize("NFKC", rel))
    if path.suffix.lower() in (".vtt", ".srt", ".json"):
        return ""
    return (
        "name"
        if _NAME.search(path.stem) or any(_FOLDER.fullmatch(part) for part in path.parts[:-1])
        else ""
    )


def mode(exclude_drafts, source_tier=None, *, literal=False):
    if exclude_drafts is not None and type(exclude_drafts) is not bool:
        raise InputProblem("请选择是否排除作者旧稿。")
    if source_tier == "working_draft":
        if exclude_drafts:
            raise InputProblem("仅查旧稿时请取消排除旧稿。")
        return "only"
    if exclude_drafts is None:
        exclude_drafts = not literal
    return "exclude" if exclude_drafts else "include"


def current(studio, project, rel):
    """Re-read just the decision after a long search without loading private notes."""
    base = original_path(rel)
    with studio._lock:
        row = studio._conn.execute(
            """SELECT material_kind,tags_json FROM doc_annotations
               WHERE kb='primary' AND project=? AND relative_path=?""",
            (project, base),
        ).fetchone()
        if not row and base != rel:
            row = studio._conn.execute(
                """SELECT material_kind,tags_json FROM doc_annotations
                   WHERE kb='primary' AND project=? AND relative_path=?""",
                (project, base[:-4] + ".PDF"),
            ).fetchone()
    return basis(base, dict(material_kind=row[0], tags=json.loads(row[1])) if row else {})


def verify_hits(studio, hits):
    seen = set()
    for hit in hits:
        if hit.kb != "primary":
            continue
        key = (hit.project, hit.relative_path, hit.draft_basis)
        if key not in seen:
            if current(studio, hit.project, hit.relative_path) != hit.draft_basis:
                raise InputProblem("检索过程中资料用途已变化，请按最新标注重新检索。")
            seen.add(key)


def selection(engine, project, sub_kb, scope):
    """Build the eligible set before top-k, scoring, alternate queries or grouping.

    Fetch only identifiers and classification, never free-text notes. Keep
    confirmed-only sources eligible even before their raw index has been built.
    """
    if scope not in ("exclude", "only", "include"):
        raise InputProblem("请核对作者旧稿的检索范围。")
    with engine.primary_store._lock:
        names = set(
            map(
                tuple,
                engine.primary_store._conn.execute(
                    "SELECT project,relative_path FROM documents WHERE (? IS NULL OR project=?)",
                    (project, project),
                ),
            )
        )
    studio = engine.studio_store
    with studio._lock:
        names.update(
            map(
                tuple,
                studio._conn.execute(
                    """SELECT project,relative_path FROM review_documents WHERE active=1 AND published_id<>''
               AND (? IS NULL OR project=?)""",
                    (project, project),
                ),
            )
        )
        annotations = {
            (p, rel): dict(tags=json.loads(tags), material_kind=kind)
            for p, rel, tags, kind in studio._conn.execute(
                """SELECT project,relative_path,tags_json,material_kind FROM doc_annotations
               WHERE kb='primary' AND (? IS NULL OR project=?) AND (tags_json<>'[]' OR material_kind<>'')""",
                (project, project),
            )
        }
    drafts = {}
    for p, rel in names:
        base = original_path(rel)
        ann = annotations.get((p, base))
        if ann is None and rel != base:
            ann = annotations.get((p, base[:-4] + ".PDF"))
        why = basis(base, ann or {})
        if why:
            drafts[p, rel] = why
    if scope == "only":
        allowed = set(drafts)
    elif scope == "exclude" and drafts:
        allowed = names - drafts.keys()
    else:
        allowed = None
    prefix = (sub_kb or "").strip("/").lower()
    excluded = scope == "exclude" and any(
        not prefix or rel.lower().startswith(prefix + "/") for _, rel in drafts
    )
    return allowed, drafts, excluded
