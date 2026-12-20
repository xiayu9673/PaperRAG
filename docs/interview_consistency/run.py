"""Explicit, limited live run on the sealed fictional packet only. Offline scoring is separate."""

import argparse
import asyncio
import json
import time
from datetime import datetime, timezone

from paper_rag.review_eval import transport
from paper_rag.review_eval.align import encode

from .protocol import MODELS, ROOT, RUNS, Session, insist, parse, read, sha, verify

LOCK = "87e8d2095cacd875636ade94d1a66e382da775a45912fd5b81e4eb1c7ea62548"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def call(client, session, folder, mode):
    prefix = folder / (client.name + f"-r{session.rep}-{session.project}-{session.stage}")
    messages = session.messages()
    prompt = sha(encode(messages))
    existing = sorted(folder.glob(prefix.name + "-*.json"))
    for file in existing:
        prev = json.loads(file.read_text("utf8"))
        insist(prev["request"] == prompt and prev["model"] == client.model)
        if prev["status"] == "ok":
            return session.normalize(prev["reply"])
    if mode == "offline" or not session.unique():
        return [] if not session.unique() else None
    for n in range(len(existing) + 1, 3):
        if (folder / "STOP").exists():
            return None
        insist(verify()["stamp"] == LOCK)
        dest = folder / (prefix.name + f"-{n}.json")
        row = dict(
            client=client.name,
            model=client.model,
            request=prompt,
            project=session.project,
            rep=session.rep,
            stage=session.stage,
            attempt=n,
            chars=session.charcount(),
            units=session.unique(),
            selected=session.chosen,
            start=now(),
            status="sent",
        )
        with dest.open("x", encoding="utf8") as f:
            f.write(encode(row))
        begin = time.monotonic()
        answer = None
        try:
            raw, meta = await transport.deliver(client, session, None)
            row.update(meta, reply_hash=sha(raw))
            answer = parse(raw)
            checked = session.normalize(answer)
            row.update(status="ok", reply=answer)
        except Exception as ex:
            row.update(
                status="invalid" if row.get("reply_hash") else "unavailable", failure=type(ex).__name__
            )
            if answer is not None:
                row["invalid_reply"] = answer
        row.update(end=now(), seconds=round(time.monotonic() - begin, 3))
        dest.write_text(encode(row) + "\n", encoding="utf8")
        print(prefix.name, n, row["status"], row["seconds"], flush=True)
        if row["status"] == "ok":
            return checked
        if row["status"] == "unavailable":
            return None
    return None


async def execute(which, mode):
    assert __debug__
    stamp = verify()
    insist(stamp["stamp"] == LOCK and sha(encode(stamp["sha"])) == LOCK)
    source = read("inputs.json")
    local = read("native.json")["projects"]
    folder = ROOT / "runs"
    if mode != "offline":
        folder.mkdir(exist_ok=True)
    client = (
        transport.resolve(None, which, MODELS[which])
        if mode != "offline"
        else transport.Client(which, MODELS[which], "offline")
    )
    gate = asyncio.Semaphore(3)

    async def project(p, rep):
        async with gate:
            pick = await call(client, Session(p, rep, source[p], "find"), folder, mode)
            order = ["agent", "joint"] if (int(p) + rep) % 2 else ["joint", "agent"]
            for stage in order:
                links = pick if stage == "agent" else local[p]["menu"]
                if links is None or not links:
                    continue
                await call(client, Session(p, rep, source[p], stage, links), folder, mode)

    todo = [(f"{p:02d}", rep) for model, rep, ns in RUNS if model == which for p in ns]
    await asyncio.gather(*(project(*entry) for entry in todo))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("client", choices=list(MODELS))
    parser.add_argument(
        "--live-synthetic",
        action="store_true",
        help="Uses the named signed-in client's quota on synthetic strings",
    )
    args = parser.parse_args()
    asyncio.run(execute(args.client, "live" if args.live_synthetic else "offline"))
