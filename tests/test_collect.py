"""เทสต์ collect.py ส่วนที่รีวิวรอบ 1 เจอ — รัน: python -m unittest discover -s tests

transcript ขัดกับไฟล์สถานะ · ข้อความที่แอปแทรกเอง · คนละไดรฟ์ · ไฟล์สถานะเก่า · meta ของ subagent
"""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mod"))
import collect  # noqa: E402
from test_background import bash_start, iso  # noqa: E402


def asst(ts: float, text: str = "", stop: str = "tool_use", model: str = "claude-x", mid: str = "") -> dict:
    return {"type": "assistant", "timestamp": iso(ts), "cwd": "C:/p",
            "message": {"id": mid or f"m{ts}", "model": model, "stop_reason": stop,
                        "content": [{"type": "text", "text": text}] if text else [],
                        "usage": {"input_tokens": 0 if model == "<synthetic>" else 1000, "output_tokens": 10}}}


def user(ts: float, text: str, origin: str | None = None) -> dict:
    d = {"type": "user", "timestamp": iso(ts), "cwd": "C:/p", "message": {"role": "user", "content": text}}
    if origin:
        d["origin"] = {"kind": origin}
    return d


class Reconcile(unittest.TestCase):
    """reconcile(s, state, since) — เวลาใน s มาจาก transcript (turn_end_ts / asst_ts)"""
    T = 1_000_000.0

    def s(self, end=None, act=None) -> dict:
        return {"turn_end_ts": end, "asst_ts": act}

    def test_working_but_the_turn_ended_later_becomes_waiting_from_that_end(self):
        self.assertEqual(collect.reconcile(self.s(end=self.T + 60, act=self.T + 59), "working", self.T),
                         ("waiting", self.T + 60, True))

    def test_working_with_steps_after_the_last_end_stays_working(self):
        # จบเทิร์นก่อนหน้า (ก่อน since) แล้วเริ่มเทิร์นใหม่ที่ยังวิ่ง
        self.assertEqual(collect.reconcile(self.s(end=self.T - 5, act=self.T + 30), "working", self.T)[0], "working")

    def test_waiting_but_the_model_moved_on_becomes_working(self):
        # เทิร์นที่งานเบื้องหลังปลุก — ปลั๊กอินไม่ได้เขียนสถานะ
        self.assertEqual(collect.reconcile(self.s(end=self.T, act=self.T + 120), "waiting", self.T),
                         ("working", self.T + 120, True))

    def test_waiting_with_a_newer_finished_turn_stays_waiting_from_the_newer_end(self):
        self.assertEqual(collect.reconcile(self.s(end=self.T + 300, act=self.T + 299), "waiting", self.T),
                         ("waiting", self.T + 300, True))

    def test_permission_answered_outside_the_plugin_is_no_longer_blocked(self):
        self.assertEqual(collect.reconcile(self.s(end=None, act=self.T + 10), "permission", self.T)[0], "working")

    def test_the_turns_own_closing_message_does_not_reopen_waiting(self):
        # คำตอบสุดท้ายเขียนก่อน turn.complete ไม่กี่ ms — ไม่นับเป็นก้าวใหม่
        self.assertEqual(collect.reconcile(self.s(end=self.T - 0.5, act=self.T - 0.6), "waiting", self.T),
                         ("waiting", self.T, False))

    def test_apply_status_takes_the_question_from_the_transcript_when_it_overrides(self):
        s = {"age_sec": 5, "turn_end_ts": time.time() - 30, "asst_ts": time.time() - 31,
             "last_assistant": "ทำเสร็จแล้ว จะให้ push เลยไหม"}
        collect.apply_status(s, {"state": "working", "since": (time.time() - 600) * 1000})
        self.assertEqual((s["state"], s["question"], s["state_source"]), ("waiting", True, "transcript"))
        self.assertLess(s["state_age_sec"], 60)


