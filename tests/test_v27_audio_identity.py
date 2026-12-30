"""Independent path and handle snapshots. Synthetic audio only."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from paper_rag.transcription import service
from tests.test_review_core import review as review
from tests.test_transcription import recording, session, BASE


def _handle_info(st, delay):
    return SimpleNamespace(
        st_dev=st.st_dev,
        st_ino=st.st_ino,
        st_size=st.st_size,
        st_mtime_ns=st.st_mtime_ns,
        st_ctime_ns=st.st_ctime_ns + delay,
    )


def test_replaced_cache_and_range_use_same_checked_handle(review, monkeypatch):
    """A different handle ctime must not discard valid upload or disable seeking."""
    root = review.engine.config.primary_dir / "甲"
    path = root / "校对.txt"
    path.write_text("说话人 1 00:00:00\n本机回听。", encoding="utf8")
    scope = dict(project="甲", rel_path=path.name)
    raw = recording(2, freq=432)
    opened = []
    real_open = Path.open

    def watch(file, *a, **kw):
        stream = real_open(file, *a, **kw)
        if file.suffix == ".wav" and file.parent.name == "audio":
            opened.append(stream)
        return stream

    real_fstat = os.fstat

    def fstat(fd):
        stamp = real_fstat(fd)
        if any(not f.closed and f.fileno() == fd for f in opened):
            return _handle_info(stamp, 100)
        return stamp

    monkeypatch.setattr(service, "_use_cached_digest", lambda: False)
    monkeypatch.setattr(Path, "open", watch)
    monkeypatch.setattr(os, "fstat", fstat)
    with session(review) as c:
        bound = c.post(
            BASE + "bind-audio",
            data=scope,
            files={"recording": ("s.wav", raw, "audio/wav")},
        )
        assert bound.json()["bound_audio"]["available"], bound.text[:180]
        params = dict(scope, lib=c.headers["X-PaperRAG-Library"])
        assert opened and all(s.closed for s in opened)
        for headers, options, status, expected in [
            ({"Range": "bytes=77-102"}, {}, 206, raw[77:103]),
            ({"Range": "bytes=-413"}, {}, 206, raw[-413:]),
            ({}, {}, 200, raw),
            ({"Range": "bytes=100000000-"}, {}, 416, None),
            ({}, {"v": "wrong"}, 404, None),
        ]:
            opened.clear()
            resp = c.get(
                BASE + "bound-audio", params={**params, **options}, headers=headers
            )
            assert resp.status_code == status
            if expected is not None:
                assert resp.content == expected
            assert len(opened) == 1 and opened[0].closed
        cache = Path(opened[0].name)
        stamp = cache.stat()
        changed = recording(2, freq=421)
        assert len(raw) == len(changed) and raw != changed
        cache.write_bytes(changed)
        os.utime(cache, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert c.get(BASE + "bound-audio", params=params).status_code == 404
        assert opened[-1].closed


@pytest.mark.parametrize("target", ["handle", "path"])
def test_changed_during_check_rejected_even_if_digest_matches(
    tmp_path, monkeypatch, target
):
    p = tmp_path / "lease.wav"
    p.write_bytes(recording(1))
    expected = hashlib.sha256(p.read_bytes()).hexdigest()
    monkeypatch.setattr(service, "_use_cached_digest", lambda: False)
    reads = []
    real_fstat = os.fstat
    real_stat = Path.stat

    def later(st):
        reads.append(st)
        return _handle_info(st, 100 * len(reads))

    if target == "handle":
        monkeypatch.setattr(os, "fstat", lambda fd: later(real_fstat(fd)))
    else:
        monkeypatch.setattr(
            Path,
            "stat",
            lambda self, *a, **kw: (
                later(real_stat(self, *a, **kw))
                if self == p
                else real_stat(self, *a, **kw)
            ),
        )
    assert not service._playable(p, expected)
    assert len(reads) >= 2
