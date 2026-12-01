"""เทสต์ตัวติดตามงานเบื้องหลังใน collect.py — รัน: python -m unittest discover -s tests

บทสนทนาจำลองทุกทางที่ข้อความ "งานจบ" มาถึงได้ (ดูหัวข้อ "งานเบื้องหลัง" ใน mod/collect.py)
"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mod"))
import collect  # noqa: E402


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def bash_start(tid: str, cmd: str, ts: float, tu: str) -> list[dict]:
    return [
        {"type": "assistant", "timestamp": iso(ts), "message": {"id": f"m-{tu}", "content": [
            {"type": "tool_use", "id": tu, "name": "Bash", "input": {"command": cmd, "run_in_background": True}}]}},
        {"type": "user", "timestamp": iso(ts), "toolUseResult": {"backgroundTaskId": tid, "stdout": ""},
         "message": {"content": [{"type": "tool_result", "tool_use_id": tu, "content": f"Command running in background with ID: {tid}."}]}},
    ]


def agent_start(aid: str, desc: str, ts: float) -> list[dict]:
    return [{"type": "user", "timestamp": iso(ts),
             "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": aid, "description": desc},
             "message": {"content": [{"type": "tool_result", "tool_use_id": f"tu-{aid}", "content": "Async agent launched"}]}}]


def note(tid: str) -> str:
    return f"<task-notification>\n<task-id>{tid}</task-id>\n<status>completed</status>\n</task-notification>"


class Background(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s1.jsonl")
        self.now = time.time()

    def write(self, rows: list[dict], append: bool = False) -> None:
        with open(self.path, "a" if append else "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def agent_file(self, aid: str, age: float) -> None:
        d = os.path.join(self.dir, "s1", "subagents")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"agent-{aid}.jsonl")
        open(p, "w").close()
        os.utime(p, (self.now - age, self.now - age))

    def view(self, cache: dict | None = None, turn_end: float | None = None) -> dict:
        cache = {} if cache is None else cache
        return collect.background_view(self.path, collect.update_bg(self.path, cache),
                                       self.now - 600 if turn_end is None else turn_end)

    def test_running_agent_and_command_count(self):
        t = self.now - 300
        self.write(agent_start("a1", "ตรวจภาพ", t) + bash_start("b1", "bash make.sh", t, "tu1"))
        self.agent_file("a1", 20)
        v = self.view()
        self.assertEqual((v["agents"], v["commands"], v["servers"]), (1, 1, 0))
        self.assertIn("ตรวจภาพ", v["labels"])

    def test_every_completion_route_closes_the_task(self):
        t = self.now - 300
        rows = agent_start("a1", "x", t) + agent_start("a2", "y", t) + bash_start("b1", "bash make.sh", t, "tu1")
        rows += bash_start("b2", "python render.py", t, "tu2")
        rows += [
            {"type": "user", "timestamp": iso(t + 10), "origin": {"kind": "task-notification"},
             "message": {"content": note("a1")}},
            {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(t + 11), "content": note("a2")},
            {"type": "attachment", "timestamp": iso(t + 12),
             "attachment": {"type": "queued_command", "prompt": note("b1"), "commandMode": "task-notification"}},
            {"type": "assistant", "timestamp": iso(t + 13), "message": {"id": "m9", "content": [
                {"type": "tool_use", "id": "tu9", "name": "TaskStop", "input": {"task_id": "b2"}}]}},
        ]
        self.write(rows)
        self.agent_file("a1", 20)
        self.agent_file("a2", 20)
        v = self.view(turn_end=self.now)   # agent ทั้งคู่จบก่อนจบเทิร์น
        self.assertEqual((v["agents"], v["commands"]), (0, 0))

    def test_task_status_attachment_wins(self):
        t = self.now - 300
        self.write(agent_start("a1", "x", t) + [
            {"type": "attachment", "timestamp": iso(t + 5),
             "attachment": {"type": "task_status", "taskId": "a1", "status": "completed"}}])
        self.agent_file("a1", 200)
        self.assertEqual(self.view(turn_end=self.now)["agents"], 0)

    def test_server_is_reported_but_never_counts_as_work(self):
        t = self.now - 5000
        self.write(bash_start("b1", "cd site && python -X utf8 scene/serve.py", t, "tu1") + [
            {"type": "attachment", "timestamp": iso(t + 5),
             "attachment": {"type": "task_status", "taskId": "b1", "status": "running"}}])
        v = self.view()
        self.assertEqual((v["commands"], v["servers"]), (0, 1))
        s = {"state": "waiting", "reason": "จบเทิร์นแล้ว"}
        collect.apply_background(s, v)
        self.assertEqual(s["state"], "waiting")
        self.assertIn("server เปิดค้าง 1", s["reason"])

    def test_sendmessage_wakes_a_finished_agent(self):
        t = self.now - 300
        self.write(agent_start("a1", "ผู้ค้าน", t) + [
            {"type": "user", "timestamp": iso(t + 10), "origin": {"kind": "task-notification"}, "message": {"content": note("a1")}}])
        self.agent_file("a1", 20)
        cache: dict = {}
        self.assertEqual(self.view(cache, turn_end=self.now)["agents"], 0)
        self.write([{"type": "assistant", "timestamp": iso(self.now - 30), "message": {"id": "m2", "content": [
            {"type": "tool_use", "id": "tu2", "name": "SendMessage", "input": {"to": "a1", "message": "รอบ 2"}}]}}], append=True)
        self.assertEqual(self.view(cache)["agents"], 1)   # อ่านต่อจากตำแหน่งเดิม

    def test_dead_or_old_tasks_are_dropped(self):
        old = self.now - collect.BG_BASH_MAX - 60
        self.write(agent_start("a1", "x", self.now - 300) + bash_start("b1", "bash long.sh", old, "tu1"))
        self.agent_file("a1", collect.BG_AGENT_QUIET + 60)   # ไฟล์ agent เงียบนานเกิน = ตายแล้ว
        v = self.view()
        self.assertEqual((v["agents"], v["commands"]), (0, 0))

    def test_agent_started_before_the_read_window_still_counts(self):
        self.write([{"type": "user", "timestamp": iso(self.now - 60), "message": {"content": "hi"}}])
        self.agent_file("zz", 10)   # ไม่มีจุดเริ่มในไฟล์ แต่ไฟล์ agent ขยับหลังจบเทิร์น
        self.assertEqual(self.view(turn_end=self.now - 60)["agents"], 1)
        self.assertEqual(self.view(turn_end=self.now)["agents"], 0)   # ขยับก่อนจบเทิร์น = agent ปกติ

    def test_waiting_with_work_moves_to_working_blocked_stays(self):
        bg = {"agents": 1, "commands": 0, "servers": 0, "labels": []}
        w = {"state": "waiting", "question": True, "reason": "จบเทิร์นด้วยคำถาม"}
        collect.apply_background(w, bg)
        self.assertEqual((w["state"], w["question"]), ("working", False))
        self.assertIn("รองานเบื้องหลัง", w["reason"])
        b = {"state": "blocked", "reason": "รอนายกดอนุญาต"}
        collect.apply_background(b, bg)
        self.assertEqual(b["state"], "blocked")


if __name__ == "__main__":
    unittest.main()
