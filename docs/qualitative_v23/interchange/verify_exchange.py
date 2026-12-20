"""Offline interoperability probes using public XSDs provided separately."""

import argparse
import io
import json
import sys
import zipfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from lxml import etree
from starlette.testclient import TestClient

from paper_rag.qualitative import refi
from paper_rag.web_server import create_app
from tests.test_qualitative_exchange import Desk
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "exploration"))
from verify import seed


def sample_files(write, codes, items):
    files = {}
    for fmt in ("qdc", "qdpx"):
        v = write(
            "exchange/export-preview",
            format=fmt,
            codes=list(codes.values()),
            items=list(items.values()),
            cases="alias",
            extras=True,
        )
        files[fmt] = write("exchange/export", ticket=v["ticket"], confirmed=True).body
    return files


def verify(engine, client, path):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)

    def validate(fmt, raw):
        name = "Codebook" if fmt == "qdc" else "Project"
        schema = etree.XMLSchema(etree.parse(str(path / (name + ".xsd")), parser))
        if fmt == "qdpx":
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                assert z.testzip() is None
                raw = z.read("project.qde")
        schema.assertValid(etree.fromstring(raw, parser))

    def workspace(name):
        (engine.config.primary_dir / name).mkdir()
        return Desk(client, engine.config, name)

    w, codes, _cases, items = seed(engine, "Trial")
    original = Desk(client, engine.config, "Trial")
    outputs = sample_files(w, codes, items)
    for fmt, content in outputs.items():
        validate(fmt, content)
    target = workspace("Receiving")
    report = target.receive("qdpx", outputs["qdpx"])
    assert report["codes"] == len(codes) and report["selections"] == len(items)
    assert target.matrix()["counts"] == original.matrix()["counts"]

    def assignments(s):
        return sorted(
            (
                r["quote"],
                sorted(
                    v["name"] for v in s.call("qa/item", id=r["id"])["item"]["marks"]
                ),
            )
            for r in s.catalog()["items"]
        )

    assert assignments(original) == assignments(target)
    book = workspace("Book")
    book.receive("qdc", outputs["qdc"])
    second = book.give(
        "qdc", codes=[r["id"] for r in book.book()["codes"]], extras=True
    )
    validate("qdc", second)
    assert (
        refi.load(outputs["qdc"], "qdc")["codes"] == refi.load(second, "qdc")["codes"]
    )
    foreign = workspace("Foreign")
    external = foreign.receive("qdc", (path / "example_codebook.qdc").read_bytes())
    validate(
        "qdc", foreign.give("qdc", codes=[r["id"] for r in foreign.book()["codes"]])
    )
    result = {
        "project": {
            k: report[k]
            for k in ("codes", "sources", "cases", "selections", "assignments")
        },
        "matrix": target.matrix()["counts"],
        "codebook_identity": True,
        "original_quote_code_match": True,
        "public_example_codes": external["codes"],
        "schema_checks": 4,
    }
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("schemas", type=Path)
    args = cli.parse_args()
    with (
        TemporaryDirectory() as temp,
        closing(make_engine(_write_test_config(Path(temp)))) as engine,
        TestClient(
            create_app(engine=engine), base_url="http://127.0.0.1:8765"
        ) as client,
    ):
        data = verify(engine, client, args.schemas)
    print(data)
    (HERE / "results.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
