"""Generate 16/48/128 PNG icons for the MV3 Chrome/Edge extension and register them in manifest.json."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = PROJECT_ROOT / "browser_extension"
ICONS_DIR = EXT_DIR / "icons"
MANIFEST_PATH = EXT_DIR / "manifest.json"


def build_extension_icons() -> None:
    ICONS_DIR.mkdir(parents=True, exist_ok=True)
    size = 256
    svg = f"""<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" fill="none" xmlns="http://www.w3.org/2000/svg">
  <rect x="16" y="16" width="224" height="224" rx="52" fill="#faf8f4" stroke="#d6d0c4" stroke-width="4"/>
  <g transform="translate(36 36) scale(5.75)">
    <path d="M5.4 10.6C9.1 10.3 11.0 12.6 10.8 16.8C10.6 20.6 11.8 23.4 14.9 25.2C11.0 24.6 8.5 21.5 8.3 17.2C8.2 14.0 7.3 12.0 5.4 10.6Z" fill="#3b668c"/>
    <path d="M15.0 25.2C12.5 21.0 13.8 15.6 18.3 10.8C20.2 8.7 21.6 6.4 22.0 4.0C23.7 7.1 22.7 11.0 19.8 14.5C16.7 18.1 15.2 21.5 15.6 24.9Z" fill="#b45309"/>
    <path d="M16.2 22.6C16.2 19.3 17.9 16.1 21.2 13.7C22.8 12.6 24.4 11.8 26.0 11.5C24.3 13.5 22.7 15.2 20.7 17.1C18.7 19.0 17.2 20.8 16.2 22.6Z" fill="#0f766e"/>
    <g transform="translate(21.4 22.0) rotate(-38)">
      <rect x="-5.2" y="-2.4" width="10.4" height="4.8" rx="2.4" fill="#faf8f4" stroke="#b45309" stroke-width="1.2"/>
      <ellipse cx="-3.0" cy="0" rx="1.6" ry="2.4" fill="#fef3c7" stroke="#b45309" stroke-width="1.05"/>
      <circle cx="-3.0" cy="0" r="0.6" fill="#b45309"/>
    </g>
  </g>
</svg>"""
    doc = pymupdf.open(stream=svg.encode("utf-8"), filetype="svg")
    pix = doc[0].get_pixmap(alpha=True)
    doc.close()
    img = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)

    for px in (16, 48, 128):
        out_path = ICONS_DIR / f"icon{px}.png"
        img.resize((px, px), Image.Resampling.LANCZOS).save(out_path, format="PNG")

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    icon_map = {
        "16": "icons/icon16.png",
        "48": "icons/icon48.png",
        "128": "icons/icon128.png",
    }
    manifest["icons"] = icon_map
    manifest.setdefault("action", {})["default_icon"] = icon_map
    MANIFEST_PATH.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    build_extension_icons()
    print("Generated browser extension icons in", ICONS_DIR)
