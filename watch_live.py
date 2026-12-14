"""代看指定的一场抖音直播，保存本机回放和带时间的要点。"""
import base64
import html
import json
import math
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError as BrowserTimeout, sync_playwright

from zoneinfo import ZoneInfo
from probe import DOM, PLAYER, assess, read_page, read_shelf
from process_session import video_info
from live_analysis import analyze, render_report

ROOT = Path(__file__).resolve().parent
ZONE = ZoneInfo("Asia/Shanghai")

# Read only the playing element, never system audio, the microphone or other tabs.
RECORDER = """([selector, ms]) => {
  const video = [...document.querySelectorAll(':is('+selector+') video')]
    .find(v=>v.getClientRects().length && v.videoWidth && !v.paused && v.readyState>=2);
  if (!video) throw Error('播放器还没有可看的画面');
  const stream = video.captureStream();
  const recorder = new MediaRecorder(stream, {mimeType:'video/webm;codecs=vp8,opus',videoBitsPerSecond:900000});
  const state = {chunks:[], done:false, reason:''};
  const finish = reason => {
    if (recorder.state!=='inactive') { state.reason=reason; recorder.stop(); }
  };
  const room = location.pathname;
  let last=video.currentTime, stalled=0;
  const check=setInterval(()=>{
    if (location.pathname!==room || !video.isConnected || video.ended) finish('播放器已结束或离开本场');
    stalled = last===video.currentTime ? stalled+1 : 0;
    last=video.currentTime;
    if(stalled>=10) finish('播放器停止推进');
  },1000);
  const timer=setTimeout(()=>finish('到达结束时间'),ms);
  recorder.ondataavailable=e=>{if(e.data.size) state.chunks.push(e.data)};
  recorder.onerror=()=>{state.reason='浏览器录制中断'};
  recorder.onstop=()=>{
    clearTimeout(timer);clearInterval(check);state.done=true;
    stream.getTracks().forEach(track=>track.stop());
  };
  recorder.start(2000);
  return state;
}"""

DRAIN = """async state=>{
  const blob=new Blob(state.chunks.splice(0));
  const done=state.done, reason=state.reason;
  if (!blob.size) return {done,reason,data:''};
  const reader=new FileReader();
  const data=await new Promise((resolve,reject)=>{
    reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;
    reader.readAsDataURL(blob);
  });
  return {done,reason,data};
}"""


def start_time(value, now):
    if not value:
        return now
    if re.fullmatch(r'\d{1,2}:\d{2}', value):
        value = f"{now.date()}T{value.zfill(5)}"
    start = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=ZONE)
    if start < now.replace(second=0, microsecond=0):
        raise ValueError("请填写尚未过去的北京时间 HH:MM 或 YYYY-MM-DDTHH:MM，立即开始请留空")
    return start


def collect(page, folder, seconds, status):
    # Stream copy into independently recoverable segments. Avoid holding a long recording in RAM.
    dest = folder / f"段-{status.get('attempt', 0):02d}-%05d.mkv"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-c", "copy", "-f", "segment",
           "-segment_time", "300", "-reset_timestamps", "1", str(dest)]
    handle = page.evaluate_handle(RECORDER, [PLAYER, round(seconds * 1000)])
    deadline = time.monotonic() + seconds + 10
    heartbeat = time.monotonic()
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as mux:
        while time.monotonic() < deadline:
            page.wait_for_timeout(1000)
            part = handle.evaluate(DRAIN)
            if part["data"]:
                mux.stdin.write(base64.b64decode(part["data"], validate=True))
                mux.stdin.flush()
            if time.monotonic() - heartbeat >= 20:
                save(folder, status)
                heartbeat = time.monotonic()
            if part["done"]:
                return part["reason"] or "音画轨道提前结束"
    return "录制超时"


