"""Project-local mention graph. A spelling is a search key, never an identity."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from uuid import uuid4

from paper_rag.evidence_store import check, string

from .scope import STALE

KINDS = {
    "person": "人物",
    "contact": "联系方式",
    "id": "个人标识",
    "place": "地点",
    "org": "单位",
    "birth": "出生信息",
    "rare": "特殊经历",
    "other": "信息",
}
VALID = {"mask", "keep", "general", "pending"}


def uid():
    return uuid4().hex


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def initial():
    return {"docs": {}, "links": [], "next": 1, "events": [], "deliveries": [], "reviews": []}


def anchor(doc, body):
    i = body.get("unit")
    f = body.get("field")
    a, b = body.get("start"), body.get("stop")
    check(type(i) is int and 0 <= i < len(doc["units"]) and f in ("text", "speaker"), STALE)
    s = doc["units"][i][f]
    check(
        type(a) is int
        and type(b) is int
        and 0 <= a < b <= len(s)
        and s[a:b] == body.get("exact")
        and s[a:b].strip(),
        "未能逐字定位。请重新选中原句。",
    )
    return {"unit": i, "field": f, "start": a, "stop": b, "exact": s[a:b]}


def mark(state, pos, kind, choice="pending", why="手动标记", general=""):
    check(kind in KINDS and choice in VALID, "请核对类别与处理方式。")
    n = state["next"]
    state["next"] += 1
    return dict(**pos, id=uid(), identity=uid(), number=n, kind=kind, choice=choice, why=why, general=general)


def table(state):
    return {m["id"]: (d, m) for d, x in state["docs"].items() for m in x["marks"]}


class Graph:
    """Rebuild connected components after each revocation, preserving every explicit exclusion."""

    def __init__(self, state):
        self.items = table(state)
        self.names = state.get("names", {})
        parent = {m: m for m in self.items}

        def root(m):
            while m != parent[m]:
                parent[m] = parent[parent[m]]
                m = parent[m]
            return m

        def order(m):
            return self.items[m][1]["number"]

        for e in state["links"]:
            if e["choice"] == "same":
                a, b = sorted([root(e["left"]), root(e["right"])], key=order)
                parent[b] = a
        self.owner = {m: root(m) for m in parent}
        self.groups = defaultdict(list)
        self.edges = defaultdict(list)
        self.forbidden = set()
        for m, owner in self.owner.items():
            self.groups[owner].append(m)
        for e in state["links"]:
            a, b = self.owner[e["left"]], self.owner[e["right"]]
            if e["choice"] != "same":
                check(a != b, "两组中已有不同人或暂分的决定。请先核对并撤回冲突关系。")
                self.forbidden.update(((a, b), (b, a)))
            for m in {a, b}:
                self.edges[m].append(e["id"])

    def metadata(self, m):
        k = m["id"]
        root = self.owner[k]
        number = self.items[root][1]["number"]
        entity = self.items[root][1]["identity"]
        code = self.names.get(entity, f"人物{number:02d}")
        return {"entity": entity, "code": f"〔{code}〕", "size": len(self.groups[root])}

    def blocked(self, state, doc):
        for m in doc["marks"]:
            for k in self.groups[self.owner[m["id"]]]:
                if state["docs"][self.items[k][0]].get("stale"):
                    return True
        return False


def change(state, docid, body):
    doc = state["docs"][docid]
    mid = body.get("id")
    old = next((x for x in doc["marks"] if x["id"] == mid), None)
    check(not mid or old)
    check(
        not any(mid in [e["left"], e["right"]] for e in state["links"]),
        "这处人物已有关系。请先撤回对应关系，再改动范围或处理方式。",
    )
    if body.get("choice") == "remove":
        check(old)
        updated = None
    else:
        pos = anchor(doc, body)
        kind, choice = body.get("kind"), body.get("choice")
        general = string(body.get("general", ""), 60)
        check(choice in VALID and kind in KINDS)
        if choice == "general":
            check(
                general and not re.search(r"[\x00-\x1f〔〕]", general) and pos["exact"] not in general,
                "概括语请使用不含原标识的简短描述。",
            )
        else:
            general = ""
        for m in doc["marks"]:
            if m is not old and m["field"] == pos["field"] and m["unit"] == pos["unit"]:
                check(
                    m["start"] >= pos["stop"] or m["stop"] <= pos["start"],
                    "范围与已有标记重叠。请先调整或撤去原标记。",
                )
        if old and all(old[k] == v for k, v in pos.items()) and old["kind"] == kind:
            updated = dict(old, choice=choice, general=general, version=uid())
        else:
            updated = mark(state, pos, kind, choice, general=general)
    if old:
        doc["marks"].remove(old)
    if updated:
        doc["marks"].append(updated)
    state["events"].append(
        {"id": uid(), "at": now(), "action": "edit", "doc": docid, "before": old, "after": updated}
    )


def decision(state, body):
    graph = Graph(state)
    a, b = body.get("left"), body.get("right")
    choice = body.get("choice")
    check(choice in ("same", "different", "uncertain") and a != b and a in graph.items and b in graph.items)
    for k in (a, b):
        d, m = graph.items[k]
        check(not state["docs"][d].get("stale"), STALE)
        check(m["kind"] == "person" and m["choice"] == "mask", "请先将两处都确认为人物代号。")
    check(graph.owner[a] != graph.owner[b], "这两处已关联。如需拆分，请先撤回原有关系。")
    check(not any({e["left"], e["right"]} == {a, b} for e in state["links"]), "请先撤回这对称呼的原判断。")
    check(body.get("confirmed") is True, "请先核对受影响的稿件和代号。")
    edge = {"id": uid(), "left": a, "right": b, "choice": choice, "at": now()}
    state["links"].append(edge)
    Graph(state)
    state["events"].append(dict(edge, action="link"))


def undo(state, body):
    requested = body.get("event")
    event = next(
        (
            e
            for e in reversed(state["events"])
            if not e.get("undone") and (not requested or e["id"] == requested)
        ),
        None,
    )
    check(event, "没有可撤销的决定。")
    if event["action"] == "rename":
        entity = event["entity"]
        check(state["names"].get(entity) == event["code"], "请先撤销较晚的改名。")
        if event["old"]:
            state["names"][entity] = event["old"]
        else:
            state["names"].pop(entity)
    elif event["action"] == "link":
        state["links"] = [x for x in state["links"] if x["id"] != event["id"]]
    else:
        d = state["docs"][event["doc"]]
        check(not d.get("stale"), STALE)
        check(
            not any(
                e.get("doc") == event["doc"] and not e.get("undone")
                for e in state["events"][state["events"].index(event) + 1 :]
            ),
            "请先撤销同稿中较晚的改动。",
        )
        if m := event["after"]:
            check(not any(m["id"] in (e["left"], e["right"]) for e in state["links"]), "请先撤回关联决定。")
            check(m in d["marks"])
            d["marks"].remove(m)
        if event["before"]:
            d["marks"].append(event["before"])
    event["undone"] = now()


def cues(doc, m, others):
    """Show why a second reading may be useful; no automatic grouping."""
    i = m["unit"]
    line = doc["units"][i]["text"]
    context = line[max(0, m["start"] - 24) : m["stop"] + 24] if m["field"] == "text" else line[:45]
    flags = []
    if re.search(
        "同名|重名|另一[个人位]|两个人|不同人|前任|现任|接班|接替|接的.*班|并非|不是.{1,6}本人", context
    ):
        flags.append("同名或先后任，核对是否不同人")
    if re.search("绰号|人称|也叫|都叫|昵称|外号|原名|曾用名|改名|喊[他她我]|签字|调任|调到", context):
        flags.append("别称或任职变化，核对身份")
    if others > 1:
        flags.append(f"相同写法 {others} 处，分别核对")
    return flags


def compare(state, left, right):
    """Explain counterevidence at two explicit anchors, including same-role names."""
    graph = Graph(state)
    check(left in graph.items and right in graph.items and left != right)
    sides = []
    for k in (left, right):
        did, m = graph.items[k]
        d = state["docs"][did]
        check(not d["stale"] and m["kind"] == "person" and m["choice"] == "mask")
        line = d["units"][m["unit"]]["text"]
        a, b = (m["start"], m["stop"]) if m["field"] == "text" else (0, 0)
        near = line[max(0, a - 24) : b + 24]
        sides.append((did, m, near))
    (d1, x, s1), (d2, y, s2) = sides
    same = x["exact"] == y["exact"]
    group = (graph.owner[left], graph.owner[right])
    evidence = []
    if group in graph.forbidden:
        return {"blocked": True, "advice": "必须分开", "reasons": ["这两组中已有不同人或暂分的决定。"]}
    if same:
        evidence.append("写法相同，不能据此合并。")
    if any(
        re.search(r"同名|重名|另一[人个位]|两个人|并非同一|分别是|同时出席|不是同一", s) for s in (s1, s2)
    ):
        evidence.append("附近有同名、并列或排除表述，先核对指的是哪两个人。")
    if any(re.search(r"现任|前任|接替|继任|接班|接的正是|上一任", s) for s in (s1, s2)):
        evidence.append("存在交接或任期线索，同岗位也可能是不同人。")
    if same and d1 != d2 and x["field"] == y["field"] == "speaker":
        evidence.append("发言标签只在各自稿件内编号。")
    roles = re.compile(
        "校医|村医|医生|会计|支书|书记|村长|护林员|司机|教师|老师|邮递员|渡工|干部|主任|工程师"
    )
    before_roles = len(evidence)
    if same:
        left_roles, right_roles = (set(roles.findall(text)) for text in (s1, s2))
        if left_roles & right_roles:
            evidence.append(
                "两端都提到"
                + "、".join(sorted(left_roles & right_roles))
                + "。同一岗位也可能先后由不同人担任。"
            )
        elif left_roles and right_roles:
            evidence.append("附近的岗位称呼不同。请区分调任、兼任与同名异人。")
    if before_roles > int(same):
        advice = "建议先分开"
    elif d1 == d2 and x["unit"] == y["unit"] and x["field"] == y["field"] == "text":
        first, last = sorted([x, y], key=lambda m: m["start"])
        gap = state["docs"][d1]["units"][x["unit"]]["text"][first["stop"] : last["start"]]
        if re.search(r"外号|原名|昵称|网名|人称|喊[他她我]|都叫|又名|曾用名", gap):
            advice = "可能是别称"
            evidence.append("两处称呼之间有别称线索，请核对主语。")
        else:
            advice = "暂不确定"
    else:
        advice = "暂不确定"
    return {"blocked": False, "advice": advice, "reasons": evidence or ["尚缺直接证据，请对照两端原话。"]}


def rename(state, body):
    graph = Graph(state)
    mid = body.get("id")
    check(mid in graph.items and body.get("confirmed") is True)
    d, m = graph.items[mid]
    check(
        not graph.blocked(state, state["docs"][d]) and m["kind"] == "person" and m["choice"] == "mask", STALE
    )
    entity = graph.metadata(m)["entity"]
    code = string(body.get("code"), 18, required=True)
    check(
        re.fullmatch(r"(受访者|研究者|访谈员|参与者|代号|第三方|当事人)[A-Z]?[0-9]{1,8}", code),
        "请输入如“受访者07”“访谈员A2”的代号，不要填写真实姓名。",
    )
    reserved = state.setdefault("reserved", {})
    check(reserved.get(code, entity) == entity, "这个项目中该代号已被使用。请换一个代号。")
    check(
        not any(mark["exact"] == code for _, mark in graph.items.values()),
        "代号与原文标记相同，请换一个代号。",
    )
    reserved[code] = entity
    names = state.setdefault("names", {})
    previous = names.get(entity, "")
    check(previous != code, "当前已经是这个代号。")
    names[entity] = code
    state["events"].append(
        {"id": uid(), "action": "rename", "entity": entity, "at": now(), "old": previous, "code": code}
    )
