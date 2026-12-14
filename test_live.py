"""Focused checks for the shared entry points, safe history and interruption recovery."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
import live
from live_analysis import analyze, render_report, validate


class LiveReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        change = patch.multiple(live, ROOT=root, QUEUE=root/"data"/"单场代看",
                                BOOK=root/"直播任务.xlsx", HOME=root/"代看总览.html")
        change.start()
        self.addCleanup(change.stop)
        live.main(["init"])

    def test_speech_and_workbook_use_same_sheet(self):
        book,sheet=live.workbook()
        sheet.append(["https://live.douyin.com/111",None,15,"赠品"])
        book.save(live.BOOK)
        req=[{"url":"https://live.douyin.com/222","focus":"=不要当公式","minutes":3}]
        (self.root/".venv/bin").mkdir(parents=True)
        (self.root/".venv/bin/python").touch()
        submitted=[]
        with patch("sys.stdin",io.StringIO(json.dumps(req))),patch("live.media_path"),patch("live.run",side_effect=lambda keys,r:submitted.extend(keys) or 0):
            with self.assertRaises(SystemExit):
                live.main(["batch","--engine","off"])
            self.assertEqual(len(live.jobs()),1)
            with self.assertRaises(SystemExit):
                live.main(["sheet","--engine","off"])
            live.main(["sheet","--engine","off"])
        self.assertEqual(len(set(submitted)),2)
        book=load_workbook(live.BOOK)
        self.assertEqual(book.active.max_row,3)
        self.assertEqual(book.active["D3"].data_type,"s")
        self.assertEqual({book.active["G2"].value,book.active["G3"].value},set(submitted))
        with self.assertRaises(ValueError):
            live.register([{"url":"https://live.douyin.com/333"},{"url":"https://not-douyin.invalid"}],"off")
        self.assertEqual(len(live.jobs()),2)

    def test_dead_process_and_no_invented_comparisons(self):
        folder=live.QUEUE/"20261212-99999"
        folder.mkdir()
        live.save(folder,dict(state="代看中",pid=99999999))
        self.assertEqual(live.read_job(folder)["state"],"已中断")
        raw=dict(findings=[dict(text="示例文本",refs=["C1"])],changes=[dict(text="假变化",refs=["C1","H2"])],ideas=[],unknowns=[])
        self.assertFalse(validate(raw,{"C1":1,"H1":2})["changes"])

    def test_history_bound_to_room_slot_product_and_earlier_evidence(self):
        folder=live.QUEUE/"new"
        folder.mkdir()
        data=dict(frames=[],transcript=[dict(start_s=1,text="含一本书")])
        meta=dict(engine="codex",account="示例主播",room="https://live.douyin.com/111",focus="赠品",
                  product="同一款",duration=30,started="2026-12-09T10:00:00+08:00",coverage="完整")
        for i,change in enumerate([{},dict(product="异款"),dict(account="同名店铺"),dict(room="另一间"),
                                   dict(started="2026-12-08T17:00:00+08:00"),dict(started="2026-12-10T10:00:00+08:00")]):
            old=live.QUEUE/f"old{i}"
            (old/"归档").mkdir(parents=True)
            (old/"回放.mp4").touch()
            (old/"任务.json").write_text(json.dumps({**meta,"started":"2026-12-08T10:00:00+08:00",**change}))
            (old/"归档/archive.json").write_text(json.dumps(data))
        answer=dict(findings=[dict(text="<img>",refs=["C1"])],changes=[dict(text="两个时点",refs=["C1","H1"])],ideas=[],unknowns=[])
        with patch("live_analysis.ask",return_value=answer):
            result=analyze(folder,meta,data)
        self.assertEqual(result["history"]["folder"],"old0")
        report=render_report(result,meta)
        self.assertIn("&lt;img&gt;",report)
        self.assertIn("../old0/回放.mp4#t=1",report)
        with patch("live_analysis.ask",side_effect=ValueError("分析失败")):
            self.assertIsNone(analyze(folder,meta,data))
            self.assertIn("未生成 AI 分析",render_report(None,meta))


if __name__=="__main__":
    unittest.main()