def watch(folder, url, expected, seconds, until, status):
    with sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
        page = browser.new_page(viewport={"width":1280,"height":820}, locale="zh-CN")
        grace = min(until, datetime.now(ZONE) + timedelta(minutes=5)) if until else None
        while True:
            result = read_page(page, url, open_shelf=False)
            snap = page.evaluate(DOM)
            state, note = assess(page.url, snap)
            room = urlsplit(page.url).hostname == "live.douyin.com"
            if room and result.evidence.rstrip("/") != page.url.split("?")[0].rstrip("/"):
                raise ValueError(result.note)
            if room and state == "unknown" and not snap["liveVideo"] and not snap["dialogs"] and snap["nickname"]:
                try:
                    page.wait_for_function("selector => [...document.querySelectorAll(':is('+selector+') video')].some(v => !v.paused && v.currentTime>0 && v.videoWidth)", arg=PLAYER, timeout=6000)
                except BrowserTimeout:
                    pass
                snap = page.evaluate(DOM)
                state, note = assess(page.url, snap)
            if room and state == "live" and snap["liveVideo"]:
                break
            # A scheduled room may open a little late. Never retry an access challenge.
            if (not grace or datetime.now(ZONE) + timedelta(seconds=60) >= grace
                    or not (state == "offline" or note == "账号页面没有明确的直播状态提示。")
                    or "验证码" in snap["title"]):
                raise ValueError(result.note if not room else note)
            status["state"] = "等待本场开播"
            save(folder, status)
            time.sleep(60)
        nickname = snap["nickname"]
        if expected and expected != nickname:
            raise ValueError("主播名与指定账号不一致，本次未录制")
        if status.get("room") and status["room"] != page.url.split("?")[0]:
            raise ValueError("重连时直播间变更，已停止")
        if result.picture and not (folder/"首屏.jpg").exists():
            (folder/"首屏.jpg").write_bytes(result.picture)
        now = datetime.now(ZONE)
        seconds = (until-now).total_seconds() if until else seconds
        if seconds <= 0:
            raise ValueError("指定时段已过，没有补录其他时段")
        status.update(account=nickname, room=page.url.split("?")[0], started=status.get("started") or now.isoformat(timespec="seconds"),
                      metrics=snap["metrics"], state="代看中")
        save(folder,status)
        try:
            status["stop"] = collect(page, folder, seconds, status)
            if page.url.split("?")[0] == status["room"] and not result.items:
                read_shelf(page,result)
            status["items"] = result.items
            status["shelf"] = ("商品面板要求登录" if "要求登录" in result.note else
                               "只记录可见商品" if result.items else "未取得可核实的商品卡")
        except Error:
            if not any(folder.glob("段-*.mkv")):
                raise
            status.setdefault("stop","页面中断，保留已录片段")


def save(folder,status):
    status["updated"] = datetime.now(ZONE).isoformat(timespec="seconds")
    path = folder/"任务.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(path)
    print(status["state"], folder, flush=True)


def capture(folder, status):
    scheduled = datetime.fromisoformat(status["scheduled"])
    until = scheduled + timedelta(seconds=status["requested"]) if status["timed"] else None
    time.sleep(max(0, (scheduled - datetime.now(ZONE)).total_seconds()))
    if until and datetime.now(ZONE) >= until:
        raise ValueError("已错过指定时段，未启动录制")
    for attempt in range(2):
        status.update(state="打开直播间" if not attempt else "尝试重连", attempt=attempt)
        save(folder, status)
        watch(folder, status["target"], status.get("account") or status.get("expected"),
              status["requested"], until, status)
        if status["stop"] not in ("播放器停止推进", "页面中断，保留已录片段", "音画轨道提前结束"):
            break
        if not until:
            until = datetime.fromisoformat(status["started"]) + timedelta(seconds=status["requested"])
        if datetime.now(ZONE) + timedelta(seconds=15) >= until:
            break
        status["gap"] = status["stop"]


def segments(folder):
    return sorted(p for p in folder.glob("段-*.mkv") if re.fullmatch(r"段-\d+-\d+\.mkv",p.name)) + list(folder.glob("原始片段.webm"))


def finish(folder, status):
    video = folder / "回放.mp4"
    status["state"] = "整理中"
    save(folder, status)
    if not video.is_file():
        parts = [p for p in segments(folder) if p.stat().st_size]
        if not parts:
            raise ValueError("未留下可用片段")
        listing = folder/"片段清单.txt"
        listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf8")
        tmp = folder/"转码中.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                        "-i", str(listing), "-c:v", "libx264", "-preset", "veryfast", "-threads", "3",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(tmp)], check=True)
        duration, audio = video_info(tmp)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("没有有效时长，保留原始片段")
        tmp.replace(video)
    duration, audio = video_info(video)
    complete = (status.get("stop") == "到达结束时间" and not status.get("gap")
                and duration + 2 >= status["requested"])
    status.update(duration=round(duration, 1), audio=audio, coverage="完整" if complete else "部分时段")
    archive = folder/"归档"
    if not (archive/"archive.json").exists():
        with (folder/"处理日志.txt").open("a") as log:
            subprocess.run([str(ROOT/".venv/bin/python"), str(ROOT/"process_session.py"), str(video),
                            str(archive), "--every", "20", "--hotwords", status.get("account","")],
                           stdout=log, stderr=subprocess.STDOUT, check=True)
    data = json.loads((archive/"archive.json").read_text(encoding="utf-8"))
    status.update(sentences=len(data["transcript"]), frames=len(data["frames"]), state="分析中")
    save(folder, status)
    report = analyze(folder, status, data)
    status["state"] = "已完成" if complete else "仅覆盖部分时段"
    if not report:
        status["state"] += " · 仅素材"
    if not audio:
        status["state"] += " · 无音轨"
    write_brief(folder, status, data, report)
    save(folder, status)


TOPICS = {"价格与优惠":r"价格|到手价|元|块钱|满减|优惠|领券|折扣|减免|便宜|满.{1,6}减|[¥￥]",
          "赠品与教材":"赠|送|包邮|教材|纸质|资料|书包|读物",
          "内容与适用年级":"年级|适合|阅读|精读|课时|课次|作文|讲义|课程",
          "开课与售后":"开课|开通|上课|退|有效期|核销|收货|发货|地址|短信"}


