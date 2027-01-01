"""Real Studio and native media playback, synthetic local audio, no real vendor request."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

import httpx
from playwright.sync_api import expect

from paper_rag.review_core import ReviewCore
from paper_rag.transcription import audio, doubao, filetrans, hunyuan, qwen
from tests.browser_menus import check_visible_controls
from tests.browser_research_e2e import main
from tests.test_transcription import recording, event, _policy_payload, _filetrans_result


def exercise(page, engine, base, _requests):
    loc = page.locator
    seen = []
    gate = threading.Event()
    actual = qwen.recognize

    async def stub(*args, **kwargs):
        seen.append(args[4])
        if args[4] == 1 and len(seen) == 1:
            await asyncio.to_thread(gate.wait, 20)
        def reply(req):
            if seen == [1, 2]:
                return httpx.Response(500, text="internal_error secret_test")
            if kwargs.get("hotwords"):
                return httpx.Response(200, json=event(f"局部重转含热词：{'、'.join(kwargs['hotwords'])}。", a=20, b=900))
            suffix = "[待核]" if args[4] == 3 else ""
            return httpx.Response(200, json=event(f"第{args[4]}片合成访谈。{suffix}", a=20,b=900))
        return await actual(*args, **kwargs, transport=httpx.MockTransport(reply))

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
        expect(settings).to_contain_text("已保存至")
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
            check_visible_controls(page)
            assert page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth + 1 &&
                [...document.querySelectorAll('.view.active')].every(el=>el.scrollWidth<=el.clientWidth+1)""")
            expect(form.locator("[name=engine]")).to_have_value("filetrans")
            expect(form.locator("[name=mode]")).to_have_value("speakers")
            form.locator("[name=engine]").select_option("flash")
            form.locator("[name=workspace]").fill("ws-synthetic")
            expect(form.locator("[name=mode]")).to_have_value("speakers")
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
        audio_element = loc("#review-audio")
        # A hidden turn must not repeatedly redraw the filtered transcript as audio advances.
        loc('[data-turn-filter="listen"]').click()
        expect(loc(".rv-turn")).to_have_count(1)
        expect(loc(".rv-turn")).to_contain_text("第3片合成访谈")
        assert audio_element.evaluate("""audio => {
            audio.currentTime=0.15;
            audio.dispatchEvent(new Event("timeupdate"));
            const turn=document.querySelector(".rv-turn");
            for (let i=0;i<5;i++) audio.dispatchEvent(new Event("timeupdate"));
            return turn.isConnected && !turn.matches('[aria-current=time]');
        }""")
        audio_element.evaluate("audio => {audio.currentTime=5.9; audio.dispatchEvent(new Event('timeupdate'))}")
        expect(loc(".rv-turn")).to_have_attribute("aria-current", "time")
        loc('[data-turn-filter="all"]').click()
        expect(loc(".rv-turn")).to_have_count(3)
        loc("#review-follow").click()
        expect(loc(".rv-turn[aria-current]")).to_have_count(0)
        assert not page.evaluate("Object.values(localStorage).join('').includes('secret_test')")
        assert len(list(engine.config.primary_dir.rglob("*转录稿.json"))) == 1
        if folder := os.environ.get("PAPER_REVIEW_SHOTS"):
            page.screenshot(path=str(Path(folder)/"asr-player.png"))

        # Phase 2 Filetrans E2E on the same synthetic recording: cross-mode warning,
        # pause polling, direct resume without re-upload, and unlocated turn rendering.
        ft_uploads, ft_submits = [], []
        ft_entered_poll = threading.Event()
        ft_allow_done = threading.Event()

        def ft_handler(req):
            if req.url.path == "/api/v1/uploads":
                ft_uploads.append(1)
                return httpx.Response(200, json=_policy_payload())
            if req.method == "POST" and "maas" not in req.url.host:
                return httpx.Response(200, text="")
            if req.url.path.endswith("/services/audio/asr/transcription"):
                ft_submits.append(1)
                return httpx.Response(200, json={"output": {"task_id": "ft_e2e_01"}})
            if req.url.path.endswith("/tasks/ft_e2e_01"):
                ft_entered_poll.set()
                if not ft_allow_done.is_set():
                    return httpx.Response(200, json={"output": {"task_id": "ft_e2e_01", "task_status": "RUNNING"}})
                return httpx.Response(200, json={
                    "output": {
                        "task_id": "ft_e2e_01",
                        "task_status": "SUCCEEDED",
                        "results": [{"subtask_status": "SUCCEEDED", "transcription_url": "https://res.oss-cn-beijing.aliyuncs.com/e2e.json"}],
                    },
                    "usage": {"total_tokens": 64, "input_tokens": 44, "output_tokens": 20},
                })
            if req.url.host == "res.oss-cn-beijing.aliyuncs.com":
                return httpx.Response(200, json=_filetrans_result(
                    duration_ms=8000,
                    sentences=[
                        dict(text="整段方言第一句。", begin_time=100, end_time=2200, speaker_id=0),
                        dict(text="整段缺少时间码一句。", speaker_id=1),
                    ],
                ))
            raise AssertionError(str(req.url))

        real_ft = filetrans.run
        async def ft_stub(*args, **kwargs):
            return await real_ft(*args, transport=httpx.MockTransport(ft_handler))

        with patch.object(filetrans, "run", ft_stub), patch.object(filetrans, "POLL_INTERVAL", 0.05):
            for width, height in [(850, 760), (1360, 900)]:
                page.set_viewport_size(dict(width=width, height=height))
                entry.click()
                expect(form.locator("[name=engine]")).to_be_visible()
                form.locator("[name=engine]").select_option("filetrans")
                form.locator("[name=mode]").select_option("both")
                expect(form.locator("[name=speaker_count]")).to_be_visible()
                form.locator("[name=speaker_count]").fill("2")
                assert form.evaluate("f=>f.scrollWidth<=f.clientWidth+1")
                if width == 850:
                    page.keyboard.press("Escape")
            form.locator("[name=workspace]").fill("ws-synthetic")
            picker.set_input_files(media)
            submit.click()
            expect(form).to_contain_text("本项目已有同一录音的转录稿")
            expect(form).to_contain_text(filetrans.MODEL)
            expect(form).to_contain_text("48 小时")
            expect(form).to_contain_text("预估费用")
            assert not ft_uploads and not ft_submits
            form.locator("[name=key]").fill("secret_ft_test")
            submit.click()
            ft_btn = loc("#task-dock [data-transcription]").first
            expect(ft_btn).to_have_text("暂停查询")
            assert ft_entered_poll.wait(10)
            ft_btn.click()
            expect(loc("#task-dock")).to_contain_text("可能继续运行并计费")
            expect(ft_btn).to_have_text("继续查询结果")
            ft_allow_done.set()
            ft_btn.click()
            expect(form).to_contain_text("不重新上传录音")
            expect(form.locator("[name=recording]")).to_have_count(0)
            form.locator("[name=key]").fill("secret_ft_test")
            submit.click()
            expect(ft_btn).to_have_text("打开访谈稿回听")
            assert len(ft_uploads) == 1 and len(ft_submits) == 1
            ft_btn.click()
            expect(loc("#review-playback")).to_be_visible()
            expect(loc("#review-segments")).to_contain_text("整段方言第一句")
            expect(loc("#review-segments")).to_contain_text("说话人 0")
            expect(loc("#review-segments")).to_contain_text("未返回可靠时间码，请回听核对")
            assert len(list(engine.config.primary_dir.rglob("*转录稿*.json"))) == 2
            assert not page.evaluate("Object.values(localStorage).join('').includes('secret_ft_test')")

            # Phase 3 E2E: project hotword + segment re-transcription in review workbench +
            # usage/cost summary + multi-file batch completion.
            ReviewCore(engine).handle("term_add", {
                "project": "default", "canonical": "邓州", "alias": "登州",
                "kind": "地名", "term_scope": "project",
            })
            loc(".rv-turn [data-retranscribe]").first.click()
            seg_form = loc("#segment-asr-form")
            expect(seg_form).to_be_visible()
            expect(seg_form.locator('[name=mode]')).to_have_value("speakers")
            expect(seg_form).to_contain_text("整段方言第一句")
            seg_form.locator("[data-hw-summary]").click()
            seg_form.locator('input[name="hotword"][value="邓州"]').check()
            seg_form.locator("[name=workspace]").fill("ws-synthetic")
            seg_form.locator("[type=submit]").click()
            expect(seg_form).to_contain_text("附带获准发送的 1 个项目热词")
            expect(seg_form).to_contain_text("预估费用")
            seg_form.locator("[name=key]").fill("secret_seg_test")
            seg_form.locator("[type=submit]").click()
            expect(seg_form).to_contain_text("局部重转含热词：邓州")
            seg_form.locator("[data-apply]").click()
            expect(seg_form).to_have_count(0)
            # Original text preserved while proposal is queued
            expect(loc("#review-segments")).to_contain_text("整段方言第一句")
            expect(loc("#review-queue")).to_contain_text("局部重转含热词：邓州")

            # Phase 4 E2E: multi-model cross-check (Hunyuan + Doubao), punctuation vs substantive
            # diff, scoped assistant review, and manual researcher decision.
            async def mock_hy(wav, sid, skey, *, speakers=False, offset_ms=0, duration_ms=0, transport=None):
                return {
                    "provider": "hunyuan", "label": "混元 Hy ASR 3.0", "model": hunyuan.MODEL,
                    "offset_ms": offset_ms, "duration_ms": duration_ms,
                    "text": "整段方言没有第一句。",
                    "turns": [{"text": "整段方言没有第一句。", "speaker": "混元说话人 0", "start_ms": offset_ms + 100, "end_ms": offset_ms + 2000, "timing": "sentence"}],
                    "usage": {"duration": 2},
                }

            async def mock_db(wav, api_key, *, resource_id=doubao.DEFAULT_RESOURCE_ID, speakers=False, offset_ms=0, duration_ms=0, transport=None):
                return {
                    "provider": "doubao", "label": "豆包录音文件识别 2.0", "model": resource_id,
                    "offset_ms": offset_ms, "duration_ms": duration_ms,
                    "text": "整段方言第一句",
                    "turns": [{"text": "整段方言第一句", "speaker": "", "start_ms": None, "end_ms": None, "timing": "unlocated"}],
                    "usage": {"duration": 2},
                }

            with patch.object(hunyuan, "verify_clip", mock_hy), patch.object(doubao, "verify_clip", mock_db):
                loc(".rv-turn [data-retranscribe]").first.click()
                expect(seg_form).to_be_visible()
                seg_form.locator('[data-seg-tab="crosscheck"]').click()
                seg_form.locator('input[name="provider"][value="hunyuan"]').check()
                seg_form.locator('input[name="provider"][value="doubao"]').check()
                seg_form.locator("[type=submit]").click()
                expect(seg_form).to_contain_text("禁止按模型票数自动改稿")
                seg_form.locator("[name=hunyuan_id]").fill("AKID_E2E_0001")
                seg_form.locator("[name=hunyuan_key]").fill("HY_E2E_SECRET_01")
                seg_form.locator("[name=doubao_key]").fill("DB_E2E_SECRET_01")
                seg_form.locator("[type=submit]").click()
                expect(seg_form).to_contain_text("实质分歧")
                expect(seg_form).to_contain_text("涉及否定词或语气反转")
                expect(seg_form).to_contain_text("仅标点或断句差异")
                expect(seg_form).to_contain_text("无标点原话（已保留）")
                seg_form.locator("[data-assist-preview]").click()
                expect(seg_form).to_contain_text("整段方言没有第一句")
                seg_form.locator("[name=verified_text]").fill("整段方言第一句（回听核实）。")
                seg_form.locator("[data-cc-apply]").click()
                expect(seg_form).to_have_count(0)
                expect(loc("#review-queue")).to_contain_text("1 / 2")
                loc("#review-queue").get_by_role("button", name="下一条").click()
                expect(loc("#review-queue")).to_contain_text("整段方言第一句（回听核实）")
                assert not page.evaluate("Object.values(localStorage).join('').includes('HY_E2E_SECRET_01')")
                assert not page.evaluate("Object.values(localStorage).join('').includes('DB_E2E_SECRET_01')")

            # Open transcription modal: check cost/usage ledger & run 2-file batch
            entry.click()
            expect(form.locator("[data-usage]")).to_be_visible()
            form.locator("[data-usage] summary").click()
            expect(form).to_contain_text("按模型汇总")
            expect(form).to_contain_text("按录音核对")
            assert form.evaluate("f=>f.scrollWidth<=f.clientWidth+1")
            media_b = {"name": "合成访谈B.wav", "mimeType": "audio/wav", "buffer": recording(2, freq=520)}
            media_c = {"name": "合成访谈C.wav", "mimeType": "audio/wav", "buffer": recording(2, freq=620)}
            form.locator("[name=engine]").select_option("flash")
            form.locator("[name=recording]").set_input_files([media_b, media_c])
            expect(form).to_contain_text("已选 2 份录音")
            form.locator("[name=workspace]").fill("ws-synthetic")
            form.locator("[type=submit]").click()
            expect(form).to_contain_text("批量转写 · 2 份录音")
            expect(form).to_contain_text("预估费用")
            form.locator("[name=key]").fill("secret_batch_test")
            form.locator("[type=submit]").click()
            expect(loc("#task-dock")).to_contain_text("批量转写完成，共 2 份")
            assert len(list(engine.config.primary_dir.rglob("*转录稿*.json"))) == 4


