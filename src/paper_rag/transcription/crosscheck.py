"""Multi-model alignment, punctuation vs substantive diff classification, and scoped assistant review.

Hard design invariant (Principle 13):
- Preserve verbatim unpunctuated text from every provider without inventing punctuation.
- Distinguish punctuation/segmentation differences from substantive wording divergences.
- Never auto-select a winning transcript by model majority vote; the researcher decides after listening.
- Assistant review sees ONLY the explicitly authorized divergent sentences and optional brief context.
"""
from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Any

from paper_rag.config import LlmConfig
from paper_rag.feedback import InputProblem
from paper_rag.llm_client import (
    _default_chat_transport,
    _require_configured,
    _strip_thinking_tags,
    model_endpoint,
)

_PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’（）()\[\]【】《》<>—…·,\.!?;:\"'`~\-]+")
_HAS_PUNCT_RE = re.compile(r"[，。！？、；：,\.!?;:]")
_NEGATION_RE = re.compile(r"[不没未非别无莫甭勿]")
_NUMBER_RE = re.compile(r"[0-9０-９一二三四五六七八九十百千万亿两半]+")

POLICY_NOTICE = "以下为多模型对照结果，禁止按模型票数自动改稿；请回听原音后由研究者自行决定。"


def strip_punctuation(text: str) -> str:
    return _PUNCT_RE.sub("", text or "")


def inspect_structure(text: str, turns: list[dict]) -> dict:
    raw = str(text or "")
    has_punc = bool(_HAS_PUNCT_RE.search(raw))
    has_speakers = any(bool(str(t.get("speaker") or "").strip()) for t in turns)
    has_timestamps = any(t.get("start_ms") is not None and t.get("end_ms") is not None for t in turns)
    has_boundaries = len(turns) > 1 or (len(turns) == 1 and has_punc)
    return {
        "has_punctuation": has_punc,
        "has_speakers": has_speakers,
        "has_boundaries": has_boundaries,
        "has_timestamps": has_timestamps,
        "turn_count": len(turns),
        "raw_text": raw,
    }


