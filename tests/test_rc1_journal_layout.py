"""Invented mastheads, titles and signatures only. No study documents or URLs."""

from dataclasses import replace

import pymupdf
import pytest

from paper_rag import bibliography, journal_pdf
from paper_rag.journal_byline import is_placeholder
from paper_rag.journal_index import preferred_title
from paper_rag.journal_issue import extract_issue
from tests.test_v28_journal_byline import article, line, page
from tests.test_v28_journal_index import bib, make, mcp_env as mcp_env, records


def parse(*pages):
    return journal_pdf.parse_pages(list(pages), len(pages), "样张.pdf", {})


@pytest.mark.parametrize("left", [False, True])
@pytest.mark.parametrize("broken", [False, True])
def test_wrapped_heading_next_to_stacked_imprint(left, broken):
    # The journal and title are on different baselines but the large type
    # overlaps multiple lines of the small stack. There are no column hints.
    x, side = (175, 55) if left else (40, 452)
    sheet = article(
        line("港湾为何需要", 142, 21, x),
        line("冬季联防？", 171, 21, x),
        line("三地船队的比较观察", 198, 17, x),
        line("罗言", 231, 13, x),
        line("远岛学报", 135, 8, side),
        line("!@@#·$" if broken else "２０３８·０５", 146, 8, side),
        line("ABC", 157, 8, side),
        line("第%&卷" if broken else "第３２卷", 168, 8, side),
    )
    result = parse(sheet)
    fields = result["fields"]
    assert fields["title"] == "港湾为何需要冬季联防？三地船队的比较观察"
    assert fields["author"] == "罗言" and fields["venue"] == "远岛学报"
    if broken:
        assert not set(fields).intersection({"year", "volume", "issue"})
    else:
        assert (fields["year"], fields["volume"], fields["issue"]) == ("2038", "32", "5")
        assert "侧栏" in result["provenance"]["year"]


def test_smaller_subtitle_and_separate_names_with_trailing_space_in_box():
    first = line("吴如舟", 201, 13, 123)
    first = replace(first, box=(123, 188, 175, 201))
    result = parse(article(
        line("水网的季节变化", 112, 20),
        line("以三处水道为例", 138, 16),
        line("田明秋", 201, 13, 176), first,
    ))
    assert result["fields"] == {"title": "水网的季节变化：以三处水道为例", "author": "吴如舟、田明秋"}


def test_rule_encoded_as_minus_and_spaced_first_author():
    fields = parse(article(
        line("盐田工人的通行方式", 115, 22),
        line("−渡船班次的变化", 141, 17),
        line("唐    舟", 180, 13, 130),
        line("1，田月白", 180, 13, 178),
        line("2，徐晓冬", 180, 13, 238),
        line("1", 174, 8, 307),
    ))["fields"]
    assert fields["title"] == "盐田工人的通行方式——渡船班次的变化"
    assert fields["author"] == "唐舟、田月白、徐晓冬"


@pytest.mark.parametrize("fragment", ["−20度的气温", "海岛大学航运学院", "作者简介：罗明"])
def test_not_a_subtitle(fragment):
    fields = parse(article(
        line("水文调查的分工", 117, 21), line(fragment, 147, 16), line("罗明", 184, 13),
    ))["fields"]
    assert fields["title"] == "水文调查的分工"


def bilingual(span):
    return line("近海学报 2036, Vol. 34, No. 08, " + span, 52, 9, 48)


@pytest.mark.parametrize("dash", ["\uf02d", "–", "-"])
def test_named_bilingual_masthead_with_journal_range(dash):
    out = parse(
        page(bilingual("257" + dash + "258"), line("© 2035 测试学会", 52, 8, 440), line("257", 750)),
        page(line("258", 750), number=2),
    )
    fields = out["fields"]
    assert (fields["year"], fields["volume"], fields["issue"]) == ("2036", "34", "8")
    assert fields["venue"] == "近海学报"
    assert fields["journal_page_range"] == fields["suggested_page_range"] == "257-258"
    assert "刊头" in out["provenance"]["journal_page_range"]