def exercise_folder_picker(page, engine, base, requests):
    """Select a folder via the UI, never pass a source path straight to preview."""
    page.goto(base, wait_until="domcontentloaded")
    page.locator("#nav-cleaning").click()
    entry = page.locator("#review-transcribe")
    form = page.locator("#recording-form")
    folder = form.locator("[data-pick-folder]")
    hint = form.locator("[data-file-name]")
    sent = []
    page.on("request", lambda req: sent.append(req.url) if req.method == "POST" and (
        not req.url.startswith(base + "/") or req.url.endswith(("/batch-start", "/start"))) else None)
    for width, height in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size(dict(width=width, height=height))
        entry.click()
        expect(form.locator("[name=recording]")).to_be_visible()
        if width == 1360:
            folder.click()
            expect(form.locator(".field-issue")).to_contain_text("选择文件夹")
        folder.press("Enter")
        expect(hint).to_contain_text("已选文件夹")
        expect(form.locator(".field-issue")).to_have_count(0)
        expect(form.locator("[name=recording]")).to_be_hidden()
        expect(folder).to_be_focused()
        if width == 1360:
            folder.click()  # Cancel a second pick and preserve the original selection.
            expect(folder).to_be_enabled()
            expect(hint).to_contain_text("已选文件夹")
        for preview in (False, True):
            if preview:
                form.locator('[type="submit"]').click()
                expect(form).to_contain_text("批量转写 · 3 份录音（文件夹）")
                expect(form).to_contain_text("第二天/乙.WAV")
                expect(form).to_contain_text("跳过 1 份")
                choices=form.locator("[name=parallelism]")
                expect(choices).to_have_value("1")
                expect(choices.locator("option")).to_have_count(2)
                choices.select_option("2")
                expect(form).to_contain_text("已发请求可能计费")
                expect(form).to_contain_text("预估费用")
            assert form.evaluate("""f=>f.scrollWidth<=f.clientWidth+1 &&
                f.querySelector('[type=submit]').getBoundingClientRect().bottom<=innerHeight"""), width
        form.locator("[data-back]").click()
        expect(hint).to_contain_text("已选文件夹")
        with page.expect_file_chooser() as chooser:
            form.locator("[data-pick-files]").click()
        chooser.value.set_files(dict(name="另选.wav", mimeType="audio/wav", buffer=recording(1)))
        expect(hint).to_contain_text("另选.wav")
        expect(form.locator("[name=recording]")).to_be_visible()
        page.keyboard.press("Escape")
        expect(form).to_be_hidden()
    assert not sent and not requests
    assert not list(engine.config.primary_dir.rglob("*转录稿*.json"))
    print("PASS: recording folder retry, cancel, nested preview and switch to files, no cloud requests")


