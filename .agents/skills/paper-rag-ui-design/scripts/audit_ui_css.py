#!/usr/bin/env python3
"""Deterministic UI/CSS quality & design-token auditor for PaperRAG.

Zero external dependencies (stdlib only). Checks:
- P0: External CDN URLs (violates local-first offline sovereignty)
- P0: WCAG AA contrast failures for key :root ink/background pairs
- P1: transition: all occurrences (causes layout/paint jank)
- P1: Missing prefers-reduced-motion media query
- P1: Hardcoded hex colors outside :root (token drift)
- P1: WKWebView <select> vertical-centering drift (height without line-height)
- P1: Root/shell bare 100vh sizing (causes green-light fullscreen scrollbar)
- P2: Font sizes outside the usual range (review where appropriate)
- P2: Ad-hoc z-index values not using CSS variables
- P2: !important usage & hover font-weight shift risks
- P3: tabular-nums adoption check
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CSS_FILES = [
    *sorted((ROOT / "src/paper_rag/web").glob("*.css")),
    ROOT / "browser_extension/popup/popup.css",
]
HTML_FILES = [
    ROOT / "src/paper_rag/web/index.html",
    ROOT / "browser_extension/popup/popup.html",
]

ALLOWED_FONT_SIZES = {"11px", "12px", "13px", "14px", "15px", "16px", "20px", "22px", "24px"}


def hex_to_rgb(hex_color: str) -> tuple[int, int, int] | None:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return None
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def ch(v: int) -> float:
        s = v / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(c1: str, c2: str) -> float | None:
    rgb1, rgb2 = hex_to_rgb(c1), hex_to_rgb(c2)
    if not rgb1 or not rgb2:
        return None
    l1, l2 = relative_luminance(rgb1), relative_luminance(rgb2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def extract_root_vars(css: str) -> dict[str, str]:
    m = re.search(r":root\s*\{([^}]*)\}", css, re.S)
    if not m:
        return {}
    return dict(re.findall(r"(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);", m.group(1)))


def strip_root_block(css: str) -> str:
    return re.sub(r":root\s*\{[^}]*\}", "", css, flags=re.S)


def audit_css(path: Path) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    if not path.exists():
        return [("P0", f"Missing file: {path.relative_to(ROOT)}")]

    text = path.read_text(encoding="utf-8")
    rel = str(path.relative_to(ROOT))
    no_comments = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    body = strip_root_block(no_comments)

    # P0: External CDN links
    ext_urls = re.findall(r"url\(\s*['\"]?https?://[^)'\"]+", no_comments)
    if ext_urls:
        findings.append(("P0", f"{rel}: {len(ext_urls)} external URL(s) in CSS (breaks offline sovereignty)"))

    # P0: Contrast checks on :root tokens
    root_vars = extract_root_vars(no_comments)
    if root_vars:
        inks = [k for k in ("--ink", "--ink-secondary", "--ink-muted") if k in root_vars]
        bgs = [k for k in ("--bg-surface", "--bg-canvas", "--bg-sidebar") if k in root_vars]
        for ink in inks:
            for bg in bgs:
                ratio = contrast_ratio(root_vars[ink].strip(), root_vars[bg].strip())
                if ratio is not None and ratio < 4.5:
                    findings.append((
                        "P0",
                        f"{rel}: WCAG AA contrast fail {ink}({root_vars[ink].strip()}) on {bg}({root_vars[bg].strip()}) = {ratio:.2f}:1 (< 4.5:1)",
                    ))

    # P1: transition: all
    t_all = len(re.findall(r"transition\s*:\s*all\b", body))
    if t_all:
        findings.append(("P1", f"{rel}: {t_all} occurrence(s) of `transition: all`"))

    # P1: prefers-reduced-motion (checked on main styles.css)
    if path.name == "styles.css" and "prefers-reduced-motion" not in no_comments:
        findings.append(("P1", f"{rel}: Missing `@media (prefers-reduced-motion: reduce)` guard"))

    # P1: Hardcoded hex outside :root
    hexes = sorted(set(re.findall(r"#[0-9a-fA-F]{3,8}\b", body)))
    if hexes:
        sample = ", ".join(hexes[:8]) + ("..." if len(hexes) > 8 else "")
        findings.append(("P1", f"{rel}: {len(hexes)} hardcoded hex color(s) outside :root ({sample})"))

    # P1: WKWebView <select> height without matching line-height
    # Collect selectors that explicitly specify line-height anywhere in this stylesheet.
    select_lh_selectors: set[str] = set()
    select_rules: list[tuple[str, str]] = []
    for m in re.finditer(r"([^{}\n;]*select[^{};]*)\{([^}]+)\}", body, flags=re.I):
        sel_text = " ".join(m.group(1).split())
        rule_body = m.group(2)
        if re.search(r"\bline-height\s*:", rule_body):
            for part in sel_text.split(","):
                select_lh_selectors.add(" ".join(part.split()))
        select_rules.append((sel_text, rule_body))
    for sel_text, rule_body in select_rules:
        if re.search(r"(?<![a-z-])height\s*:\s*\d+(?:\.\d+)?px", rule_body) and not re.search(r"\bline-height\s*:", rule_body):
            select_parts = [" ".join(p.split()) for p in sel_text.split(",") if "select" in p.lower()]
            missing = [p for p in select_parts if p not in select_lh_selectors]
            if missing:
                findings.append(("P1", f"{rel}: `<select>` sets fixed height without `line-height` (WKWebView vertical drift): {', '.join(missing[:3])}"))

    # P1: Bare height: 100vh / min-height: 100vh on root or desktop shell containers
    for m in re.finditer(r"([^{};]+)\{([^}]+)\}", body):
        sel_text = " ".join(m.group(1).split())
        rule_body = m.group(2)
        if re.search(r"(?:^|[,\s])(html|body|\.app-shell|\.main-canvas|\.doc-drawer)(?:$|[,\s.:#])", sel_text):
            if re.search(r"\b(?:min-)?height\s*:\s*100vh\b", rule_body):
                findings.append(("P1", f"{rel}: Root/shell selector `{sel_text}` uses bare `100vh` (prefer `100%` to avoid macOS fullscreen scrollbar)"))

    # P2: Font size sprawl
    raw_sizes = set(s.strip() for s in re.findall(r"font-size\s*:\s*([^;}\n]+)", body))
    non_scale = sorted(
        s for s in raw_sizes
        if s not in ALLOWED_FONT_SIZES and not s.startswith(("var(", "inherit", "clamp("))
    )
    if non_scale:
        findings.append(("P2", f"{rel}: {len(non_scale)} off-scale font-size(s): {', '.join(non_scale)}"))

    # P2: Ad-hoc numeric z-index
    z_nums = sorted(set(re.findall(r"z-index\s*:\s*(\d+)\b", body)), key=int)
    if z_nums:
        findings.append(("P2", f"{rel}: Ad-hoc numeric z-index values {z_nums} (prefer --z-* tokens)"))

    # P2: !important usage (excluding standard prefers-reduced-motion block)
    body_no_prm = re.sub(
        r"@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        "",
        body,
        flags=re.S,
    )
    imp = len(re.findall(r"!important", body_no_prm))
    if imp > 2:
        findings.append(("P2", f"{rel}: {imp} `!important` declarations (review specificity)"))

    # P2: Hover font-weight shift
    hover_fw = re.findall(r":hover[^{]*\{[^}]*font-weight\s*:", body, flags=re.S)
    if hover_fw:
        findings.append(("P2", f"{rel}: {len(hover_fw)} `:hover` rule(s) mutate `font-weight` (causes layout shift)"))

    # P3: tabular-nums check
    if path.name == "styles.css" and "tabular-nums" not in no_comments:
        findings.append(("P3", f"{rel}: `font-variant-numeric: tabular-nums` not yet adopted for counts/metrics"))

    return findings


def audit_html(path: Path) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    if not path.exists():
        return [("P0", f"Missing file: {path.relative_to(ROOT)}")]
    text = path.read_text(encoding="utf-8")
    rel = str(path.relative_to(ROOT))
    asset_tags = re.findall(
        r"<(?:link|script|img)\b[^>]*(?:src|href)=['\"](https?://[^'\"]+)['\"]",
        text,
        flags=re.I,
    )
    ext = [
        url for url in asset_tags
        if not re.match(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/|$)", url, re.I)
    ]
    if ext:
        findings.append(("P0", f"{rel}: {len(ext)} external asset link(s) (breaks offline sovereignty)"))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit PaperRAG UI files. Omit paths for a full scan.")
    parser.add_argument("files", nargs="*", type=Path, help="CSS or HTML paths relative to the current directory")
    args = parser.parse_args()
    paths = list(dict.fromkeys(p.resolve() for p in args.files)) or CSS_FILES + HTML_FILES
    all_findings: list[tuple[str, str]] = []
    for path in paths:
        if not path.is_relative_to(ROOT) or path.suffix not in {".css", ".html"} or path.is_dir():
            parser.error(f"Expected a CSS or HTML file inside the repository: {path}")
        audit = audit_css if path.suffix == ".css" else audit_html
        all_findings.extend(audit(path))

    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    all_findings.sort(key=lambda x: (order[x[0]], x[1]))

    print(f"=== PaperRAG UI Static Audit (files: {len(paths)}) ===")
    if not all_findings:
        print("PASS: No P0-P3 issues found.")
        return 0

    counts = {k: 0 for k in order}
    for sev, msg in all_findings:
        counts[sev] += 1
        print(f"[{sev}] {msg}")

    print(
        f"\nSummary: P0={counts['P0']}, P1={counts['P1']}, P2={counts['P2']}, P3={counts['P3']}"
    )
    return 1 if counts["P0"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
