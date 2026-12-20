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
# Keep each base64 request below 10 MB, including the WAV header and JSON.
CLIP_SECONDS = 220
UNREADABLE = "无法读取这份录音。请先确认能播放，或另存为标准 WAV（16 kHz 单声道）后再试。"


@dataclass
class Recording:
    pcm: BinaryIO
    sha256: str
    # Half-open sample ranges. No crossfade, padding, or duplicated words.
    boundaries: list[int]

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


def _convert(source: Path, target: Path) -> None:
    if sys.platform == "darwin":
        cmd = ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
               str(source), str(target)]
    elif executable := shutil.which("ffmpeg"):
        fmt = {".wav": "wav", ".m4a": "mov", ".mp3": "mp3"}[source.suffix]
        cmd = [executable, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
               "-f", fmt, "-i", str(source), "-vn", "-map", "0:a:0", "-c:a", "pcm_s16le",
               "-ar", str(RATE), "-ac", "1", "-t", str(MAX_SECONDS + 1), str(target)]
    else:
        raise InputProblem("本机无法转换这种录音。可改选 16 kHz、16 位单声道 WAV，或安装 FFmpeg 后重启工作台。")
    try:
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=300,
                       env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
                            if k in os.environ}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise InputProblem(UNREADABLE) from None


def prepare(stream: BinaryIO, suffix: str) -> Recording:
    if suffix not in (".wav", ".mp3", ".m4a"):
        raise InputProblem("请选择 MP3、M4A 或 WAV 录音。")
    with tempfile.TemporaryDirectory(prefix="pr-audio-") as scratch:
        source = Path(scratch) / ("input" + suffix)
        digest = hashlib.sha256()
        with source.open("wb") as out:
            while block := stream.read(1024 * 1024):
                if out.tell() + len(block) > MAX_BYTES:
                    raise InputProblem("录音超过 512 MB。请先在本机分段或压缩后再选择。")
                digest.update(block)
                out.write(block)
        native = False
        if suffix == ".wav":
            try:
                with wave.open(str(source)) as reader:
                    native = reader.getparams()[:3] == (1, 2, RATE)
            except (wave.Error, EOFError):
                pass
        if not native:
            converted = Path(scratch) / "mono.wav"
            _convert(source, converted)
            source = converted
        pcm = tempfile.TemporaryFile()
        try:
            with wave.open(str(source)) as reader:
                if reader.getparams()[:3] != (1, 2, RATE):
                    raise InputProblem(UNREADABLE)
                if reader.getnframes() > MAX_SECONDS * RATE:
                    raise InputProblem("单次最多转写 4 小时。请分开选择较短的录音。")
                while samples := reader.readframes(RATE * 10):
                    pcm.write(samples)
                if not pcm.tell() or pcm.tell() != reader.getnframes() * 2:
                    raise InputProblem(UNREADABLE)
                return Recording(pcm, digest.hexdigest(), _cuts(pcm, reader.getnframes()))
        except (wave.Error, EOFError):
            pcm.close()
            raise InputProblem(UNREADABLE) from None
        except BaseException:
            pcm.close()
            raise