def run_folder_picker():
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "本机 录音"
        (source / "第二天").mkdir(parents=True)
        (source / "甲.wav").write_bytes(recording(2))
        (source / "第二天" / "乙.WAV").write_bytes(recording(2, freq=520))
        (source / "坏.wav").write_bytes(b"invalid")
        (source / ".隐藏.wav").write_bytes(b"hidden")
        with patch("paper_rag.web_server.pick_local_directory_native", autospec=True,
                   side_effect=[RuntimeError("fixture"), source, None, source, source, source]):
            main(exercise_folder_picker)


def exercise_missing_audio(page, engine, base, requests):
    name = "历史转录稿.json"
    content = recording(2)
    file = engine.config.primary_dir / "default" / name
    file.write_text(json.dumps(dict(
        time_unit="ms", source=dict(audio_sha256=hashlib.sha256(content).hexdigest()),
        sentences=[dict(start_ms=50, end_ms=900, text="历史合成访谈。", speaker="甲")],
    ), ensure_ascii=False), "utf8")
    assert not engine.sync_primary().errors
    loc = page.locator

    def reopen():
        page.goto(base, wait_until="domcontentloaded")
        loc("#nav-cleaning").click()
        if page.viewport_size["width"] == 850:
            loc("#review-files-toggle").click()
        loc(f'#review-files [data-file="{name}"]').click()
        expect(loc(".rv-body").first).to_contain_text("历史合成访谈")

    reopen()
    note = loc("#review-audio-note")
    expect(note).to_contain_text("无需重新转写")
    for width, height in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size(dict(width=width, height=height))
        expect(loc("#review-link-audio")).to_be_visible()
        assert loc("#review-player").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    with page.expect_response("**/api/transcription/bind-audio") as saved:
        loc("#review-audio-file").set_input_files(dict(name="历史录音.wav", mimeType="audio/wav", buffer=content))
    assert saved.value.json()["bound"]
    reopen()
    expect(loc("#review-playback")).to_be_visible()
    with page.expect_response("**/api/transcription/unbind-audio") as removed:
        loc("#review-unlink").click()
    assert removed.value.ok
    reopen()
    expect(loc("#review-link-audio")).to_have_text("关联录音")
    expect(note).not_to_contain_text("未找到对应录音")
    assert not requests
    print("PASS: historical recording association after reload and explicit unlink at four viewport sizes")


