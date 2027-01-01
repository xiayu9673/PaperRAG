"""Local, versioned plan for transcript review.

Source coordinates live only in Studio. The two transports have different
wire formats and budgets. Never drop a turn, glossary hit or authorized
reference to make a batch fit. Estimates are not tokenizer measurements.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass

from . import review_web
from .feedback import InputProblem
from .llm_client import chat_body

VERSION = 2
BODY_LIMIT = 4000
REPLY_LIMIT = 4096
CONTEXT_DEFAULT = 32768
AGENT_BYTES = 24576
MARGIN = 128
MAX_ROWS = 160
# These are signals for allocating response space, not proposed corrections.
_NAME = re.compile(r"[\u3400-\u9fff]{2,6}(?:委员会|办事处|街道|社区|村|镇|乡|县|局|站)")
_HIGHLIGHT = re.compile(
    r"[\u3400-\u9fff]{2,8}(?:镇|乡|县|村|书记|主任|社区|委员会|局|站|街道)"
    r"|(?<![0-9〇零一二三四五六七八九十百千万亿两])[0-9〇零一二三四五六七八九十百千万亿两]+(?:年|人|元|亩|户)"
)
_SUSPECT = re.compile(
    r"(?:这个|那个|然后|就是|嗯|呃)(?:[，, ]*(?:这个|那个|然后|就是|嗯|呃))+"
    r"|(?<=[\u3400-\u9fff])[,;:](?=[\u3400-\u9fff])|[ \t]{2,}"
    r"|(?:不对|应该是|记不清|说错了)|(?<![0-9〇零一二三四五六七八九十百千万亿两])(?:[0-9〇零一二三四五六七八九十百千万亿两]+(?:[.．]\d+)?(?:年|人|元|亩|户|吨|%|％))"
)
_NUMBER = re.compile(r"\d{1,18}(?:[.．点年月时分／/:：-]\d{1,8}){0,4}(?:万|亿)?(?:[年月日元人亩户吨%％])?")
_INCOMPLETE = "当前批次没有完整返回，未计为完成。请核对已完成范围，重新预览未完成步骤。"


class Incomplete(InputProblem):
    def __init__(self):
        super().__init__(_INCOMPLETE)


def _bytes(data, *, mcp=False):
    # httpx uses compact JSON. The interview stdio adapter uses JSON with
    # default whitespace. Include the inner JSON's escapes in the outer body.
    return len(
        json.dumps(data, ensure_ascii=False, allow_nan=False, separators=None if mcp else (",", ":")).encode(
            "utf-8"
        )
    )


def completion_usage(provider, data):
    """Project only valid counters; never persist a reply, prompt or key."""
    if not isinstance(data, dict):
        return {}
    if provider == "gemini":
        usage = data.get("usageMetadata")
        keys = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
    elif provider == "anthropic":
        usage = data.get("usage")
        keys = ("input_tokens", "output_tokens", "total_tokens")
    else:
        usage = data.get("usage")
        keys = ("prompt_tokens", "completion_tokens", "total_tokens")
    if not isinstance(usage, dict):
        return {}
    return {
        out: usage[key]
        for key, out in zip(keys, ("input_tokens", "output_tokens", "total_tokens"))
        if type(usage.get(key)) is int and usage[key] >= 0
    }


def require_complete(data):
    """An HTTP success or even a syntactically valid list can be truncated."""
    if not isinstance(data, dict):
        return
    for key in ("choices", "candidates"):
        options = data.get(key)
        if isinstance(options, list) and options and isinstance(options[0], dict):
            require_complete(options[0])
    reason = data.get("finish_reason") or data.get("finishReason") or data.get("stop_reason")
    if reason and reason not in ("end_turn", "stop_sequence", "STOP", "stop"):
        if reason in ("length", "max_tokens", "MAX_TOKENS", "max_output_tokens"):
            raise Incomplete()
        raise InputProblem("模型未返回完整结果。本批未保存，请核对服务状态和接收范围。")
    if (
        data.get("complete", True) is not True
        or data.get("truncated", False) is not False
        or data.get("has_more", False) is not False
        or data.get("partial", False) is not False
        or data.get("status") == "incomplete"
        or data.get("incomplete_details")
    ):
        raise Incomplete()


@dataclass(frozen=True)
class Capacity:
    context: int
    output: int
    agent: bool

    @classmethod
    def from_options(cls, options, api):
        context = options.get("context_limit", CONTEXT_DEFAULT)
        output = options.get("output_limit", REPLY_LIMIT)
        if (
            type(context) is not int
            or not 8192 <= context <= 131072
            or type(output) is not int
            or not 1024 <= output <= 8192
            or context - output < 4096
        ):
            raise InputProblem("请核对一次能容纳的文字量和回复额度，至少给输入留出 4,096 个 Token。")
        return cls(context, output, not api)

    def limit(self, config):
        if self.agent:
            # Agent controls its model and prior context. This bounds only
            # the three local tools and the expected reply, not its quota.
            return min(AGENT_BYTES, self.context - self.output - MARGIN)
        return self.context - self.output - (1024 if config.provider == "gemini" else 0) - MARGIN

    def size(self, batch, config, discover):
        if self.agent:
            # Upper bound for all tool replies, even if the client asks for
            # context and terms separately. Real counters are much shorter.
            n = 10**15
            main = {
                **batch.payload(),
                "ok": True,
                "done": n,
                "total": n,
                "added": n,
                "batch_id": n,
                "instructions": batch.instructions() + (review_web.DISCOVER if discover else ""),
            }
            return sum(
                _bytes(item, mcp=True)
                for item in (main, {"ok": True, "context": batch.context}, {"ok": True, "terms": batch.terms})
            )
        return _bytes(chat_body(config.provider, config.model.strip(), batch.messages(), self.output, 0.1))


def _break(text, goal, protected=(), *, hard=False):
    """Prefer the end of a sentence, falling back to a Unicode character."""
    lower = max(1, goal // 2)
    cut = goal
    for marks in ("。！？；!?\n", "，、,：: \t"):
        boundary = max(text.rfind(ch, lower - 1, goal) for ch in marks)
        if boundary >= 0:
            cut = boundary + 1
            break
    # A failed reply can be split either side of a name. At the hard
    # initial body limit only an earlier boundary is allowed. Do not lose
    # glossary terms by repeatedly splitting them into unmatched fragments.
    ceiling = goal if hard else len(text) - 1
    forbidden = set()
    for word in protected:
        if 1 < len(word) and word in text:
            start = 0
            while (at := text.find(word, start)) >= 0:
                forbidden.update(range(at + 1, at + len(word)))
                start = at + len(word)
    for match in _NUMBER.finditer(text):
        forbidden.update(range(match.start() + 1, match.end()))
    for step in range(ceiling):
        for pos in (cut - step, cut + step) if step else (cut,):
            if (
                1 <= pos <= ceiling
                and pos not in forbidden
                and not unicodedata.combining(text[pos])
                and text[pos] not in "\u200d\ufe0e\ufe0f"
                and text[pos - 1] != "\u200d"
            ):
                return pos
    raise InputProblem("这一处专名、数字或连写字符不宜再拆小。请核对模型容量和附带的资料。")


def can_subdivide(batch):
    if len(batch.segments) > 1:
        return True
    text = batch.segments[0]["text"]
    if len(text) < 2:
        return False
    try:
        _break(text, len(text) // 2, [x for t in batch.terms for x in (t["alias"], t["canonical"]) if x])
    except InputProblem:
        return False
    return True


def _unit(turn, number, ordinal, start, end, token, *, check=False):
    return dict(
        segment_id=token,
        raw_id=turn["id"],
        text=turn["original"][start:end],
        speaker=turn["speaker"],
        offset=start,
        partial=check or bool(start) or end < len(turn["original"]),
        doc=number,
        turn=ordinal,
        time=None if turn.get("time_warning") else turn.get("start"),
    )


def _parts(turns, number, terms):
    count = 0
    protected = [word for t in terms for word in (t["alias"], t["canonical"]) if word]
    for i, turn in enumerate(turns, 1):
        text = turn["original"]
        start = 0
        while True:
            end = len(text)
            if end - start > BODY_LIMIT:
                end = start + _break(text[start : start + BODY_LIMIT + 256], BODY_LIMIT, protected, hard=True)
            count += 1
            yield _unit(turn, number, i, start, end, f"u{number}.{count}")
            if end == len(text):
                break
            start = end


def _consistency_parts(turns, number):
    # Locate highlights in the original turn so a first-pass seam cannot
    # make a name or quantity disappear from the consistency check.
    speakers = set()
    count = 0
    for i, turn in enumerate(turns, 1):
        text = turn["original"]
        offsets = {max(0, m.start() - 20) for m in _HIGHLIGHT.finditer(text)}
        if turn["speaker"] not in speakers:
            offsets.add(0)
            speakers.add(turn["speaker"])
        last = -1
        for start in sorted(offsets):
            if start + 32 <= last:
                continue
            end = min(len(text), start + 96)
            count += 1
            yield _unit(turn, number, i, start, end, f"c{number}.{count}", check=True)
            last = end


def _pressure(rows, terms):
    """Reserve room for densely repeated issues without classifying speech."""
    chars = sum(len(r["text"]) for r in rows)
    hits = sum(1 for row in rows for _ in _SUSPECT.finditer(row["text"]))
    for t in terms:
        alias = t["alias"]
        if not alias or alias == t["canonical"]:
            continue
        if t["kind"] == "speaker":
            hits += sum(row["speaker"] == alias for row in rows)
        else:
            hits += sum(row["text"].count(alias) for row in rows)
    # Capacity heuristic, not a predicted number of model judgements.
    return 96 + max(math.ceil(chars / 240), math.ceil(len(rows) / 10), hits) * 160


def _split(rows, context, terms):
    if len(rows) > 1:
        middle = len(rows) // 2
        left, right = rows[:middle], rows[middle:]
    else:
        row = rows[0]
        text = row["text"]
        if len(text) < 2:
            raise InputProblem("单个发言的必要内容仍超出容量。请核对模型容量或减少附带的词条和档案。")
        protected = [x for t in terms for x in (t["alias"], t["canonical"]) if x]
        cut = _break(text, len(text) // 2, protected)
        left = [dict(row, text=text[:cut], segment_id=row["segment_id"] + "a", partial=True)]
        right = [
            dict(
                row,
                text=text[cut:],
                segment_id=row["segment_id"] + "b",
                partial=True,
                offset=row["offset"] + cut,
            )
        ]
    return (
        (left, [context[0], right[0]["text"][:200], *context[2:]]),
        (right, [left[-1]["text"][-200:], context[1], *context[2:]]),
    )


def manifest(batches):
    """Compact local selectors. A version + turn + code point selects the immutable speaker and clock."""
    result = []
    for b in batches:
        rows = b.segments
        first, last = rows[0], rows[-1]
        head = [first["doc"], int(b.check), sum(len(row["text"]) for row in rows)]
        if b.check:
            spans = [[s["turn"], s["offset"], len(s["text"])] for s in rows]
        else:
            spans = [first["turn"], first["offset"], last["turn"], last["offset"] + len(last["text"])]
        result.append([*head, spans])
    return result


class Planner:
    def __init__(self, options, config, policy):
        self.options, self.config, self.policy = options, config, policy
        self.capacity = Capacity.from_options(options, config is not None)
        self.terms = {}
        self.names = {}

    def document(self, path, turns, number, terms):
        public = [
            {k: t[k] for k in ("alias", "canonical", "kind")}
            for t in terms
            if not t.get("rel_path") or t["rel_path"] == path
        ]
        self.terms[path] = public
        self.names[path] = {m[0] for t in turns for m in _NAME.finditer(t["original"])}
        parts = list(_parts(turns, number, public))
        return list(self.pack(path, parts, False)), list(_consistency_parts(turns, number))

    def pack(self, path, parts, check):
        others = set()
        if check:
            others = {word for key, words in self.names.items() if key != path for word in words}
        extra = ["其他获准稿件中的专名候选，仅供核对：" + "、".join(sorted(others)[:100])] if others else []
        start = 0
        while start < len(parts):
            end, size = start, 0
            while end < len(parts) and end - start < MAX_ROWS:
                chars = len(parts[end]["text"])
                if size + chars > BODY_LIMIT:
                    break
                size += chars
                end += 1
            if end == start:
                raise InputProblem("单次发言未能拆开。请检查原文和分段。")
            context = [
                parts[start - 1]["text"][-200:] if start else "",
                parts[end]["text"][:200] if end < len(parts) else "",
                *extra,
            ]
            yield from self.fit(path, parts[start:end], check, context)
            start = end

    def fit(self, path, rows, check, context):
        from .review_jobs import Batch

        text = "\n".join(s["text"] for s in rows)
        speakers = {s["speaker"] for s in rows}
        # Names of other speakers or terms from another transcript are not sent.
        terms = [
            t
            for t in self.terms[path]
            if any(
                w and (w in speakers or (t["kind"] != "speaker" and w in text))
                for w in (t["alias"], t["canonical"])
            )
        ]
        wanted = _pressure(rows, terms)
        capacity = self.capacity
        if wanted <= capacity.output:
            batch = Batch(path, rows, context, terms, check, api_completion_hint=not capacity.agent)
            if self.policy is not None:
                batch.policy = self.policy.search(text, automatic=True, limit=3)
            batch.wire_bytes = capacity.size(batch, self.config, self.options.get("discover"))
            batch.estimated_output = wanted
            if batch.wire_bytes <= capacity.limit(self.config):
                yield batch
                return
        for smaller, context_part in _split(rows, context, terms):
            yield from self.fit(path, smaller, check, context_part)

    def subdivide(self, batches, index):
        """Replay a prior approved subdivision, or propose splitting the failed batch only."""
        if type(index) is not int or index < 0 or index >= len(batches):
            raise InputProblem("上次分批记录无法对应，请重新核对剩余范围。")
        batch = batches[index]
        replacement = [
            b
            for rows, context in _split(batch.segments, batch.context, batch.terms)
            for b in self.fit(batch.path, rows, batch.check, context)
        ]
        batches[index : index + 1] = replacement