def write_brief(folder,status,data,report=None):
    esc=html.escape
    def jump(sec):
        return f'<button data-sec="{float(sec)}">{int(sec)//60:02}:{int(sec)%60:02}</button>'
    def line(row):
        return f'<p>{jump(row["start_s"])} {esc(row["text"])}</p>'
    transcript=data["transcript"]
    highlights=[]
    for title,pattern in TOPICS.items():
        rows=[r for r in transcript if re.search(pattern,r["text"])]
        if rows:
            highlights.append(f'<h3>{title} · {len(rows)} 处</h3>')
            highlights.extend(line(row) for row in rows[:4])
    visual=[]
    seen=set()
    for frame in data["frames"]:
        matches=[word["text"] for word in frame["ocr"] if word["score"] >= 0.95
                 and word["text"] not in seen and re.search(r"满.{1,6}减|[¥￥]|折扣|券后|赠|包邮|纸质|手册|教材|书包|[0-9][册本讲]|核销|试听|售后|退费|开课", word["text"])]
        seen.update(matches)
        if matches:
            visual.append(f'<p>{jump(frame["at_s"])} {esc(" · ".join(matches)[:160])}</p>')
    frames=''.join(f'<figure><a href="归档/frames/{f["frame"]}"><img loading="lazy" src="归档/frames/{f["frame"]}" alt="直播画面"></a>'
                   f'<figcaption>{jump(f["at_s"])} {esc(" · ".join(f["new_text"])[:110])}</figcaption></figure>' for f in data["frames"])
    items=''.join(f'<p>{esc(item["name"])} · {esc(item["product_id"])}</p>' for item in status.get("items",[]))
    screen='<a href="首屏.jpg">查看直播首屏</a>' if (folder/"首屏.jpg").exists() else ''
    poster=f'poster="归档/frames/{data["frames"][0]["frame"]}"' if data["frames"] else ""
    page=f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>代看记录 · {esc(status['account'])}</title>
<style>body{{max-width:1080px;margin:24px auto;padding:0 5%;background:#faf8ee;color:#183f36;font:16px/1.65 "PingFang SC",sans-serif}}
main{{display:grid;grid-template-columns:minmax(240px,35%) 1fr;gap:5%}}video{{width:100%;max-height:70vh;background:#152923;position:sticky;top:18px}}
.source{{background:#ebf0e4;padding:10px 14px;margin:10px 0;font-size:.9em;overflow-wrap:anywhere}}section{{min-width:0;overflow-wrap:anywhere}}h1,h2{{font-family:"Songti SC",serif}}h3{{color:#943a1b}}p{{margin:8px 0}}a,summary{{color:#205c48;cursor:pointer}}
button{{background:#1e5746;color:#fffbed;border:0;padding:6px 10px;border-radius:5px;cursor:pointer}}figure{{margin:10px 0;display:flex;align-items:center;gap:12px}}img{{width:108px}}summary{{margin-top:22px;font-weight:bold}}
@media(max-width:680px){{main{{display:block}}video{{max-height:32vh;top:0}}}}</style>
<p>直播复盘　／　单场代看　·　{status['state']}</p><h1>{esc(status['account'])}</h1>
<p>北京时间 {status['started'][:19].replace('T',' ')} 起 · 实录 {status["duration"]} 秒 / 计划 {status['requested']:g} 秒 · {esc(status['stop'])}　{screen}</p>
<main><video {poster} controls playsinline preload="metadata" src="回放.mp4"></video><section>
{render_report(report,status)}
<h2>画面上的卖点与优惠</h2><p>从画面识别的文字，实际价格和适用规格以商品页为准。</p>
{''.join(visual[:4]) or '未识别到有关文字。'}
<h2>口播重点</h2><p>按关键词摘录，每类先看前四处。点时间回听前后文，数字和适用条件请结合原画面核对。</p>
{''.join(highlights) or ('未识别到可用口播，请查看画面。' if not transcript else '未匹配到重点词，可展开逐字稿。')}
<h2>商品卡</h2>{esc(status.get('shelf','未核对'))}{items}
<details><summary>全部口播 · {len(transcript)} 句</summary>{''.join(map(line,transcript))}</details>
<details open><summary>画面与新出现的文字 · {len(data['frames'])} 帧</summary>{frames}</details>
</section></main><script>const player=document.querySelector('video');document.addEventListener('click',e=>{{
if(e.target.matches('button')){{player.currentTime=Math.max(0,Number(e.target.dataset.sec)-1);player.play()}}
}})</script></html>"""
    tmp = folder/"结果.tmp"
    tmp.write_text(page,encoding="utf-8")
    tmp.replace(folder/"代看结果.html")


if __name__ == "__main__":
    from live import main
    import sys
    main(["add", *sys.argv[1:]])
