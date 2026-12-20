"""Opt-in interoperability experiment on a throw-away synthetic Studio only.

There is no option to supply a personal workspace, input file, session or port.
The harness supplies the researcher's grant to this private test fixture.
"""

import argparse
import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import httpx
import uvicorn
from protocol import HERE, MODEL

from paper_rag.review_agent import (
    _cli,
    _codex_args,
    _environment,
    reported_settings,
    usage_event,
)
from paper_rag.web_server import create_app
from tests.test_qualitative_comparison import Fieldwork
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

SAMPLE = [
    "村里设了点，我把表给干部送，自己全程没进镇大厅。",
    "设点后第一次办补贴，村里只收表，镇大厅要求我本人补签，我又去了一回。",
    "可以在手机上提交，我这回办补贴连村口都没出。",
    "我办补贴得借手机，儿子请了半天假才帮我填好。",
]
TOOLS = [
    "claim_analysis_task",
    "get_analysis_plan",
    "get_codebook",
    "get_analysis_batch",
    "preview_analysis_query",
    "submit_analysis_batch",
    "get_analysis_progress",
    "finish_analysis_task",
]
PROMPT = """这是专用MCP在全虚构资料上的质性分析联调。本轮只使用 paper-rag-qualitative 工具，绝不使用其他工具，不联网。先调用 claim_analysis_task，临时测试库会立即完成授权，无须输出连接码，第二次调用取得 task。按研究问题领取唯一的批次，做逐段的中文开放编码，逐片含原话和建议新码（new 含 name、definition），保留语境。start=0 且 stop 是整段 Unicode 字数，或选择更短的准确引文。不得代替人工批准。交回前核实连续原文、原编号和版次。若校验失败就修正并重试。所有批次交齐后，用 finish_analysis_task(task,insights) 一次提交三条综合建议：concept 给出一个概念和排除条件、compare 给出两个授权案例的差异和竞争解释、counter 给出一条能推翻所给命题的反例及其边界。各项按工具定义填写，可用 whole=true 引用整段。务必检查工具返回，完成后只回答是否成功，不复述凭据或正文。"""


