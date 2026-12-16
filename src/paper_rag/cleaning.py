"""Non-destructive transcript proposals and project-level review statistics.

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

import math
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from paper_rag.studio_db import StudioStore

CleaningTaskKind = Literal["asr_entity", "public_fact", "irrelevant_segment"]
CleaningRuleType = Literal["entity_glossary", "public_fact_boundary", "noise_filter"]
ProposalStatus = Literal["pending", "approved", "rejected"]

VALID_CLEANING_TASK_KINDS: tuple[str, ...] = (
    "asr_entity",
    "public_fact",
    "irrelevant_segment",
)
VALID_CLEANING_RULE_TYPES: tuple[str, ...] = (
    "entity_glossary",
    "public_fact_boundary",
    "noise_filter",
)
VALID_PROPOSAL_STATUSES: tuple[str, ...] = ("pending", "approved", "rejected")


def validate_proposal_status(status: str) -> str:
    """Validate a cleaning proposal review status."""
    if not isinstance(status, str) or status.strip() not in VALID_PROPOSAL_STATUSES:
        raise ValueError(
            f"非法的提案状态：{status!r}，允许值：{', '.join(VALID_PROPOSAL_STATUSES)}"
        )
    return status.strip()


def validate_cleaning_rule(
    *,
    project: str,
    rule_type: str,
    source_pattern: str,
    canonical_value: str = "",
    rationale: str = "",
) -> dict[str, str]:
    """Validate reserved cleaning rule fields (non-empty project/pattern, valid rule_type)."""
    if not isinstance(project, str) or not project.strip():
        raise ValueError("清洗规则的 project 不能为空。")
    if not isinstance(rule_type, str) or rule_type.strip() not in VALID_CLEANING_RULE_TYPES:
        raise ValueError(
            f"非法的清洗规则类型：{rule_type!r}，允许值：{', '.join(VALID_CLEANING_RULE_TYPES)}"
        )
    if not isinstance(source_pattern, str) or not source_pattern.strip():
        raise ValueError("清洗规则名/匹配模式 source_pattern 不能为空。")
    if not isinstance(canonical_value, str):
        raise ValueError("canonical_value 必须为字符串。")
    if not isinstance(rationale, str):
        raise ValueError("rationale 必须为字符串。")
    return {
        "project": project.strip(),
        "rule_type": rule_type.strip(),
        "source_pattern": source_pattern.strip(),
        "canonical_value": canonical_value.strip(),
        "rationale": rationale.strip(),
    }


def _validate_optional_line_no(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} 必须为正整数或 None（收到 {value!r}）。")
    if value < 1:
        raise ValueError(f"{field_name} 越界：必须 >= 1（收到 {value}）。")
    return value


def validate_proposal(proposal: CleaningProposal) -> CleaningProposal:
    """Validate all boundary invariants on a `CleaningProposal` instance."""
    if not isinstance(proposal.project, str) or not proposal.project.strip():
        raise ValueError("清洗提案的 project 不能为空。")
    if not isinstance(proposal.relative_path, str) or not proposal.relative_path.strip():
        raise ValueError("清洗提案的 relative_path 不能为空。")
    if (
        not isinstance(proposal.proposal_type, str)
        or proposal.proposal_type not in VALID_CLEANING_TASK_KINDS
    ):
        raise ValueError(
            f"非法的提案类型：{proposal.proposal_type!r}，"
            f"允许值：{', '.join(VALID_CLEANING_TASK_KINDS)}"
        )
    ls = _validate_optional_line_no(proposal.line_start, "line_start")
    le = _validate_optional_line_no(proposal.line_end, "line_end")
    if ls is not None and le is not None and le < ls:
        raise ValueError(
            f"行号范围越界：line_end ({le}) 不能小于 line_start ({ls})。"
        )
    if not isinstance(proposal.original_text, str) or not proposal.original_text.strip():
        raise ValueError("清洗提案的 original_text 不能为空。")
    if not isinstance(proposal.proposed_text, str):
        raise ValueError("清洗提案的 proposed_text 必须为字符串。")
    if not isinstance(proposal.rationale, str):
        raise ValueError("清洗提案的 rationale 必须为字符串。")
    if (
        isinstance(proposal.confidence, bool)
        or not isinstance(proposal.confidence, (int, float))
        or not math.isfinite(float(proposal.confidence))
    ):
        raise ValueError(f"confidence 必须为有限数值（收到 {proposal.confidence!r}）。")
    conf = float(proposal.confidence)
    if conf < 0.0 or conf > 1.0:
        raise ValueError(f"confidence 越界：必须在 [0.0, 1.0] 之间（收到 {conf}）。")
    validate_proposal_status(proposal.status)
    if not isinstance(proposal.metadata, dict):
        raise ValueError("metadata 必须为字典。")
    return proposal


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
    status: ProposalStatus = "pending"

    def __post_init__(self) -> None:
        validate_proposal(self)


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
        raw_name = getattr(plugin, "name", None)
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("清洗插件/规则名称 name 不能为空。")
        clean_name = raw_name.strip()

        kinds = getattr(plugin, "supported_kinds", None)
        if not isinstance(kinds, (tuple, list, set)) or not kinds:
            raise ValueError(f"清洗插件 {clean_name!r} 的 supported_kinds 不能为空。")
        invalid_kinds = [
            k for k in kinds if not isinstance(k, str) or k not in VALID_CLEANING_TASK_KINDS
        ]
        if invalid_kinds:
            raise ValueError(
                f"清洗插件 {clean_name!r} 包含非法任务类型：{invalid_kinds!r}，"
                f"允许值：{', '.join(VALID_CLEANING_TASK_KINDS)}"
            )

        analyze_fn = getattr(plugin, "analyze_document", None)
        if not callable(analyze_fn):
            raise TypeError(
                f"清洗插件 {clean_name!r} 未实现可调用的 analyze_document(...) 协议方法。"
            )

        self._plugins[clean_name] = plugin

    def validate_rule(
        self,
        *,
        project: str,
        rule_type: str,
        source_pattern: str,
        canonical_value: str = "",
        rationale: str = "",
    ) -> dict[str, str]:
        return validate_cleaning_rule(
            project=project,
            rule_type=rule_type,
            source_pattern=source_pattern,
            canonical_value=canonical_value,
            rationale=rationale,
        )

    def list_proposals(
        self,
        project: str | None = None,
        relative_path: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        valid_status = validate_proposal_status(status) if status is not None else None
        return self.studio_store.list_cleaning_proposals(
            project=project, relative_path=relative_path, status=valid_status
        )

    def get_workbench_overview(self, project: str | None = None) -> dict[str, Any]:
        summary = self.studio_store.cleaning_summary(project=project)
        return {
            "status": "ready",
            "version": "2.0",
            "registered_plugins": sorted(self._plugins.keys()),
            "boundary": {
                "allow_asr_entity_suggestions": self.boundary.allow_asr_entity_suggestions,
                "allow_public_fact_verification": self.boundary.allow_public_fact_verification,
                "allow_irrelevant_segment_folding": self.boundary.allow_irrelevant_segment_folding,
                "never_modify_raw_source": self.boundary.never_modify_raw_source,
                "require_human_approval": self.boundary.require_human_approval,
                "protect_subjective_quotes": self.boundary.protect_subjective_quotes,
            },
            "summary": summary,
        }
