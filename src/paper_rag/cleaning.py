"""Extensible Primary Source Cleaning Architecture (Reserved Hook for v2).

Core Academic Design Principles (locked in from v1):
1. Raw fieldwork transcripts are FOREVER IMMUTABLE / READ-ONLY.
2. Cleaning outputs are strictly non-destructive proposals (`cleaning_proposals`)
   plus project-scoped entity glossaries (`cleaning_rules`) stored in `studio.db`,
   and derived overlays rather than in-place overwrites.
3. Explicit Human-in-the-Loop Gate: AI may propose ASR homophone fixes (people,
   places, institutions), public-fact checks, or irrelevant-chatter folds, but
   NEVER silently rewrites subjective interviewee narratives without approval.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from paper_rag.studio_db import StudioStore

CleaningTaskKind = Literal["asr_entity", "public_fact", "irrelevant_segment"]


@dataclass(frozen=True)
class CleaningScopeBoundary:
    """Explicit guardrails defining what a future AI cleaner may/may not touch."""

    allow_asr_entity_suggestions: bool = True
    allow_public_fact_verification: bool = True
    allow_irrelevant_segment_folding: bool = True
    never_modify_raw_source: bool = True
    require_human_approval: bool = True
    protect_subjective_quotes: bool = True


@dataclass
class CleaningProposal:
    project: str
    relative_path: str
    proposal_type: CleaningTaskKind
    line_start: int | None
    line_end: int | None
    original_text: str
    proposed_text: str
    rationale: str
    confidence: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


class CleaningPluginProtocol(Protocol):
    """Interface for future pluggable AI/rule-based transcript cleaners (v2)."""

    name: str
    supported_kinds: tuple[CleaningTaskKind, ...]

    def analyze_document(
        self,
        *,
        project: str,
        relative_path: str,
        raw_text: str,
        existing_rules: list[dict[str, Any]],
        boundary: CleaningScopeBoundary,
    ) -> list[CleaningProposal]: ...


class CleaningWorkbenchService:
    """Facade exposed to Web API & future MCP cleaning tools."""

    def __init__(self, studio_store: StudioStore) -> None:
        self.studio_store = studio_store
        self.boundary = CleaningScopeBoundary()
        self._plugins: dict[str, CleaningPluginProtocol] = {}

    def register_plugin(self, plugin: CleaningPluginProtocol) -> None:
        self._plugins[plugin.name] = plugin

    def get_workbench_overview(self, project: str | None = None) -> dict[str, Any]:
        summary = self.studio_store.cleaning_summary(project=project)
        return {
            "status": "reserved_ready",
            "version": "v2-extensible-hook",
            "registered_plugins": sorted(self._plugins.keys()),
            "boundary": {
                "allow_asr_entity_suggestions": self.boundary.allow_asr_entity_suggestions,
                "allow_public_fact_verification": self.boundary.allow_public_fact_verification,
                "allow_irrelevant_segment_folding": self.boundary.allow_irrelevant_segment_folding,
                "never_modify_raw_source": self.boundary.never_modify_raw_source,
                "require_human_approval": self.boundary.require_human_approval,
                "protect_subjective_quotes": self.boundary.protect_subjective_quotes,
            },
            "planned_modules": [
                {
                    "id": "asr_entity",
                    "title": "ASR 人名 / 地名 / 机构同音错字校对",
                    "description": "基于项目实体词表与上下文，由 AI 标出疑似同音错写候选（如村名、人名、部门名），生成 Diff 提案交人工逐条确认。",
                    "boundary_note": "仅提候选修正，绝不静默覆盖原始转录稿。",
                    "state": "planned",
                },
                {
                    "id": "public_fact",
                    "title": "公开事实核验与注释层",
                    "description": "针对访谈中提及的政策文件号、年份、公开机构变更等客观事实，由 AI 附注核验参考，同时区分客观偏差与受访者主观记忆分歧。",
                    "boundary_note": "只做旁注核验，严禁替受访者“纠正”具有分析价值的立场与记忆差异。",
                    "state": "planned",
                },
                {
                    "id": "irrelevant_segment",
                    "title": "无关寒暄 / 噪音片段非破坏性过滤",
                    "description": "识别开场寒暄、试音、与议题无关的插曲片段，允许标记为“检索时折叠跳过”，提升 RAG 检索信噪比。",
                    "boundary_note": "采用可逆标记层（非删除原文），随时可展开还原完整原始语境。",
                    "state": "planned",
                },
            ],
            "summary": summary,
            "rules": self.studio_store.list_cleaning_rules(project=project),
            "proposals": self.studio_store.list_cleaning_proposals(project=project),
        }