class Parked(unittest.TestCase):
    """แอปเดสก์ท็อปพัก process ของแชตที่เงียบ → session.end reason other · แชตยังรอนายอยู่"""

    def run_case(self, reason: str, in_app: bool, act_after_end: bool = False) -> dict:
        now = time.time()
        end = now - 600
        s = {"age_sec": 300, "turn_end_ts": end, "asst_ts": end + (120 if act_after_end else -1),
             "last_assistant": "เสร็จแล้ว เอาแบบไหนดี?"}
        collect.apply_status(s, {"state": "ended", "endReason": reason, "since": (now - 300) * 1000}, in_app=in_app)
        return s

    def test_desktop_chat_parked_by_the_app_still_waits_from_its_turn_end(self):
        s = self.run_case("other", in_app=True)
        self.assertEqual((s["state"], s["question"]), ("waiting", True))
        self.assertAlmostEqual(s["state_age_sec"], 600, delta=5)

    def test_terminal_chat_closed_is_idle(self):
        self.assertEqual(self.run_case("other", in_app=False)["state"], "idle")

    def test_exit_command_is_idle(self):
        self.assertEqual(self.run_case("prompt_input_exit", in_app=True)["state"], "idle")

    def test_ended_in_the_middle_of_a_turn_is_idle(self):
        self.assertEqual(self.run_case("other", in_app=True, act_after_end=True)["state"], "idle")


