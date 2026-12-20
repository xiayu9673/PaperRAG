"""R3 independent acceptance. Two unrelated spaces have byte-identical sources.
No real files, accounts, model credentials or connectivity are needed.
"""

from __future__ import annotations

import json
import os
from contextlib import closing
from copy import deepcopy

import pytest
from starlette.testclient import TestClient

from paper_rag import backup
from paper_rag.config import set_llm_config
from paper_rag.consistency import gaps, offline, scope
from paper_rag.evidence_store import fingerprint
from paper_rag.feedback import InputProblem
from paper_rag.web_server import create_app
from tests.test_consistency import send, wait
from tests.test_review_pipeline import _write_test_config, make_engine

HIDDEN = "夹在两段间的保密编号"
EXTRA = "另一个没有授权的文件"
PRIMARY = ["我说合同。🛟后来档案馆接收了合同。", "我们始终拿着合同原件。"]
CITES = ["库房登记的是合同正本。", "在馆内保管了两个月。", "那两个月正本由我们持有。"]


class Receiver:
    def __init__(self):
        self.requests = []
        self.cited = [0, 1]
        self.fail = False

    def __call__(self, **params):
        request = params["messages"]
        self.requests.append(request)
        if self.fail:
            raise TimeoutError("synthetic offline")
        obj = json.loads(request[1]["content"])
        selected = {r[-1]: r[0] for r in obj["rows"]}
        used = [[selected[CITES[i]], CITES[i]] for i in self.cited]
        return json.dumps(
            dict(
                kind="C",
                main=[v[-1] for v in obj["main"].values()],
                used=used,
                gap=[],
                reason="所说的保管情况不同。",
            ),
            ensure_ascii=False,
        )


@pytest.fixture
def study(tmp_path):
    cfg = _write_test_config(tmp_path)
    price = dict(provider="openai_compatible", model="simulated", base_url="https://offline.invalid/v1")
    set_llm_config(cfg, api_key="none", **price)
    with closing(make_engine(cfg)) as e:
        for project in ("one", "two"):
            path = e.config.primary_dir / project
            path.mkdir()
            for i, vals in enumerate(
                [[PRIMARY[0], HIDDEN, *CITES[:2]], [PRIMARY[1], HIDDEN, CITES[2]], [EXTRA]]
            ):
                (path / f"{i}.txt").write_bytes("\n\n".join(vals).encode())
        assert not e.sync_primary().errors
        fake = Receiver()
        app = create_app(engine=e, llm_transport_override=fake)
        with TestClient(app, headers={"X-PaperRAG-Library": backup.workspace(e.config)}) as c:
            assert c.post(
                "/api/review/job_price", json=dict(price, input=1, output=1, currency="CNY")
            ).is_success

            def build(project):
                cat = send(c, "open", {"project": project})
                params = {k: cat[k] for k in ("space_id", "generation", "project")}
                picks = []
                for f in sorted(cat["files"], key=lambda x: x["rel_path"])[:2]:
                    unit = send(c, "units", dict(params, **f))
                    picks.append(dict(f, units=[j for j in range(unit["total"]) if j != 1], rev=unit["rev"]))
                r = send(c, "create", params, sources=picks)
                snap = r["snapshot"]
                a = scope.end(snap, "S1.0", "后来档案馆接收了合同。")
                b = scope.end(snap, "S2.0", PRIMARY[1])
                params.update(run_id=r["run_id"])
                pid = send(c, "pair", params, ends=[a, b], kind="C", note="人工私有备注")["pair_id"]
                params.update(
                    pair_id=pid,
                    basis_revision=0,
                    gap_revision=0,
                    protocol="focus-2",
                    mode="local",
                    client="api",
                    reading="excerpt",
                )
                return params

            yield c, build("one"), build("two"), fake, e.config.primary_dir / "one"


def take(report, b):
    return next(q for q in report["pairs"] if q["id"] == b["pair_id"])


def authorize(c, b, p, bad=False):
    return send(c, "start", b, ticket=p["ticket"], version=p["version"], confirmed=True, bad=bad)


