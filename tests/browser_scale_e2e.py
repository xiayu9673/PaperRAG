"""Slow a single real read to verify disconnect. All data stays in a disposable library."""

from __future__ import annotations

import os
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

from playwright.sync_api import expect

from docs.qualitative_v23.closing.benchmark import seed
from paper_rag.qualitative.comparison import Matrix
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    start = time.monotonic()
    seed(engine, 5000, project="default")
    original = Matrix.verify
    stopped = Event()

    def slow(self, *args):
        try:
            for i in range(150):
                self.progress("核对原句", i, len(self.items))
                time.sleep(0.025)
            return original(self, *args)
        except InterruptedError:
            stopped.set()
            raise

    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def tab(name):
        loc(f'[data-panel="{name}"]').click()

    def q(name):
        return loc(f'[data-qa="{name}"]:visible').last

    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    expect(loc("#qa-list .qa-entry")).to_have_count(50)
    with patch.object(Matrix, "verify", slow):
        tab("matrix")
        expect(loc(".qw-progress")).to_contain_text("核对原句")
        q("stop-screen").click()
        expect(loc(".qw-progress")).to_contain_text("已停止")
        assert stopped.wait(3), "Disconnected query still running"
    tick = time.monotonic()
    q("retry-screen").click()
    expect(loc(".qc-totals")).to_contain_text("5000 条摘录 · 6 份资料 · 15000 次赋码")
    elapsed = round((time.monotonic() - tick) * 1000)
    cell = loc("button[data-cell]").first
    count = int(cell.inner_text().strip())
    assert count > 100
    cell.click()
    quotes = loc(".qc-evidence .qc-quote")
    expect(quotes).to_have_count(50)
    first = quotes.first.get_attribute("data-quote")
    assert first
    q("cell-next0").click()
    expect(loc(".qw-pager")).to_contain_text("第 2 /")
    assert quotes.first.get_attribute("data-quote") != first
    expect(quotes).to_have_count(50)
    for w, h in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size({"width": w, "height": h})
        assert page.evaluate(
            """()=>[...document.querySelectorAll('.qc-nav,.qc-host,.qw-pager,.qc-evidence')].every(e=>e.scrollWidth<=e.clientWidth+1)"""
        )
        if where := os.getenv("QA_SHOTS"):
            page.screenshot(
                path=str(Path(where) / f"closing-large-{w}.png"), animations="disabled"
            )
    q("cell-prev0").click()
    expect(quotes.first).to_have_attribute("data-quote", first)
    tab("case")
    expect(loc(".qw-links .qc-quote")).to_have_count(50)
    loc(".qw-links [data-page-more]").click()
    expect(loc(".qw-links .qc-quote")).to_have_count(100)
    tab("matrix")
    expect(loc(".qc-totals")).to_contain_text("5000 条摘录")
    path = engine.config.primary_dir / "default" / "片段0.txt"
    old = path.read_bytes()
    path.write_bytes(old.replace("代办".encode(), "代理".encode()))
    cell.click()
    expect(q("retry-screen")).to_be_visible()
    q("retry-screen").click()
    expect(loc(".qc-totals")).to_contain_text("4166 条摘录")
    path.write_bytes(old)
    tab("matrix")
    expect(loc(".qc-totals")).to_contain_text("5000 条摘录")
    assert not requests
    print(
        f"PASS: cancelled worker, retry, 5k/15k, paged proof, source replacement. One retry to display {elapsed} ms, test {time.monotonic() - start:.1f}s"
    )


if __name__ == "__main__":
    main(exercise)
