"""Check the public MCP contract, not just the Python function annotations."""
import asyncio
import json

import pytest

from paper_rag.mcp_server import create_server
from paper_rag.research.tools import server
from tests.test_mcp_confirmed_edition import mcp_env as mcp_env


@pytest.mark.parametrize("mode", ["general", "locked", "studio"])
def test_quote_schema_keeps_source_and_speaker_visible(mode, mcp_env):
    def no_read(*_):
        raise AssertionError("listing tools should not inspect the library")

    instance = (server("Alpha", no_read, studio=True) if mode == "studio" else
                create_server("Alpha" if mode == "locked" else None))
    specs = {tool.name: tool.input_schema for tool in asyncio.run(instance.list_tools())}
    schema = specs["verify_quotes"]["properties"]["quotes"]
    assert "needs_source" in schema["description"]
    kinds = {kind["type"]: kind for kind in schema["items"]["anyOf"]}
    assert set(kinds) == {"object", "string"}
    obj = kinds["object"]
    assert obj["required"] == ["quote"]
    assert {"quote", "relative_path", "edition", "revision", "speaker_hint", "segment_id", "proof",
            "page", "location", "selection", "layout"} <= obj["properties"].keys()
    assert {"unit", "start", "stop"} == set(obj["properties"]["selection"]["required"])
    assert set(obj["examples"][0]) == {"quote", "speaker_hint", "relative_path"}
    assert set(specs["audit_manuscript_citations"]["properties"]["quote_view"]["enum"]) == {
        "auto", "priority", "likely", "all"}
    assert specs["read_document_excerpt"]["properties"]["fold_watermarks"]["default"] is False


@pytest.mark.parametrize("project", [None, "Alpha"])
def test_invalid_speaker_constraint_never_silently_disappears(project, mcp_env):
    eng, core, file = mcp_env
    opts = {"project":"Alpha", "rel_path":file.name}
    scope = core.handle("open", opts)
    core.handle("confirm", dict(opts, version=scope["version"]))
    from paper_rag.mcp_server import get_review_bundle

    get_review_bundle()[1].refresh("Alpha", file.name)
    instance = create_server(project)
    q = {"quote":"我们青何村去年开始修渠", "relative_path":file.name}
    quotes = [q["quote"], dict(q, speaker="错误"), dict(q, speaker_hint="错误"),
              dict(q, speaker_hint="说话人 2")]
    result = asyncio.run(instance.call_tool("verify_quotes", {"quotes":quotes, "project":"Alpha"}))
    payload = json.loads(result.content[0].text)
    assert [item["status"] for item in payload["results"]] == [
        "needs_source", "invalid_reference", "speaker_mismatch", "exact_match"]
    assert payload["verified"] == 1