def test_foreign_catalog_stale_ticket_and_hidden_context(study):
    c, b, d, fake, _ = study
    tab = send(c, "suggest", b)
    assert {v["exact"] for v in tab["options"]} == set(CITES)
    assert send(c, "suggest", d)["id"] != tab["id"]
    send(c, "preview", d, catalog_id=tab["id"], candidate_ids=[0], bad=True)
    send(c, "suggest", d, run_id=b["run_id"], bad=True)
    params = dict(b, catalog_id=tab["id"], candidate_ids=[0])
    p = send(c, "preview", params)
    authorize(c, dict(b, reading="full"), p, bad=True)
    grant = send(c, "preview", b)
    authorize(c, d, grant, bad=True)
    authorize(c, dict(b, space_id=d["space_id"]), grant, bad=True)
    assert not fake.requests
    approved = send(c, "preview", params)
    assert len(json.loads(approved["messages"][1]["content"])["rows"]) == 1
    for forbidden in [HIDDEN, EXTRA, "人工私有备注", "🛟"] + [
        x for x in CITES if x != tab["options"][0]["exact"]
    ]:
        assert forbidden not in str(approved["messages"])
    send(c, "gap", b, purpose="custody", cause="permission", side="R", required=True)
    authorize(c, params, approved, bad=True)
    assert not fake.requests
    assert not take(send(c, "get", d), d)["gaps"]


@pytest.mark.parametrize("reading", ["excerpt", "full"])
@pytest.mark.parametrize("refs", [[0, 1], [0, 2], [1, 2]])
def test_custody_without_shared_period_or_copy(study, reading, refs):
    c, b, _, fake, _ = study
    fake.cited = refs
    if reading == "excerpt":
        m = send(c, "suggest", b)
        b.update(catalog_id=m["id"], candidate_ids=list(range(len(m["options"]))))
    b.update(reading=reading)
    p = send(c, "preview", b)
    assert HIDDEN not in str(p["messages"]) and EXTRA not in str(p["messages"])
    authorize(c, b, p)
    item = take(wait(c, b), b)
    assert fake.requests == [p["messages"]]
    op = item["opinions"][-1]
    assert op["reported_kind"] == "C" and op["kind"] == "U"
    assert op["gap"]["purpose"] == "custody" and op["gap"]["cause"] == "limit"
    assert op["gap"]["side"] == ("R" if refs == [0, 1] else "L")
    assert not item["decision"] and not item["supports"]
    assert [r["anchor"]["exact"] for r in op["proposals"]] == [CITES[i] for i in refs]
    assert item["readings"][-1]["cited"] == 2


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("去年我把护照原件交给公司保管。", "去年我一直拿着护照原件。", True),
        ("2023年我把护照原件交给公司保管。", "2023年我一直拿着护照原件。", False),
        ("那天他拿着档案袋正本。", "那天我本人一直拿着档案袋正本。", False),
        ("2016年存折原件由社里代管。", "2019年我持有存折原件。", True),
        ("同一天那份契约原件在我手里保管。", "同一天另一方拿着契约复印件。", True),
        ("村里的单位都在2017年搬迁。", "那几年没有一家单位搬走。", False),
    ],
)
def test_other_cases(a, b, expected):
    ends = [dict(id=k, exact=t) for k, t in zip("LR", (a, b), strict=True)]
    assert bool(gaps.custody_gap(ends, [])) == expected


def test_denied_no_response_and_retry(study):
    c, b, _, fake, _ = study
    b.update(reading="full")
    p = send(c, "preview", b)
    fake.fail = True
    authorize(c, b, p)
    r = wait(c, b)
    assert r["log"][-1]["status"] == "error" and not take(r, b)["readings"][-1]["verified"]
    authorize(c, b, p, bad=True)
    retry = send(c, "preview", b)
    assert retry["unknown"] == 1
    fake.fail = False
    authorize(c, b, retry)
    readings = take(wait(c, b), b)["readings"]
    assert [x["verified"] for x in readings] == [False, True] and len({x["id"] for x in readings}) == 2


def test_changed_bytes_without_mtime_change_and_one_project_reversion(study):
    c, b, d, fake, folder = study
    grant = send(c, "preview", b)
    f = folder / "0.txt"
    old = f.read_bytes()
    t = f.stat()
    f.write_bytes(old.replace("接收".encode(), "拒收".encode()))
    os.utime(f, ns=(t.st_atime_ns, t.st_mtime_ns))
    authorize(c, b, grant, bad=True)
    f.write_bytes(old)
    assert not fake.requests
    assert take(send(c, "get", b), b)["stale"]
    assert not take(send(c, "get", d), d)["stale"]
    send(c, "preview", b, bad=True)
    plain = send(c, "export", d, confirmed=True)
    altered = deepcopy(plain)
    p = take(altered["report"], d)
    p["ends"][0]["start"] -= 1
    altered["checksum"] = fingerprint(dict(format=altered["format"], report=altered["report"]))
    with pytest.raises(InputProblem):
        offline.restore(altered)