def test_masthead_and_folio_disagreement_remains_unresolved():
    assert "journal_page_range" not in parse(page(bilingual("55-56")))["fields"]
    out = parse(page(bilingual("55-56"), line("1", 750)), page(line("2", 750), number=2))
    assert out["fields"]["suggested_page_range"] == "1-2"
    assert "刊页待核" in out["provenance"]["suggested_page_range"]
    assert "journal_page_range" not in out["fields"]
    assert set(out["conflicts"]["journal_page_range"]) == {"55-56", "1-2"}
    assert "journal_page_range" not in out["provenance"]


def test_disagreeing_headers_cannot_overwrite_even_a_matching_citation():
    first = page(
        bilingual("70-71"), replace(bilingual("80-81"), baseline=72),
        line("引用格式：李山.海峡渡运[J].近海学报,2036,34(8):70-71.", 187),
        line("70", 750),
    )
    result = parse(first, page(line("71", 750), number=2))
    assert set(result["conflicts"]["journal_page_range"]) == {"70-71", "80-81"}
    assert "journal_page_range" not in result["fields"]


def test_bilingual_references_and_body_dates_never_vote():
    for sheet in (
        page(line("参考文献", 21), bilingual("56-60")),
        page(line("他刊载于近海学报 2036, Vol. 34, No. 8, 56-60", 61)),
        page(line("近海学报 2036, Vol. 34, No. 8, 56-60", 420)),
        page(bilingual("56-60"), number=3),
    ):
        assert extract_issue([sheet]) == {"provenance": {}, "conflicts": {}}


def test_postscript_job_name_does_not_masquerade_as_title(tmp_path):
    for name in ("draft001.PS", "sheet-123.eps"):
        assert is_placeholder(name)
        assert preferred_title(None, {}, name, tmp_path / "海岛调查.pdf") == "海岛调查"
    assert not is_placeholder("理解 PostScript 的 .ps 文件")


def test_parser_upgrade_refreshes_cached_heading_without_new_vectors(mcp_env, monkeypatch):
    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "渡口样张.pdf"
    make(path)
    original = path.read_bytes()
    assert not engine.sync_theory().errors
    before = records(engine)
    with engine.theory_store._conn as db:
        db.execute("UPDATE journal_metadata SET parser_version=2")
        db.execute("UPDATE documents SET title='旧版残缺标题'")

    def reject(*args, **kwargs):
        pytest.fail("A journal metadata upgrade must preserve existing vectors")

    monkeypatch.setattr(engine.embedder, "embed_documents", reject)
    result = engine.sync_theory()
    assert not result.errors and result.bibliography_scanned == 1
    assert engine.theory_store.indexed_source(str(path.resolve()))["title"] == "港口治理与地方合作"
    assert not engine.sync_theory().bibliography_scanned
    assert records(engine) == before and path.read_bytes() == original


def test_filename_used_instead_of_spool_title_keeps_its_source(mcp_env):
    engine, _, _ = mcp_env
    path = engine.config.theory_dir / "图版乙号.pdf"
    with pymupdf.open() as doc:
        for _ in range(engine.config.parsing.auto_local_ocr_max_pages + 1):
            doc.new_page()
        doc.set_metadata({"title": "Job_83.PS", "author": "Administrator"})
        doc.save(path)
    assert not engine.sync_theory().errors

    def preview():
        body = dict(kb="theory", relative_paths=[path.name])
        return bibliography.Bibliographies().run(engine, "preview", body)["rows"][0]

    row = preview()
    assert row["current"]["title"] == path.stem and not row["current"]["author"]
    assert row["provenance"]["title"] == bib(path)["provenance"]["title"] == "文件名，待核"
    engine.studio_store.upsert_annotation(kb="theory", relative_path=path.name, title=path.stem)
    assert preview()["provenance"]["title"] == "工作台已有值"