def exercise():
    with (
        tempfile.TemporaryDirectory(prefix="pr-qual-fixture-") as directory,
        socket.socket() as sock,
    ):
        tmp = Path(directory)
        empty = tmp / "work"
        empty.mkdir()
        with closing(make_engine(_write_test_config(tmp))) as engine:
            p = engine.config.primary_dir / "Alpha"
            p.mkdir()
            (p / "虚构.txt").write_text("\n\n".join(SAMPLE), "utf8")
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            state = {"tools": []}
            studio = create_app(engine=engine)

            async def fixture(scope, receive, send):
                if scope.get("path") != "/api/evidence/analysis-bridge":
                    return await studio(scope, receive, send)
                # Buffer the handshake until the normal UI grant endpoint has
                # confirmed the one synthetic task. This wrapper is not shipped.
                responses = []

                async def collect(m):
                    responses.append(m)

                async def incoming():
                    message = await receive()
                    if (
                        message.get("type") == "http.request"
                        and message.get("body")
                        and not message.get("more_body")
                    ):
                        name = json.loads(message["body"]).get("tool")
                        if name not in TOOLS:
                            raise ValueError("Unexpected MCP request")
                        state["tools"].append(name)
                    return message

                await studio(scope, incoming, collect)
                payload = json.loads(b"".join(m.get("body", b"") for m in responses))
                if payload.get("connection_code") and "grant" in state:
                    state["task"] = await asyncio.to_thread(
                        state.pop("grant"), payload["connection_code"]
                    )
                for message in responses:
                    await send(message)

            server = uvicorn.Server(uvicorn.Config(fixture, log_level="warning"))
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            try:
                for _ in range(150):
                    if server.started:
                        break
                    time.sleep(0.05)
                assert server.started
                with httpx.Client(base_url=base, trust_env=False) as client:
                    s = Fieldwork(client, engine.config)
                    ids = [s.save("虚构.txt", sentence) for sentence in SAMPLE]
                    cases = [s.case("村一", ids[:2]), s.case("村二", ids[2:])]
                    preview = s.call(
                        "qa/ai/preview",
                        recipient="Codex 合成测试",
                        question="村级窗口与手机办理如何影响本人和家属的时间负担？",
                        goals=["concept", "compare", "counter"],
                        items=ids,
                        cases=cases,
                        claim="设点后所有办补贴的居民都不必亲自去镇大厅。",
                    )
                    assert [u["text"] for u in preview["units"]] == SAMPLE
                    state["grant"] = lambda code: s.call(
                        "qa/ai/grant",
                        code=code,
                        ticket=preview["ticket"],
                        confirmed=True,
                    )["id"]
                    prefix = "mcp_servers.paper-rag-qualitative."
                    config = {
                        "features.shell_tool": False,
                        "web_search": "disabled",
                        "features.apps": False,
                        "features.hooks": False,
                        "features.memories": False,
                        "features.computer_use": False,
                        "features.multi_agent_v2": False,
                        "project_doc_max_bytes": 0,
                        prefix + "command": sys.executable,
                        prefix + "args": [
                            "-I",
                            "-m",
                            "paper_rag.qualitative_mcp",
                            "--port",
                            str(port),
                        ],
                        prefix + "required": True,
                        prefix + "enabled_tools": TOOLS,
                        prefix + "default_tools_approval_mode": "approve",
                    }
                    args = [
                        _cli("codex"),
                        *_codex_args({"model": MODEL, "effort": "medium"}, config),
                        "--no-subagents",
                        "-",
                    ]
                    start = time.monotonic()
                    proc = subprocess.run(
                        args,
                        env=_environment(),
                        cwd=empty,
                        capture_output=True,
                        input=PROMPT.encode(),
                        timeout=270,
                        check=False,
                    )
                    out = {
                        "exit": proc.returncode,
                        "elapsed": round(time.monotonic() - start, 2),
                        "requested": MODEL,
                        "effort": "medium",
                        "usage": None,
                        "reported": None,
                        "tools": state["tools"],
                        "events": [],
                    }
                    for line in proc.stdout.decode().splitlines():
                        data = json.loads(line)
                        out["usage"] = usage_event("codex", line) or out["usage"]
                        out["reported"] = reported_settings(line) or out["reported"]
                        if data["type"] == "item.completed":
                            item = data["item"]
                            out["events"].append(item["type"])
                            if item["type"] in ("tool_call", "mcp_tool_call"):
                                print(
                                    "client event",
                                    item["type"],
                                    sorted(item),
                                    str(item.get("name", ""))[:54],
                                    flush=True,
                                )
                        if data["type"] == "error":
                            print(str(data.get("message", ""))[:150])
                    if "task" in state:
                        task = s.call("qa/ai/detail", task=state["task"])
                        out.update(
                            finished=task["finished"],
                            coverage=task["coverage"],
                            proposals=[x["proposal"] for x in task["candidates"]],
                            insights=task["insights"],
                            codes_written=len(s.book()["codes"]),
                            notes_written=len(s.catalog()["notes"]),
                            rejected=sum(
                                e["event"] == "整批拒收" for e in task["audit"]
                            ),
                        )
                    print(
                        {
                            k: v
                            for k, v in out.items()
                            if k not in ("proposals", "insights")
                        }
                    )
                    assert {
                        "claim_analysis_task",
                        "get_analysis_batch",
                        "submit_analysis_batch",
                        "finish_analysis_task",
                    } <= set(out["tools"])
                    assert (
                        out.get("finished")
                        and out["coverage"]["received"] == 4
                        and len(out["insights"]) >= 3
                    )
                    assert not out["codes_written"] and not out["notes_written"]
                    (HERE / "mcp_result.json").write_text(
                        json.dumps(out, ensure_ascii=False, indent=2) + "\n", "utf8"
                    )
            finally:
                server.should_exit = True
                thread.join(8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-synthetic", action="store_true", required=True)
    parser.parse_args()
    exercise()
