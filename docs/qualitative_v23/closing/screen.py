"""Wall clock in a real browser. Match the isolated workloads in benchmark.py."""

from __future__ import annotations

import json
import os
import statistics
import sys
from unittest.mock import patch

from docs.qualitative_v23.closing.benchmark import seed
from tests.browser_research_e2e import main


def measure(page, engine, base, requests):
    n = int(sys.argv[1])
    cases = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    cols = int(sys.argv[3]) if len(sys.argv) > 3 else 12
    seed(engine, n, project="default", case_count=cases, columns=cols)
    page.goto(base, wait_until="domcontentloaded")
    page.locator("#nav-evidence").click()
    page.locator("#ev-qa").click()
    page.locator("#qa-list .qa-entry").first.wait_for()
    for lifetime in (0, 180):
        with patch("paper_rag.qualitative.overview.TTL", lifetime):
            samples = page.evaluate(
                """async ([n,count])=>{
              const timings=[];
              for(let i=0;i<31;i++){
                const t=performance.now();
                document.querySelector('[data-panel="matrix"]').click();
                if(document.querySelector('.qc-totals'))throw Error('stale display');
                while(!document.querySelector('.qc-totals')){
                  if(performance.now()-t>15000)throw Error('timeout');
                  await new Promise(requestAnimationFrame);
                }
                const totals=document.querySelector('.qc-totals').textContent;
                for(const label of [n+' 条摘录',count+' 份资料',3*n+' 次赋码']){
                  if(!totals.includes(label))throw Error('counts');
                }
                await new Promise(requestAnimationFrame);
                timings.push(performance.now()-t);
              }
              return timings;
            }""",
                [n, cases],
            )
        assert not requests
        times = samples[1:]
        print(
            json.dumps(
                {
                    "n": n,
                    "mode": "screen" if lifetime else "fresh",
                    "cases": cases,
                    "columns": cols,
                    "channel": os.getenv("QA_BROWSER", "chromium"),
                    "samples": len(times),
                    "first_ms": round(samples[0], 1),
                    "p95_ms": round(sorted(times)[28], 1),
                    "median_ms": round(statistics.median(times), 1),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main(measure)
