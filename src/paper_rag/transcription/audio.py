"""Local only. Decode once, split on pauses and keep exact sample offsets."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

from paper_rag.feedback import InputProblem

RATE = 16_000
MAX_BYTES = 512 * 1024**2
MAX_SECONDS = 4 * 3600
LONG_BYTES = 2_000_000_000
LONG_SECONDS = 12 * 3600
TEMP_LIMIT = 1_000_000_000
# Keep each base64 request below 10 MB, including the WAV header and JSON.
CLIP_SECONDS = 220
UNREADABLE = "无法读取这份录音。请先确认能播放，或另存为标准 WAV（16 kHz 单声道）后再试。"


@dataclass
class Recording:
    pcm: BinaryIO
    sha256: str
    # Half-open sample ranges. No crossfade, padding, or duplicated words.
    boundaries: list[int]
    # Filetrans streams a fully framed, metadata-free file from this same handle.
    container: str = ""
    byte_size: int = 0
    # Optional unlinked temp copy of the uploaded original audio for local playback binding.
    original: BinaryIO | None = None
    original_suffix: str = ""

    def close(self) -> None:
        try:
            self.pcm.close()
        finally:
            if self.original is not None:
                self.original.close()

    def clip(self, index: int) -> bytes:
        start, stop = self.boundaries[index:index + 2]
        self.pcm.seek(start * 2)
        samples = self.pcm.read((stop - start) * 2)
        if len(samples) != (stop - start) * 2:
            raise InputProblem("转写所用的临时录音已不完整。请重新选择原录音。")
        data = io.BytesIO()
        with wave.open(data, "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            wav.writeframes(samples)
        return data.getvalue()


def _cuts(stream: BinaryIO, total: int) -> list[int]:
    limit = CLIP_SECONDS * RATE
    points = [0]
    while total - points[-1] > limit:
        # Prefer a pause over a hard cut. Scan only the last 30 seconds and
        # keep a useful tail even when the file just exceeds one request.
        end = min(points[-1] + limit, total - min(5 * RATE, limit // 3))
        start = max(points[-1] + limit // 2, end - 30 * RATE)
        stream.seek(start * 2)
        audio = np.frombuffer(stream.read((end - start) * 2), "<i2")
        frame = RATE // 50
        energy = np.mean(np.square(audio[:len(audio) // frame * frame].reshape(-1, frame),
                                   dtype=np.float32), axis=1)
        window = min(15, len(energy))
        scores = np.convolve(energy, np.ones(window), mode="valid")
        pos = len(scores) - 1 - int(np.argmin(scores[::-1]))
        points.append(start + (pos + window // 2) * frame)
    return points + [total]


def _subproc_env() -> dict[str, str]:
    return {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
            if k in os.environ}


def _convert(source: Path, target: Path, max_seconds: int) -> None:
    if sys.platform == "darwin":
        cmd = ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
               str(source), str(target)]
    elif executable := shutil.which("ffmpeg"):
        fmt = {".wav": "wav", ".m4a": "mov", ".mp3": "mp3"}[source.suffix]
        cmd = [executable, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
               "-f", fmt, "-i", str(source), "-vn", "-map", "0:a:0", "-c:a", "pcm_s16le",
               "-ar", str(RATE), "-ac", "1", "-t", str(max_seconds + 1), str(target)]
    else:
        raise InputProblem("本机无法转换这种录音。可改选 16 kHz、16 位单声道 WAV，或安装 FFmpeg 后重启工作台。")
    try:
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=300, env=_subproc_env(),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise InputProblem(UNREADABLE) from None


def _compact_file(source: Path, dest: Path) -> None:
    """Only recordings whose mono WAV exceeds the temporary upload limit need AAC encoding."""
    if sys.platform == "darwin":
        cmd = ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", "-b", "48000", str(source), str(dest)]
    elif exe := shutil.which("ffmpeg"):
        cmd = [exe, "-nostdin", "-v", "error", "-f", "wav", "-i", str(source), "-map_metadata",
               "-1", "-c:a", "aac", "-b:a", "48k", str(dest)]
    else:
        raise InputProblem("整段转换后超过临时上传限制。请将录音分为较短的部分再转写。")
    try:
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=900, env=_subproc_env(),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise InputProblem("长录音压缩未完成，请检查磁盘空间或改用较短录音。") from None
    if not 0 < dest.stat().st_size <= TEMP_LIMIT:
        raise InputProblem("转换后仍超过临时上传限制，请将录音分成较短的部分。")


def prepare(
    stream: BinaryIO,
    suffix: str,
    long_form: bool = False,
    *,
    keep_original: bool = False,
) -> Recording:
    if suffix not in (".wav", ".mp3", ".m4a"):
        raise InputProblem("请选择 MP3、M4A 或 WAV 录音。")
    max_bytes = LONG_BYTES if long_form else MAX_BYTES
    max_seconds = LONG_SECONDS if long_form else MAX_SECONDS
    original_handle: BinaryIO | None = tempfile.TemporaryFile() if keep_original else None
    try:
        with tempfile.TemporaryDirectory(prefix="pr-audio-") as scratch:
            scratch_dir = Path(scratch)
            source = scratch_dir / ("input" + suffix)
            digest = hashlib.sha256()
            with source.open("wb") as out:
                while block := stream.read(1024 * 1024):
                    if out.tell() + len(block) > max_bytes:
                        if long_form:
                            raise InputProblem("整段转写单份录音最多 2 GB。请分开选择。")
                        raise InputProblem("录音超过 512 MB。请先在本机分段或压缩后再选择。")
                    digest.update(block)
                    out.write(block)
                    if original_handle is not None:
                        original_handle.write(block)
            if original_handle is not None:
                original_handle.seek(0)
            native = False
            if suffix == ".wav":
                try:
                    with wave.open(str(source)) as reader:
                        native = reader.getparams()[:3] == (1, 2, RATE)
                except (wave.Error, EOFError):
                    pass
            if not native:
                converted = scratch_dir / "mono.wav"
                _convert(source, converted, max_seconds)
                source.unlink()
                source = converted
            pcm = tempfile.TemporaryFile()
            try:
                with wave.open(str(source)) as reader:
                    if reader.getparams()[:3] != (1, 2, RATE):
                        raise InputProblem(UNREADABLE)
                    frames = reader.getnframes()
                    if not frames:
                        raise InputProblem(UNREADABLE)
                    if frames > max_seconds * RATE:
                        raise InputProblem("整段转写单次最多 12 小时。" if long_form else
                                           "分片转写单次最多 4 小时。请改选整段转写。")
                    if long_form:
                        wav_size = 44 + frames * 2
                        compact = wav_size > TEMP_LIMIT
                        if compact:
                            # Validate the full PCM payload is readable before compacting directly
                            # from source to avoid doubling multi-GB disk usage.
                            read_bytes = 0
                            while samples := reader.readframes(RATE * 10):
                                read_bytes += len(samples)
                            if read_bytes != frames * 2:
                                raise InputProblem(UNREADABLE)
                        else:
                            with wave.open(pcm, "wb") as writer:
                                writer.setparams((1, 2, RATE, frames, "NONE", "not compressed"))
                                while samples := reader.readframes(RATE * 10):
                                    writer.writeframesraw(samples)
                            if pcm.tell() != wav_size:
                                raise InputProblem(UNREADABLE)
                    else:
                        while samples := reader.readframes(RATE * 10):
                            pcm.write(samples)
                        if pcm.tell() != frames * 2:
                            raise InputProblem(UNREADABLE)
                if long_form:
                    if compact:
                        dest = scratch_dir / "speech.m4a"
                        _compact_file(source, dest)
                        source.unlink()
                        with dest.open("rb") as encoded:
                            shutil.copyfileobj(encoded, pcm, 1024 * 1024)
                        size = pcm.tell()
                        pcm.seek(0)
                        rec = Recording(
                            pcm, digest.hexdigest(), [0, frames], "m4a", size,
                            original=original_handle, original_suffix=suffix if original_handle else "",
                        )
                        original_handle = None
                        return rec
                    source.unlink()
                    size = pcm.tell()
                    pcm.seek(0)
                    rec = Recording(
                        pcm, digest.hexdigest(), [0, frames], "wav", size,
                        original=original_handle, original_suffix=suffix if original_handle else "",
                    )
                    original_handle = None
                    return rec
                rec = Recording(
                    pcm, digest.hexdigest(), _cuts(pcm, frames), "", frames * 2,
                    original=original_handle, original_suffix=suffix if original_handle else "",
                )
                original_handle = None
                return rec
            except (wave.Error, EOFError):
                pcm.close()
                raise InputProblem(UNREADABLE) from None
            except BaseException:
                pcm.close()
                raise
    finally:
        if original_handle is not None:
            original_handle.close()


def extract_clip(stream: BinaryIO, suffix: str, start_ms: int, end_ms: int) -> tuple[bytes, str, int]:
    """Decode audio and extract a single 16 kHz mono WAV clip for [start_ms, end_ms]."""
    if start_ms < 0 or end_ms <= start_ms:
        raise InputProblem("请填写有效的起止时间，结束时间须晚于开始时间。")
    span_ms = end_ms - start_ms
    if span_ms < 300:
        raise InputProblem("局部重转时长至少需要 0.3 秒。")
    if span_ms > CLIP_SECONDS * 1000:
        raise InputProblem(f"单次局部重转最多支持 {CLIP_SECONDS} 秒，请缩小时间范围。")
    rec = prepare(stream, suffix, long_form=False)
    try:
        total_frames = rec.boundaries[-1]
        total_ms = round(1000 * total_frames / RATE)
        if start_ms >= total_ms:
            raise InputProblem("开始时间超出了原录音总时长，请核对时间码。")
        clamped_end = min(end_ms, total_ms)
        if clamped_end - start_ms < 300:
            raise InputProblem("所选时间段超出录音结尾或过短，请调整起止时间。")
        start_sample = max(0, min(total_frames, round(start_ms * RATE / 1000)))
        end_sample = max(start_sample + 1, min(total_frames, round(clamped_end * RATE / 1000)))
        rec.pcm.seek(start_sample * 2)
        samples = rec.pcm.read((end_sample - start_sample) * 2)
        if len(samples) != (end_sample - start_sample) * 2:
            raise InputProblem(UNREADABLE)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            wav.writeframes(samples)
        return buf.getvalue(), rec.sha256, clamped_end
    finally:
        rec.pcm.close()
