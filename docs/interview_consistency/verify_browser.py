"""Optional local browser checks. Synthetic report only, no connection to a running Studio instance."""

import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parent


def verify(engine, channel):
    b = engine.chromium.launch(headless=True, channel=channel)
    p = b.new_page(viewport=dict(width=1290, height=950))
    p.set_default_timeout(4000)
    errors = []
    requests = []
    p.on("pageerror", lambda exc: errors.append(str(exc)))
    p.on("request", lambda r: requests.append(r.url))
    url = (root / "report.html").as_uri()
    p.goto(url)
    loc = p.locator
    assert not errors, errors
    checked = rows = 0
    for i, tab in enumerate(["主试验", "压力同题", "追加同主题"]):
        loc(f'[data-nav="{tab}"]').click()
        db = root if i != 2 else root / "dense"
        raw = json.loads((db / "inputs.json").read_text("utf8"))
        for item in loc("#stats tr").all():
            item.locator("button").click()
            assert item.get_attribute("class") == "active"
            rows += 1
        loc("#reset").click()
        # Use the UI's real paging/selection path, then compare every displayed passage to the frozen data.
        cards = loc("#queue [data-pair]").evaluate_all("""bs=>bs.map(b=>{
            let id=b.dataset.pair;
            document.querySelector('[data-pair="'+id+'"]').click();
            return [id,[...document.querySelectorAll('#detail blockquote')].map(n=>n.textContent)];
        })""")
        for code, items in cards:
            group, link = code.split(":")
            assert items == [raw[group]["units"][k]["text"] for k in link.split("~")]
            checked += 1
        for condition in ("false", "miss", "drop", "hard", "bounds", "diff"):
            loc("#filter").select_option(condition)
        loc("#query").fill("不应存在的检索词")
        assert loc("#queue button").count() == 0
        loc("#reset").click()
    for button in loc("#examples button").all():
        button.click()
        assert loc("#queue button").count() == 1 and loc("#detail blockquote").count() == 2
        loc("#ref").uncheck()
        loc("#ref").check()
    loc('[data-nav="主试验"]').click()
    for width in (1290, 1024, 850, 390):
        p.set_viewport_size(dict(width=width, height=900))
        assert p.evaluate("document.documentElement.scrollWidth<=window.innerWidth+1"), width
        if out := os.environ.get("X_SHOTS"):
            p.screenshot(path=str(Path(out) / f"panel-{width}.png"))
    assert not errors and requests == [url], (errors, requests)
    b.close()
    print(
        channel, "PASS", checked, "comparison cards", rows, "metric rows, 6 shortcuts, 4 widths, no network"
    )


if __name__ == "__main__":
    with sync_playwright() as pw:
        for browser in os.environ.get("X_CHANNELS", "chromium").split(","):
            verify(pw, browser)
