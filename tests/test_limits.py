"""เทสต์ limits.py — นับโทเค็นต่อหน้าต่าง + อ่านค่า % ที่ปลั๊กอินเขียน · รัน: python -m unittest discover -s tests"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mod"))
import limits  # noqa: E402
from test_background import iso  # noqa: E402


def asst(ts: float, mid: str, model: str = "claude-opus-5-5", side: bool = False,
         usage: tuple[int, int, int, int] = (1, 10, 100, 5)) -> dict:
    i, cw, cr, o = usage
    return {"type": "assistant", "timestamp": iso(ts), "isSidechain": side,
            "message": {"id": mid, "model": model,
                        "usage": {"input_tokens": i, "cache_creation_input_tokens": cw,
                                  "cache_read_input_tokens": cr, "output_tokens": o}}}


class Tokens(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.path = os.path.join(tempfile.mkdtemp(), "s.jsonl")

    def write(self, rows: list[dict], mode: str = "w", tail: str = "") -> None:
        with open(self.path, mode, encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")
            f.write(tail)

    def test_one_count_per_message_and_skips_synthetic_sidechain_and_old(self):
        t = self.now - 600
        self.write([
            asst(t, "a"), asst(t, "a"),                       # บรรทัดแตกของคำตอบเดียวกัน
            asst(t + 1, "b", model="<synthetic>"),
            asst(t + 2, "c", side=True),                      # transcript หลักรุ่นเก่ามีบรรทัด subagent ปน
            asst(self.now - 9 * 86400, "old"),
            asst(t + 3, "d", model="claude-sonnet-5-5"),
        ])
        cache: dict = {}
        merged = {}
        for k, ms in limits.update_tokens(self.path, cache, side=False, now=self.now)["b"].items():
            merged[k] = ms
        got = limits.tokens_between(merged, self.now - 3600, self.now + 1)
        self.assertEqual(got["total"], 2 * 116)
        self.assertEqual(dict(got["by_model"]), {"opus": 116, "sonnet": 116})

    def test_partial_last_line_waits_and_shrunk_file_restarts(self):
        t = self.now - 60
        self.write([asst(t, "a")], tail='{"type":"assistant","timest')
        cache: dict = {}
        a = limits.update_tokens(self.path, cache, side=False, now=self.now)
        self.assertEqual(sum(sum(r) for ms in a["b"].values() for r in ms.values()), 116)
        with open(self.path, "a", encoding="utf-8") as f:   # เขียนบรรทัดที่ค้างให้จบ (แทนที่ด้วยบรรทัดเต็ม)
            f.truncate(a["offset"])
        self.write([asst(t + 1, "b")], mode="a")
        b = limits.update_tokens(self.path, cache, side=False, now=self.now)
        self.assertEqual(sum(sum(r) for ms in b["b"].values() for r in ms.values()), 232)
        self.write([asst(t, "z")])   # ไฟล์ถูกเขียนใหม่สั้นลง → นับใหม่จากต้น
        c = limits.update_tokens(self.path, cache, side=False, now=self.now)
        self.assertEqual(sum(sum(r) for ms in c["b"].values() for r in ms.values()), 116)

    def test_window_edges(self):
        b = limits.BUCKET
        start = 100 * b
        merged = {str(start - b): {"opus": [1, 0, 0, 0]}, str(start): {"opus": [0, 0, 0, 2]},
                  str(start + 5 * b): {"haiku": [0, 4, 0, 0]}}
        self.assertEqual(limits.tokens_between(merged, start, start + 5 * b)["total"], 2)
        self.assertEqual(limits.tokens_between(merged, start - 1, start + 6 * b)["total"], 7)


class View(unittest.TestCase):
    def reading(self, rows: list[dict]) -> str:
        p = os.path.join(tempfile.mkdtemp(), "_limits.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"at": time.time() * 1000, "rateLimits": rows}, f)
        return p

    def test_current_reading_gives_percent_start_and_elapsed(self):
        now = time.time()
        p = self.reading([{"kind": "five_hour", "percentUsed": 23, "resetsAt": iso(now + 3600)},
                          {"kind": "seven_day", "percentUsed": 55, "resetsAt": iso(now + 4 * 86400)}])
        with mock.patch.object(limits, "LIMITS_FILE", p):
            v = limits.view({}, now)
        five, week = v["windows"]
        self.assertEqual((five["percent"], week["percent"]), (23, 55))
        self.assertAlmostEqual(five["start"], now - 4 * 3600, delta=2)
        self.assertAlmostEqual(five["elapsed"], 0.8, places=2)
        self.assertAlmostEqual(week["elapsed"], 3 / 7, places=2)
        self.assertEqual(five["tokens"]["total"], 0)

    def test_window_that_already_reset_has_no_percent(self):
        now = time.time()
        p = self.reading([{"kind": "five_hour", "percentUsed": 90, "resetsAt": iso(now - 60)},
                          {"kind": "seven_day", "percentUsed": 99, "resetsAt": iso(now - 60)}])
        with mock.patch.object(limits, "LIMITS_FILE", p):
            five, week = limits.view(None, now)["windows"]
        self.assertEqual((five["percent"], week["percent"]), (None, None))
        self.assertIsNone(five["resets_at"])                       # 5 ชม. เริ่มใหม่ตอนข้อความแรก เดาไม่ได้
        self.assertAlmostEqual(week["resets_at"], now - 60 + 7 * 86400, delta=2)
        self.assertNotIn("tokens", five)                           # ยังนับไม่เสร็จรอบแรก

    def test_no_reading_counts_back_over_the_window_length(self):
        now = time.time()
        with mock.patch.object(limits, "LIMITS_FILE", os.path.join(tempfile.mkdtemp(), "none.json")):
            v = limits.view({}, now)
        self.assertEqual([w["percent"] for w in v["windows"]], [None, None])
        self.assertAlmostEqual(v["windows"][1]["start"], now - 7 * 86400, delta=2)
        self.assertIsNone(v["read_at"])

    def test_other_windows_are_passed_through(self):
        now = time.time()
        p = self.reading([{"kind": "spend_limit", "percentUsed": 40}])
        with mock.patch.object(limits, "LIMITS_FILE", p):
            kinds = [w["kind"] for w in limits.view({}, now)["windows"]]
        self.assertEqual(kinds, ["five_hour", "seven_day", "spend_limit"])


if __name__ == "__main__":
    unittest.main()
