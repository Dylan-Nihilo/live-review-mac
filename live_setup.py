"""Verify the actual local browser, codec, OCR, speech and chosen model without business data."""
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

import live
from live_analysis import ask, runtime, validate
from process_session import extract_frames, read_frames, speech_model, video_info


def check_media():
    live.media_path()
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        movie = folder / "sample.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=12",
                        "-f","lavfi","-i","sine=frequency=440:sample_rate=16000","-t","3","-c:v","libx264",
                        "-pix_fmt","yuv420p","-c:a","aac",str(movie)],check=True)
        with sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            page = browser.new_page()
            page.goto("about:blank")
            index=folder/"index.html"
            index.write_text('<video autoplay muted loop src="sample.mp4"></video>',encoding="utf8")
            page.goto(index.as_uri())
            page.wait_for_function("document.querySelector('video').currentTime>0",timeout=10000)
            if not page.evaluate("() => typeof document.querySelector('video').captureStream==='function' && MediaRecorder.isTypeSupported('video/webm;codecs=vp8,opus')"):
                raise RuntimeError("当前 Chrome 不支持所需的音画采集")
        frames = folder/"frames"
        frames.mkdir()
        if not video_info(movie)[1] or not read_frames(extract_frames(movie,frames,2,False)):
            raise RuntimeError("FFmpeg 或 OCR 未就绪")
    print("Chrome、音画编解码、抽帧和 OCR 就绪", flush=True)


def check_ai(engine):
    refs = {"C1":[1,"口播转写","本次介绍三年级阅读体验课，赠一本书。"]}
    reply=ask(engine,json.dumps(dict(focus="介绍了什么",evidence=refs),ensure_ascii=False))
    validate(reply,refs)


def setup():
    check_media()
    print("正在准备本地语音模型，首次下载可能需要几分钟。",flush=True)
    speech_model()
    live.main(["init"])
    preference = live.ROOT/"data"/"运行时.txt"
    previous = preference.read_text(encoding="utf8").strip() if preference.exists() else "auto"
    engine=runtime(os.environ.get("LIVE_ENGINE",previous))
    if engine not in ("codex","kimi"):
        raise SystemExit("本机提取已就绪。没有找到 Codex CLI 或 Kimi Code CLI，AI 分析尚未就绪。")
    print(f"使用 {engine} 和一句虚构文字验证报告生成。",flush=True)
    check_ai(engine)
    preference.write_text(engine,encoding="utf8")
    print(f"安装验证完成 · {engine} 可生成带依据的报告 · 没有发起任何直播任务。")


if __name__=="__main__":
    setup()
