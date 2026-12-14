"""Demo server: the web dashboard filled with made-up data (no real chats are read).

Use it to try the UI, take README screenshots, or work on index.html without touching
your own conversations:

    python scripts/demo.py            # http://127.0.0.1:8766
    python scripts/demo.py --port 9000

Binds 127.0.0.1 only. POST /api/summary just returns the canned summary.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mod", "web", "index.html")


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def session(sid: str, title: str, state: str, age: int, **kw) -> dict:
    now = time.time()
    act = kw.pop("act", [0] * 12)
    s = {
        "id": sid, "path": "", "mtime": iso(now - age), "age_sec": age, "cwd": kw.pop("cwd", "~/projects/demo"),
        "branch": kw.pop("branch", "main"), "title": title, "model": kw.pop("model", "claude-opus-5-5"),
        "first_user": title, "last_user": kw.pop("last_user", ""), "last_assistant": kw.pop("last_assistant", ""),
        "last_tool": kw.pop("last_tool", ""), "state": state, "state_source": "mod",
        "resume": f'cd "~/projects/demo"; claude --resume {sid}', "out_tokens": kw.pop("out", 40_000),
        "ctx_tokens": kw.pop("ctx", 120_000), "tool_calls": kw.pop("calls", 60), "tool_errors": kw.pop("errs", 1),
        "recent_errors": kw.pop("recent_errors", 0), "repeat_max": kw.pop("repeat", 1), "flags": kw.pop("flags", []),
        "last_error": kw.pop("last_error", ""), "health": kw.pop("health", "ok"), "activity": act,
        "activity_err": kw.pop("act_err", [0] * 12), "tokens_1h": kw.pop("tok", 0),
        "subagents_running": kw.pop("subs", 0), "state_age_sec": kw.pop("state_age", age),
        "question": kw.pop("question", False), "reason": kw.pop("reason", ""), "app_id": f"local_demo-{sid}",
        "worktree": kw.pop("worktree", None), "background": kw.pop("background", None),
    }
    s.update(kw)
    return s


def project(name: str, sessions: list[dict], worklogs=(), hub=None, more: int = 0) -> dict:
    return {
        "name": name, "path": f"~/projects/{name}", "worklogs": list(worklogs), "hub": hub, "sessions": sessions,
        "session_count": len(sessions) + more,
        "working": sum(s["state"] == "working" for s in sessions),
        "blocked": sum(s["state"] == "blocked" for s in sessions),
        "waiting": sum(s["state"] == "waiting" for s in sessions),
        "last_age_sec": min(s["age_sec"] for s in sessions),
    }


def data() -> dict:
    now = time.time()
    busy = [3, 5, 4, 6, 8, 7, 9, 6, 8, 10, 7, 9]
    shop = project("shop-web", [
        session("a1b2c3d4", "Checkout: add PromptPay QR payment", "blocked", 40, state_age=40,
                reason="รอนายกดอนุญาต · Bash", last_tool="Bash: npm run migrate", act=busy, ctx=210_000, tok=1_400_000,
                last_assistant="Migration is ready. It adds a `payments.qr_ref` column — approve the command to run it."),
        session("b2c3d4e5", "Product page: image gallery + zoom", "working", 5, act=[2, 4, 6, 9, 11, 12, 10, 12, 14, 13, 15, 12],
                ctx=330_000, tok=2_600_000, heavy_rank=1, subs=2, worktree="gallery-3f9a1c",
                last_tool="Agent: Review gallery on 390px screens", health="ok"),
        session("c3d4e5f6", "Fix flaky cart test", "waiting", 600, state_age=600, question=True,
                reason="จบเทิร์นด้วยคำถาม", last_assistant="The test fails only when the clock crosses midnight UTC.\n\nShould I freeze time in the fixture, or change the cart expiry rule?"),
    ], hub={"path": "", "mtime": iso(now - 300), "title": "Spring sale release", "lanes": [{}, {}, {}],
            "logs": [{"name": "log-gallery.md", "path": "", "mtime": iso(now - 300), "age_sec": 300, "tail": []}]}, more=4)
    data_pipe = project("data-pipeline", [
        session("d4e5f6a7", "Nightly import: retry failed batches", "working", 30, state_age=900,
                reason="จบเทิร์นแล้ว รองานเบื้องหลัง: agent 1 · คำสั่ง 1",
                background={"agents": 1, "commands": 1, "servers": 0, "labels": ["Verify 3 retried batches", "python import.py --since 2026-11-30"]},
                act=[0, 0, 1, 2, 2, 3, 1, 0, 2, 3, 2, 1], subs=1),
        session("e5f6a7b8", "Dashboard: monthly revenue chart", "waiting", 1800, state_age=1800, reason="จบเทิร์นแล้ว · server เปิดค้าง 1",
                background={"agents": 0, "commands": 0, "servers": 1, "labels": []},
                last_assistant="Chart is live at http://localhost:5173 — totals match the finance export for Oct and Nov."),
    ], worklogs=[{"path": "", "mtime": iso(now - 1200), "goal": "Make the nightly import self-healing",
                  "status": "Retry logic merged · verifying on yesterday's 3 failed batches", "failed": "", "log": [], "extra": {},
                  "worktree": None}])
    mobile = project("mobile-app", [
        session("f6a7b8c9", "Push notifications for order status", "working", 12, act=[1, 3, 2, 4, 6, 5, 7, 8, 6, 9, 8, 10],
                ctx=360_000, health="warn", flags=["context 90% — ใกล้ compact"], last_tool="Edit: src/push/handler.ts"),
        session("a7b8c9d0", "Dark mode polish", "recent", 1500),
    ], more=2)
    docs = project("docs-site", [session("b8c9d0e1", "Rewrite getting-started guide", "idle", 9000)], more=6)
    projects = [shop, data_pipe, mobile, docs]
    allss = [s for p in projects for s in p["sessions"]]
    return {
        "generated": iso(now), "root": "~/projects", "compact_at": 400_000, "days": 3,
        "totals": {"projects": len(projects), "sessions": sum(p["session_count"] for p in projects),
                   "working": sum(s["state"] == "working" for s in allss), "blocked": sum(s["state"] == "blocked" for s in allss),
                   "waiting": sum(s["state"] == "waiting" for s in allss), "attention": 2},
        "attention": [], "projects": projects, "limits": limits(),
    }


def limits() -> dict:
    """Plan usage panel: % of the 5-hour and weekly windows + tokens counted in each (same shape as mod/limits.py)."""
    now = time.time()

    def window(kind: str, label: str, span: int, percent: int, left: float, toks: tuple[int, int, int, int],
               models: list[tuple[str, float]]) -> dict:
        resets = now + left
        i, cw, cr, o = toks
        total = i + cw + cr + o
        return {"kind": kind, "label": label, "span": span, "percent": percent, "resets_at": resets,
                "start": resets - span, "note": "", "elapsed": round((span - left) / span, 3),
                "tokens": {"input": i, "cache_write": cw, "cache_read": cr, "output": o, "total": total,
                           "by_model": [[m, round(total * share)] for m, share in models]}}

    week = window("seven_day", "สัปดาห์ · ทุกโมเดล", 7 * 86400, 63, 2 * 86400 + 5 * 3600,
                  (610_000, 24_800_000, 298_000_000, 3_900_000), [("opus", 0.74), ("sonnet", 0.23), ("haiku", 0.03)])
    # Which chats used this week's quota + this machine's share of the account percent (same shape as mod/limits.py)
    mine = 51.4
    week["calib"] = {"n": 18, "err": 0.14, "full_usd": 2800, "fable_x": 2.8, "fable_measured": True,
                     "mine": mine, "elsewhere": round(63 - mine, 1), "tok_per_usd": 227_000}

    def row(sid: str, proj: str, title: str, share: float, turns: int, models: list, subs: int = 0,
            sub_share: float = 0.0, cold: int = 0) -> dict:
        return {"id": sid, "project": proj, "title": title, "share": share, "usd": round(share * 1439, 2),
                "sub_share": sub_share, "subagents": subs, "tokens": round(share * 327_000_000), "turns": turns,
                "cold": cold, "ctx": 0, "models": models, "quota": round(share * mine, 1)}

    rows = [
        row("b2c3d4e5", "shop-web", "Product page: image gallery + zoom", 0.31, 212, [["opus", 0.86], ["sonnet", 0.14]],
            subs=2, sub_share=0.18, cold=2),
        row("f6a7b8c9", "mobile-app", "Push notifications for order status", 0.22, 140, [["fable", 0.7], ["opus", 0.3]], cold=4),
        row("a1b2c3d4", "shop-web", "Checkout: add PromptPay QR payment", 0.17, 96, [["opus", 1.0]]),
        row("d4e5f6a7", "data-pipeline", "Nightly import: retry failed batches", 0.12, 77, [["sonnet", 0.62], ["opus", 0.38]],
            subs=1, sub_share=0.31),
        row("e5f6a7b8", "data-pipeline", "Dashboard: monthly revenue chart", 0.08, 58, [["opus", 1.0]]),
        row("c3d4e5f6", "shop-web", "Fix flaky cart test", 0.05, 31, [["sonnet", 1.0]]),
    ]
    week["chats"] = {"rows": rows, "usd": 1439, "count": 9, "rest_share": round(1 - sum(r["share"] for r in rows), 2)}
    return {"windows": [
        window("five_hour", "5 ชั่วโมง", 5 * 3600, 41, 2 * 3600 + 20 * 60,
               (48_000, 1_900_000, 21_400_000, 310_000), [("opus", 0.81), ("sonnet", 0.17), ("haiku", 0.02)]),
        week,
    ], "read_at": now - 90, "counted": True, "count_seconds": 1.2}

def summary() -> dict:
    return {"running": False, "error": "", "stale": False, "auto": False, "model": "sonnet", "summary": {
        "generated": iso(time.time() - 240), "model": "sonnet", "seconds": 27, "text": "",
        "data": {
            "overview": "4 สายกำลังเดิน · 2 เรื่องรอนาย: อนุญาต migration ของ checkout และเลือกวิธีแก้เทสต์ cart",
            "projects": [
                {"name": "shop-web", "health": "watch", "doing": "เพิ่มจ่ายด้วย QR และแกลเลอรีรูปสินค้า",
                 "progress": "migration พร้อมรัน · แกลเลอรีผ่านรีวิวจอ 390px แล้ว 2 จาก 3 ข้อ", "failed": "",
                 "waiting_on": "อนุญาตรัน migration · เลือกวิธีแก้เทสต์ cart ที่พังตอนข้ามเที่ยงคืน"},
                {"name": "data-pipeline", "health": "good", "doing": "ทำ import กลางคืนให้ลองใหม่เองเมื่อพัง",
                 "progress": "merge แล้ว · กำลังตรวจ 3 batch ที่เคยพังเมื่อวาน", "failed": "", "waiting_on": ""},
                {"name": "mobile-app", "health": "watch", "doing": "แจ้งเตือนสถานะคำสั่งซื้อ",
                 "progress": "context 90% ใกล้ถูก compact", "failed": "", "waiting_on": ""},
            ],
            "priorities": ["อนุญาต migration ของ shop-web", "ตอบเรื่องเทสต์ cart", "ให้ mobile-app สรุปงานก่อนถูก compact"],
        }}}


class Handler(BaseHTTPRequestHandler):
    def send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def js(self, obj: dict, code: int = 200) -> None:
        self.send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(WEB, "rb") as f:
                self.send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/api/data":
            self.js(data())
        elif path == "/api/summary":
            self.js(summary())
        else:
            self.send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        self.js(summary(), 202) if self.path.split("?")[0] == "/api/summary" else self.send(404, b"not found", "text/plain")

    def log_message(self, *a) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8766)
    a = ap.parse_args()
    print(f"demo dashboard: http://127.0.0.1:{a.port}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
