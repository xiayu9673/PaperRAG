"""Offline draft preflight. No project configuration, database or network needed.

    python scripts/convert_research_drafts.py 底稿.md 引注.tsv 对照稿.docx
    python scripts/convert_research_drafts.py 底稿.md 来源.csv -o 候选.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from paper_rag.feedback import InputProblem, explain
from paper_rag.platform_utils import check_unlinked, ensure_utf8_console
from paper_rag.research.drafts import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, parse_files


def _local(path):
    if str(path).replace("\\", "/").startswith("//") or ":" in str(path)[len(path.drive):]:
        raise InputProblem("请只选择本机普通文件。")
    return check_unlinked(path)


def _read(paths):
    if len(paths) > MAX_FILES:
        raise InputProblem("请一次选择不超过 100 份研究底稿。")
    selected = []
    remaining = MAX_TOTAL_BYTES
    for p in paths:
        if not _local(p).is_file():
            raise InputProblem("未找到所选普通文件，请核对文件位置。")
        with p.open("rb") as stream:
            data = stream.read(min(remaining, MAX_FILE_BYTES) + 1)
        remaining -= len(data)
        if remaining < 0 or len(data) > MAX_FILE_BYTES:
            raise InputProblem("单份底稿最多 16 MB，合计最多 32 MB，请分批预检。")
        selected.append(dict(name=p.name, data=data))
    return selected


def _save(path, report):
    if path.suffix.lower() != ".json":
        raise InputProblem("请为候选清单选择新的 .json 文件。")
    data = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if len(data) > MAX_FILE_BYTES:
        raise InputProblem("清单超过 16 MB，请按章节分批转换，以便后续预检。")
    # Exclusive creation protects both the original and existing output.
    with open(_local(path), "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        stream.write(data)


def main(argv=None):
    ensure_utf8_console()
    parser = argparse.ArgumentParser(description="离线预检底稿中的引注，不读取库内原文，不写入研究本。")
    parser.add_argument("files", nargs="+", type=Path, help="本机 Markdown、TSV、CSV、JSON 或 Word 对照稿")
    parser.add_argument("-o", "--output", type=Path, help="另存新 JSON，含内部研究内容，请留在获准目录")
    args = parser.parse_args(argv)
    try:
        report = parse_files(_read(args.files))
        counts = report["counts"]
        print(f"预检 {counts['files']} 份文件，得到 {counts['rows']} 条候选，"
              f"其中 {counts['without_citations']} 条未附引注。")
        print(f"{counts['citations']} 次引注，去重后 {counts['unique_ranges']} 组定位。"
              f"清单中有 {counts['mapped_sources']} 份来源带库内路径，"
              f"{counts['unresolved']} 次引注待关联。未核对原文、权限或人工决定。")
        for warning in report["warnings"]:
            print(warning, file=sys.stderr)
        if not report["rows"]:
            print("没有可转换的候选，未生成清单。", file=sys.stderr)
            return 1
        if args.output:
            _save(args.output, report)
            print("已另存候选清单，未写入知识库或研究本。")
    except (OSError, InputProblem) as exc:
        print(explain(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
