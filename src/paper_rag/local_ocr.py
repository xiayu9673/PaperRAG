"""Pure-offline local OCR parser for scanned PDFs (macOS Vision & Windows/Linux RapidOCR).

Designed as a zero-network, zero-cost local fallback when scanned archives
(e.g., confidential fieldwork transcripts or local gazetteers) should never
leave the user's machine. Writes a sibling `<stem>.ocr.md` file while keeping
the original PDF permanently read-only.
"""

from __future__ import annotations

from collections import OrderedDict
import asyncio
from collections.abc import Awaitable
import gc
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pymupdf

from paper_rag.ocr_geometry import RegionText, clean_ocr_text, quad_box
from paper_rag.platform_utils import check_unlinked, write_recognition
from paper_rag.pdf_worker import pdf_session
from paper_rag import recognition_guard as guard

from paper_rag.feedback import InputProblem, OperationProblem

_COMPILE_LOCK = threading.Lock()
_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_INSTANCE: Any = None
_PAGE_CACHE_LOCK = threading.Lock()
_PAGE_TEXT_CACHE: OrderedDict[tuple[str, int, int, int, int, int, int], str] = OrderedDict()
_PAGE_CACHE_MAX = 600
_NON_MATCH_CHARS = re.compile(r"[^\w\u4e00-\u9fff]+")

_VISION_SWIFT_SOURCE = r"""
import Foundation
import Vision
import ImageIO

struct OcrSegment: Codable {
    let text: String
    let box: [Double]?
}

struct OcrItem: Codable {
    let file: String
    let text: String
    let segments: [OcrSegment]
}

let args = Array(CommandLine.arguments.dropFirst())
var results: [OcrItem] = []

for path in args {
    let url = URL(fileURLWithPath: path)
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cgImage = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        results.append(OcrItem(file: path, text: "", segments: []))
        continue
    }

    var lines: [OcrSegment] = []
    let request = VNRecognizeTextRequest { req, _ in
        guard let observations = req.results as? [VNRecognizedTextObservation] else {
            return
        }
        for obs in observations {
            if let top = obs.topCandidates(1).first {
                let s = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
                if !s.isEmpty {
                    // Vision's normalized origin is the lower left.
                    let b = obs.boundingBox
                    let box = [Double(b.minX), 1 - Double(b.maxY), Double(b.maxX), 1 - Double(b.minY)]
                    lines.append(OcrSegment(text: s, box: box.allSatisfy { $0.isFinite } ? box : nil))
                }
            }
        }
    }
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
    request.usesLanguageCorrection = true

    let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
    do {
        try handler.perform([request])
    } catch {
        // Leave lines empty on per-page failure
    }
    results.append(OcrItem(file: path, text: lines.map { $0.text }.joined(separator: "\n"), segments: lines))
}

let encoder = JSONEncoder()
if let data = try? encoder.encode(results),
   let str = String(data: data, encoding: .utf8) {
    print(str)
} else {
    print("[]")
}
"""


@dataclass
class LocalOcrResult:
    source_pdf: Path
    output_md: Path
    total_pages: int
    recognized_pages: int
    engine: str
    char_count: int
    region_map: dict | None = None
    pdf_digest: str = ""
    output_digest: str = ""


