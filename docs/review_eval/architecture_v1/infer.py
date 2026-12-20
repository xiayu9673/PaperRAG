"""Optional live inference. Only the frozen synthetic input may be sent. No keys saved."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from paper_rag.review_agent import _environment

from .protocol import MODELS, ROOT, TAGS, batches, read

BLIND_HASH = "476b56a18bf29903199e54786751f861b8375998122626ef639b6c19ae0299aa"


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def call(stage, prompt):
    model = MODELS[stage]
    if stage == "A":
        args = [
            shutil.which("codex"),
            "exec",
            "--json",
            "--no-subagents",
            "--ephemeral",
            "--ignore-user-config",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "-c",
            "features.shell_tool=false",
            "-c",
            'web_search="disabled"',
            "-c",
            'model_reasoning_effort="medium"',
            "-m",
            model,
            "-",
        ]
    else:
        args = [
            shutil.which("claude"),
            "-p",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--disable-slash-commands",
            "--no-session-persistence",
            "--output-format",
            "json",
            "--model",
            model,
            "--system-prompt",
            "你是一个只做文本判断的评审器。仅返回请求的结果，不调用工具。",
        ]
    start = time.monotonic()
    meta = {
        "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested": model,
        "prompt_sha": digest(prompt),
        "reported": None,
    }
    result = ""
    with tempfile.TemporaryDirectory(prefix="blind-review-") as d:
        try:
            p = subprocess.run(
                args,
                cwd=d,
                input=prompt,
                text=True,
                encoding="utf8",
                capture_output=True,
                env=_environment(),
                timeout=240,
            )
            meta["exit"] = p.returncode
            if p.returncode == 0 and stage == "A":
                for line in p.stdout.splitlines():
                    event = json.loads(line)
                    if event["type"] == "item.completed":
                        item = event["item"]
                        if item["type"] == "agent_message":
                            result = item["text"]
                        elif item["type"] != "reasoning":
                            raise RuntimeError("non-text event")
                    if event["type"] == "turn.completed":
                        meta["usage"] = event.get("usage", {})
            elif p.returncode == 0:
                obj = json.loads(p.stdout)
                meta["reported"] = list(obj.get("modelUsage", {}))
                if not obj.get("is_error") and model in meta["reported"]:
                    result = obj["result"]
                    meta["usage"] = {
                        k: v for k, v in obj.get("usage", {}).items() if "tokens" in k and type(v) == int
                    }
        except (ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            meta["error"] = type(exc).__name__
    meta["elapsed"] = round(time.monotonic() - start, 2)
    return meta, result


def extract(raw, ids):
    found = {}
    duplicates = set()
    for line in re.sub(r"</?final_answer>", "", raw).splitlines():
        parts = [x.strip() for x in line.strip().strip("|").split("|", 3)]
        if len(parts) != 4:
            continue
        key, t, c, note = parts
        if key not in ids or t not in TAGS or c not in ("H", "L") or not note or len(note) > 100:
            continue
        if key in found:
            duplicates.add(key)
        found[key] = [t, c, note]
    for key in duplicates:
        del found[key]
    return found


def process(out, rep, stage, num, ids, prompt):
    path = out / f"r{rep + 1}-{stage}-{num + 1:02d}.json"
    if path.exists():
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored["calls"][0]["prompt_sha"] == digest(prompt)
        return stored["answers"]
    records = []
    answers = {}
    for attempt in (1, 2):
        ask = prompt
        expected = [key for key in ids if key not in answers]
        if attempt == 2:
            ask = "\n".join(
                l for l in prompt.splitlines() if not l.startswith('["') or json.loads(l)[0] in expected
            )
        meta, raw = call(stage, ask)
        part = extract(raw, expected)
        answers.update(part)
        meta.update(received=list(part), requested_ids=expected, reply_sha=digest(raw))
        records.append(meta)
        print(
            path.name,
            attempt,
            len(part),
            len(expected),
            meta["elapsed"],
            meta.get("reported"),
            meta.get("exit"),
            flush=True,
        )
        if not raw and len(part) == 0 and attempt == 1:
            time.sleep(3)
        if len(answers) == len(ids):
            break
    payload = {"rep": rep + 1, "stage": stage, "ids": ids, "calls": records, "answers": answers}
    with path.open("x", encoding="utf8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return answers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-synthetic", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        raise ValueError("require Python checks")
    assert digest((ROOT / "blind.json").read_text(encoding="utf8")) == BLIND_HASH
    rows = read("blind.json")
    args.out.mkdir(parents=True, exist_ok=True)
    for rep in (0, 1):
        inputs = {"R": read("rules.json")}
        for stages in (("A", "B"), ("C", "H")):
            jobs = {}
            with ThreadPoolExecutor(max_workers=4) as pool:
                tasks = {s: list(batches(rows, rep, s, inputs if s in "CH" else None)) for s in stages}
                for s in stages:
                    inputs[s] = {}
                for i in range(max(map(len, tasks.values()))):
                    for s in stages:
                        if i >= len(tasks[s]):
                            continue
                        ids, prompt = tasks[s][i]
                        jobs[pool.submit(process, args.out, rep, s, i, ids, prompt)] = s
                for f in as_completed(jobs):
                    inputs[jobs[f]].update(f.result())
            for s in stages:
                if len(inputs[s]) != sum(len(ids) for ids, _ in tasks[s]):
                    raise RuntimeError(
                        f"unscored rows for {s} in replicate {rep + 1}; do not silently impute N"
                    )
        print("Round", rep + 1, {k: len(v) for k, v in inputs.items()}, flush=True)


if __name__ == "__main__":
    main()
