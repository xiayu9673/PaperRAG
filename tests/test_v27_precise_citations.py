"""Only delivered text, at the named location, can count as located evidence."""

from __future__ import annotations

import json

import pytest

from scripts import v27_rotation as rotation
from scripts import v27_rotation_score as score
from tests.test_v27_compact_delivery import _isolated, _tools, project as project
from tests.test_v27_scan_proof import pdf
from tests.test_research_scope import scoped as scoped
from tests.test_review_core import review as review

PAGE1 = "Station one\nNet: 18"
PAGE2 = "Station two\nNet: 18*\n* preliminary only"
CHUNK = PAGE1 + "\n" + PAGE2
BLOCKS = [dict(text=t, page=i) for i, t in enumerate((PAGE1, PAGE2), 1)]
ENTRY = dict(
    blocks=BLOCKS,
    chunks=[
        dict(content=CHUNK, chunk_index=0, page_start=1, page_end=2, location="p.1–2")
    ],
)
ITEM = dict(
    id="P",
    question="Net",
    required=[["p", "replacement"], ["q"]],
    counter=["q"],
    docs={
        k: dict(file="n.pdf", page=i, text=t)
        for k, i, t in (
            ("p", 1, "Net: 18"),
            ("q", 2, "Net: 18"),
            ("replacement", 2, "Station two"),
        )
    },
)
PIN = dict(
    kb="primary",
    relative_path="P/n.pdf",
    edition="original",
    layout="layout",
    revision="version",
)
INV = dict(files={"P/n.pdf": ENTRY})
PLAN = dict(product=True, files={"P/n.pdf": dict(pin=PIN)})


def audit(visible, offset):
    args = dict(query="Net", sub_kb="P")
    after = len(CHUNK) - offset - len(visible)
    hit = dict(
        **PIN,
        chunk_index=0,
        location="p.1–2",
        offset=offset,
        text=visible,
        omitted_before=offset,
        omitted_after=after,
        truncated=bool(offset or after),
    )
    call = dict(
        id="P",
        stamp="s",
        action="search",
        tool="search_primary",
        arguments=args,
        body=rotation.dump(dict(project=rotation.PROJECT, hits=[hit])),
        elapsed_ms=1,
    )
    return score.audit(ITEM, PLAN, INV, [call], "s")


def test_excerpt_anchor_only_credits_the_correct_page():
    text = "Net: 18"
    for pos, ref in [(CHUNK.index(text), "p"), (CHUNK.rindex(text), "q")]:
        result = audit(text, pos)
        assert not result["errors"]
        assert set(result["pool"]["ranked"]) == {"p", "q", "replacement"}
        assert result["pool"]["delivered"] == [ref]
        assert set(result["trail"][0]["returned"][0]["positions"]) == {ref}
    assert audit(text, CHUNK.index(text) + 1)["errors"]
    assert audit("18", CHUNK.index("18"))["pool"]["delivered"] == []
    assert set(audit(CHUNK, 0)["pool"]["delivered"]) == {"p", "q", "replacement"}


def test_missing_pages_or_cross_page_splices_are_not_single_page_proofs():
    chunk = ENTRY["chunks"][0]
    for blocks, row, expected in [
        (BLOCKS[:1], chunk, "missing_page"),
        (list(reversed(BLOCKS)), chunk, "missing_page"),
        (BLOCKS, dict(chunk, content="Net: 18"), "ambiguous"),
        (BLOCKS, dict(chunk, content="unmapped Net: 18"), "unaligned"),
    ]:
        assert score.locate_passage(blocks, row, row["content"], 0, "Net: 18") == dict(
            status=expected, spans=[]
        )
    assert score.locate_passage(BLOCKS, chunk, CHUNK, 0, "18Station") == dict(
        status="cross_page", spans=[]
    )
    assert not score.locate_passage(BLOCKS, chunk, "Net: 18", -1, "18")["spans"]


def test_whitespace_mapping_keeps_offsets_and_distinct_occurrences():
    text = "河 岸\n３号 河岸\n３ 号"
    blocks = [dict(page=7, text=text)]
    chunk = dict(page_start=7, page_end=None, content=text)
    data = score.locate_passage(blocks, chunk, text, 0, "河岸３号")
    assert [text[s["start"] : s["stop"]] for s in data["spans"]] == [
        "河 岸\n３号",
        "河岸\n３ 号",
    ]
    assert not score.locate_passage(blocks, chunk, text, 0, "河岸3号")["spans"]


def test_short_reference_location_separate_from_claim_support():
    receipt = audit(PAGE2, len(PAGE1) + 1)
    start = PAGE2.index("18")
    selected = dict(quote="18", start=start, stop=start + 2, page=2, ref="q")

    def submit(*refs):
        answer = dict(
            id="P", answer="Test", seen=["q"], cited=["q"], citations=list(refs)
        )
        return score.summarize(ITEM, receipt, answer, inventory=INV)

    short = submit(selected)
    assert (
        short["groups"]["located_citations"] == 1 and short["meaning"] == "unassessed"
    )
    assert short["citation_review"] == [[0, "short_quote_review_scope"]]
    full = dict(selected, quote="Net: 18", start=PAGE2.index("Net"))
    assert (
        submit(full, full)["groups"]["located_citations"] == 1
        and not submit(full)["flags"]
    )
    for changed in (
        dict(quote="19"),
        dict(page=1),
        dict(ref="p"),
        dict(start=False),
        dict(layout="outdated"),
        dict(relative_path="different"),
        dict(revision="old"),
        dict(kb="theory"),
        dict(edition="confirmed"),
        dict(project="elsewhere"),
        dict(location="p.12"),
        dict(chunk_index=False),
        dict(chunk_index=3),
        dict(unsupported=True),
    ):
        invalid = submit(selected | changed)
        assert (
            invalid["groups"]["located_citations"] == 0
            and "check_citation_locations" in invalid["flags"]
        )
    assert (
        submit(dict(selected, ref="p"))["groups"]["delivered"] == 2
    )  # alternative visible


