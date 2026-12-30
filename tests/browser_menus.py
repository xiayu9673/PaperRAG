"""Real clicks through the three workbench menus. No forced clicks or DOM overrides."""
from playwright.sync_api import expect


def check_visible_controls(page):
    """Check usable bounds rather than assuming equal buttons or a fixed sidebar height."""
    errors = page.evaluate("""() => {
        const errors = [];
        for (const id of ['btn-open-settings','btn-notifications']) {
            const button = document.getElementById(id);
            if (!button || !button.clientWidth || button.scrollWidth > button.clientWidth + 1 ||
                button.scrollHeight > button.clientHeight + 1) errors.push(id);
        }
        for (const el of document.querySelectorAll('.footer-actions button, dialog[open] footer, .ev-dialog[open] footer')) {
            const r = el.getBoundingClientRect();
            if (r.width && (r.top < -1 || r.bottom > innerHeight + 1 || r.left < -1 || r.right > innerWidth + 1))
                errors.push(el.id || el.className || el.tagName);
        }
        return errors;
    }""")
    assert not errors, (page.viewport_size, errors)


def _choose(trigger, item):
    expect(trigger).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(item).to_be_visible()
    item.click()
    expect(trigger).to_have_attribute("aria-expanded", "false")


def review_action(page, name):
    item = page.locator(f"#review-more-menu #review-{name}")
    expect(item).to_be_enabled()
    _choose(page.locator("#review-more-btn"), item)


def evidence_action(page, name):
    _choose(page.locator("#ev-more-btn"), page.locator(f"#ev-more-menu #ev-{name}"))


def turn_action(turn, name):
    turn.hover()
    _choose(turn.locator("[data-turn-more]"), turn.locator(f".rv-turn-menu [data-{name}]"))


def select_panel(page, name):
    item = page.locator(f'.qc-nav [data-panel="{name}"]')
    if name in {"event", "contest", "argument", "diagram", "ai", "exchange"}:
        _choose(page.locator("#qc-more-btn"), item)
    else:
        item.click()
    expect(item).to_have_attribute("aria-pressed", "true")


def monitor_audio_transfers(page, base):
    """Allow local playback persistence only at this test server's bind endpoint."""
    bindings, unexpected = [], []

    def record(req):
        if req.method != "POST":
            return
        if not req.url.startswith(base + "/"):
            unexpected.append(req.url)
        elif "multipart" in req.headers.get("content-type", ""):
            if req.url == base + "/api/transcription/bind-audio":
                bindings.append(req.url)
            else:
                unexpected.append(req.url)

    page.on("request", record)
    return bindings, unexpected
