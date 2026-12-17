"""Plan local inventory coverage before consent, then run only the confirmed requests."""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass

import anyio

from paper_rag.config import LlmConfig
from paper_rag.feedback import InputProblem, explain
from paper_rag.llm_client import (
    MAX_INVENTORY_CHARS_PER_KB, ModelServiceError, generate_gaps_and_writing_advice,
)
from paper_rag.store import tokenize_for_fts
from paper_rag.task_tracker import TaskTracker


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fingerprint(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _groups_in_turn(groups):
    """One record per project, rotating sub-libraries within each project."""
    # Finish one round across *all* sub-libraries before taking second
    # records. Within each round interleave projects, even if their sizes differ.
    projects = [
        [deque(sorted(rows)) for _, rows in sorted(groups[p].items())]
        for p in sorted(groups)
    ]
    while projects:
        queues = deque(deque(rows) for rows in projects)
        while queues:
            subs = queues.popleft()
            yield subs.popleft().popleft()
            if subs:
                queues.append(subs)
        projects = [list(filter(bool, rows)) for rows in projects if any(rows)]


def _in_scope(folder: str, selected: str) -> bool:
    if selected == "__root__":
        return not folder
    return not selected or folder == selected or folder.startswith(selected + "/")


def _format_entry(file, annotation, code, options):
    row = {"库": "理论" if not code else "一手", "子库": file["sub_kb"] or "未归类",
           "标题": file["title"] or file["filename"]}
    if code:
        row["project"] = code
    for key, field in (("作者或角色", "author"), ("年份", "year_or_date"), ("标签", "tags")):
        if file.get(field):
            row[key] = file[field]
    for flag, label, field in (("summaries", "已有摘要", "ai_summary"), ("notes", "手写备注", "note")):
        if options[flag] and (value := (annotation.get(field) or "").strip()):
            row[label] = value
    # Protect the size limit even for records imported from older versions.
    clipped = False
    budget = MAX_INVENTORY_CHARS_PER_KB if options["mode"] == "full" else 1200
    if len(_json(row)) > budget:
        for key in ("手写备注", "已有摘要", "标签", "作者或角色", "年份", "标题", "子库"):
            if key in row and len(_json(row)) > budget and len(str(row[key])) > 512:
                row[key] = str(row[key])[:512] + "…"
                clipped = True
    line = _json(row)
    if len(line) > MAX_INVENTORY_CHARS_PER_KB:
        raise InputProblem("有一条题录过长，请缩短题录或取消附加备注后重试。")
    return line, clipped


# At most eight compact intermediate reports per summary. The tree depends
# only on the original batch count, so the preflight includes every merge.
def _merges(count):
    nodes = list(range(count))
    next_id = count
    while len(nodes) > 1:
        level = []
        for start in range(0, len(nodes), 8):
            children = nodes[start:start + 8]
            if len(children) == 1:
                level.extend(children)
            else:
                yield next_id, children
                level.append(next_id)
                next_id += 1
        nodes = level


def _compact_report(report):
    # Keep concrete candidate titles and project routing even on very large runs.
    return _json({
        "分析": report["writing_advice"][:640],
        "建议": [[gap["kb"], gap.get("project", ""), gap["sub_kb"][:36], gap["title"][:80]]
               for gap in report["gaps"]],
    })


@dataclass
class Diagnosis:
    scope: dict
    options: dict
    config: LlmConfig
    roots: dict
    inventory: list[list[tuple[str, str]]]
    counts: dict
    existing: list
    fingerprint: str
    results: dict
    merges: list

    def coverage(self):
        selected = sum(len(b) for b in self.inventory)
        done = sum(len(b) for i, b in enumerate(self.inventory) if str(i) in self.results)
        n = len(self.inventory)
        pending = sum(str(i) not in self.results for i in range(n))
        merges = sum(str(i) not in self.results for i, _ in self.merges)
        return {
            **self.options, **self.counts, "selected": selected, "completed": done,
            "unfinished": selected - done, "batches": n, "remaining_batches": pending,
            "merges": merges, "requests": pending + merges,
            "total_requests": n + len(self.merges),
        }

    def checkpoint(self, store):
        store.save_ai_report(
            **self.scope, model=self.config.model, research_topic=self.options["topic"],
            report_type="gap_progress", coverage={
                **self.coverage(), "fingerprint": self.fingerprint, "parts": self.results,
            },
        )

    def ask(self, index, children, transport):
        if children:
            text = "\n".join(_compact_report(self.results[str(i)]) for i in children)
        else:
            text = "\n".join(line for _, line in self.inventory[index])
        label = {"all": "双库", "theory": "理论文献库", "primary": "指定一手资料项目"}[self.scope["kb"]]
        result = generate_gaps_and_writing_advice(
            self.config, scope_label=label + ("·抽样" if self.options["mode"] == "quick" else "·全面"),
            default_kb="primary" if self.scope["kb"] == "primary" else "theory",
            default_sub_kb="" if self.scope["sub_kb"] == "__root__" else self.scope["sub_kb"],
            research_topic=self.options["topic"], theory_inventory=[], primary_inventory=[],
            existing_gaps=self.existing, prepared_inventory=text, merge=bool(children),
            transport_fn=transport,
        )
        if not result["writing_advice"] and not result["gaps"]:
            raise InputProblem("模型没有返回有效内容，请重试本批。")
        return result

    def finish(self, store):
        last = self.merges[-1][0] if self.merges else 0
        result = self.results[str(last)]
        gaps = []
        seen = set()
        for item in result["gaps"]:
            gap = dict(item)
            if gap["kb"] == "primary":
                code = gap.pop("project", "")
                gap["project"] = self.scope["project"] or self.counts["project_codes"].get(code, "")
            if gap["sub_kb"] in ("未归类", "__root__"):
                gap["sub_kb"] = ""
            identity = (gap["kb"], gap.get("project", ""), gap["title"].casefold())
            if identity not in seen:
                gaps.append(gap)
                seen.add(identity)
        store.save_ai_report(
            **self.scope, research_topic=self.options["topic"], model=self.config.model,
            writing_advice=result["writing_advice"], gaps=gaps, coverage=self.coverage(),
        )


def _identity(engine, name, path):
    try:
        stat = path.stat()
    except (OSError, AttributeError):
        return None
    return (str(path), stat.st_dev, stat.st_ino, engine.studio_store.project_epoch(name))


def plan_diagnosis(engine, scope, body):
    engine.reload_config_if_changed()
    cfg = engine.config.llm
    if not cfg.is_configured:
        raise InputProblem("请先在「扩展与设置」中配置 AI 模型接口。")
    kb, project, sub = (scope[k] for k in ("kb", "project", "sub_kb"))
    opts = {
        "mode": body.get("mode", "full"), "topic": str(body.get("research_topic", "")).strip(),
        "summaries": body.get("summaries", True), "notes": body.get("notes", False),
    }
    if opts["mode"] not in ("full", "quick") or any(type(opts[k]) is not bool for k in ("summaries", "notes")):
        raise InputProblem("请重新选择诊断方式和发送内容。")
    if len(opts["topic"]) > 2000:
        raise InputProblem("选题请控制在 2000 字以内。", "research_topic")
    roots = engine.config.resolve_primary_projects() if kb != "theory" else {}
    if (kb == "primary" and project not in roots) or (kb != "primary" and project) or (kb == "all" and sub):
        raise InputProblem("选定的诊断范围已失效，请重新选择项目或子库。")
    roots = {name: path for name, path in roots.items() if not project or name == project}
    identities = {name: _identity(engine, name, path) for name, path in roots.items()}
    projects = {f"P{i}": name for i, name in enumerate(sorted(roots), 1)}
    sources = ([("", "")] if kb != "primary" else []) + list(projects.items())
    grouped = defaultdict(lambda: defaultdict(list))
    stats = dict(theory=0, primary=0, clipped=0)
    terms = set(tokenize_for_fts(opts["topic"]).split()) if opts["mode"] == "quick" and opts["topic"] else set()
    for code, name in sources:
        library = "primary" if code else "theory"
        records = engine.list_live_files(kb=library, project=name, sub_kb=sub)
        annotations = {unicodedata.normalize("NFC", key[1]): ann
                       for key, ann in engine.studio_store.list_annotations(library, name).items()}
        for f in records:
            path = f["relative_path"]
            ann = annotations.get(path, {})
            line, clipped = _format_entry(f, ann, code, opts)
            stats[library] += 1
            stats["clipped"] += int(clipped)
            relevance = sum(len(t) for t in terms if t in line.casefold())
            grouped[code][f["sub_kb"]].append((-relevance, path, line))
    if not grouped:
        raise InputProblem("当前范围还没有资料，请先导入资料或换一个范围。")

    batches = [[]]
    size = 0
    for _, path, line in _groups_in_turn(grouped):
        if size and size + len(line) + 1 > MAX_INVENTORY_CHARS_PER_KB:
            if opts["mode"] == "quick":
                continue
            batches.append([])
            size = 0
        size += len(line) + int(bool(size))
        batches[-1].append((path, line))
    chosen = [json.loads(line) for batch in batches for _, line in batch]
    selected_projects = {row["project"]: projects[row["project"]] for row in chosen if "project" in row}
    aliases = {name: code for code, name in selected_projects.items()}
    has_theory = any("project" not in row for row in chosen)
    # Apply the consent boundary before truncation, including the quick sample.
    existing = [
        {"kb": g["kb"], "project": aliases.get(g["project"], ""), "sub_kb": g["sub_kb"], "title": g["title"]}
        for g in engine.studio_store.list_gaps(kb=None if kb == "all" else kb, project=project or None)
        if _in_scope(g["sub_kb"], sub) and (g["project"] in aliases if g["kb"] == "primary" else has_theory)
    ][:30]
    identities = {name: identities[name] for name in aliases}
    if any(value is None for value in identities.values()):
        raise InputProblem("所选项目暂时不可用，请检查挂载目录。")
    stamp = _fingerprint([opts, scope, stats, batches, existing, selected_projects, cfg.provider, cfg.base_url,
                          cfg.model, str(engine.config.theory_dir), identities])
    stats.update(
        selected_primary=sum("project" in row for row in chosen),
        project_codes=selected_projects, gap_count=len(existing),
        selected_projects=len(selected_projects),
        total_projects=sum(bool(k) for k in grouped),
        summary_count=sum("已有摘要" in row for row in chosen),
        note_count=sum("手写备注" in row for row in chosen),
    )
    results = {}
    retry = body.get("retry_id")
    if retry is not None:
        progress = engine.studio_store.get_latest_ai_report(**scope, pending=True)
        if not progress or progress["id"] != retry or progress["coverage"].get("fingerprint") != stamp:
            raise InputProblem("资料、设置或进度已变化。已完成的结果保留，请核对后重新诊断。")
        results = progress["coverage"]["parts"]
    return Diagnosis(scope, opts, cfg, identities, batches, stats, existing, stamp,
                     results, list(_merges(len(batches))))


class GapJobs:
    """A preview never sends data. Each confirmation is consumed at most once."""

    def __init__(self, engine, tracker: TaskTracker, transport):
        self.engine = engine
        self.tracker = tracker
        self.transport = transport
        self.tickets = {}
        self.task: asyncio.Task | None = None
        self.job_id = ""
        self.scope = {}
        self.stopping = False

    def active(self, scope):
        return self.job_id if self.scope == scope and self.task and not self.task.done() else ""

    def preview(self, plan, retry_id):
        ticket = secrets.token_hex(16)
        if len(self.tickets) >= 64:
            self.tickets.pop(next(iter(self.tickets)))
        self.tickets[ticket] = (plan.fingerprint, plan.config, retry_id)
        return {**plan.coverage(), "ticket": ticket, "model": plan.config.model,
                "base_url": plan.config.base_url, "projects": list(plan.counts["project_codes"].values())}

    def start(self, plan, body):
        if self.task and not self.task.done():
            raise InputProblem("已有诊断正在进行，请先查看任务进度。")
        ticket = str(body.get("ticket", ""))
        if body.get("confirmed") is not True or self.tickets.pop(ticket, None) != (
            plan.fingerprint, plan.config, body.get("retry_id")
        ):
            raise InputProblem("请重新核对资料范围、模型和请求次数后确认。")
        self.tickets.clear()
        task = self.tracker.start_task("gap_analysis", "AI 缺口诊断", steps=[("diagnose", "准备诊断")],
                                       meta={"scope": plan.scope})
        self.job_id, self.scope, self.stopping = task.task_id, plan.scope, False
        self.task = asyncio.create_task(self._execute(plan))
        return self.job_id

    def stop(self, task_id):
        if not task_id or self.active(self.scope) != task_id:
            raise InputProblem("这次诊断已结束。请查看诊断报告。")
        self.stopping = True
        self.tracker.update_task(task_id, stage_label="正在停止，等待当前请求结束",
                                 meta_update={"stopping": True})

    async def close(self):
        if self.task and not self.task.done():
            self.stop(self.job_id)
            await self.task

    def _validate(self, plan):
        self.engine.reload_config_if_changed()
        if self.engine.config.llm != plan.config:
            raise InputProblem("模型设置已变化，已停止后续请求。请重新核对设置。")
        if plan.roots:
            current = self.engine.config.resolve_primary_projects()
            if any(_identity(self.engine, name, current.get(name)) != original
                   for name, original in plan.roots.items()):
                raise InputProblem("一手资料项目已变更，已停止诊断并丢弃本次返回内容。请重新核对范围。")

    def _save(self, plan, final):
        # Share the project lifecycle lock with remove/rename, never across a model call.
        with self.engine._primary_sync_lock:
            self._validate(plan)
            if final:
                plan.finish(self.engine.studio_store)
            else:
                plan.checkpoint(self.engine.studio_store)

    async def _execute(self, plan):
        tid = self.job_id
        n = len(plan.inventory)
        steps = [(i, []) for i in range(n)] + plan.merges
        try:
            for i, children in steps:
                if str(i) in plan.results:
                    continue
                if self.stopping:
                    raise InputProblem("已停止安排新请求。")
                self._validate(plan)
                label = f"正在汇总分析 {i-n+1}/{len(plan.merges)}" if children else f"正在诊断第 {i+1}/{n} 批"
                done = len(plan.results)
                self.tracker.update_task(
                    tid, stage_label=label, current=done, total=len(steps), percent=100 * done / len(steps),
                    detail=f"已分析 {plan.coverage()['completed']} 份题录",
                )
                result = await anyio.to_thread.run_sync(plan.ask, i, children, self.transport)
                plan.results[str(i)] = result
                if i != steps[-1][0]:
                    await anyio.to_thread.run_sync(self._save, plan, False)
            await anyio.to_thread.run_sync(self._save, plan, True)
            self.tracker.update_task(tid, current=len(steps), total=len(steps))
            self.tracker.finish_task(tid, summary=f"诊断完成，已分析 {plan.coverage()['completed']} 份题录")
        except Exception as exc:
            help_data = {}
            if isinstance(exc, ModelServiceError):
                help_data = {"title": exc.title, "advice": exc.advice, "settings": exc.settings}
            self.tracker.update_task(tid, meta_update={"model_help": help_data})
            self.tracker.fail_task(tid, explain(exc, "model"))
