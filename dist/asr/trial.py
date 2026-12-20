"""Independent development preview. No desktop registration or default port."""
import fcntl, os, socket, sys, threading, time, urllib.request, webbrowser
from pathlib import Path
import uvicorn
from paper_rag.config import load_config
from paper_rag.web_server import create_app

trial = (Path.cwd()/"dist"/"asr-trial").resolve()
lock = (trial/"preview.lock").open("w")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit("隔离试用已打开。请返回原窗口，或先停止上一次试用。")
cfg = load_config(os.environ["PAPER_RAG_CONFIG"])
if not all(p.resolve().is_relative_to(trial) for p in (cfg.primary_dir,cfg.theory_dir,cfg.index_dir)):
    raise SystemExit("试用库位置已改变。为保护日常资料，未启动。")
cfg.ensure_directories()
(cfg.primary_dir/"转写试用"/"01_访谈转录").mkdir(parents=True,exist_ok=True)
app = create_app(config=cfg,privacy_root_override=trial/"privacy")
sock = socket.socket()
sock.bind(("127.0.0.1",0))
url = "http://127.0.0.1:%d/" % sock.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(app,log_level="warning",access_log=False))
verified = []
def ready():
    for _ in range(200):
        if server.started:
            break
        time.sleep(.05)
    if "--check" in sys.argv:
        try:
            get = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
            assert b'review-transcribe' in get(url,timeout=5).read()
            assert "转写试用" in get(url+"api/overview",timeout=30).read().decode()
            assert b'TranscriptionUI' in get(url+"assets/transcription.js",timeout=5).read()
            verified.append(True)
        finally:
            server.should_exit=True
        return
    print("语音转写隔离试用已打开",url,flush=True)
    print("进入「一手资料清洗 → 录音转写」。确认后会发送录音，可能计费。",flush=True)
    print("试用资料保存在本机", cfg.primary_dir, flush=True)
    print("完成后在此按 Control + C 停止。",flush=True)
    webbrowser.open(url+"#transcription")
thread = threading.Thread(target=ready,daemon=True)
thread.start()
server.run(sockets=[sock])
if "--check" in sys.argv:
    assert verified, "试用库启动校验失败"
    print("Isolated preview smoke passed")
