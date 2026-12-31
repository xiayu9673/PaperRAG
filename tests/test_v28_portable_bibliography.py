"""Exercise the release fixture locally even on branches without an artifact exchange."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from tests.portable_backup import consume, installation, produce


@pytest.mark.parametrize("version", ["PaperRAG/2", "PaperRAG/16"])
def test_portable_pair_without_source_installation(tmp_path, version):
    outgoing = tmp_path / "exchange"
    with installation() as home:
        options = {"bibliography": False} if version == "PaperRAG/2" else {}
        produce(home, outgoing, **options)

    assert not home.exists()
    packages = []
    for path in outgoing.glob("PaperRAG-*.zip"):
        with ZipFile(path) as z:
            m = json.loads(z.read("manifest.json"))
            assert m["format"] == version
            packages.append(m["light"])
    assert sorted(packages) == [False, True]

    # The release jobs must exchange every file consumed here in both directions.
    workflow = Path(__file__).parents[1] / ".github/workflows/ci.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf8"))["jobs"]
    for job, name in (("export-fixture", "synthetic-windows-latest"), ("test", "synthetic-macos-latest")):
        (upload,) = (
            step["with"] for step in jobs[job]["steps"]
            if "upload-artifact" in step.get("uses", "") and step["with"]["name"] == name
        )
        patterns = upload["path"].splitlines()
        assert all(p.startswith("${{ runner.temp }}/synthetic-out/") for p in patterns)
        assert {f for p in patterns for f in outgoing.glob(p.rsplit("/", 1)[1])} == set(outgoing.iterdir())

    with installation() as home:
        consume(home, outgoing)
