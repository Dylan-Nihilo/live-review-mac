"""One shared Mac queue for conversation and Excel requests. Only submitted rows run."""
import argparse
import fcntl
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, time as clock
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import psutil
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from playwright.sync_api import Error

from live_analysis import runtime
from probe import account_target
from watch_live import ROOT, ZONE, capture, finish, save, segments, start_time

QUEUE = ROOT/"data"/"单场代看"
BOOK = ROOT/"直播任务.xlsx"
HOME = ROOT/"代看总览.html"
COLUMNS = ["直播间或主页链接", "北京时间（留空立即）", "分钟", "关注重点", "主播全名（选填）", "产品与规格（选填）",
           "任务号", "进度", "结果"]
FIELDS = ["url", "start", "minutes", "focus", "name", "product"]
ACTIVE = {"排队中", "等待开始", "等待本场开播", "打开直播间", "代看中", "尝试重连", "等待整理", "整理中", "分析中"}
DEFAULT_FOCUS = "产品策略、变化、营销手段、可借鉴动作及不确定信息"


@contextmanager
def locked(name):
    QUEUE.mkdir(parents=True, exist_ok=True)
    with (QUEUE/name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def owner():
    proc = psutil.Process()
    return {"pid":proc.pid, "born":proc.create_time()}


def alive(job):
    try:
        proc = psutil.Process(job["pid"])
        if "born" in job:
            return proc.create_time() == job["born"] and proc.status()!=psutil.STATUS_ZOMBIE
        return "watch_live.py" in " ".join(proc.cmdline())
    except (KeyError, psutil.Error):
        return False


def read_job(folder):
    job = json.loads((folder/"任务.json").read_text(encoding="utf8"))
    if job["state"] in ACTIVE and not alive(job):
        job.update(state="已中断", reason="任务进程已退出。可尝试恢复已留片段，不会重录。")
    return job


def jobs():
    return {p.parent.name:read_job(p.parent) for p in sorted(QUEUE.glob("*/任务.json"))}


def normalize(entry, now):
    raw = entry.get("url")
    if not isinstance(raw,str) or not raw.strip():
        raise ValueError("缺少直播入口")
    if len(re.findall(r"https?://", raw.replace(r"\://","://"))) > 1:
        raise ValueError("每行只放一个直播入口")
    target,_ = account_target(raw)
    value = entry.get("start")
    if isinstance(value, clock):
        value = value.strftime("%H:%M")
    if isinstance(value,datetime):
        value = value.strftime("%Y-%m-%dT%H:%M")
    start = str(value or "").strip().replace(" ","T")
    if start in ("立即","现在"):
        start = ""
    when = start_time(start, now)
    duration = entry.get("minutes")
    minutes = 30 if duration in (None, "") else float(duration)
    if not math.isfinite(minutes) or minutes<=0 or minutes*60000 > 2147483647:
        raise ValueError("请填写有效的代看分钟数")
    if start and when + timedelta(minutes=minutes) <= now:
        raise ValueError("指定时段已过")
    return dict(target=target, scheduled=when.isoformat(timespec="seconds"), timed=bool(start),
                requested=round(minutes*60,2), focus=str(entry.get("focus") or DEFAULT_FOCUS).strip(),
                expected=str(entry.get("name") or "").strip(), product=str(entry.get("product") or "").strip())


def workbook():
    if BOOK.is_file():
        book = load_workbook(BOOK)
        if "直播任务" not in book.sheetnames or [c.value for c in book["直播任务"][1]][:9] != COLUMNS:
            raise ValueError("任务表头已改变，请保留原表并恢复模板列名")
        return book,book["直播任务"]
    book = Workbook()
    sheet = book.active
    sheet.title = "直播任务"
    sheet.append(COLUMNS)
    sheet.freeze_panes="B2"
    sheet.row_dimensions[1].height=32
    for i,w in enumerate([41,29,10,44,26,26,27,28,18],1):
        sheet.column_dimensions[get_column_letter(i)].width=w
        c=sheet.cell(1,i)
        c.fill=PatternFill("solid",fgColor="215749" if i<=6 else "53665F")
        c.font=Font(color="FFFFFF",bold=True)
        c.alignment=Alignment(vertical="center",horizontal="center")
    how=book.create_sheet("填写说明")
    how.column_dimensions["A"].width=115
    for text in ["一行一场。前六列可填，后三列由系统登记。只填链接就会立即看 30 分钟。",
                 "开始可填 10:00 或 2026-12-25 10:00，按北京时间。分钟填数字。",
                 "主播全名会做严格比对，不确定就留空。产品标记建议填写准确版本和年级，便于历史对齐。",
                 "保存并关闭后说“提交表格里的新场次”，或双击 提交直播任务.command。已经有任务号的行不再提交。",
                 "已提交的行只作记录，修改它不会改动已登记任务。进度与证据见同目录的 代看总览.html。",
                 "仅使用有权留存的内容。AI 运行时将处理所选关注点及转写、识别文字与历史摘录，可能使用云端和额度。"]:
        how.append([text])
    return book,sheet


def write_cell(sheet,r,c,value):
    cell=sheet.cell(r,c)
    cell.value=value
    if isinstance(value,str):
        cell.data_type="s"
    cell.alignment=Alignment(vertical="center",wrap_text=True)
    return cell


def store_book(book):
    if (BOOK.parent/("~$"+BOOK.name)).exists():
        raise ValueError("请先保存并关闭直播任务表")
    with NamedTemporaryFile(dir=BOOK.parent,suffix=".xlsx",delete=False) as f:
        tmp=Path(f.name)
    try:
        book.save(tmp)
        tmp.replace(BOOK)
    finally:
        tmp.unlink(missing_ok=True)


def register(entries, engine):
    """Validate the entire submission before reserving IDs. Speech never submits unrelated drafts."""
    with locked("登记.lock"):
        book,sheet=workbook()
        now=datetime.now(ZONE)
        if entries is None:
            entries=[]
            for r in range(2,sheet.max_row+1):
                cells=sheet[r][:6]
                if sheet.cell(r,7).value or all(c.value is None for c in cells):
                    continue
                if any(c.data_type=="f" for c in cells):
                    raise ValueError(f"第 {r} 行含公式，请粘贴纯文本或数值")
                entries.append((r,dict(zip(FIELDS,[c.value for c in cells]))))
        else:
            entries=[(sheet.max_row+i,d) for i,d in enumerate(entries,1)]
        prior=jobs()
        pending={}
        for r,entry in entries:
            try:
                if not isinstance(entry,dict) or set(entry)-set(FIELDS):
                    raise ValueError("仅支持 url、start、minutes、focus、name、product")
                job=normalize(entry,now)
            except (ValueError,TypeError) as exc:
                raise ValueError(f"第 {r} 行，{exc}") from exc
            for key,old in {**prior,**pending}.items():
                if old["target"]!=job["target"]:
                    continue
                if old["scheduled"]==job["scheduled"] or (not job["timed"] and old["state"] in ACTIVE
                        and not old.get("timed",True)):
                    raise ValueError(f"第 {r} 行与已有任务 {key} 重复，本批未提交")
            uid=f"{now:%Y%m%d}-{uuid4().hex[:10]}"
            job.update(engine=engine,state="排队中",**owner())
            pending[uid]=job
            sheet.row_dimensions[r].height=48
            for col,val in enumerate([job["target"],job["scheduled"][:16].replace("T"," "),job["requested"]/60,
                                      job["focus"],job["expected"],job["product"],uid,"已登记"],1):
                write_cell(sheet,r,col,val)
            link=write_cell(sheet,r,9,"查看进度")
            link.hyperlink=HOME.name
            link.style="Hyperlink"
        if not pending:
            return []
        if (BOOK.parent/("~$"+BOOK.name)).exists():
            raise ValueError("请先保存并关闭直播任务表")
        made=[]
        try:
            for key,job in pending.items():
                dest=QUEUE/key
                dest.mkdir()
                made.append(dest)
                save(dest,job)
            store_book(book)
        except Exception:
            for dest in made:
                (dest/"任务.json").unlink(missing_ok=True)
                dest.rmdir()
            raise
        return list(pending)


def refresh(sync=False):
    with locked("登记.lock"):
        alljobs=jobs()
        if sync and BOOK.exists() and not (BOOK.parent/("~$"+BOOK.name)).exists():
            book,sheet=workbook()
            for r in range(2,sheet.max_row+1):
                uid=sheet.cell(r,7).value
                if uid not in alljobs:
                    continue
                job=alljobs[uid]
                write_cell(sheet,r,8,job["state"])
                report=QUEUE/uid/"代看结果.html"
                if report.exists():
                    cell=write_cell(sheet,r,9,"阅读报告")
                    cell.hyperlink=str(report.relative_to(ROOT))
                    cell.style="Hyperlink"
            store_book(book)
        cards=[]
        for key,j in sorted(alljobs.items(),key=lambda v:v[1]["scheduled"],reverse=True):
            folder=QUEUE/key
            report=folder/"代看结果.html"
            link=f'<a href="{html.escape(str(report.relative_to(ROOT)))}">阅读分析与回放 ↗</a>' if report.is_file() else ""
            name=j.get("account") or j.get("expected") or j["target"]
            note=j.get("reason") or j.get("ai_error") or j.get("shelf","")
            timing=f'计划 {j["requested"]/60:g} 分钟'
            if "duration" in j:
                timing+=f' · 实录 {j["duration"]} 秒'
            cards.append(f"""<article><small>{html.escape(j["scheduled"][:16].replace("T"," "))}　{timing}　{html.escape(key)}</small>
            <h2>{html.escape(name)}　<span>{html.escape(j["state"])}</span></h2>
            <p>{html.escape(j.get("product",""))}　{html.escape(j.get("focus",""))}</p>
            <p>{html.escape(note)}</p>{link}</article>""")
        auto=""
        if any(j["state"] in ACTIVE for j in alljobs.values()):
            auto=f"""<meta http-equiv="refresh" content="10">
            <script>addEventListener('DOMContentLoaded',()=>{{
              if(Date.now()-{int(time.time()*1000)}>90000)
                document.getElementById('watch').textContent='进度未刷新，请让 Codex 检查进程，勿重复提交。'
            }})</script>"""
        page=f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">{auto}
        <meta name="viewport" content="width=device-width, initial-scale=1"><title>直播代看 · 任务与报告</title>
        <style>body{{margin:5vh auto;padding:0 6%;max-width:940px;background:#faf8ee;color:#183f36;font:16px/1.65 "PingFang SC",sans-serif}}
        h1,h2{{font-family:"Songti SC",serif;margin:.4em 0}}a,span{{color:#a34124;font-weight:bold}}small{{color:#52665d}}
        article{{border-top:1px solid #cad3c4;padding:18px 0;overflow-wrap:anywhere}}p{{margin:.35em 0}}</style>
        <h1>直播代看</h1><p>北京时间 · {datetime.now(ZONE):%m-%d %H:%M:%S} 更新　<a href="{BOOK.name}">直播任务表</a></p>
        <p id="watch">这里只显示已提交的场次。点击报告中的时间即可回听。</p>
        {''.join(cards) or '<p>还没有提交场次。可直接告诉 Codex 直播间链接、时间与关注重点。</p>'}</html>"""
        tmp=HOME.with_suffix(".tmp")
        tmp.write_text(page,encoding="utf8")
        tmp.replace(HOME)
        return alljobs


def run_one(key, repair=False):
    folder=QUEUE/key
    job=read_job(folder)
    try:
        if not repair:
            job["state"]="等待开始"
            save(folder,job)
            try:
                capture(folder,job)
            except (Error,ValueError,OSError,subprocess.SubprocessError) as exc:
                if not segments(folder):
                    raise
                job["stop"]="页面或录制中断，已保留可读片段"
                job["gap"]=job["stop"]
        job.setdefault("stop","从已中断的片段恢复")
        job["state"]="等待整理"
        save(folder,job)
        with locked("分析.lock"):
            finish(folder,job)
    except Exception as exc:
        job.update(state="未完成",reason=str(exc) if type(exc) is ValueError else
                   f"{job['state']}失败（{type(exc).__name__}），检查 Chrome、原始片段及处理日志")
        save(folder,job)
    return job["state"]


def run(keys,repair=False):
    mine=owner()
    for key in keys:
        j=read_job(QUEUE/key)
        j.update(mine)
        save(QUEUE/key,j)
    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        synced = 0
        futures=[pool.submit(run_one,k,repair) for k in keys]
        while True:
            count=sum(f.done() for f in futures)
            if count==len(futures):
                break
            refresh(sync=count!=synced)
            synced=count
            time.sleep(3)
    for future in futures:
        future.result()
    final = refresh(sync=True)
    return int(any(final[k]["state"] == "未完成" or
                   (final[k].get("ai_error") and final[k]["engine"] != "off") for k in keys))


def media_path():
    if shutil.which("ffmpeg"):
        check = subprocess.run(["ffmpeg", "-hide_banner", "-h", "full"], capture_output=True)
        if b"stats_mux_pre" in check.stdout + check.stderr:
            return
    from imageio_ffmpeg import get_ffmpeg_exe
    directory = ROOT/"data"/"media-bin"
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory/"ffmpeg"
    if not binary.exists():
        if binary.is_symlink():
            binary.unlink()
        binary.symlink_to(get_ffmpeg_exe())
    os.environ["PATH"] = str(directory) + os.pathsep + os.environ["PATH"]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    for mode in ("init","status","sheet","add","batch","recover","_work"):
        cmd=sub.add_parser(mode)
        cmd.add_argument("--open",action="store_true")
        if mode=="add":
            cmd.add_argument("url")
            for k in FIELDS[1:]:
                cmd.add_argument("--"+k)
        if mode in ("recover","_work"):
            cmd.add_argument("ids",nargs="+")
        if mode=="_work":
            cmd.add_argument("--repair",action="store_true")
        if mode in ("add","batch","sheet","recover"):
            cmd.add_argument("--engine",choices=["auto","codex","kimi","off"],default="auto")
            cmd.add_argument("--background",action="store_true")
    args=parser.parse_args(argv)
    try:
        if args.command=="init":
            with locked("登记.lock"):
                if not BOOK.exists():
                    store_book(workbook()[0])
            refresh()
            print(BOOK)
            return
        if args.command=="status":
            for key,j in refresh(sync=True).items():
                print(key,j["state"],j.get("reason") or j.get("ai_error",""))
            print(HOME)
            return
        media_path()
        if not (ROOT/".venv/bin/python").is_file():
            raise ValueError("请先运行首次配置")
        repair=args.command=="recover"
        if args.command=="_work":
            keys=args.ids
            repair=args.repair
        else:
            preference=ROOT/"data"/"运行时.txt"
            choice = preference.read_text(encoding="utf8").strip() if args.engine=="auto" and preference.exists() else args.engine
            engine=runtime(choice)
            if engine=="missing":
                raise ValueError("未找到 Codex 或 Kimi，请让 Codex 重新检查配置")
            if repair:
                keys=list(dict.fromkeys(args.ids))
                with locked("登记.lock"):
                    saved=jobs()
                    for k in keys:
                        if k not in saved or saved[k]["state"] in ACTIVE:
                            raise ValueError("任务不存在或仍在执行")
                        if not (segments(QUEUE/k) or (QUEUE/k/"回放.mp4").is_file()):
                            raise ValueError(f"{k} 没有可恢复的片段")
                    for k in keys:
                        j=saved[k]
                        j.pop("reason",None)
                        j.update(engine=engine,state="排队中",**owner())
                        j.setdefault("focus",DEFAULT_FOCUS)
                        save(QUEUE/k,j)
            else:
                entries=None
                if args.command=="batch":
                    entries=json.load(sys.stdin)
                    if not isinstance(entries,list) or not entries:
                        raise ValueError("请提供非空的任务数组")
                if args.command=="add":
                    entries=[{k:getattr(args,k) for k in FIELDS}]
                keys=register(entries,engine)
            refresh()
            if not keys:
                print("没有新增场次，已登记行不会重复执行。", HOME)
                if args.open:
                    subprocess.run(["open",str(HOME)],check=True)
                return
            if args.background:
                with (QUEUE/"后台.log").open("a") as log:
                    proc=subprocess.Popen(["/usr/bin/caffeinate","-i",sys.executable,str(ROOT/"live.py"),"_work",
                                           *keys,*(["--repair"] if repair else [])],cwd=ROOT,start_new_session=True,
                                          stdin=subprocess.DEVNULL,stdout=log,stderr=log)
                    for _ in range(100):
                        if all(read_job(QUEUE/k)["pid"] != os.getpid() for k in keys):
                            break
                        if proc.poll() is not None:
                            raise ValueError("后台进程未就绪，请核查 data/单场代看/后台.log")
                        time.sleep(.1)
                    else:
                        raise ValueError("未收到后台回执，请核对状态，避免重复提交")
                    print("已提交",*keys,"后台进程",proc.pid,HOME)
                if args.open:
                    subprocess.run(["open",str(HOME)],check=True)
                return
        if any(not re.fullmatch(r"[0-9a-f-]+",k) for k in keys):
            raise ValueError("任务号不正确")
        code=run(keys,repair)
        print(HOME)
        if args.open:
            result=QUEUE/keys[0]/"代看结果.html"
            subprocess.run(["open",str(result if len(keys)==1 and result.is_file() else HOME)],check=True)
        raise SystemExit(code)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1,f"{exc}\n")


if __name__=="__main__":
    main()