class Transcript(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s1.jsonl")
        self.now = time.time()

    def write(self, rows: list[dict]) -> None:
        with open(self.path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_turn_markers_notifications_and_synthetic_messages(self):
        t = self.now - 100
        self.write([
            user(t, "ทำรายงาน"),
            asst(t + 1, "เสร็จแล้ว", stop="end_turn"),
            {"type": "system", "subtype": "stop_hook_summary", "timestamp": iso(t + 2)},
            user(t + 10, "<task-notification><task-id>b1</task-id></task-notification>", origin="task-notification"),
            asst(t + 11, "งานเบื้องหลังจบแล้ว", stop="tool_use"),
            asst(t + 12, "You've hit your limit", stop="stop_sequence", model="<synthetic>"),
        ])
        s = collect.parse_session(self.path)
        self.assertEqual(s["last_user"], "ทำรายงาน")                     # ข้อความจากระบบไม่ใช่ "นายสั่งล่าสุด"
        self.assertEqual(s["model"], "claude-x")                           # ข้อความแทรกไม่ทับชื่อโมเดล
        self.assertAlmostEqual(s["asst_ts"], t + 11, delta=1)
        self.assertAlmostEqual(s["turn_end_ts"], t + 12, delta=1)         # ติดลิมิต = เทิร์นจบ
        self.assertEqual(s["resume"], f"cd 'C:/p'; claude --resume s1")

    def test_parse_cache_reuses_unchanged_files_and_rereads_changed_ones(self):
        self.write([user(self.now - 50, "แรก"), asst(self.now - 49, "ตอบ", stop="end_turn")])
        cache: dict = {}
        a = collect.parse_session(self.path, cache)
        with mock.patch.object(collect, "read_session", side_effect=AssertionError("read again")):
            b = collect.parse_session(self.path, cache)
        self.assertEqual(a["last_assistant"], b["last_assistant"])
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(asst(self.now, "ใหม่", stop="end_turn")) + "\n")
        self.assertEqual(collect.parse_session(self.path, cache)["last_assistant"], "ใหม่")

    def test_synthetic_message_keeps_the_context_size(self):
        self.write([asst(self.now - 20, "ok", mid="a"), asst(self.now - 10, "limit", model="<synthetic>", mid="b")])
        self.assertEqual(collect.update_usage(self.path, {})["ctx"], 1000)


class Round2(unittest.TestCase):
    """รีวิวรอบ 2 ของ collect.py — แต่ละเทสต์คือเคสที่ reviewer ทำซ้ำได้จริง"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s1.jsonl")
        self.now = time.time()

    def write(self, rows: list[dict], mode: str = "w") -> None:
        with open(self.path, mode, encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_esc_mid_turn_ends_the_turn_and_a_parked_chat_still_waits(self):
        t = self.now - 900
        self.write([
            user(t, "ทำรายงานต่อ"),
            asst(t + 5, "", stop="tool_use"),
            user(t + 30, "[Request interrupted by user for tool use]"),
            {"type": "user", "timestamp": iso(t + 31), "isMeta": True, "message": {"content": "Base directory for this skill: …"}},
            {"type": "user", "timestamp": iso(t + 32), "isCompactSummary": True, "message": {"content": "This session is being continued…"}},
        ])
        s = collect.parse_session(self.path)
        self.assertEqual(s["last_user"], "ทำรายงานต่อ")
        self.assertAlmostEqual(s["turn_end_ts"], t + 30, delta=1)
        self.assertTrue(s["turn_aborted"])
        collect.apply_status(s, {"state": "ended", "endReason": "other", "since": (self.now - 60) * 1000}, in_app=True)
        self.assertEqual((s["state"], s["reason"]), ("waiting", "นายหยุดกลางเทิร์น"))

    def test_waiting_rewritten_on_reload_keeps_its_age_and_question(self):
        end = self.now - 7200
        s = {"age_sec": 7000, "turn_end_ts": end, "asst_ts": end - 1, "last_assistant": "เสร็จแล้ว จะ push เลยไหม"}
        collect.apply_status(s, {"state": "waiting", "since": (self.now - 20) * 1000, "answerTail": ""})
        self.assertTrue(s["question"])
        self.assertAlmostEqual(s["state_age_sec"], 7200, delta=5)

    def test_question_in_the_last_lines_not_only_at_the_very_end(self):
        self.assertTrue(collect.is_question("ทำครบแล้ว\nจะเปิดเพจแยกไหม ตอบพร้อมข้อ 4 ได้เลย"))
        self.assertTrue(collect.is_question("แบบไหนดี? เดี๋ยวฉันทำต่อ"))
        self.assertFalse(collect.is_question("เปิดดูที่ http://127.0.0.1/?q=1 ได้เลย"))
        self.assertFalse(collect.is_question("เสร็จแล้ว ทดสอบผ่านครบ"))

    def test_age_comes_from_the_last_record_not_the_file_mtime(self):
        self.write([user(self.now - 7200, "x"), asst(self.now - 7190, "ok", stop="end_turn"),
                    {"type": "cost-state", "total": 1}])   # บันทึกไม่มีเวลาที่ CLI ต่อท้ายตอนปิด
        os.utime(self.path, (self.now, self.now))
        s = collect.parse_session(self.path)
        self.assertAlmostEqual(s["age_sec"], 7190, delta=5)
        self.assertEqual(s["state"], "idle")

    def test_background_command_started_before_the_first_read_window_still_counts(self):
        rows = [user(self.now - 8 * 3600, "เก่า")] + bash_start("b1", "bash build.sh", self.now - 3600, "tu1")
        rows += [asst(self.now - 3500 + i, "x" * 200, mid=f"f{i}") for i in range(80)]   # ~25 KB ต่อจากนั้น
        self.write(rows)
        with mock.patch.object(collect, "ACT_FIRST_READ", 2000):
            v = collect.background_view(self.path, collect.update_bg(self.path, {}), self.now - 60)
        self.assertEqual(v["commands"], 1)

    def test_working_is_not_stale_while_a_foreground_subagent_runs(self):
        old = (self.now - 3600) * 1000
        s = {"age_sec": 3000, "subagents_running": 1}
        collect.apply_status(s, {"state": "working", "since": old})
        self.assertEqual(s["state"], "working")
        s = {"age_sec": 3000, "subagents_running": 0}
        collect.apply_status(s, {"state": "working", "since": old})
        self.assertEqual(s["state"], "idle")

    def test_cache_write_retries_a_locked_target_and_never_leaves_temp_files(self):
        p = os.path.join(self.dir, "c.json")
        real = os.replace
        calls = {"n": 0}

        def flaky(a, b):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError("locked")
            real(a, b)

        with mock.patch.object(collect.os, "replace", flaky), mock.patch.object(collect.time, "sleep"):
            collect.save_json(p, {"a": 1})
        self.assertEqual(collect.load_json(p), {"a": 1})
        with mock.patch.object(collect.os, "replace", side_effect=PermissionError("locked")), \
                mock.patch.object(collect.time, "sleep"):
            collect.save_json(p, {"a": 2})
        self.assertEqual(os.listdir(self.dir), ["c.json"])


class Files(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "ไดรฟ์ Windows")
    def test_chat_on_another_drive_does_not_crash(self):
        self.assertEqual(collect.project_of("E:\\DCIM\\clips", "C:\\Users\\me\\Documents"), ("clips", None))

    def test_status_files_outside_the_window_are_skipped_and_very_old_ones_removed(self):
        d = tempfile.mkdtemp()
        now = time.time()
        for name, age in (("new", 60), ("old", 5 * 86400), ("ancient", 40 * 86400)):
            p = os.path.join(d, f"{name}.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"id": name, "state": "waiting"}, f)
            os.utime(p, (now - age, now - age))
        with mock.patch.object(collect, "STATUS_DIR", d):
            got = collect.load_status(now - 3 * 86400)
        self.assertEqual(list(got), ["new"])
        self.assertFalse(os.path.exists(os.path.join(d, "ancient.json")))
        self.assertTrue(os.path.exists(os.path.join(d, "old.json")))

    def test_subagent_meta_finished_or_nested_is_not_background_work(self):
        d = tempfile.mkdtemp()
        main = os.path.join(d, "s1.jsonl")
        open(main, "w").close()
        sub = os.path.join(d, "s1", "subagents")
        os.makedirs(sub)
        for aid, meta in (("live", {"spawnDepth": 1}), ("done", {"spawnDepth": 1, "finished": True}),
                          ("child", {"spawnDepth": 2}), ("nometa", None)):
            open(os.path.join(sub, f"agent-{aid}.jsonl"), "w").close()
            if meta is not None:
                with open(os.path.join(sub, f"agent-{aid}.meta.json"), "w", encoding="utf-8") as f:
                    json.dump(meta, f)
        v = collect.background_view(main, {"tasks": {}}, time.time() - 600)
        self.assertEqual(v["agents"], 2)   # live + nometa (ไม่มี meta ใช้กติกาเวลาไฟล์เดิม)


class AllFolders(unittest.TestCase):
    """0.9.1: ทุกโฟลเดอร์ที่มีแชต ไม่ใช่แค่ใต้ root — worklog/.hub · worktree พับเข้าแม่ · ชื่อซ้ำ
    เครื่องจำลองทั้งหมดอยู่ใน temp: root = <base>\\home\\Documents · โปรเจกต์นอก root = <base>\\home\\dev\\* · แชต = <base>\\claude\\projects\\*"""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.root = self.mk("home", "Documents")
        self.claude = self.mk("claude")
        self.projects = self.mk("claude", "projects")
        cache = self.mk("cache")
        self.now = time.time()
        # temp ของเทสต์อยู่ใต้ %TEMP% จริง — ชี้ TMP ของ collect ไปที่อื่น ไม่งั้นทุกโฟลเดอร์ถูกข้ามเป็นของใน temp
        patches = {"PROJECTS_DIR": self.projects, "CLAUDE_DIR": self.claude, "HOME": os.path.join(self.base, "home"),
                   "TMP": cache, "STATUS_DIR": self.mk("claude", "agent-status"), "APP_DATA": self.mk("appdata")}
        for name in ("CWD_CACHE", "USAGE_CACHE", "ACT_CACHE", "BG_CACHE", "PARSE_CACHE", "APP_CACHE"):
            patches[name] = os.path.join(cache, name + ".json")
        for k, v in patches.items():
            p = mock.patch.object(collect, k, v)
            p.start()
            self.addCleanup(p.stop)
        collect._GIT_MAIN.clear()

    def mk(self, *parts: str) -> str:
        p = os.path.join(self.base, *parts)
        os.makedirs(p, exist_ok=True)
        return p

    def worklog(self, folder: str, status: str) -> None:
        os.makedirs(os.path.join(folder, ".claude"), exist_ok=True)
        with open(os.path.join(folder, ".claude", "worklog.md"), "w", encoding="utf-8") as f:
            f.write(f"# งาน\n\n## เป้า\nทำให้เสร็จ\n\n## สถานะ\n{status}\n")

    def session(self, cwd: str, sid: str, age: float = 60) -> None:
        # ชื่อโฟลเดอร์ใน projects/ เข้ารหัสเสียข้อมูลเหมือนของจริง — collect ต้องใช้ cwd ในไฟล์
        d = os.path.join(self.projects, re.sub(r"[^A-Za-z0-9]", "-", cwd))
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"{sid}.jsonl")
        t = self.now - age
        with open(p, "w", encoding="utf-8") as f:
            for r in (dict(user(t, "เริ่มงาน"), cwd=cwd), dict(asst(t + 1, "เสร็จ", stop="end_turn"), cwd=cwd)):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.utime(p, (t + 1, t + 1))

    def git_worktree(self, main: str, wt: str) -> None:
        """git worktree add แบบย่อ: <main>/.git/worktrees/<ชื่อ>/{gitdir,commondir} + <wt>/.git (ไฟล์)"""
        name = os.path.basename(wt)
        gd = os.path.join(main, ".git", "worktrees", name)
        os.makedirs(gd, exist_ok=True)
        os.makedirs(wt, exist_ok=True)
        with open(os.path.join(gd, "gitdir"), "w") as f:
            f.write(os.path.join(wt, ".git").replace("\\", "/") + "\n")
        with open(os.path.join(gd, "commondir"), "w") as f:
            f.write("../..\n")
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: " + gd.replace("\\", "/") + "\n")

    def run_collect(self, days: float = 3) -> dict[str, dict]:
        return {p["name"]: p for p in collect.collect(self.root, days, 6)["projects"]}

    def test_project_outside_root_gets_its_worklog_and_hub_read(self):
        app = self.mk("home", "dev", "app")
        self.worklog(app, "ทำหน้า login อยู่")
        os.makedirs(os.path.join(app, ".hub"))
        with open(os.path.join(app, ".hub", "board.md"), "w", encoding="utf-8") as f:
            f.write("# บอร์ด app\n\n## สาย\n| สาย | งาน |\n|---|---|\n| A | login |\n")
        self.session(app, "s-app")
        old = self.mk("home", "dev", "old-tool")   # แชตเก่ากว่า --days ก็ยังนับเป็นโฟลเดอร์ที่ต้องอ่าน
        self.worklog(old, "พักไว้")
        self.session(old, "s-old", age=40 * 86400)
        got = self.run_collect()
        self.assertEqual(got["app"]["path"], app)
        self.assertTrue(got["app"]["outside_root"])
        self.assertEqual(got["app"]["worklogs"][0]["status"], "ทำหน้า login อยู่")
        self.assertEqual(got["app"]["hub"]["title"], "บอร์ด app")
        self.assertEqual([s["id"] for s in got["app"]["sessions"]], ["s-app"])
        self.assertEqual((got["old-tool"]["worklogs"][0]["status"], got["old-tool"]["session_count"]), ("พักไว้", 0))

    def test_external_git_worktree_and_claude_worktree_fold_into_the_parent(self):
        app = self.mk("home", "dev", "app")
        lane = os.path.join(self.base, "home", "dev", "app-lane-b")   # git worktree ข้าง repo
        self.git_worktree(app, lane)
        self.worklog(lane, "สาย B ทำ API")
        cw = self.mk("home", "dev", "app", ".claude", "worktrees", "fix-1")
        self.worklog(cw, "แก้บั๊ก 1")
        self.session(lane, "s-lane")
        self.session(cw, "s-cw")
        self.session(os.path.join(self.base, "home", "dev", "app", ".claude", "worktrees", "gone-2"), "s-gone")   # ลบไปแล้ว
        self.session(os.path.join(self.base, "home", "dev", "app-lane-c"), "s-lane-c")   # สายข้าง repo ที่ลบไปแล้ว
        got = self.run_collect()
        self.assertEqual(sorted(got), ["app"])   # ไม่มีการ์ด app-lane-b / fix-1 / gone-2 / app-lane-c แยก
        self.assertEqual({s["id"]: s["worktree"] for s in got["app"]["sessions"]},
                         {"s-lane": "lane-b", "s-cw": "fix-1", "s-gone": "gone-2", "s-lane-c": "lane-c"})
        self.assertEqual(sorted((w["worktree"], w["status"]) for w in got["app"]["worklogs"]),
                         [("fix-1", "แก้บั๊ก 1"), ("lane-b", "สาย B ทำ API")])

    def test_submodule_git_file_is_not_a_worktree(self):
        sub = self.mk("home", "dev", "app", "vendor", "lib")
        gd = self.mk("home", "dev", "app", ".git", "modules", "lib")   # submodule: ไม่มี commondir
        with open(os.path.join(sub, ".git"), "w") as f:
            f.write(f"gitdir: {gd}\n")
        self.assertIsNone(collect.git_main(sub))
        self.assertEqual(collect.project_home(sub, self.root), (sub, None))

    def test_same_folder_name_gets_the_parent_folder(self):
        mine = self.mk("home", "Documents", "database")
        self.worklog(mine, "ของ Documents")
        for parent in ("dev", "work"):
            d = self.mk("home", parent, "database")
            self.session(d, f"s-{parent}")
        got = self.run_collect()
        self.assertEqual(sorted(got), ["database", "dev/database", "work/database"])
        self.assertEqual(got["database"]["path"], mine)   # ใต้ root คงชื่อสั้นเดิม
        self.assertEqual(got["dev/database"]["sessions"][0]["id"], "s-dev")

    def test_names_go_up_until_unique_and_ignore_case(self):
        ps = [{"name": "tool", "path": os.path.join("C:", os.sep, x, "dev", "tool"), "outside_root": True}
              for x in ("a", "b")]
        ps.append({"name": "Tool", "path": os.path.join("C:", os.sep, "c", "Tool"), "outside_root": True})
        collect.name_projects(ps)
        self.assertEqual([p["name"] for p in ps], ["a/dev/tool", "b/dev/tool", "c/Tool"])

    def test_missing_folders_are_skipped_but_their_chats_still_show(self):
        gone = os.path.join(self.base, "home", "old-place")
        self.session(gone, "s-gone")
        got = self.run_collect()
        self.assertEqual([s["id"] for s in got["old-place"]["sessions"]], ["s-gone"])
        self.assertEqual(got["old-place"]["worklogs"], [])

    def test_history_cache_reads_only_new_or_grown_files(self):
        a = self.mk("home", "dev", "a")
        self.session(a, "s1")
        self.assertEqual(collect.known_cwds(), {a})
        with mock.patch.object(collect, "first_cwd", side_effect=AssertionError("read again")):
            self.assertEqual(collect.known_cwds(), {a})
        b = self.mk("home", "dev", "b")
        self.session(b, "s2")
        self.assertEqual(collect.known_cwds(), {a, b})
        # ไฟล์ที่เพิ่งสร้างยังไม่มี cwd → จำขนาดไว้ · ต่อท้ายแล้ว (mtime โฟลเดอร์ไม่ขยับ) ต้องอ่านใหม่
        c = os.path.join(self.base, "home", "dev", "c")
        d = self.mk("claude", "projects", "new-dir")
        with open(os.path.join(d, "s3.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "file-history-snapshot"}) + "\n")
        self.assertEqual(collect.known_cwds(), {a, b})
        with open(os.path.join(d, "s3.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(user(self.now, "x") | {"cwd": c}, ensure_ascii=False) + "\n")
        self.assertEqual(collect.known_cwds(), {a, b, c})


if __name__ == "__main__":
    unittest.main()


def wrap(ts: float, ask: str = "", blocked: bool = False, recap: str = "สรุป") -> dict:
    inp = {"recap": recap}
    if ask:
        inp["ask"] = ask
    if blocked:
        inp["blocked"] = True
    d = asst(ts, stop="tool_use")
    d["message"]["content"] = [{"type": "tool_use", "id": f"w{ts}", "name": "mcp__ccd_turn__wrap_up", "input": inp}]
    return d


def turn(ts: float, text: str, origin: str) -> dict:
    d = user(ts, text)
    d["turnOrigin"] = origin
    return d


class TurnVerdict(unittest.TestCase):
    """คิว "รอนาย" ต้องมีแต่แชตที่ต้องการนายจริง (เจอจริง 2 ธ.ค. 69: กดเข้าไปแล้วไม่มีอะไรให้ทำ)
    กล่องท้ายเทิร์นของแอป (wrap_up) มี ask = รอนายตัดสิน · ไม่มี = จบแล้ว · เทิร์นที่ระบบปลุกไม่ได้ถามนาย"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s1.jsonl")
        self.t = time.time() - 600

    def judge(self, rows: list[dict], tail: str = "") -> dict:
        with open(self.path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        s = collect.parse_session(self.path)
        end = s["turn_end_ts"]
        collect.apply_status(s, {"state": "waiting", "since": (end + 0.5) * 1000, "answerTail": tail})
        return s

    def done(self, rows: list[dict], at: float, text: str = "เสร็จแล้ว") -> list[dict]:
        return rows + [asst(at, text, stop="end_turn")]

    def test_ask_in_the_closing_box_is_a_question_even_when_the_text_is_not(self):
        t = self.t
        s = self.judge(self.done([turn(t, "ทำโลโก้", "human"), wrap(t + 5, ask="เลือกแบบไหน?")], t + 6),
                       tail="ทำมาให้เลือก 4 แบบ")
        self.assertEqual((s["state"], s["question"], s["settled"]), ("waiting", True, False))
        self.assertEqual(s["reason"], "ถาม: เลือกแบบไหน?")

    def test_closing_box_without_ask_means_nothing_waits(self):
        t = self.t
        rows = self.done([turn(t, "แก้บั๊ก", "human"), wrap(t + 5)], t + 6)
        s = self.judge(rows, tail="แก้แล้ว ถ้าจะให้ทำต่อไหม บอกได้เลย")   # "ไหม" กลางบรรทัดไม่ชนะกล่องที่บอกว่าไม่มีอะไรรอ
        self.assertEqual((s["question"], s["settled"], s["reason"]), (False, True, "จบงานแล้ว ไม่มีอะไรรอ"))
        s = self.judge(rows, tail="แก้แล้ว จะให้ deploy เลยไหม?")   # แต่ปิดท้ายด้วยคำถามจริง = ยังถามอยู่
        self.assertEqual((s["question"], s["settled"]), (True, False))

    def test_main_chat_woken_by_a_side_session_report_is_not_waiting_on_me(self):
        t = self.t
        rows = [turn(t, "<system-reminder>The session \"lane\" you started reported</system-reminder>", "host_synthetic")]
        s = self.judge(self.done(rows, t + 5, "รับรายงานแล้ว สายนั้นจะแจ้ง hub ไหม ไม่แน่"), tail="รับรายงานแล้ว สายนั้นจะแจ้ง hub ไหม ไม่แน่")
        self.assertEqual((s["question"], s["settled"]), (False, True))
        self.assertIn("แชตย่อยรายงาน", s["reason"])
        s = self.judge(self.done(rows, t + 5, "รวมงานสายนั้นแล้ว จะให้ merge เลยไหม?"), tail="รวมงานสายนั้นแล้ว จะให้ merge เลยไหม?")
        self.assertEqual((s["question"], s["settled"]), (True, False))   # จบด้วยคำถามจริง ยังขึ้นคิว

    def test_an_unanswered_ask_survives_later_automatic_turns_until_i_type(self):
        t = self.t
        rows = [turn(t, "ทำรายงาน", "human"), wrap(t + 5, ask="push เลยไหม?"), asst(t + 6, "รอ", stop="end_turn"),
                turn(t + 60, "<task-notification>b1</task-notification>", "task_notification"), wrap(t + 65)]
        s = self.judge(self.done(rows, t + 66))
        self.assertEqual((s["question"], s["reason"]), (True, "ถาม: push เลยไหม?"))
        rows += [asst(t + 66, "ok", stop="end_turn"), turn(t + 120, "push เลย", "human"), wrap(t + 125)]
        s = self.judge(self.done(rows, t + 126))
        self.assertEqual((s["question"], s["settled"]), (False, True))

    def test_local_slash_command_after_the_turn_does_not_reset_it(self):
        t = self.t
        rows = self.done([turn(t, "แก้บั๊ก", "human"), wrap(t + 5)], t + 6)
        rows += [turn(t + 30, "<command-name>/agent-board</command-name>", "human"),
                 user(t + 31, "<local-command-stdout>เปิดแผงแล้ว</local-command-stdout>")]
        self.assertTrue(self.judge(rows)["settled"])

    def test_old_transcripts_without_these_fields_keep_the_text_heuristic(self):
        t = self.t
        s = self.judge(self.done([user(t, "ช่วยดู")], t + 5, "แบบไหนดี?"), tail="แบบไหนดี?")
        self.assertEqual((s["question"], s["settled"]), (True, False))
        s = self.judge(self.done([user(t, "ช่วยดู")], t + 5, "เสร็จแล้ว"), tail="เสร็จแล้ว")
        self.assertEqual((s["question"], s["settled"], s["reason"]), (False, False, "จบเทิร์นแล้ว"))

    def test_blocked_box_without_ask_still_needs_me(self):
        t = self.t
        s = self.judge(self.done([turn(t, "เปิด ingest", "human"), wrap(t + 5, blocked=True, recap="ต่อ broker ไม่ได้ เปิด Docker ก่อน")], t + 6))
        self.assertTrue(s["question"])
        self.assertEqual(s["reason"], "ติดอยู่ รอนาย: ต่อ broker ไม่ได้ เปิด Docker ก่อน")