def test_verify_pinned_duplicate_page_and_same_page_in_both_connections(
    tmp_path, project
):
    with _isolated(tmp_path) as engine:
        root = engine.config.primary_dir / "Alpha"
        root.mkdir()
        path = root / "notice.pdf"
        pdf(path, "Status pending. Status pending.", "Status pending.")
        assert not engine.sync_primary().errors
        tools = _tools(project)

        def check(**options):
            data = json.loads(
                tools["verify_quotes"](
                    project="Alpha",
                    quotes=[
                        dict(
                            quote="Status pending.", relative_path=path.name, **options
                        )
                    ],
                )
            )
            return data["results"][0]

        first = check()
        assert first["status"] == "ambiguous" and not first["verified"]
        choices = first["choices"]
        assert [c["page"] for c in choices] == [1, 1, 2]
        revision = first["revision"]
        for choice in choices:
            match = check(revision=revision, selection=choice)
            assert (
                match["verified"]
                and match["start"] == choice["start"]
                and match["page"] == choice["page"]
            )
        assert not check(selection=choices[0])["verified"]
        assert not check(revision=revision, selection=choices[0], page=2)["verified"]
        for bad in (
            dict(unit=1),
            dict(start=True),
            dict(start=1, stop=16),
            dict(stop=0),
            dict(page=False),
        ):
            assert not check(revision=revision, selection=choices[0] | bad)["verified"]
        assert not check(selection=choices[0], revision="stale")["verified"]
        assert check(page=1)["status"] == "ambiguous"
        assert check(page=2)["verified"]
        path.unlink()
        pdf(path, "Status pending.", "Status pending.")
        assert not engine.sync_primary().errors
        assert not check(revision=revision, selection=choices[0])["verified"]


@pytest.mark.parametrize("defect", ["ambiguous", "invisible", "unbound"])
def test_invalid_or_naive_locator_disables_scoring(monkeypatch, defect):
    original = score.locate_passage

    def broken(blocks, chunk, text, offset, needle):
        result = original(blocks, chunk, text, offset, needle)
        if (
            (defect == "ambiguous" and result["status"] == "ambiguous")
            or (defect == "invisible" and result["status"] == "not_visible")
            or (defect == "unbound" and result["status"] == "invalid_excerpt")
        ):
            return dict(status="located", spans=[dict(page=2, start=5, stop=9)])
        return result

    monkeypatch.setattr(score, "locate_passage", broken)
    with pytest.raises(ValueError, match="controls"):
        score.scoring_gate()


def test_repeated_scan_phrase_filters_the_verified_page_before_ambiguity():
    from paper_rag.research.verification import _match

    class Scan:
        edition = "scan"
        total = 2

        def unit(self, i):
            return dict(text="原文核对", location="扫描选区")

        def selection(self, i, start, stop):
            return dict(
                source_rev="r",
                anchor_key=str(i),
                selector=dict(unit=i, location="扫描选区"),
            )

        def proof(self, selected):
            n = selected["selector"]["unit"] + 1
            return dict(page=n, label=f"页{n}", token=f"id{n}"), None

    hit = _match(Scan(), dict(quote="原文", page=2))
    assert hit["status"] == "exact_match" and hit["unit"] == 1 and hit["page"] == 2
    both = _match(Scan(), dict(quote="原文"))
    assert both["status"] == "ambiguous" and [c["page"] for c in both["choices"]] == [
        1,
        2,
    ]
    assert _match(Scan(), dict(quote="原文", page=3))["status"] == "location_mismatch"


def test_interleaved_duplicate_pages_are_not_a_unique_alignment():
    cells = [
        dict(page=n, text=t) for n, t in [(1, "first"), (2, "second"), (1, "last")]
    ]
    data = score.locate_passage(
        cells,
        dict(page_start=1, page_end=2, content="firstlastsecond"),
        "firstlastsecond",
        0,
        "firstlast",
    )
    assert data["status"] == "missing_page" and not data["spans"]


def test_confirmed_repeated_phrase_is_still_bound_to_speaker_and_revocable(scoped):
    from paper_rag.research.reading import pin
    from tests.test_research_scope import tools
    from tests.test_research_verification import confirm
    from tests.test_review_core import write

    f, scope, _ = write(
        scoped.core, "采访者：听见了。\n受访者：听见了。\n受访者：听见了。", "复访.txt"
    )
    assert not scoped.engine.sync_primary().errors
    confirm(scoped, scope)
    call, _ = tools(scoped)
    src = pin(scoped.catalog("primary").inspect(f.name))

    def verify(**opt):
        result = call("verify_quotes", quotes=[dict(src, quote="听见了。", **opt)])
        return result["results"][0]

    found = verify(speaker_hint="受访者")
    assert found["status"] == "ambiguous" and len(found["choices"]) == 2
    one, two = found["choices"]
    assert verify(selection=one, speaker_hint="受访者")["verified"]
    assert not verify(selection=one, speaker_hint="采访者")["verified"]
    assert not verify(selection=one, segment_id=two["segment_id"])["verified"]
    assert not verify(selection=one, proof=verify(selection=two)["proof"])["verified"]
    scoped.core.handle("unconfirm", scope)
    assert not verify(selection=two)["verified"]