@lru_cache(maxsize=1)
def _has_macos_vision() -> bool:
    """Apple ships swift shims even without an installed developer toolchain."""
    if sys.platform != "darwin" or not (shutil.which("swiftc") or shutil.which("swift")):
        return False
    try:
        return subprocess.run(
            ["xcode-select", "-p"], capture_output=True, timeout=3, check=False
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _has_rapidocr() -> bool:
    """Return True if cross-platform offline `rapidocr_onnxruntime` is installed."""
    return importlib.util.find_spec("rapidocr_onnxruntime") is not None


def _has_windows_winrt_ocr() -> bool:
    """Return True on Windows 10/11 when PowerShell WinRT OCR fallback is callable."""
    return sys.platform.startswith("win") and bool(shutil.which("powershell"))


def get_local_ocr_engine_name() -> str:
    """Return human-readable local offline OCR engine label for this host, or ''."""
    if _has_macos_vision():
        return "macOS Vision"
    if _has_rapidocr():
        return "RapidOCR ONNX"
    if _has_windows_winrt_ocr():
        return "Windows OCR"
    return ""


def is_local_ocr_available() -> bool:
    """Return True if at least one pure-offline local OCR engine is ready."""
    return bool(get_local_ocr_engine_name())


def is_vision_ocr_available() -> bool:
    """Backward-compatible alias for `is_local_ocr_available`."""
    return is_local_ocr_available()


def _ensure_vision_binary(
    cache_dir: Path,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> Path | None:
    """Compile the small Swift Vision helper once and cache it under `cache_dir`."""
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None
    ocr_cache = cache_dir / "vision_ocr"
    ocr_cache.mkdir(parents=True, exist_ok=True)
    src_hash = hashlib.sha256(_VISION_SWIFT_SOURCE.encode("utf-8")).hexdigest()[:12]
    bin_path = ocr_cache / f"vision_ocr_{src_hash}"
    if bin_path.exists() and bin_path.is_file():
        return bin_path

    with _COMPILE_LOCK:
        if bin_path.exists() and bin_path.is_file():
            return bin_path
        if progress_cb is not None:
            progress_cb({"stage": "ocr", "substage": "compiling_vision"})
        unique_tag = f"{os.getpid()}_{secrets.token_hex(4)}"
        src_path = ocr_cache / f"vision_ocr_{src_hash}_{unique_tag}.swift"
        tmp_bin = ocr_cache / f"vision_ocr_{src_hash}_{unique_tag}.tmp"
        try:
            src_path.write_text(_VISION_SWIFT_SOURCE, encoding="utf-8")
            res = subprocess.run(
                [swiftc, "-O", str(src_path), "-o", str(tmp_bin)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if res.returncode != 0:
                raise OperationProblem("本地文字识别未能启动。请重新运行安装程序，检查识别工具是否已安装。")
            tmp_bin.replace(bin_path)
            return bin_path
        finally:
            src_path.unlink(missing_ok=True)
            tmp_bin.unlink(missing_ok=True)


def _ocr_pages(items, image_paths: list[Path]) -> list[str]:
    """Keep old helper output usable. Missing coordinates never imply a whole-page box."""
    by_file = {}
    for item in items:
        if isinstance(item, dict):
            parts = item.get("segments")
            by_file[str(item.get("file", ""))] = RegionText.from_segments(
                str(item.get("text", "")), parts if isinstance(parts, list) else []
            )
    return [by_file.get(str(path), RegionText("")) for path in image_paths]


def _run_vision_ocr_on_images(
    image_paths: list[Path],
    cache_dir: Path,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> list[str]:
    if not image_paths:
        return []
    if not _has_macos_vision():
        raise RuntimeError("当前系统不支持 macOS Vision 本地离线 OCR。")

    bin_path = _ensure_vision_binary(cache_dir, progress_cb=progress_cb)
    str_paths = [str(p) for p in image_paths]
    if bin_path is not None:
        proc = subprocess.run(
            [str(bin_path), *str_paths],
            capture_output=True,
            text=True,
            timeout=300,
        )
    else:
        swift_bin = shutil.which("swift")
        assert swift_bin is not None
        proc = subprocess.run(
            [swift_bin, "-", *str_paths],
            input=_VISION_SWIFT_SOURCE,
            capture_output=True,
            text=True,
            timeout=300,
        )

    if proc.returncode != 0:
        raise OperationProblem("本地文字识别未能启动。请重新运行安装程序，检查识别工具是否已安装。")
    try:
        items = json.loads(proc.stdout.strip() or "[]")
    except Exception:
        raise OperationProblem("本机没有返回可用的识别结果。请检查原文件，或选择少量页面重试。") from None

    return _ocr_pages(items, image_paths)


def _run_rapidocr_on_images(image_paths: list[Path]) -> list[str]:
    from PIL import Image

    global _RAPIDOCR_INSTANCE
    if not image_paths:
        return []
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_INSTANCE is None:
            from rapidocr_onnxruntime import RapidOCR

            _RAPIDOCR_INSTANCE = RapidOCR()
        engine = _RAPIDOCR_INSTANCE

    outputs: list[str] = []
    for p in image_paths:
        res, _ = engine(str(p))
        if not res:
            outputs.append(RegionText(""))
            continue
        try:
            with Image.open(p) as image:
                width, height = image.size
        except (OSError, Image.DecompressionBombError):
            width = height = 0
        segments = []
        for item in res:
            if len(item) < 2 or not (text := str(item[1]).strip()):
                continue
            segments.append(dict(text=text, box=quad_box(item[0], width, height)))
        outputs.append(RegionText.from_segments("\n".join(s["text"] for s in segments), segments))
    return outputs


def _run_windows_winrt_ocr_on_images(image_paths: list[Path]) -> list[str]:
    if not image_paths:
        return []
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ps_script = r"""
param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Paths)
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await-WinRT($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
$ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $ocr) {
    Write-Output "[]"
    exit 0
}
$results = @()
foreach ($p in $Paths) {
    try {
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocrRes = Await-WinRT ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $segments = @()
        try {
            $w = [double]$bitmap.PixelWidth
            $h = [double]$bitmap.PixelHeight
            # Do not apply word rectangles in a deskewed coordinate space
            # when the inverse transform is unavailable.
            if ($w -gt 0 -and $h -gt 0 -and ($null -eq $ocrRes.TextAngle -or $ocrRes.TextAngle -eq 0)) {
                $segments = @(foreach ($line in $ocrRes.Lines) {
                    foreach ($word in $line.Words) {
                        $b = $word.BoundingRect
                        [PSCustomObject]@{
                            text = [string]$word.Text
                            box = @(($b.X / $w), ($b.Y / $h), (($b.X + $b.Width) / $w), (($b.Y + $b.Height) / $h))
                        }
                    }
                })
            }
        } catch { $segments = @() }
        $results += [PSCustomObject]@{ file = $p; text = ($ocrRes.Text -as [string]); segments = $segments }
        $stream.Dispose()
    } catch {
        $results += [PSCustomObject]@{ file = $p; text = "" }
    }
}
$results | ConvertTo-Json -Depth 5 -Compress
"""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".ps1", encoding="utf-8", delete=False
    ) as tf:
        tf.write(ps_script)
        ps_path = Path(tf.name)
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_path), *[str(p) for p in image_paths]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            creationflags=creation_flags,
        )
    finally:
        ps_path.unlink(missing_ok=True)

    if proc.returncode != 0:
        raise OperationProblem("本地文字识别未能启动。请重新运行安装程序，检查识别工具是否已安装。")
    raw = proc.stdout.lstrip("\ufeff").strip() or "[]"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise OperationProblem("本机没有返回可用的识别结果。请检查原文件，或选择少量页面重试。") from None
    if isinstance(parsed, dict):
        parsed = [parsed]
    elif not isinstance(parsed, list):
        raise OperationProblem("本机没有返回可用的识别结果。请检查原文件，或选择少量页面重试。") from None
    return _ocr_pages(parsed, image_paths)


def _run_local_ocr_dispatch(
    image_paths: list[Path],
    cache_dir: Path,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[list[str], str]:
    if _has_macos_vision():
        return (
            _run_vision_ocr_on_images(image_paths, cache_dir, progress_cb=progress_cb),
            "macOS Vision (offline)",
        )
    if _has_rapidocr():
        return _run_rapidocr_on_images(image_paths), "RapidOCR ONNX (offline)"
    if _has_windows_winrt_ocr():
        return _run_windows_winrt_ocr_on_images(image_paths), "Windows OCR (offline)"
    raise OperationProblem("本机尚未安装文字识别工具。请重新运行安装程序补齐。")


def _format_page_heading(page_no: int, printed_page_start: int | None) -> str:
    if printed_page_start is not None and printed_page_start >= 1:
        book_pno = printed_page_start + page_no - 1
        return f"## [原书页码 p.{book_pno} | PDF p.{page_no}]"
    return f"## [原文页码 p.{page_no}]"


def _render_batch(doc: pymupdf.Document, start: int, end: int, dpi: int, root: Path) -> list[Path]:
    images = []
    for idx in range(start, end + 1):
        path = root / f"page_{idx + 1:04d}.png"
        doc[idx].get_pixmap(dpi=dpi, alpha=False, annots=False).save(str(path))
        images.append(path)
    try:
        pymupdf.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()
    return images


def parse_pdf_with_local_ocr(
    pdf_path: Path,
    *,
    cache_dir: Path,
    dpi: int = 200,
    batch_pages: int = 10,
    printed_page_start: int | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ocr_images_fn: Callable[[list[Path]], list[str]] | None = None,
    validate_output: Callable[[Path, int], None] | None = None,
) -> LocalOcrResult:
    """Run offline local OCR on a PDF and write sibling `<stem>.ocr.md`.

    Never modifies or deletes `pdf_path`.
    """
    entry_pdf = Path(pdf_path)
    entry_dir = entry_pdf.parent.resolve()
    entry_path = entry_dir / entry_pdf.name
    resolved_pdf = entry_pdf.resolve()
    output_md = entry_dir / f"{entry_path.stem}.ocr.md"
    check_unlinked(output_md)
    if (
        not resolved_pdf.exists()
        or not resolved_pdf.is_file()
        or entry_pdf.suffix.lower() != ".pdf"
    ):
        raise ValueError(f"仅支持对本地 PDF 文件执行本地 OCR：{entry_path}")

    if ocr_images_fn is None and not is_local_ocr_available():
        raise OperationProblem("本机尚未安装文字识别工具。请重新运行安装程序补齐。")

    detected_engine = get_local_ocr_engine_name() or "Local Offline OCR"

    if printed_page_start is not None and int(printed_page_start) < 1:
        printed_page_start = None
    elif printed_page_start is not None:
        printed_page_start = int(printed_page_start)

    per_batch = max(1, min(int(batch_pages or 10), 30))
    render_dpi = max(100, min(int(dpi or 200), 350))

    page_sections: list[str] = []
    region_map = {}
    recognized_pages = 0
    total_chars = 0

    changed = "PDF 已被移动或修改。未保存本次识别结果，请刷新列表后重新选择。"

    def source_identity() -> tuple[int, ...]:
        try:
            current = entry_path.resolve(strict=True)
            if current != resolved_pdf:
                raise InputProblem(changed)
            stat = current.stat()
        except OSError:
            raise InputProblem(changed) from None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    original = source_identity()
    prior_output = guard.version(output_md)
    # MuPDF must not hold the researcher's file during rendering or callbacks.
    # Hash while copying so every batch renders exactly the bytes we validate.
    with tempfile.TemporaryDirectory(prefix="paper_rag_render_") as private:
        snapshot = Path(private) / "source.pdf"
        h = hashlib.sha256()
        with resolved_pdf.open("rb") as origin, snapshot.open("xb") as copy:
            while block := origin.read(1024 * 1024):
                h.update(block)
                copy.write(block)
        original_digest = h.hexdigest()

        def check_source() -> None:
            if source_identity() != original:
                raise InputProblem(changed)

        start_idx = 0
        while True:
            with tempfile.TemporaryDirectory(prefix="paper_rag_ocr_") as tmp_dir:
                check_source()
                with pdf_session(snapshot, "本地 OCR") as (total_pages, pdf):
                    total_batches = (total_pages + per_batch - 1) // per_batch
                    batch_idx = start_idx // per_batch + 1
                    end_idx = min(total_pages - 1, start_idx + per_batch - 1)
                    page_start = start_idx + 1
                    page_end = end_idx + 1

                    if progress_cb is not None:
                        progress_cb(
                            {
                                "stage": "ocr",
                                "substage": "rendering",
                                "file": entry_path.name,
                                "batch_index": batch_idx,
                                "total_batches": total_batches,
                                "page_start": page_start,
                                "page_end": page_end,
                                "page_count": total_pages,
                                "recognized_pages": recognized_pages,
                                "chunks_done": total_chars,
                            }
                        )

                    img_paths = pdf(_render_batch, start_idx, end_idx, render_dpi, Path(tmp_dir))
                check_source()
                page_nos = range(page_start, page_end + 1)

                if progress_cb is not None:
                    progress_cb(
                        {
                            "stage": "ocr",
                            "substage": "recognizing",
                            "file": entry_path.name,
                            "batch_index": batch_idx,
                            "total_batches": total_batches,
                            "page_start": page_start,
                            "page_end": page_end,
                            "page_count": total_pages,
                            "recognized_pages": recognized_pages,
                            "chunks_done": total_chars,
                        }
                    )

                def _forward_compile_evt(evt: dict[str, Any]) -> None:
                    if progress_cb is not None:
                        progress_cb(
                            {
                                **evt,
                                "file": entry_path.name,
                                "batch_index": batch_idx,
                                "total_batches": total_batches,
                                "page_start": page_start,
                                "page_end": page_end,
                                "page_count": total_pages,
                                "recognized_pages": recognized_pages,
                                "chunks_done": total_chars,
                            }
                        )

                if ocr_images_fn is not None:
                    texts = ocr_images_fn(img_paths)
                    engine_used = detected_engine
                else:
                    texts, engine_used = _run_local_ocr_dispatch(
                        img_paths, cache_dir, progress_cb=_forward_compile_evt
                    )
                detected_engine = engine_used
                if len(texts) != len(page_nos):
                    raise InputProblem("本次识别结果与页数不一致，请逐页核对。")
                for pno, txt in zip(page_nos, texts):
                    cleaned = clean_ocr_text(txt)
                    heading = _format_page_heading(pno, printed_page_start)
                    if cleaned:
                        recognized_pages += 1
                        total_chars += len(cleaned)
                        page_sections.append(f"{heading}\n\n{cleaned}")
                        if regions := getattr(cleaned, "regions", None):
                            region_map[str(pno)] = {
                                "regions": regions,
                                "digest": hashlib.sha256(cleaned.encode()).hexdigest(),
                            }
                    else:
                        page_sections.append(f"{heading}\n\n<!-- 本地 OCR 未识别到文本内容 -->")

            if progress_cb is not None:
                progress_cb(
                    {
                        "stage": "ocr",
                        "substage": "batch_done",
                        "file": entry_path.name,
                        "batch_index": batch_idx,
                        "total_batches": total_batches,
                        "page_start": page_start,
                        "page_end": page_end,
                        "page_count": total_pages,
                        "recognized_pages": recognized_pages,
                        "chunks_done": total_chars,
                    }
                )

            start_idx = end_idx + 1
            if start_idx == total_pages:
                break

    check_source()
    if recognized_pages == 0:
        raise RuntimeError(
            "本地离线 OCR 未能从该 PDF 提取到任何文本内容，已取消生成空派生文件。"
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    printed_note = ""
    if printed_page_start is not None:
        printed_end = printed_page_start + total_pages - 1
        printed_note = f"；原书印刷页码：`p.{printed_page_start}-{printed_end}`"

    header = (
        f"# {entry_path.stem}\n\n"
        f"> **本地离线 OCR 派生稿**（纯本地运行，原扫描 PDF 永久只读保留）\n"
        f"> - 原文件：`{entry_path.name}`（共 {total_pages} 页，识别 {recognized_pages} 页{printed_note}）\n"
        f"> - PaperRAG-PDF-SHA256: {original_digest}\n"
        f"> - 解析引擎：{detected_engine} @ {render_dpi} DPI\n"
        f"> - 生成时间：{now_iso}\n\n---\n\n"
    )
    full_markdown = header + "\n\n".join(page_sections).strip() + "\n"

    staged_digest = ""

    def before_replace(staged: Path) -> None:
        nonlocal staged_digest
        if validate_output is not None:
            validate_output(staged, total_pages)
        staged_digest = guard.digest(staged)
        check_source()
        if guard.digest(resolved_pdf) != original_digest or guard.version(output_md) != prior_output:
            raise InputProblem(guard.CHANGED)
        check_source()

    with guard.COMMIT:
        write_recognition(output_md, full_markdown, before_replace=before_replace)
        # Hash the file itself: Windows text-mode output uses CRLF.
        output_digest = guard.digest(check_unlinked(output_md))
        if output_digest != staged_digest:
            raise InputProblem("识别稿写入后已被修改，请重新同步并核对。")

    return LocalOcrResult(
        source_pdf=entry_path,
        output_md=output_md,
        total_pages=total_pages,
        recognized_pages=recognized_pages,
        engine=detected_engine,
        char_count=len(full_markdown),
        region_map=region_map,
        pdf_digest=original_digest,
        output_digest=output_digest,
    )


def _normalize_for_match(text: str) -> str:
    return _NON_MATCH_CHARS.sub("", unicodedata.normalize("NFKC", text or "").casefold())


def _extract_match_signals(phrase: str, snippet: str) -> tuple[str, list[str], list[str]]:
    norm_phrase = _normalize_for_match(phrase)
    if len(norm_phrase) < 2:
        norm_phrase = ""
    norm_snippet = _normalize_for_match(snippet)
    if norm_phrase and norm_phrase in norm_snippet and len(norm_snippet) > 420:
        idx = norm_snippet.index(norm_phrase)
        lo = max(0, idx - 200)
        norm_snippet = norm_snippet[lo : lo + 420]
    elif len(norm_snippet) > 420:
        norm_snippet = norm_snippet[:420]

    anchors: list[str] = []
    if len(norm_snippet) >= 6:
        win = min(8, len(norm_snippet))
        step = max(win, len(norm_snippet) // 8)
        for pos in range(0, len(norm_snippet) - win + 1, step):
            chunk = norm_snippet[pos : pos + win]
            if chunk not in anchors:
                anchors.append(chunk)
            if len(anchors) >= 8:
                break

    bigrams: list[str] = []
    seen_bg: set[str] = set()
    for pos in range(0, max(0, len(norm_snippet) - 1)):
        bg = norm_snippet[pos : pos + 2]
        if bg not in seen_bg:
            seen_bg.add(bg)
            bigrams.append(bg)
            if len(bigrams) >= 80:
                break
    return norm_phrase, anchors, bigrams


def _score_page_text(
    page_norm: str, norm_phrase: str, anchors: list[str], bigrams: list[str]
) -> tuple[float, bool, bool, int, float]:
    if not page_norm:
        return 0.0, False, False, 0, 0.0
    phrase_hit = bool(norm_phrase and norm_phrase in page_norm)
    anchor_hits = sum(1 for a in anchors if a in page_norm)
    bigram_ratio = (sum(1 for bg in bigrams if bg in page_norm) / len(bigrams)) if bigrams else 0.0
    score = (10.0 if phrase_hit else 0.0) + anchor_hits * 2.0 + bigram_ratio * 5.0
    matched = (
        phrase_hit
        or (anchor_hits >= 2 and bigram_ratio >= 0.25)
        or (len(bigrams) >= 8 and bigram_ratio >= 0.35)
    )
    strong = (
        (phrase_hit and (bigram_ratio >= 0.45 or not bigrams))
        or (not norm_phrase and anchor_hits >= 3 and bigram_ratio >= 0.5)
    )
    return score, matched, strong, anchor_hits, bigram_ratio


def _cache_get(key: tuple[str, int, int, int, int, int, int]) -> str | None:
    with _PAGE_CACHE_LOCK:
        val = _PAGE_TEXT_CACHE.get(key)
        if val is not None:
            _PAGE_TEXT_CACHE.move_to_end(key)
        return val


def _cache_put(key: tuple[str, int, int, int, int, int, int], norm_text: str) -> None:
    with _PAGE_CACHE_LOCK:
        _PAGE_TEXT_CACHE[key] = norm_text
        _PAGE_TEXT_CACHE.move_to_end(key)
        while len(_PAGE_TEXT_CACHE) > _PAGE_CACHE_MAX:
            _PAGE_TEXT_CACHE.popitem(last=False)


def _extract_native_pages(doc: pymupdf.Document, page_nos: list[int]) -> dict[int, str]:
    from paper_rag.parsers import _pdf_reading_order
    return {pno: _normalize_for_match(_pdf_reading_order(doc[pno - 1])) for pno in page_nos}


def _render_pages(doc: pymupdf.Document, page_nos: list[int], dpi: int, root: Path) -> list[Path]:
    images: list[Path] = []
    for pno in page_nos:
        img = root / f"page_{pno:04d}.png"
        doc[pno - 1].get_pixmap(dpi=dpi, alpha=False, annots=False).save(str(img))
        images.append(img)
    try:
        pymupdf.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()
    return images


def locate_batch_page(
    pdf_path: Path,
    *,
    page_start: int,
    page_end: int,
    phrase: str = "",
    snippet: str = "",
    cache_dir: Path | None = None,
    dpi: int = 150,
    mini_batch: int = 5,
    page_cache=None,
    ocr_images_fn: Callable[[list[Path]], list[str]] | None = None,
) -> dict[str, Any]:
    """Locate the exact scanned PDF page inside a multi-page OCR/OXR batch range.

    Read-only on the source PDF; caches normalized text locally (memory-only without Studio).
    Never guesses a page number from character length—returns matched=False if
    no page in [page_start, page_end] actually matches the target text.
    """
    resolved_pdf = Path(pdf_path).resolve()
    if not resolved_pdf.is_file() or resolved_pdf.suffix.lower() != ".pdf":
        raise ValueError("仅支持定位本地 PDF 影印页。")

    norm_phrase, anchors, bigrams = _extract_match_signals(phrase, snippet)
    # A semantic query need not occur in the passage: in that case match the
    # passage itself, never an unrelated occurrence of the query elsewhere.
    if norm_phrase and snippet and norm_phrase not in _normalize_for_match(snippet):
        norm_phrase = ""
    if not norm_phrase and not anchors and not bigrams:
        return {
            "matched": False,
            "page": max(1, int(page_start)),
            "page_start": max(1, int(page_start)),
            "page_end": max(1, int(page_end)),
            "candidate_pages": [],
            "engine": "",
            "cached": True,
            "reason": "缺少可供匹配的定位文本。",
        }

    st = resolved_pdf.stat()
    def identity(stat):
        return (str(resolved_pdf), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    pdf_key = identity(st)
    render_dpi = max(110, min(int(dpi or 150), 220))
    step_pages = max(1, min(int(mini_batch or 5), 10))
    ocr_cache = Path(cache_dir) if cache_dir is not None else Path(tempfile.gettempdir()) / "paper_rag_ocr_cache"

    scores: dict[int, float] = {}
    phrase_pages: list[int] = []
    reused = 0
    unreadable: list[int] = []
    engine_used = "cache"
    normalized = _normalize_for_match(snippet)
    # Neighbouring words distinguish a heading from the passage itself. Sample
    # both sides of every occurrence, including matches near the end of a chunk.
    context = set()
    if norm_phrase:
        for found in re.finditer(re.escape(norm_phrase), normalized):
            context.add(normalized[max(0, found.start()-12):found.end()+12])

    def evaluate(page_no: int, page_norm: str) -> None:
        if not page_norm:
            unreadable.append(page_no)
            return
        score, matched, _, _, _ = _score_page_text(page_norm, norm_phrase, anchors, bigrams)
        if norm_phrase:
            if norm_phrase not in page_norm:
                return
            phrase_pages.append(page_no)
            if any(span in page_norm for span in context):
                score += 25
        if matched:
            scores[page_no] = score

    with pdf_session(resolved_pdf, "定位影印页") as (total_pages, pdf):
        start_p = max(1, min(int(page_start), total_pages))
        end_p = max(start_p, min(int(page_end), total_pages))
        if end_p - start_p + 1 > 50:
            raise ValueError("单次定位最多支持 50 页批次范围。")

        stored, pending = {}, {}
        if page_cache is not None:
            backend = "custom" if ocr_images_fn else get_local_ocr_engine_name()
            stored = page_cache.load(resolved_pdf, start_p, end_p, render_dpi, backend)

        def checkpoint():
            if identity(resolved_pdf.stat()) != pdf_key:
                raise ValueError("影印件已变化，请同步后重新检索。")
            if pending:
                page_cache.save(pending)
                pending.clear()

        def remember(page, text):
            if not text:
                return  # A temporarily empty OCR response must not poison later lookups.
            if page_cache is None:
                _cache_put((*pdf_key, render_dpi, page), text)
            else:
                pending[page] = text

        uncached: list[int] = []
        for pno in range(start_p, end_p + 1):
            cached_text = stored.get(pno) if page_cache is not None else _cache_get((*pdf_key, render_dpi, pno))
            if cached_text:
                reused += 1
                evaluate(pno, cached_text)
            else:
                uncached.append(pno)

        # Inspect every page in the authorized range. An early match in a
        # contents page or a cached page cannot rule out a better match later.
        missing: list[int] = []
        if uncached:
            native_map = pdf(_extract_native_pages, uncached)
            for pno in uncached:
                native_norm = native_map.get(pno, "")
                if len(native_norm) >= 15:
                    remember(pno, native_norm)
                    engine_used = "PDF 文本层"
                    evaluate(pno, native_norm)
                else:
                    missing.append(pno)

        checkpoint()
        unavailable = bool(missing and ocr_images_fn is None and not is_local_ocr_available())
        if unavailable:
            # Even a sparse native text layer can contain the requested words.
            for pno in missing:
                evaluate(pno, native_map.get(pno, ""))
        elif missing:
            for idx in range(0, len(missing), step_pages):
                chunk_pages = missing[idx : idx + step_pages]
                with tempfile.TemporaryDirectory(prefix="paper_rag_locate_") as tmpdir:
                    img_paths = pdf(_render_pages, chunk_pages, render_dpi, Path(tmpdir))
                    if ocr_images_fn is not None:
                        texts = ocr_images_fn(img_paths)
                        engine_used = "local-ocr-custom"
                    else:
                        texts, engine_used = _run_local_ocr_dispatch(img_paths, ocr_cache)
                if len(texts) != len(chunk_pages):
                    raise ValueError("本次识别结果与页数不一致，请逐页核对。")
                for pno, raw_txt in zip(chunk_pages, texts):
                    norm_txt = _normalize_for_match(raw_txt) or native_map.get(pno, "")
                    remember(pno, norm_txt)
                    evaluate(pno, norm_txt)

                checkpoint()

    checkpoint()
    ranked = sorted(scores, key=lambda p: (-scores[p], p))
    tied = len(ranked) > 1 and scores[ranked[0]] == scores[ranked[1]]
    return {
        "matched": bool(ranked) and not tied,
        "ambiguous": tied,
        "page": ranked[0] if ranked else start_p,
        "page_start": start_p,
        "page_end": end_p,
        "candidate_pages": sorted(phrase_pages) if norm_phrase else ranked[:5],
        "engine": engine_used,
        "cached": reused == end_p - start_p + 1,
        "reused": reused,
        "unreadable": sorted(unreadable),
        "partial": unavailable or bool(unreadable),
    }


_OCR_PAGE_HEADING_RE = re.compile(r"^##\s*\[(?:原书页码|PDF)\b[^\]]*\]\s*$")
_OCR_COMMENT_RE = re.compile(r"^<!--.*-->$")


def count_effective_ocr_chars(md_path: Path) -> int:
    """Count non-whitespace body characters in a `.ocr.md` file excluding headers/placeholders."""
    try:
        raw = md_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    if raw.startswith("# "):
        sep = re.search(r"\n---\s*\n", raw[:2000])
        if sep is not None and (
            "本地离线 OCR 派生稿" in raw[: sep.start()]
            or "OXR 深度解析派生稿" in raw[: sep.start()]
        ):
            raw = raw[sep.end() :]
    total = 0
    for line in raw.splitlines():
        s = line.strip()
        if not s or _OCR_PAGE_HEADING_RE.match(s) or _OCR_COMMENT_RE.match(s):
            continue
        if "未能识别出有效文字" in s:
            continue
        total += len(re.sub(r"\s+", "", s))
    return total


MAX_QUEUED_OCR_BATCHES = 8


class LocalOcrBatch:
    """Run sequential user-confirmed local OCR batches with serial background queueing."""

    def __init__(self, tracker: Any) -> None:
        self.tracker = tracker
        self.task_id = ""
        self.stopping = False
        self._closing = False
        self._current_key: tuple[Any, ...] | None = None
        self._queue: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def is_queued(self, task_id: str) -> bool:
        return any(item["task_id"] == task_id for item in self._queue)

    def cancel(self, task_id: str) -> bool:
        for idx, item in enumerate(self._queue):
            if item["task_id"] == task_id:
                self._queue.pop(idx)
                self.tracker.finish_task(
                    task_id,
                    summary="已取消排队",
                    detail="尚未开始执行，已从队列移除",
                    stopped=True,
                    meta_update={"queued": False, "cancelled_from_queue": True},
                )
                return True
        if not self.running or self.task_id != task_id:
            return False
        self.stopping = True
        self.tracker.update_task(
            task_id,
            stage_label="正在停止，等待当前文档识别完成",
            meta_update={"stopping": True},
        )
        return True

    async def close(self) -> None:
        self._closing = True
        while self._queue:
            item = self._queue.pop(0)
            self.tracker.finish_task(
                item["task_id"],
                summary="已取消排队",
                detail="后台正在关闭，未开始的排队任务已取消",
                stopped=True,
                meta_update={"queued": False, "cancelled_from_queue": True},
            )
        if self.cancel(self.task_id) and self._task is not None:
            await self._task

    def start(
        self,
        paths: list[str],
        *,
        engine_label: str,
        kb: str,
        project: str,
        doc_ids: list[int | None] | None = None,
        cloud_fallback: bool = False,
        overwrite: bool = False,
        run_one: Callable[[str, Callable[[dict[str, Any]], None]], Awaitable[dict[str, Any]]],
    ) -> str:
        key = (kb, project, tuple(sorted(paths)), bool(overwrite))
        if (self.running and self._current_key == key) or any(item["key"] == key for item in self._queue):
            raise OperationProblem("相同范围的批量离线 OCR 已在运行或排队中，请到通知中心查看，无需重复提交。")
        if self.running and len(self._queue) >= MAX_QUEUED_OCR_BATCHES:
            raise OperationProblem(f"排队中的批量离线 OCR 已达上限（{MAX_QUEUED_OCR_BATCHES} 项），请等前序完成后再添加。")

        total = len(paths)
        queued_behind = self.running
        job = self.tracker.start_task(
            "local_ocr_batch",
            f"批量识别 · 本机优先，云端补扫 · {total} 份" if cloud_fallback else f"批量离线 OCR · {total} 份",
            steps=[("ocr", "本机识别与云端补扫" if cloud_fallback else "本地离线 OCR 与入库")],
            stage="queued" if queued_behind else "ocr",
            stage_label="排队等待中" if queued_behind else f"准备离线识别 {total} 份",
            indeterminate=queued_behind,
            meta={
                "engine": engine_label,
                "doc_ids": doc_ids or [],
                "cloud_fallback": cloud_fallback,
                "kb": kb,
                "project": project,
                "succeeded": 0,
                "skipped": 0,
                "failed": 0,
                "stopping": False,
                "queued": queued_behind,
            },
        )
        if queued_behind:
            self._queue.append({
                "task_id": job.task_id,
                "key": key,
                "paths": list(paths),
                "run_one": run_one,
            })
            return job.task_id

        self.stopping = False
        self.task_id = job.task_id
        self._current_key = key
        self.tracker.update_task(job.task_id, total=total, current=0)
        self._task = asyncio.create_task(self._run(list(paths), run_one))
        return self.task_id

    def _drain_next(self) -> None:
        if self._closing or not self._queue:
            self._current_key = None
            return
        nxt = self._queue.pop(0)
        self.stopping = False
        self.task_id = nxt["task_id"]
        self._current_key = nxt["key"]
        total = len(nxt["paths"])
        self.tracker.update_task(
            self.task_id,
            stage="ocr",
            stage_label=f"准备离线识别 {total} 份",
            total=total,
            current=0,
            percent=0.0,
            meta_update={"queued": False},
            force=True,
        )
        self._task = asyncio.create_task(self._run(nxt["paths"], nxt["run_one"]))

    async def _run(
        self,
        paths: list[str],
        run_one: Callable[[str, Callable[[dict[str, Any]], None]], Awaitable[dict[str, Any]]],
    ) -> None:
        total = len(paths)
        counts = {"succeeded": 0, "skipped": 0, "failed": 0, "drafted": 0, "ignored": 0}
        draft_pages = 0
        ignored_pages = 0
        failures: list[dict[str, str]] = []
        job_id = self.task_id
        batch_name = "本机与云端补扫" if (self.tracker.get_task(job_id) or {}).get("meta", {}).get("cloud_fallback") else "批量离线 OCR"

        def stats() -> str:
            drafts = f" · 按页补扫待核对 {counts['drafted']} 份 {draft_pages} 页" if draft_pages else ""
            if ignored_pages:
                drafts += f" · 无需识别 {ignored_pages} 页"
            return f"已入库 {counts['succeeded']}{drafts} · 跳过 {counts['skipped']} · 需复核/失败 {counts['failed']}"

        try:
            for idx, rel_path in enumerate(paths, 1):
                if self.stopping:
                    break
                short_name = Path(rel_path).name

                def _file_progress(evt: dict[str, Any], _idx: int = idx, _name: str = short_name) -> None:
                    sub = evt.get("substage", "")
                    b_idx = int(evt.get("batch_index", 0) or 0)
                    b_tot = max(1, int(evt.get("total_batches", 1) or 1))
                    rec = int(evt.get("recognized_pages", 0) or 0)
                    p_cnt = int(evt.get("page_count", 0) or 0)
                    if sub == "syncing" or evt.get("stage") == "sync":
                        # Sync can include an index upgrade for unrelated books.
                        # Never present an OCR fraction as the remaining sync time.
                        file_no = evt.get("file_index", 0)
                        files = evt.get("file_total", 0)
                        done, chunks = evt.get("chunks_done", 0), evt.get("chunks_total", 0)
                        stage = {"syncing": "正在检查索引", "queued": "等待前一个同步任务",
                                 "scanning": f"待更新索引 {files} 份", "parsing": "解析文档",
                                 "model_loading": "加载检索模型", "embedding": "生成检索向量",
                                 "batch_done": "本批向量已完成", "writing_db": "写入索引",
                                 "local_ocr": "同步时识别扫描页"}.get(sub, "更新索引")
                        progress = f" · 文档 {file_no}/{files}" if file_no and files else ""
                        if b_idx:
                            progress += f" · 第 {b_idx}/{b_tot} 批"
                        if sub == "embedding" and chunks:
                            progress += f" · {done}/{chunks} 片段"
                        stopping = "停止后续识别 · " if self.stopping else ""
                        self.tracker.update_task(
                            job_id, stage="sync", indeterminate=True,
                            stage_label=f"{stopping}{stage}{progress}",
                            detail=f"OCR 第 {_idx}/{total} 份识别稿已保存 · {Path(evt.get('file') or _name).name}",
                            meta_update={"index_stage": sub, "index_current": file_no, "index_total": files,
                                         "chunks_done": done, "chunks_total": chunks, "stopping": self.stopping},
                        )
                        return
                    if sub == "inspecting":
                        file_frac = 0.05 * evt["checked"] / max(p_cnt, 1)
                        label = f"检查文字层 {_idx}/{total} · {evt['checked']}/{p_cnt} 页 · {_name}"
                    elif sub == "supplement":
                        file_frac = 0.05 + 0.85 * evt["checked"] / max(p_cnt, 1)
                        label = f"按页补扫 {_idx}/{total} · 已处理 {evt['checked']}/{p_cnt} 页 · 从第 {evt['page_start']} 页开始"
                    elif sub == "drafts":
                        file_frac = 0.95
                        label = f"保存待核对草稿 · {evt['checked']} 页" if evt["checked"] else "保存无需识别标记"
                    elif sub == "cloud_page":
                        self.tracker.update_task(
                            job_id, stage="cloud_page", indeterminate=True,
                            stage_label=f"云端 OXR 补扫 · 第 {evt['page_start']} 页（{evt['checked'] + 1}/{p_cnt}）",
                            detail=f"第 {_idx}/{total} 份 · {_name}",
                        )
                        return
                    elif sub == "compiling_vision":
                        file_frac = 0.05
                        label = "首次编译本机 Vision OCR 引擎…"
                    else:
                        completed = b_idx if sub == "batch_done" else max(0, b_idx - 1)
                        file_frac = 0.05 + min(0.8, (completed / b_tot) * 0.8)
                        page_note = f"（{rec}/{p_cnt} 页）" if p_cnt > 0 else ""
                        label = f"离线识别 {_idx}/{total} · {_name}{page_note}"
                    pct = 100.0 * ((_idx - 1) + file_frac) / max(total, 1)
                    self.tracker.update_task(
                        job_id,
                        stage="ocr",
                        current=_idx - 1,
                        total=total,
                        percent=pct,
                        stage_label="正在停止，等待当前文档完成" if self.stopping else label,
                        detail=stats(),
                        meta_update={**counts, "file": rel_path, "stopping": self.stopping},
                    )

                self.tracker.update_task(
                    job_id,
                    stage="ocr",
                    current=idx - 1,
                    total=total,
                    percent=100.0 * (idx - 1) / max(total, 1),
                    stage_label=f"离线识别 {idx}/{total} · {short_name}",
                    detail=stats(),
                    meta_update={**counts, "file": rel_path, "stopping": self.stopping},
                )
                try:
                    outcome = await run_one(rel_path, _file_progress)
                    status = str(outcome.get("status", "succeeded"))
                    if status == "skipped":
                        counts["skipped"] += 1
                    elif status in ("drafted", "ignored"):
                        counts[status] += 1
                        draft_pages += outcome["draft_pages"]
                        ignored_pages += outcome["ignored_pages"]
                        missing = outcome["missing_pages"]
                        if missing:
                            reason = outcome.get("issue") or "请在「按页补扫」核对原页。"
                            failures.append({"path": rel_path, "reason": f"已保留处理结果。还有 {missing} 页暂无新增文字。{reason}"})
                    elif status == "failed":
                        counts["failed"] += 1
                        failures.append({
                            "path": rel_path,
                            "reason": str(outcome.get("reason") or "本地识别正文不足，建议改用云端 OXR"),
                        })
                    else:
                        counts["succeeded"] += 1
                except FileNotFoundError:
                    counts["failed"] += 1
                    failures.append({"path": rel_path, "reason": "文件已移动或不存在"})
                except PermissionError:
                    counts["failed"] += 1
                    failures.append({"path": rel_path, "reason": "目录为只读挂载，无法生成识别文本"})
                except Exception as exc:
                    counts["failed"] += 1
                    reason = str(exc).strip() if isinstance(exc, (OperationProblem, ValueError)) else ""
                    failures.append({
                        "path": rel_path,
                        "reason": reason or "本地识别失败，建议改用云端 OXR 深度解析",
                    })

                done = sum(counts.values())
                self.tracker.update_task(
                    job_id,
                    stage="ocr",
                    current=done,
                    total=total,
                    percent=100.0 * done / max(total, 1),
                    detail=stats(),
                    stage_label="正在停止" if self.stopping else f"已处理 {done}/{total} 份",
                    meta_update={**counts, "draft_pages": draft_pages, "ignored_pages": ignored_pages,
                                 "stopping": self.stopping},
                )

            left = total - sum(counts.values())
            detail = stats() + (f" · 未启动 {left}" if left else "")
            self.tracker.update_task(
                job_id,
                meta_update={**counts, "cancelled": left, "failures": failures, "stopping": False},
            )
            if failures:
                self.tracker.finish_task(
                    job_id,
                    summary=f"已停止{batch_name}" if left else f"{batch_name}完成（部分需复核）",
                    detail=detail,
                    stopped=bool(left),
                    meta_update={
                        "issues": [{"file": f["path"], "reason": f["reason"], "kind": "warnings"} for f in failures],
                    },
                )
            else:
                self.tracker.finish_task(
                    job_id,
                    summary=f"已停止{batch_name}" if left else (
                        f"请打开资料的「按页补扫」核对 {draft_pages} 页" if draft_pages else f"已完成{batch_name}"),
                    detail=detail,
                    stopped=bool(left),
                )
        except BaseException:
            self.tracker.fail_task(job_id, f"{batch_name}中断，已完成识别的文档已保留。")
            raise
        finally:
            if self.task_id == job_id:
                self._drain_next()