def _diff_spans(base_norm: str, other_norm: str) -> list[dict]:
    spans: list[dict] = []
    matcher = SequenceMatcher(None, base_norm, other_norm, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        spans.append({
            "op": tag,
            "base": base_norm[i1:i2],
            "other": other_norm[j1:j2],
        })
    return spans


def _risk_flags(spans: list[dict]) -> list[str]:
    flags: list[str] = []
    combined = "".join(s["base"] + s["other"] for s in spans)
    if _NEGATION_RE.search(combined):
        flags.append("涉及否定词或语气反转")
    if _NUMBER_RE.search(combined):
        flags.append("涉及数字、日期或数量")
    return flags


def classify_pair(baseline_text: str, other_text: str) -> dict:
    base_raw = (baseline_text or "").strip()
    other_raw = (other_text or "").strip()
    base_norm = strip_punctuation(base_raw)
    other_norm = strip_punctuation(other_raw)
    if base_raw == other_raw:
        return {"kind": "match", "label": "完全一致", "spans": [], "risk_flags": []}
    if base_norm == other_norm:
        return {"kind": "punctuation_only", "label": "仅标点或断句差异", "spans": [], "risk_flags": []}
    spans = _diff_spans(base_norm, other_norm)
    return {
        "kind": "substantive",
        "label": "实质分歧",
        "spans": spans,
        "risk_flags": _risk_flags(spans),
    }


def _overlap(a1: int, b1: int, a2: int, b2: int) -> int:
    return max(0, min(b1, b2) - max(a1, a2))


def align_and_diff(
    *,
    baseline_text: str,
    baseline_speaker: str,
    start_ms: int,
    end_ms: int,
    provider_results: list[dict],
) -> dict:
    baseline_turns = [{
        "text": (baseline_text or "").strip(),
        "speaker": (baseline_speaker or "").strip(),
        "start_ms": start_ms,
        "end_ms": end_ms,
        "timing": "sentence",
    }]
    baseline_diag = inspect_structure(baseline_text, baseline_turns)

    models_report: list[dict] = []
    aligned_rows: list[dict] = []
    substantive_count = 0
    punctuation_count = 0

    for res in provider_results:
        turns = res.get("turns") or []
        diag = inspect_structure(res.get("text", ""), turns)
        diff = classify_pair(baseline_text, res.get("text", ""))
        if diff["kind"] == "substantive":
            substantive_count += 1
        elif diff["kind"] == "punctuation_only":
            punctuation_count += 1

        # Align provider turns onto the baseline time window [start_ms, end_ms]
        turn_alignments: list[dict] = []
        if diag["has_timestamps"]:
            for t in turns:
                a, b = t.get("start_ms"), t.get("end_ms")
                ov = _overlap(start_ms, end_ms, a, b) if (a is not None and b is not None) else 0
                turn_alignments.append({
                    "start_ms": a,
                    "end_ms": b,
                    "overlap_ms": ov,
                    "speaker": t.get("speaker", ""),
                    "text": t.get("text", ""),
                    "timing": t.get("timing", "unlocated"),
                })
            alignment_mode = "time_aligned"
        else:
            for t in turns:
                turn_alignments.append({
                    "start_ms": None,
                    "end_ms": None,
                    "overlap_ms": 0,
                    "speaker": t.get("speaker", ""),
                    "text": t.get("text", ""),
                    "timing": "unlocated",
                })
            alignment_mode = "unsegmented"

        distinct_speakers = sorted({str(t.get("speaker") or "").strip() for t in turns if str(t.get("speaker") or "").strip()})
        speaker_diverged = bool(baseline_speaker and distinct_speakers and len(distinct_speakers) > 1)

        models_report.append({
            "provider": res["provider"],
            "label": res["label"],
            "model": res["model"],
            "raw_text": diag["raw_text"],
            "diagnostics": {
                "has_punctuation": diag["has_punctuation"],
                "has_speakers": diag["has_speakers"],
                "has_boundaries": diag["has_boundaries"],
                "has_timestamps": diag["has_timestamps"],
                "turn_count": diag["turn_count"],
                "alignment": alignment_mode,
            },
            "diff": diff,
            "speaker_diverged": speaker_diverged,
            "turns": turn_alignments,
            "usage": res.get("usage") or {},
        })

    # Build unified timeline rows sorted by start_ms (or unlocated at the end)
    for idx, t in enumerate(baseline_turns, 1):
        aligned_rows.append({
            "source": "baseline",
            "label": "当前原稿",
            "order": idx,
            "start_ms": t["start_ms"],
            "end_ms": t["end_ms"],
            "speaker": t["speaker"],
            "text": t["text"],
            "timing": t["timing"],
        })
    for m in models_report:
        for idx, t in enumerate(m["turns"], 1):
            aligned_rows.append({
                "source": m["provider"],
                "label": m["label"],
                "order": idx,
                "start_ms": t["start_ms"],
                "end_ms": t["end_ms"],
                "speaker": t["speaker"],
                "text": t["text"],
                "timing": t["timing"],
            })
    aligned_rows.sort(key=lambda r: (r["start_ms"] is None, r["start_ms"] or 0, 0 if r["source"] == "baseline" else 1, r["order"]))

    return {
        "policy": "human_decision_required",
        "policy_notice": POLICY_NOTICE,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "baseline": {
            "text": (baseline_text or "").strip(),
            "speaker": (baseline_speaker or "").strip(),
            "diagnostics": baseline_diag,
        },
        "models": models_report,
        "aligned_rows": aligned_rows,
        "summary": {
            "provider_count": len(models_report),
            "substantive_count": substantive_count,
            "punctuation_only_count": punctuation_count,
            "match_count": len(models_report) - substantive_count - punctuation_count,
            "has_substantive_divergence": substantive_count > 0,
        },
    }


def build_assistant_payload(
    report: dict,
    *,
    context_before: str = "",
    context_after: str = "",
) -> dict:
    """Build the minimal, strictly scoped text payload shown to the user before assistant review."""
    baseline = report["baseline"]
    lines = [
        f"当前原稿（{baseline['speaker'] or '未标发言人'}）：{baseline['text']}",
    ]
    divergent_models = []
    for m in report["models"]:
        kind = m["diff"]["kind"]
        tag = "实质分歧" if kind == "substantive" else ("仅标点/断句差异" if kind == "punctuation_only" else "一致")
        lines.append(f"{m['label']}（{tag}）：{m['raw_text']}")
        if kind == "substantive":
            spans = "；".join(
                f"「{s['base'] or '∅'}」vs「{s['other'] or '∅'}」" for s in m["diff"]["spans"][:8]
            )
            risks = "、".join(m["diff"]["risk_flags"])
            lines.append(f"  分歧位置：{spans}" + (f"（风险提示：{risks}）" if risks else ""))
            divergent_models.append(m["label"])
    ctx_b = (context_before or "").strip()[:300]
    ctx_a = (context_after or "").strip()[:300]
    if ctx_b:
        lines.insert(0, f"前一句上下文：{ctx_b}")
    if ctx_a:
        lines.append(f"后一句上下文：{ctx_a}")
    return {
        "authorized_text": "\n".join(lines),
        "divergent_models": divergent_models,
        "includes_context": bool(ctx_b or ctx_a),
    }


def run_assistant_review(
    cfg: LlmConfig,
    payload: dict,
    *,
    transport_fn=None,
) -> dict:
    _require_configured(cfg)
    transport = transport_fn or _default_chat_transport
    url = model_endpoint(cfg.provider, cfg.base_url, cfg.model)
    system = (
        "你是社科质性访谈转录校对助手。你只读到研究者获准发送的存疑原句、多模型转写结果与极简上下文。\n"
        "严格遵守以下研究伦理与学术边界：\n"
        "1. 禁止按模型票数多少直接裁定哪一个版本正确，也禁止替研究者自动改稿或润色口语。\n"
        "2. 区分标点断句差异与实质字词分歧，重点排查方言同音字、否定词、数字、人名地名与改口。\n"
        "3. 用简洁直白的中文指出每处实质分歧的可能成因，并告诉研究者回听原音时应重点辨别哪些音节或语气。"
    )
    user_msg = (
        "请只根据下面获准提供的多模型对照原句，列出需要回听核实的实质分歧点与听辨提示，不要替我决定最终文本：\n\n"
        + payload["authorized_text"]
    )
    raw = transport(
        url=url,
        api_key=cfg.api_key,
        model=cfg.model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ],
        timeout_seconds=cfg.timeout_seconds,
        max_tokens=800,
        temperature=0.2,
        provider=cfg.provider,
    )
    advice = _strip_thinking_tags(str(raw or "")).strip()
    if not advice:
        raise InputProblem("智能助手未返回有效的差异核对提示，请直接回听原音判断。")
    return {
        "advice": advice,
        "provider": cfg.provider,
        "model": cfg.model,
        "policy": "human_decision_required",
        "policy_notice": POLICY_NOTICE,
    }
