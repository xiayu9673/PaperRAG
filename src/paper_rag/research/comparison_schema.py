"""Describe nested reading selectors without coercing or discarding a condition.

All per-item checks are performed after binding the authorised catalog, so
one stale or ambiguous selection does not invalidate its siblings.
"""

from typing import Annotated

from pydantic import WithJsonSchema

_PIN = {
    "kb": {"type": "string", "enum": ["theory", "primary"]},
    "project": {"type": "string", "description": "须与本次授权项目相同。"},
    "relative_path": {"type": "string", "description": "库内相对路径。"},
    "edition": {"type": "string", "enum": ["original", "confirmed"]},
    "revision": {"type": "string", "description": "原样沿用完整来源版本。"},
    "layout": {"type": "string", "description": "同一版目录返回的索引位置校验值。"},
    "cursor": {"type": "string", "description": "只用本项上次返回的 next_cursor。"},
}


def _items(item):
    return WithJsonSchema({"type": "array", "minItems": 1, "maxItems": 8, "items": item})


OutlineDocuments = Annotated[
    list[str | dict],
    _items(
        {
            "anyOf": [
                {"type": "string"},
                {
                    "type": "object",
                    "required": ["relative_path"],
                    "properties": {
                        **_PIN,
                        "edition": {"type": "string", "enum": ["auto", "original", "confirmed"]},
                    },
                    "additionalProperties": False,
                },
            ]
        }
    ),
]

ReadingRanges = Annotated[
    list[dict],
    _items(
        {
            "type": "object",
            "required": ["relative_path", "edition", "revision", "layout"],
            "properties": {
                **_PIN,
                "section_filter": {
                    "type": "string",
                    "description": "完整章名，同名时还要给出 section_index。",
                },
                "section_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "来自同篇批量目录，从零起。",
                },
                "start_chunk": {"type": "integer", "minimum": 0, "description": "章内或文档内起点，从零起。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                "page_start": {"type": "integer", "minimum": 1},
                "page_end": {"type": "integer", "minimum": 1},
                "chunk_index": {"type": "integer", "minimum": 0},
                "window": {"type": "integer", "minimum": 0, "maximum": 10},
                "fold_watermarks": {"type": "boolean"},
            },
            "additionalProperties": False,
        }
    ),
]
