"""Real Studio and native media playback, synthetic local audio, no real vendor request."""
import asyncio
import os
from pathlib import Path
import threading
from unittest.mock import patch

import httpx
from playwright.sync_api import expect

from paper_rag.transcription import audio, qwen
from tests.browser_research_e2e import main
from tests.test_transcription import recording, event


def exercise(page, engine, base, _requests):
    loc = page.locator
    seen = []
    gate = threading.Event()
    actual = qwen.recognize

    async def stub(*args):
        seen.append(args[4])
        if args[4] == 1:
            await asyncio.to_thread(gate.wait, 20)
        def reply(req):
            if seen == [1, 2]:
                return httpx.Response(500, text="internal_error secret_test")
            return httpx.Response(200, json=event(f"第{args[4]}片合成访谈。", a=20,b=900))
        return await actual(*args,transport=httpx.MockTransport(reply))

    with patch.object(qwen,"recognize",stub), patch.object(audio,"CLIP_SECONDS",3):
        page.goto(base+"#transcription",wait_until="domcontentloaded")
        settings = loc("#asr-settings")
        expect(settings).to_be_visible()
        for width,height in [(1360,900),(1024,820),(940,820),(850,760)]:
            page.set_viewport_size(dict(width=width,height=height))
            assert loc(".settings-tab-btn").evaluate_all("els=>els.every(b=>b.scrollWidth<=b.clientWidth+1)")
            assert settings.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        settings.locator("[name=workspace]").fill("ws-synthetic")
        settings.locator("[name=key]").fill("session_fixture")
        settings.locator("[type=submit]").click()
        expect(settings).to_contain_text("已保存至本次后台")
        expect(settings.locator("[name=key]")).to_have_value("")
        if folder := os.environ.get("PAPER_REVIEW_SHOTS"):
            page.screenshot(path=str(Path(folder)/"asr-settings.png"))
        settings.locator("[data-open]").click()
        expect(loc("#recording-form [name=workspace]")).to_have_value("ws-synthetic")
        page.keyboard.press("Escape")
        loc("#btn-open-settings").click()
        loc("[data-settings-tab=transcription]").click()
        settings.locator("[data-clear]").click()
        expect(settings).to_contain_text("尚未配置")
        page.keyboard.press("Escape")
        loc("#nav-cleaning").click()
        entry = loc("#review-transcribe")
        expect(entry).to_be_visible()
        page.evaluate("document.querySelector('#review-audio').muted=true")
        form = loc("#recording-form")
        submit = form.locator("[type=submit]")
        picker = form.locator("[name=recording]")
        media = {"name":"合成访谈.wav","mimeType":"audio/wav","buffer":recording(8)}
        entry.focus()
        page.keyboard.press("Enter")
        expect(picker).to_be_focused()
        page.keyboard.press("Escape")
        expect(entry).to_be_focused()
        for width,height in [(1360,900),(1024,820),(940,820),(850,760)]:
            page.set_viewport_size(dict(width=width,height=height))
            entry.click()
            expect(picker).to_be_visible()
            before = page.evaluate("""() => {
              const buttons=[...document.querySelectorAll('.footer-actions button')];
              const side=document.querySelector('.sidebar-scroll');
              return [document.documentElement.scrollWidth <= innerWidth+1,
                 Math.abs(buttons[0].offsetWidth-buttons[1].offsetWidth)<=1,
                 buttons.every(b=>b.scrollWidth<=b.clientWidth+1),
                 innerHeight<820 || side.scrollHeight<=side.clientHeight+1,
                 document.querySelector('.view.active').scrollWidth<=document.querySelector('.view.active').clientWidth+1];
            }""")
            assert all(before), (width,before)
            form.locator("[name=workspace]").fill("ws-synthetic")
            expect(form.locator("[name=mode]")).to_have_value("dialect")
            form.locator("[name=mode]").select_option("speakers")
            expect(form).to_contain_text("无法同时保留方言")
            form.locator("[name=mode]").select_option("dialect")
            picker.set_input_files(media)
            submit.click()
            expect(form).to_contain_text("3 次请求")
            expect(form).to_contain_text("预估费用")
            assert not seen
            assert form.evaluate("""f=>f.scrollWidth<=f.clientWidth+1 &&
                f.querySelector('[type=submit]').getBoundingClientRect().bottom<innerHeight""")
            if folder := os.environ.get("PAPER_REVIEW_SHOTS"):
                page.screenshot(path=str(Path(folder)/f"transcription-{width}.png"))
            if width != 850:
                page.keyboard.press("Escape")
        form.locator("[name=key]").fill("secret_test")
        submit.click()
        task = loc("#task-dock [data-transcription]")
        expect(task).to_have_text("停止后续请求")
        page.wait_for_timeout(150)
        task.click()
        expect(loc("#task-dock")).to_contain_text("后续请求已停止")
        gate.set()
        expect(task).to_have_text("继续转写")
        assert seen == [1]
        page.keyboard.press("Escape")
        loc("#nav-dashboard").click()
        loc("#btn-notifications").click()
        for _ in range(2):
            task.click()
            expect(form).to_contain_text("已保存 1/3 片")
            form.locator("[name=workspace]").fill("ws-synthetic")
            picker.set_input_files(media)
            submit.click()
            expect(form).to_contain_text("2 次请求")
            form.locator("[name=key]").fill("secret_test")
            submit.click()
            if not _:
                expect(loc("#task-dock")).to_contain_text("千问没有接收本段录音")
                expect(loc("#task-dock")).not_to_contain_text("secret_test")
                expect(task).to_have_text("继续转写")
        expect(task).to_have_text("打开访谈稿回听")
        assert seen == [1,2,2,3]
        task.click()
        expect(loc("#review-playback")).to_be_visible()
        expect(loc("#review-segments")).to_contain_text("第3片合成访谈")
        expect(loc(".rv-turn")).to_have_count(3)
        expect(loc("#review-follow")).to_have_attribute("aria-pressed","true")
        loc(".rv-turn [data-play]").nth(1).click()
        expect(loc(".rv-turn").nth(1)).to_have_attribute("aria-current","time")
        loc("#review-play").click()
        pos = loc("#review-audio").evaluate("el=>el.currentTime")
        assert 2 < pos < 4, pos
        page.evaluate("""()=>{const a=document.querySelector('#review-audio');a.currentTime=5.9}""")
        expect(loc(".rv-turn").nth(2)).to_have_attribute("aria-current","time")
        loc("#review-follow").click()
        expect(loc(".rv-turn[aria-current]")).to_have_count(0)
        assert not page.evaluate("Object.values(localStorage).join('').includes('secret_test')")
        assert len(list(engine.config.primary_dir.rglob("*转录稿.json"))) == 1
        if folder := os.environ.get("PAPER_REVIEW_SHOTS"):
            page.screenshot(path=str(Path(folder)/"asr-player.png"))


if __name__=="__main__":
    main(exercise)
