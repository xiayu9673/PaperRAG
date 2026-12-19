"""Tests for extended transcript formats (.srt, .vtt, vendor .json) and untimed audio alignment."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from paper_rag.config import add_mounted_primary_project, load_config
from paper_rag.feedback import InputProblem
from paper_rag.materials import classify, inspect_upload
from paper_rag.parsers import is_indexable_file, iter_indexable_files, parse_document
from paper_rag.reading import focused_reading
from paper_rag.review_core import ReviewCore
from paper_rag.review_text import (
    estimate_missing_times,
    is_transcript_json_bytes,
    is_transcript_json_path,
    parse_transcript_json,
    parse_turns,
    parse_turns_from_text,
)
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_SRT = (
    "\ufeff1\n"
    "00:00:01,500 --> 00:00:04,200\n"
    "<i>说话人 1：</i>请问修渠是哪一年开始的？\n"
    "\n"
    "2\n"
    "00:00:05,000 --> 00:00:09,750\n"
    "{\\an8}[受访者 A03] 二〇一八年秋天。\n"
    "那会儿村里刚通公路。\n"
)

SAMPLE_VTT = (
    "WEBVTT - 访谈字幕\n"
    "Kind: captions\n"
    "Language: zh-CN\n"
    "\n"
    "NOTE 这是一段注释，不应进入发言正文\n"
    "\n"
    "STYLE\n"
    "::cue { color: white; }\n"
    "\n"
    "cue-1\n"
    "00:01.250 --> 00:04.500 align:start\n"
    "<v 访谈员>当时村里的&amp;水渠是谁负责？</v>\n"
    "\n"
    "00:00:05.100 --> 00:00:09.000\n"
    "<v.loud 受访者>老村支书带队，<c.hi>大伙儿一起干</c>。\n"
)

SAMPLE_WHISPER = {
    "language": "zh",
    "segments": [
        {"id": 0, "start": 0.0, "end": 3.4, "speaker": "SPEAKER_00", "text": " 请介绍一下试点情况。"},
        {"id": 1, "start": 3.8, "end": 8.2, "speaker": "SPEAKER_01", "text": " 我们从去年三月开始推进。"},
    ],
}

SAMPLE_TINGWU = {
    "Transcription": {
        "Paragraphs": [
            {
                "SpeakerId": "1",
                "Words": [
                    {"Text": "今天", "Start": 1200, "End": 1600},
                    {"Text": "聊聊", "Start": 1600, "End": 2100},
                    {"Text": "合作社。", "Start": 2100, "End": 2800},
                ],
            },
            {
                "SpeakerId": "2",
                "Words": [
                    {"Text": "好的，", "Start": 3500, "End": 4100},
                    {"Text": "我记得很清楚。", "Start": 4100, "End": 5900},
                ],
            },
        ]
    }
}

SAMPLE_FEISHU = {
    "utterances": [
        {"start_time": 1500, "end_time": 4200, "speaker": {"name": "张书记"}, "text": "先看田间档案。"},
        {"start_time": 5000, "end_time": 9300, "speaker": {"name": "研究员"}, "text": "档案保存在村部吗？"},
    ]
}

SAMPLE_IFLYTEK_FLAT = [
    {"bg": "1200", "ed": "4500", "onebest": "村里通知了吗？", "speaker": "1"},
    {"bg": "4800", "ed": "8900", "onebest": "通知了，在广播里喊的。", "speaker": "2"},
]

SAMPLE_IFLYTEK_ORDER = {
    "content": {
        "orderResult": json.dumps(
            {
                "lattice": [
                    {
                        "json_1best": json.dumps(
                            {
                                "st": {
                                    "bg": "1000",
                                    "ed": "3400",
                                    "rl": "1",
                                    "rt": [{"ws": [{"cw": [{"w": "老"}]}, {"cw": [{"w": "赵"}]}]}],
                                }
                            },
                            ensure_ascii=False,
                        )
                    }
                ]
            },
            ensure_ascii=False,
        )
    }
}


def test_parse_srt_and_vtt(tmp_path):
    srt_path = tmp_path / "interview.srt"
    srt_path.write_text(SAMPLE_SRT, encoding="utf-8")
    turns = parse_turns(srt_path)
    assert len(turns) == 2
    assert turns[0]["speaker"] == "说话人 1"
    assert turns[0]["original"] == "请问修渠是哪一年开始的？"
    assert turns[0]["start"] == 1.5 and turns[0]["end_clock"] == "00:00:04,200"
    assert turns[1]["speaker"] == "受访者 A03"
    assert turns[1]["original"] == "二〇一八年秋天。\n那会儿村里刚通公路。"
    assert turns[1]["start"] == 5.0

    vtt_path = tmp_path / "interview.vtt"
    vtt_path.write_text(SAMPLE_VTT, encoding="utf-8")
    vturns = parse_turns(vtt_path)
    assert len(vturns) == 2
    assert vturns[0]["speaker"] == "访谈员"
    assert vturns[0]["original"] == "当时村里的&水渠是谁负责？"
    assert vturns[0]["start"] == 1.25
    assert vturns[1]["speaker"] == "受访者"
    assert vturns[1]["original"] == "老村支书带队，大伙儿一起干。"
    assert vturns[1]["start"] == 5.1

    with pytest.raises(InputProblem):
        parse_turns_from_text("WEBVTT\n\nNOTE 只有注释", ".vtt")
    with pytest.raises(InputProblem):
        parse_turns_from_text("普通文本没有字幕时间码", ".srt")


@pytest.mark.parametrize(
    "payload,expected_first",
    [
        (SAMPLE_WHISPER, ("SPEAKER_00", 0.0, "请介绍一下试点情况。")),
        (SAMPLE_TINGWU, ("说话人 1", 1.2, "今天聊聊合作社。")),
        (SAMPLE_FEISHU, ("张书记", 1.5, "先看田间档案。")),
        (SAMPLE_IFLYTEK_FLAT, ("说话人 1", 1.2, "村里通知了吗？")),
        (SAMPLE_IFLYTEK_ORDER, ("说话人 1", 1.0, "老赵")),
        (
            {"chunks": [{"timestamp": [2.5, 5.0], "text": "HuggingFace Whisper chunk"}]},
            ("", 2.5, "HuggingFace Whisper chunk"),
        ),
        (
            [
                {"speaker": "问", "start": "00:01:05", "end": "00:01:12", "text": "字符串时间码"},
                {"speaker": "答", "text": "没有时间码的发言"},
            ],
            ("问", 65.0, "字符串时间码"),
        ),
    ],
)
def test_parse_vendor_json_schemas(payload, expected_first):
    raw = json.dumps(payload, ensure_ascii=False)
    assert is_transcript_json_bytes(raw.encode("utf-8"))
    turns = parse_transcript_json(raw)
    assert turns
    first = turns[0]
    assert (first["speaker"], first["start"], first["original"]) == expected_first
    assert first["location"] == "#1"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        [],
        {"name": "demo-app", "version": "1.0.0", "dependencies": {"react": "^18.0.0"}},
        {"compilerOptions": {"strict": True}},
        [{"role": "user", "content": "个人对话"}, {"role": "assistant", "content": "回复"}],
        {"chunks": [{"text": "仅有一段普通文字"}]},
        {"segments": [{"start":"not a time","text":"一般元数据"}]},
        [{"type": "article-journal", "DOI": "10.1000/xyz", "title": "A Paper"}],
        [{"foo": "bar", "count": 3}],
        "not json at all",
    ],
)
def test_non_transcript_json_rejected_and_skipped(tmp_path, bad_payload):
    raw = bad_payload if isinstance(bad_payload, str) else json.dumps(bad_payload, ensure_ascii=False)
    path = tmp_path / "random.json"
    path.write_text(raw, encoding="utf-8")
    assert not is_transcript_json_path(path)
    assert not is_indexable_file(path)
    assert list(iter_indexable_files(tmp_path)) == []
    with pytest.raises(InputProblem):
        parse_turns(path)
    info = inspect_upload(b"secret", "P1", "random.json", io.BytesIO(raw.encode("utf-8")))
    assert info["kind"] == "unknown"


def test_structured_formats_end_to_end_classify_upload_search_reading_and_review(tmp_path):
    cfg = _write_test_config(tmp_path)
    load_config(cfg).ensure_directories()
    mounted = tmp_path / "mounted_ext"
    mounted.mkdir()
    (mounted / "package.json").write_text('{"name":"pkg","dependencies":{"x":"1"}}', encoding="utf-8")
    (mounted / "valid_whisper.json").write_text(json.dumps(SAMPLE_WHISPER, ensure_ascii=False), encoding="utf-8")
    add_mounted_primary_project(cfg, "外挂", mounted)

    engine = make_engine(cfg)
    root = engine.config.primary_dir / "Alpha"
    root.mkdir()
    try:
        # Directory scan indexes valid transcript JSON and silently skips package.json
        report = engine.sync_primary(project="外挂")
        assert not report.errors
        indexed = [Path(p).name for p in report.added]
        assert indexed == ["valid_whisper.json"]

        with TestClient(create_app(engine=engine)) as client:
            # Non-transcript JSON in mounted dir cannot be fetched via /api/file/raw
            assert client.get(
                "/api/file/raw", params={"kb": "primary", "project": "外挂", "rel_path": "package.json"}
            ).status_code == 403
            assert client.get(
                "/api/file/raw", params={"kb": "primary", "project": "外挂", "rel_path": "valid_whisper.json"}
            ).status_code == 200

            # Uploading non-transcript JSON is rejected cleanly without leaving file on disk
            bad_up = client.post(
                "/api/file/upload",
                data={"kb": "primary", "project": "Alpha", "auto_sync": "true"},
                files=[("files", ("package.json", b'{"name":"x","dependencies":{}}'))],
            )
            assert bad_up.is_success
            assert bad_up.json()["saved"] == []
            assert bad_up.json()["rejected"]
            assert not (root / "package.json").exists()

            # Classify and upload SRT, VTT, and Tingwu JSON
            uploads = [
                ("files", ("a.srt", SAMPLE_SRT.encode("utf-8"))),
                ("files", ("b.vtt", SAMPLE_VTT.encode("utf-8"))),
                ("files", ("c.json", json.dumps(SAMPLE_TINGWU, ensure_ascii=False).encode("utf-8"))),
            ]
            cls = client.post("/api/file/classify", data={"project": "Alpha"}, files=uploads)
            assert cls.is_success, cls.text
            items = cls.json()["items"]
            assert [it["kind"] for it in items] == ["interview", "interview", "interview"]
            # Privacy check: never leak transcript speech in classify output
            assert "修渠" not in cls.text and "合作社" not in cls.text

            decisions = [
                {"ticket": it["ticket"], "kind": "interview", "sub_kb": "01_访谈转录"}
                for it in items
            ]
            up = client.post(
                "/api/file/upload",
                data={
                    "kb": "primary",
                    "project": "Alpha",
                    "confirmed": "true",
                    "classifications": json.dumps(decisions),
                    "auto_sync": "true",
                },
                files=uploads,
            )
            assert up.is_success, up.text
            assert len(up.json()["saved"]) == 3
            assert len(up.json()["interviews"]) == 3

            # Search & focused_reading work cleanly on structured transcript formats
            hits = engine.search_primary("合作社", project="Alpha", mode="keyword", rerank=False)
            assert hits and hits[0].relative_path == "01_访谈转录/c.json"
            store = engine.get_store("primary")
            doc_rec = store.get_indexed_documents(project="Alpha")[str((root / "01_访谈转录/c.json").resolve())]
            focus = focused_reading(
                store,
                root / "01_访谈转录/c.json",
                doc_rec,
                {"doc_id": hits[0].doc_id, "chunk_id": hits[0].chunk_id, "chunk_index": hits[0].chunk_index},
            )
            assert "合作社" in focus["text"]
            assert '"Transcription"' not in focus["text"]

            # Review workbench opens all three formats without mutating source files
            for rel in ("01_访谈转录/a.srt", "01_访谈转录/b.vtt", "01_访谈转录/c.json"):
                src_bytes = (root / rel).read_bytes()
                opened = client.post("/api/review/open", json={"project": "Alpha", "rel_path": rel})
                assert opened.is_success, (rel, opened.text)
                body = opened.json()
                assert len(body["segments"]) == 2
                assert body["segments"][0]["start"] is not None
                assert (root / rel).read_bytes() == src_bytes
    finally:
        engine.close()


def test_estimate_missing_times_interpolation_and_boundaries():
    # 4 equal-length untimed segments (10 chars each) across 400s
    segs = [
        {"id": f"S{i:06d}", "original": "一二三四五六七八九十", "start": None, "end": None, "inferred_end": False, "time_warning": ""}
        for i in range(1, 5)
    ]
    est = estimate_missing_times(segs, 400.0)
    assert est["S000001"] == {"start": 0.0, "end": 100.0}
    assert est["S000002"] == {"start": 100.0, "end": 200.0}
    assert est["S000003"] == {"start": 200.0, "end": 300.0}
    assert est["S000004"] == {"start": 300.0, "end": 400.0}

    # Calibrate S2 at 130.0s (no explicit end): S1 spans [0, 130], S2+S3+S4 share [130, 400] (270s / 3 = 90s each)
    segs[1]["start"] = 130.0
    est2 = estimate_missing_times(segs, 400.0)
    assert "S000002" not in est2
    assert est2["S000001"] == {"start": 0.0, "end": 130.0}
    assert est2["S000003"] == {"start": 220.0, "end": 310.0}
    assert est2["S000004"] == {"start": 310.0, "end": 400.0}

    # Explicit non-inferred end on S2 = 200.0s: S3 & S4 share [200, 400] (100s each)
    segs[1]["end"] = 200.0
    segs[1]["inferred_end"] = False
    est3 = estimate_missing_times(segs, 400.0)
    assert est3["S000003"] == {"start": 200.0, "end": 300.0}
    assert est3["S000004"] == {"start": 300.0, "end": 400.0}

    # Invalid / zero duration returns empty safely
    assert estimate_missing_times(segs, 0.0) == {}
    assert estimate_missing_times(segs, -5.0) == {}

    # Fully timed transcript returns empty
    for idx, seg in enumerate(segs):
        seg["start"] = float(idx * 50)
    assert estimate_missing_times(segs, 400.0) == {}


def test_review_core_calibrate_and_clear_anchor(tmp_path):
    cfg = _write_test_config(tmp_path)
    load_config(cfg).ensure_directories()
    engine = make_engine(cfg)
    root = engine.config.primary_dir / "Alpha"
    root.mkdir()
    transcript = root / "无时间码访谈.txt"
    content = "访谈员：请先介绍一下情况。\n受访者：好的，我们村从前年开始试点。\n访谈员：具体有什么变化？\n"
    transcript.write_text(content, encoding="utf-8")
    raw_bytes = transcript.read_bytes()
    try:
        core = ReviewCore(engine)
        opened = core.handle("open", {"project": "Alpha", "rel_path": transcript.name})
        segs = opened["segments"]
        assert len(segs) == 3
        assert all(s["start"] is None and not s["calibrated"] for s in segs)

        # Calibrate second turn as anchor
        scope = {"project": "Alpha", "rel_path": transcript.name, "version": opened["version"]}
        core.handle("time", {**scope, "segment_id": segs[1]["id"], "start": 42.5, "end": None})
        after = core.handle("open", {"project": "Alpha", "rel_path": transcript.name})
        assert after["segments"][1]["start"] == 42.5
        assert after["segments"][1]["calibrated"] is True
        assert after["segments"][0]["start"] is None
        assert after["segments"][2]["start"] is None

        # Clear anchor reverts to untimed cleanly
        core.handle("time", {**scope, "segment_id": segs[1]["id"], "clear": True})
        cleared = core.handle("open", {"project": "Alpha", "rel_path": transcript.name})
        assert cleared["segments"][1]["start"] is None
        assert cleared["segments"][1]["calibrated"] is False
        for fmt in ("md", "docx"):
            _, raw = core.export(dict(scope, target="history", format=fmt))
            if fmt == "md":
                assert "清除校准" in raw.decode()
            else:
                from docx import Document
                assert any("清除校准" in p.text for p in Document(io.BytesIO(raw)).paragraphs)
        assert transcript.read_bytes() == raw_bytes
    finally:
        engine.close()


def test_js_compute_estimated_times_matches_python():
    js_runtime = shutil.which("node") or shutil.which("jsc") or (
        "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
        if Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc").exists()
        else None
    )
    if not js_runtime:
        pytest.skip("No JS runtime available")

    review_js = (ROOT / "src/paper_rag/web/review.js").read_text(encoding="utf-8")
    start_idx = review_js.index("function computeEstimatedTimes(")
    end_idx = review_js.index("let estimatedTimes=new Map();", start_idx)
    fn_src = review_js[start_idx:end_idx]

    segs = [
        {"id": "S000001", "original": "十个字的第一段发言啊", "start": None, "end": None, "inferred_end": False, "time_warning": ""},
        {"id": "S000002", "original": "十个字的第二段发言啊", "start": 130.0, "end": None, "inferred_end": False, "time_warning": ""},
        {"id": "S000003", "original": "十个字的第三段发言啊", "start": None, "end": None, "inferred_end": False, "time_warning": ""},
        {"id": "S000004", "original": "十个字的第四段发言啊", "start": None, "end": None, "inferred_end": False, "time_warning": ""},
    ]
    expected = estimate_missing_times(segs, 400.0)
    printer = "console.log" if Path(js_runtime).stem.casefold() == "node" else "print"
    script = (
        f"{fn_src}\n"
        f"const res = Object.fromEntries(computeEstimatedTimes({json.dumps(segs, ensure_ascii=False)}, 400));\n"
        f"{printer}(JSON.stringify(res));\n"
    )
    proc = subprocess.run([js_runtime, "-e", script], capture_output=True, text=True, timeout=10, check=True)
    actual = json.loads(proc.stdout.strip())
    assert actual == expected

@pytest.mark.parametrize("payload,start", [
    ({"segments":[{"start":1200,"end":1204,"text":"长访谈"}]},1200.0),
    ({"chunks":[{"timestamp":[3680,3685],"text":"字幕"}]},3680.0),
    ({"audio_duration":120,"utterances":[{"start":1500,"end":2000,"text":"句子"}]},1.5),
    ({"time_unit":"ms","segments":[{"start":1200,"end":1450,"text":"句子"}]},1.2),
    ({"segments":[{"start_ms":1234,"text":"前段"},{"start":1210.0,"text":"后段"}]},1.234),
])
def test_long_and_explicit_json_time_units(payload, start):
    turns = parse_transcript_json(json.dumps(payload))
    assert turns[0]["start"] == start
    if len(turns) > 1:
        assert turns[1]["start"] == 1210.0
