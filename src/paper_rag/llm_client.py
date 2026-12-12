"""Optional LLM API client (DeepSeek & OpenAI-compatible relays) for Paper RAG Studio.

Strictly opt-in and triggered only by explicit user action in the UI:
- Per-document academic summaries (`generate_document_summary`)
- Collection-level gap diagnosis & writing advice (`generate_gaps_and_writing_advice`)
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

import httpx

from paper_rag.config import LlmConfig
from paper_rag.oxr_client import (
    _build_httpx_verify,
    _normalize_http_base_url,
    _redact_secret,
    _reject_control_chars,
    _sanitize_http_error_text,
)
from paper_rag.studio_db import VALID_PRIORITIES

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "label": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    "openai_compatible": {
        "label": "OpenAI 兼容中转",
        "base_url": "",
        "model": "",
    },
}

LlmTransportFn = Callable[..., str]


def _build_chat_completions_url(base_url: str) -> str:
    """Normalize a provider base URL into an OpenAI-compatible `/chat/completions` endpoint."""
    cleaned = _normalize_http_base_url(base_url, label="API Base URL")

    lower = cleaned.lower()
    if lower.endswith("/chat/completions"):
        return cleaned
    for suffix in ("/v1", "/v1beta", "/v2", "/v3", "/compatible-mode/v1", "/api/v3"):
        if lower.endswith(suffix):
            return f"{cleaned}/chat/completions"
    return f"{cleaned}/v1/chat/completions"


def _strip_thinking_tags(text: str) -> str:
    """Strip complete and unclosed `<think>` blocks emitted by reasoning models."""
    cleaned = re.sub(
        r"<think\b[^>]*>.*?</think>",
        "",
        text or "",
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(
        r"<think\b[^>]*>.*$",
        "",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(r"</think>", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _extract_choice_text(payload: Any) -> str:
    """Extract assistant reply text from OpenAI-compatible ChatCompletions payloads."""
    if isinstance(payload, str):
        return _strip_thinking_tags(payload)
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        msg = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return _strip_thinking_tags(content)
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item, str):
                    parts.append(item)
            joined = "\n".join(p for p in parts if p.strip())
            if joined.strip():
                return _strip_thinking_tags(joined)
        delta_text = first.get("text")
        if isinstance(delta_text, str) and delta_text.strip():
            return _strip_thinking_tags(delta_text)
    for key in ("output_text", "content", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return _strip_thinking_tags(val)
    return ""


def _default_chat_transport(
    *,
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    timeout_seconds: int,
    max_tokens: int = 1600,
    temperature: float | None = 0.3,
) -> str:
    clean_url = _normalize_http_base_url(url, label="API Base URL")
    clean_key = _reject_control_chars(api_key, "API Key")
    clean_model = _reject_control_chars(model, "模型名称")
    if not clean_key:
        raise ValueError("API Key 不能为空。")
    if not clean_model:
        raise ValueError("模型名称不能为空。")

    verify = _build_httpx_verify()
    body: dict[str, Any] = {
        "model": clean_model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if temperature is not None and "reasoner" not in clean_model.lower():
        body["temperature"] = temperature

    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=20.0),
            verify=verify,
        ) as client:
            resp = client.post(
                clean_url,
                headers={
                    "Authorization": f"Bearer {clean_key}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
    except httpx.ReadTimeout:
        raise RuntimeError(
            f"模型接口响应超时（超过 {timeout_seconds} 秒未返回完整结果），"
            "请稍后重试、缩短输入篇幅或在配置中调大 timeout_seconds。"
        ) from None
    except httpx.TimeoutException:
        raise RuntimeError(
            f"连接或请求模型接口超时（超时阈值 {timeout_seconds} 秒），请检查网络连接或接口地址。"
        ) from None
    except Exception as exc:
        raise RuntimeError(
            f"调用模型接口失败：{_redact_secret(str(exc), clean_key)}"
        ) from None

    if resp.status_code in (401, 403):
        raise RuntimeError(f"API Key 无效或无权访问该模型（HTTP {resp.status_code}）")
    if resp.status_code == 404:
        raise RuntimeError("接口地址或模型名称不存在（HTTP 404），请检查 Base URL 与模型名")
    if resp.status_code == 429:
        raise RuntimeError("接口触发限流或余额不足（HTTP 429），请稍后重试或检查账户额度")
    if resp.status_code >= 400:
        clean_msg = _redact_secret(
            _sanitize_http_error_text(resp.text, resp.reason_phrase or ""),
            clean_key,
        )
        raise RuntimeError(
            f"模型接口返回错误 HTTP {resp.status_code}: {clean_msg or resp.reason_phrase}"
        )
    try:
        data = resp.json()
    except Exception as exc:
        clean_msg = _redact_secret(
            _sanitize_http_error_text(resp.text, "非 JSON 响应"),
            clean_key,
        )
        raise RuntimeError(f"模型接口返回非 JSON 响应：{clean_msg}") from exc

    if isinstance(data, dict) and data.get("error"):
        err_obj = data["error"]
        err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
        raise RuntimeError(f"模型接口报错：{_redact_secret(str(err_msg), clean_key)[:200]}")

    reply = _extract_choice_text(data)
    if not reply:
        raise RuntimeError("模型接口返回了空内容，请检查模型名称或中转站点状态。")
    return reply


def _sample_document_excerpt(text: str, max_chars: int = 12000) -> str:
    """Select representative beginning, middle, and ending excerpts strictly within `max_chars`."""
    budget = int(max_chars)
    if budget <= 0:
        return ""
    cleaned = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    if len(cleaned) <= budget:
        return cleaned

    sep = "\n\n[……中略……]\n\n"
    content_budget = budget - 2 * len(sep)
    if content_budget < 30:
        if budget >= 2:
            return cleaned[: budget - 1].rstrip() + "…"
        return cleaned[:budget]

    head_len = max(1, int(content_budget * 0.60))
    mid_len = max(1, int(content_budget * 0.20))
    tail_len = max(1, content_budget - head_len - mid_len)
    if head_len + mid_len + tail_len > content_budget:
        head_len = max(1, content_budget - mid_len - tail_len)

    head = cleaned[:head_len].rstrip()
    mid_center = len(cleaned) // 2
    mid_start = max(
        head_len,
        min(len(cleaned) - tail_len - mid_len, mid_center - mid_len // 2),
    )
    mid = cleaned[mid_start : mid_start + mid_len].strip()
    tail = cleaned[-tail_len:].lstrip()
    out = f"{head}{sep}{mid}{sep}{tail}"
    if len(out) > budget:
        out = out[:budget]
    return out


def _require_configured(cfg: LlmConfig) -> None:
    if not cfg.is_configured:
        raise ValueError(
            "尚未配置 AI 模型接口，请先在左下角「AI 模型接口」中填写 DeepSeek 或 OpenAI 兼容接口。"
        )
    _reject_control_chars(cfg.base_url, "API Base URL")
    _reject_control_chars(cfg.api_key, "API Key")
    _reject_control_chars(cfg.model, "模型名称")


def test_llm_connection(
    cfg: LlmConfig,
    *,
    transport_fn: LlmTransportFn | None = None,
) -> dict[str, Any]:
    """Run a lightweight 1-turn check against the configured ChatCompletions endpoint."""
    _require_configured(cfg)
    url = _build_chat_completions_url(cfg.base_url)
    caller = transport_fn or _default_chat_transport
    started = time.perf_counter()
    reply = caller(
        url=url,
        api_key=cfg.api_key,
        model=cfg.model,
        messages=[
            {"role": "system", "content": "你是连接检查助手，请简短回复。"},
            {"role": "user", "content": "请回复：连接成功"},
        ],
        timeout_seconds=min(cfg.timeout_seconds, 45),
        max_tokens=24,
        temperature=0.0,
    )
    latency_ms = max(1, int((time.perf_counter() - started) * 1000))
    return {
        "ok": True,
        "provider": cfg.provider,
        "model": cfg.model,
        "latency_ms": latency_ms,
        "preview": reply[:80],
    }


def generate_document_summary(
    cfg: LlmConfig,
    *,
    title: str,
    kb: str,
    sub_kb: str,
    author: str,
    year: str,
    excerpt_text: str,
    transport_fn: LlmTransportFn | None = None,
) -> str:
    """Generate a concise Chinese academic summary for one theory paper or primary source."""
    _require_configured(cfg)
    excerpt = _sample_document_excerpt(excerpt_text, max_chars=12000)
    if not excerpt:
        raise ValueError("该文档暂未提取到可用文本内容，请先同步索引或执行 OCR。")

    url = _build_chat_completions_url(cfg.base_url)
    caller = transport_fn or _default_chat_transport

    if kb == "primary":
        sys_prompt = (
            "你是严谨的中文社会科学质性研究助手。"
            "请严格忠实于给定一手田野/档案节选撰写中文资料摘要（约 220–360 字），"
            "严禁补充原文没有的细节或替受访者拔高升华。输出使用紧凑 Markdown 分点：\n"
            "- **材料概要**：一句话交代场景/主体/核心事件\n"
            "- **关键事实与立场**：概括受访者或文本中的关键事实、行动逻辑与态度\n"
            "- **潜在理论线索与待核实点**：可供论文使用的经验切口或需交叉核验之处"
        )
    else:
        sys_prompt = (
            "你是严谨的中文社会科学学术研究助手。"
            "请基于给定文献正文节选撰写紧凑、信息密度高的学术摘要（约 260–420 字），"
            "只提炼节选中实际呈现的内容。输出使用紧凑 Markdown 分点：\n"
            "- **核心问题**：本文试图回答什么理论或现实问题\n"
            "- **理论视角与核心概念**：运用的分析框架或核心概念\n"
            "- **核心机制与发现**：主要论证逻辑、机制链条或类型学发现\n"
            "- **可用对话点**：在论文文献综述或讨论中可如何引用/对话"
        )

    meta_parts = [
        f"标题：{title}",
        f"所属子库：{sub_kb or '未归类'}",
        f"作者/来源：{author}" if author else "",
        f"年份/日期：{year}" if year else "",
    ]
    user_prompt = (
        "\n".join(p for p in meta_parts if p)
        + "\n\n=== 文献正文节选 ===\n"
        + excerpt
    )
    summary = caller(
        url=url,
        api_key=cfg.api_key,
        model=cfg.model,
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        timeout_seconds=cfg.timeout_seconds,
        max_tokens=900,
        temperature=0.25,
    )
    return summary.strip()


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    """Defensively parse a JSON object from raw text or multiple fenced blocks via raw_decode."""
    cleaned = _strip_thinking_tags(raw_text)
    if not cleaned:
        return None

    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []

    def _scan_text(segment: str) -> None:
        pos = 0
        while pos < len(segment):
            brace = segment.find("{", pos)
            if brace == -1:
                break
            try:
                obj, end = decoder.raw_decode(segment, brace)
                if isinstance(obj, dict):
                    candidates.append(obj)
                pos = end
            except json.JSONDecodeError:
                pos = brace + 1

    for m in re.finditer(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL | re.IGNORECASE):
        _scan_text(m.group(1).strip())

    if not candidates:
        _scan_text(cleaned)

    if not candidates:
        return None

    for obj in candidates:
        if "writing_advice" in obj or "gaps" in obj:
            return obj
    return candidates[0]


def _normalize_gap_candidates(
    raw_gaps: Any,
    *,
    default_kb: str,
    default_sub_kb: str,
    existing_gaps: list[dict[str, Any]],
) -> list[dict[str, str]]:
    if not isinstance(raw_gaps, list):
        return []
    existing_titles = {
        str(g.get("title") or "").strip().lower()
        for g in existing_gaps
        if str(g.get("title") or "").strip()
    }
    seen_titles: set[str] = set()
    normalized: list[dict[str, str]] = []
    for item in raw_gaps:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        norm_title = title.lower()
        if norm_title in existing_titles or norm_title in seen_titles:
            continue
        seen_titles.add(norm_title)

        kb_val = str(item.get("kb") or "").strip().lower()
        if kb_val not in ("theory", "primary"):
            kb_val = "primary" if default_kb == "primary" else "theory"
        sub_kb_val = str(item.get("sub_kb") or "").strip() or default_sub_kb
        prio = str(item.get("priority") or "medium").strip().lower()
        if prio not in VALID_PRIORITIES:
            prio = "medium"
        note = str(item.get("note") or "").strip()
        normalized.append(
            {
                "kb": kb_val,
                "sub_kb": sub_kb_val,
                "title": title[:160],
                "priority": prio,
                "note": note[:400],
            }
        )
        if len(normalized) >= 12:
            break
    return normalized


MAX_INVENTORY_ITEMS_PER_KB = 120
MAX_INVENTORY_CHARS_PER_KB = 14000


def _format_inventory_lines(
    items: list[dict[str, Any]],
    *,
    max_items: int = MAX_INVENTORY_ITEMS_PER_KB,
    max_chars: int = MAX_INVENTORY_CHARS_PER_KB,
) -> str:
    if not items:
        return "（当前范围暂无条目）"
    total = len(items)
    lines: list[str] = []
    used_chars = 0
    truncated = False
    reserve = 80  # room for truncation notice line

    for idx, item in enumerate(items, 1):
        if idx > max_items:
            truncated = True
            break
        sub_kb = str(item.get("sub_kb") or "根目录")[:60]
        title = str(item.get("title") or item.get("filename") or "")[:160]
        parts = [f"{idx}. [{sub_kb}] {title}"]
        if item.get("year"):
            parts.append(f"({str(item['year'])[:20]})")
        if item.get("author"):
            parts.append(f"- {str(item['author'])[:60]}")
        tags = item.get("tags") or []
        if tags:
            parts.append(f"标签:{','.join(str(t)[:24] for t in tags[:5])}")
        snippet = str(item.get("snippet") or "").replace("\n", " ").strip()
        if snippet:
            parts.append(f"| 摘要/备忘: {snippet[:140]}")
        line = " ".join(parts)
        added = len(line) + (1 if lines else 0)
        if max_chars > 0 and lines and (used_chars + added + reserve) > max_chars:
            truncated = True
            break
        if max_chars > 0 and not lines and len(line) > max_chars:
            line = line[: max(1, max_chars - 1)] + "…"
            lines.append(line)
            used_chars = len(line)
            if total > 1:
                truncated = True
            break
        lines.append(line)
        used_chars += added

    if truncated and len(lines) < total:
        lines.append(f"……（共 {total} 条，因上下文篇幅限制已截断，仅展示前 {len(lines)} 条）")
    return "\n".join(lines) if lines else "（当前范围暂无条目）"


def generate_gaps_and_writing_advice(
    cfg: LlmConfig,
    *,
    scope_label: str,
    default_kb: str,
    default_sub_kb: str,
    research_topic: str,
    theory_inventory: list[dict[str, Any]],
    primary_inventory: list[dict[str, Any]],
    existing_gaps: list[dict[str, Any]],
    transport_fn: LlmTransportFn | None = None,
) -> dict[str, Any]:
    """Generate structured literature/fieldwork gap suggestions + writing advice from metadata inventory."""
    _require_configured(cfg)
    if not theory_inventory and not primary_inventory:
        raise ValueError("当前范围内尚无已收录文献或资料，请先导入并同步后再进行 AI 诊断。")

    url = _build_chat_completions_url(cfg.base_url)
    caller = transport_fn or _default_chat_transport

    existing_lines = [
        f"- [{str(g.get('kb') or '')[:16]}/{str(g.get('sub_kb') or '根')[:40]}] {str(g.get('title') or '')[:160]}"
        for g in existing_gaps[:30]
    ]
    bounded_topic = research_topic.strip()[:2000]
    sys_prompt = (
        "你是资深中文社会科学期刊审稿人与论文写作顾问。"
        "你将收到用户知识库的题录清单（含子库分组、标题、年份、作者、标签与已有摘要，不含原文全文）。"
        "请完成两项任务并严格以纯 JSON 对象输出（不要输出 JSON 之外的多余寒暄）：\n"
        "1. `writing_advice`：结合理论库与一手材料分布，用清晰紧凑的 Markdown 给出 3–5 条具体可落地的写作与理论对话建议（含结构切入点、理论张力与实证补强方向）；\n"
        "2. `gaps`：列出 4–8 条当前最值得补齐的文献缺口或田野访谈/反例缺口（避免与现有缺口重复），每条包含：\n"
        '   `{"kb": "theory" | "primary", "sub_kb": "建议归属子库名", "title": "具体可检索/可补访的缺口标题", "priority": "high" | "medium" | "low", "note": "为什么缺、对论证有何作用"}`。\n'
        "JSON 结构固定为：`{\"writing_advice\": \"...\", \"gaps\": [...]}`。"
    )
    user_prompt = "\n".join(
        [
            f"诊断范围：{scope_label[:120]}",
            f"用户论文选题/研究问题：{bounded_topic or '（未单独填写，请结合子库命名与文献主题自行推断）'}",
            "",
            f"=== 理论文献清单（共提供 {len(theory_inventory)} 条样本） ===",
            _format_inventory_lines(theory_inventory),
            "",
            f"=== 一手资料清单（共提供 {len(primary_inventory)} 条样本） ===",
            _format_inventory_lines(primary_inventory),
            "",
            "=== 已有待补缺口清单（请勿重复） ===",
            "\n".join(existing_lines) if existing_lines else "（暂无）",
        ]
    )

    raw_reply = caller(
        url=url,
        api_key=cfg.api_key,
        model=cfg.model,
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        timeout_seconds=cfg.timeout_seconds,
        max_tokens=2200,
        temperature=0.3,
    )

    parsed = _parse_json_object(raw_reply)
    if parsed is not None:
        writing_advice = str(parsed.get("writing_advice") or "").strip() or raw_reply.strip()
        gaps = _normalize_gap_candidates(
            parsed.get("gaps"),
            default_kb=default_kb,
            default_sub_kb=default_sub_kb,
            existing_gaps=existing_gaps,
        )
    else:
        writing_advice = raw_reply.strip()
        gaps = []

    return {
        "writing_advice": writing_advice,
        "gaps": gaps,
        "model": cfg.model,
    }