def exercise_binding_order(page, engine, base, requests):
    """Use real multipart requests, with an out-of-order arrival and a recoverable local failure."""
    name = "本机关联.txt"
    folder = engine.config.primary_dir / "default"
    (folder / name).write_text("说话人 1 00:00:00\n核对录音。", "utf8")
    assert not engine.sync_primary().errors
    local = "/api/transcription/"
    held, external = [], []
    page.on("request", lambda r: external.append(r.url) if r.method == "POST"
            and not r.url.startswith(base + "/") else None)
    page.route("**" + local + "bind-audio", lambda r: held.append(r))
    loc = page.locator

    def reopen():
        page.goto(base, wait_until="domcontentloaded")
        loc("#nav-cleaning").click()
        loc(f'#review-files [data-file="{name}"]').click()
        expect(loc(".rv-body").first).to_contain_text("核对录音")

    reopen()
    wav = dict(name="本机.wav", mimeType="audio/wav", buffer=recording(2))
    loc("#review-audio-file").set_input_files(wav)
    expect(loc("#review-unlink")).to_be_visible()
    assert len(held) == 1
    with page.expect_response("**" + local + "unbind-audio") as unlink:
        loc("#review-unlink").click()
    assert unlink.value.ok
    with page.expect_response("**" + local + "bind-audio") as late:
        held[0].continue_()
    assert not late.value.ok
    page.unroute("**" + local + "bind-audio")
    reopen()
    expect(loc("#review-link-audio")).to_have_text("关联录音")
    expect(loc("#review-unlink")).to_be_hidden()
    with page.expect_response("**" + local + "bind-audio") as bound:
        loc("#review-audio-file").set_input_files(wav)
    assert bound.value.json()["bound"]
    page.set_viewport_size({"width":850,"height":760})
    page.route("**" + local + "unbind-audio", lambda r: r.fulfill(
        status=503, json={"user_message":"请稍后重试。"}), times=1)
    loc("#review-unlink").click()
    expect(loc("#review-binding-retry")).to_be_visible()
    assert loc("#review-player").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    with page.expect_response("**" + local + "unbind-audio") as retry:
        loc("#review-binding-retry").click()
    assert retry.value.ok
    expect(loc("#review-binding-status")).to_be_hidden()
    page.set_viewport_size({"width":1360,"height":900})
    reopen()
    expect(loc("#review-link-audio")).to_have_text("关联录音")
    assert not external and not requests
    print("PASS: late recording ignored, failed unlink retried, reload detached, no cloud requests")


if __name__=="__main__":
    run_folder_picker()
    main(exercise)
    main(exercise_missing_audio)
    main(exercise_binding_order)
