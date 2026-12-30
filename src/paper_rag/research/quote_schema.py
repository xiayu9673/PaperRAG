"""Shared MCP description. Keep individual errors inside the verification batch."""

from typing import Annotated, Literal

from pydantic import Field, WithJsonSchema

QuoteView = Literal["auto", "priority", "likely", "all"]

_PAGE = {"type": "integer", "minimum": 1, "description": "从 1 起的 PDF 物理页，长篇 PDF 请指定。"}
_SEGMENT = {"type": "string", "description": "发言段编号，沿用原稿本返回值。"}
_FIELDS = {
    "quote": {"type": "string", "minLength": 1, "maxLength": 4000, "description": "原文中连续的原话，保留标点。"},
    "relative_path": {"type": "string", "description": "资料在库内的相对路径。缺少来源只能查找候选。"},
    "source_hint": {"type": "string", "description": "兼容旧版的来源路径，与 relative_path 一致。"},
    "kb": {"enum": ["primary", "theory"], "type": "string", "description": "与本批资料库一致。"},
    "project": {"type": "string", "description": "与本批项目一致。"},
    "edition": {"type": "string", "enum": ["original", "confirmed", "auto"], "description": "优先沿用实际稿本。"},
    "revision": {"type": "string", "description": "检索或精读返回的完整版本号，重验选区时必填。"},
    "speaker_hint": {"type": "string", "description": "稿中发言人标记，例如 说话人 2。"},
    "segment_id": _SEGMENT,
    "page": _PAGE,
    "location": {"type": "string", "description": "原文位置的完整标签。"},
    "layout": {"type": "string", "description": "精读返回的版面或切片版本。"},
    "source_version": {"type": "string", "description": "原来源版本。"},
    "review_version": {"type": ["string", "null"], "description": "确认稿版本。"},
    "proof": {"type": "string", "description": "复核上次核验结果时回传。"},
    "selection": {
        "type": "object",
        "description": "同文多处时核对上下文，原样回传所选 choices 项。保留来源和 revision。",
        "required": ["unit", "start", "stop"],
        "properties": {
            **{k: {"type": "integer", "minimum": 0} for k in ("unit", "start", "stop")},
            "page": _PAGE,
            "segment_id": _SEGMENT,
        },
    },
}

# Schema-only annotations keep unknown keys visible to the verifier. Silently
# dropping a misspelt speaker constraint could turn a mismatch into a success.
QuoteObject = Annotated[dict, WithJsonSchema({
    "type": "object", "required": ["quote"], "properties": _FIELDS,
    "examples": [{"quote": "会上没有通过。", "relative_path": "访谈甲.txt", "speaker_hint": "说话人 2"}],
})]
Quotes = Annotated[list[QuoteObject | str], Field(
    description='每批 1 至 50 条。示例 [{"quote":"会上没有通过。","relative_path":"访谈甲.txt","speaker_hint":"说话人 2"}]。'
    '只传字符串会返回 needs_source 和来源线索。'
)]
