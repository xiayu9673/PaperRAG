"""Read-only sources. Reopen full bytes, speaker and text, never an editable draft."""

from __future__ import annotations

from paper_rag.evidence_resolver import Source, relative
from paper_rag.evidence_store import Records, binding, check, fingerprint
from paper_rag.indexer import compute_file_sha256
from paper_rag.studio_db import is_policy_path

STALE = "原件、确认稿或定位已变化。请重新选稿，旧记录仅供回看。"
SCOPE = "项目或资料库已变化，请重新打开脱敏工作台。"
PARSER = 1


def context(core, body, create=False):
    project = body.get("project")
    core._project(project)
    cfg = core.engine.config
    rec = Records(core.db, cfg, body, create=create)
    s = cfg.index_dir.stat()
    # Use stable evidence space ID across a managed rename. Do not follow a copied library.
    scope = fingerprint(
        [rec.sid, binding(cfg, project), s.st_dev, s.st_ino, getattr(s, "st_birthtime_ns", 0)]
    )
    return rec.scope, scope


def catalog(core, project):
    out = []
    for f in core.handle("list", {"project": project})["files"]:
        path = f["rel_path"]
        if is_policy_path(path):
            continue
        try:
            _, target = core._resolve(project, core._project(project), path)
            digest = compute_file_sha256(target)
            row = core._record(project, path)
            version = row["published_id"] if f["confirmed"] and row else ""
            out.append(
                {
                    "rel_path": path,
                    "digest": digest,
                    "version": version,
                    "edition": "confirmed" if version else "original",
                    "stale": f["stale"],
                }
            )
        except (ValueError, OSError, RuntimeError):
            continue
    return out


def freeze(core, project, item):
    check(isinstance(item, dict), STALE)
    rel = relative(item.get("rel_path"))
    edition = item.get("edition")
    version = item.get("version", "")
    check(
        edition in ("original", "confirmed")
        and isinstance(version, str)
        and bool(version) == (edition == "confirmed"),
        STALE,
    )
    _, path = core._resolve(project, core._project(project), rel)
    src = Source(core.engine, core, project, "primary", rel, edition, version)
    check(src.digest == item.get("digest") and path.stat().st_nlink == 1, STALE)
    fields = ("segment_id", "location", "text", "speaker")
    units = [{k: r[k] for k in fields} for r in src.units]
    src.assert_current()
    check(compute_file_sha256(path) == src.digest, STALE)
    return {
        "rel_path": rel,
        "digest": src.digest,
        "edition": edition,
        "version": version,
        "source_rev": src.rev,
        "rev": fingerprint([PARSER, src.rev, units]),
        "units": units,
    }


def changed(core, project, doc):
    try:
        return freeze(core, project, doc)["rev"] != doc["rev"]
    except (OSError, ValueError, KeyError, RuntimeError, IndexError):
        return True
