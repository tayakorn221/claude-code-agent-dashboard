"""หน้าเว็บสถานะ agent ในเครื่อง + ชั้น AI สรุปเป็นภาษาคน

  python server.py [--port 8765] [--model sonnet] [--every 60] [--min-gap 180] [--auto]
  เปิดผ่าน `python open_web.py` (หรือ /agent-web) — ลิงก์มี token ต่อท้าย: http://127.0.0.1:8765/?t=<token>

- /api/data      JSON จาก collect.py (แคช 10 วิ · เก็บทีละรอบเดียว คำขอที่มาพร้อมกันรอใช้ผลเดียวกัน)
- /api/summary   GET = สรุปล่าสุด · POST = สั่งสรุปใหม่เดี๋ยวนี้
- เธรดพื้นหลังเก็บข้อมูลทุก --every วิ · --auto = ถ้า "ลายนิ้วมือ" ของงานเปลี่ยน และห่างจากรอบสรุปก่อน ≥ --min-gap วิ → สรุปใหม่เอง
  (ค่าเริ่มต้นไม่สรุปเอง — สรุปเฉพาะตอนกดปุ่ม · --no-auto ยังรับไว้ให้ shortcut เก่าไม่พัง แต่ไม่มีผลแล้ว)
- สรุปด้วย `claude -p` (headless) · ไม่เก็บ session (--no-session-persistence) · รันใน .summarizer/ (collect.py ข้าม cwd นี้)
- ฟังเฉพาะ 127.0.0.1 — ข้อมูลในนี้คือบทสนทนาของผู้ใช้ ห้ามเปิดออกเน็ต
- ตรวจ Host ทุกคำขอ (กัน DNS rebinding) · POST ต้องมี header X-Agent-Dashboard: 1 (กันเว็บอื่นสั่งสรุป)
- token (กันผู้ใช้ Windows คนอื่นในเครื่องเดียวกันเปิดอ่าน): สุ่มเก็บใน <state_dir>/token ใช้ซ้ำข้ามการรีสตาร์ต
  GET /?t=<token> ถูก → ตั้ง cookie ad_token_<port> แล้ว 303 ไป / · ทุกทางอื่นต้องมี cookie นี้ ไม่งั้น 401
- ทุกคำตอบมี header X-Agent-Dashboard: <เวอร์ชันปลั๊กอิน> — open_web.py ใช้แยก server ของเรา (รุ่นไหน) จากโปรแกรมอื่น
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # collect.py อยู่ข้างกัน (ทั้งใน repo/mod และใน cache ของปลั๊กอิน)
import collect  # noqa: E402
import limits  # noqa: E402
WEB = os.path.join(HERE, "web")
SUM_DIR = collect.SUMMARIZER_CWD
SUM_FILE = os.path.join(SUM_DIR, "last_summary.json")
# ลิมิตแพ็กเกจ (% จากปลั๊กอิน) + โทเค็นที่นับจาก transcript ในรอบ 5 ชม./สัปดาห์ — นับในเธรดของมันเอง ไม่ถ่วง /api/data
COUNTER = limits.Counter()

lock = threading.Lock()
collect_lock = threading.Lock()  # collect ทีละรอบ (single-flight) — 20 คำขอพร้อมกันเคยสั่ง collect 20 รอบ
state = {
    "data": None, "data_at": 0.0, "digest": "",
    "collect_fail": None,  # (เวลา, ข้อความ) ของ collect รอบล่าสุดที่พัง — คนที่รอรอบนั้นอยู่ได้ error เดียวกัน
    "summary": None,  # {text, generated, digest, model, seconds}
    "running": False, "summary_error": "", "collect_error": "", "summ_digest": "", "summ_at": 0.0,
    "fails": 0,  # สรุปพังติดกันกี่รอบ → โหมดอัตโนมัติถอยห่างขึ้นเรื่อย ๆ
}
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
SUMMARY_TIMEOUT = 600
# claude -p ของชั้นสรุป: ไม่ให้ใช้ tool/MCP/skill เลย — prompt มีข้อความจากแชต (คำสั่งแฝงในนั้นต้องสั่งอะไรไม่ได้)
CLAUDE_ISOLATE = ["--tools", "", "--strict-mcp-config", "--disable-slash-commands"]
# --safe-mode = ไม่โหลด CLAUDE.md · ปลั๊กอิน · hook · skill ของผู้ใช้ (ล็อกอินยังใช้ได้ — ลองจริง 1 ธ.ค. 69 กับ 2.1.330)
# ห้ามใช้ --bare: ข้ามการอ่าน keychain → ล็อกอินหลุด · CLI รุ่นเก่าไม่มี --safe-mode → ใส่เฉพาะเมื่อ --help มี
SAFE_MODE = "--safe-mode"
_safe_mode_ok: dict[str, bool] = {}


def read_version(here: str = HERE) -> str:
    """เวอร์ชันจาก .claude-plugin/plugin.json ข้าง server.py · ไม่มี/อ่านไม่ได้ = dev"""
    try:
        with open(os.path.join(here, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            v = str(json.load(f).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return "dev"
    return v if re.fullmatch(r"[A-Za-z0-9_.+-]{1,40}", v) else "dev"   # ไปอยู่ใน header → ASCII สั้น ๆ เท่านั้น


VERSION = read_version()
TOKEN = ""  # ตั้งใน main() · ว่าง = ไม่มีใครผ่าน (ปลอดภัยไว้ก่อน)
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")


def _read_token(path: str) -> str:
    try:
        with open(path, encoding="ascii") as f:
            tok = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return tok if TOKEN_RE.fullmatch(tok) else ""


def load_token(state_dir: str) -> str:
    """token ของหน้าเว็บ — สุ่มครั้งแรก เก็บใน <state_dir>/token แล้วใช้ซ้ำข้ามการรีสตาร์ต
    open_web.py กับ server เรียกตัวนี้ทั้งคู่ · สร้างแบบ O_EXCL กันสองตัวสุ่มคนละค่า"""
    path = os.path.join(state_dir, "token")
    os.makedirs(state_dir, exist_ok=True)
    for _ in range(60):
        tok = _read_token(path)
        if tok:
            return tok
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # อีกตัวกำลังเขียน → รอแป๊บ · ไฟล์พังค้าง (เก่ากว่า 2 วิแต่อ่านไม่ได้) → เขียนทับ
            try:
                broken = time.time() - os.path.getmtime(path) > 2
            except OSError:
                broken = False
            if broken:
                tmp = f"{path}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="ascii") as f:
                    f.write(secrets.token_urlsafe(24))
                os.replace(tmp, path)
            time.sleep(0.05)
            continue
        tok = secrets.token_urlsafe(24)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(tok)
        return tok
    raise RuntimeError(f"สร้าง/อ่าน token ไม่ได้: {path}")


def isolate_flags(exe: str) -> list[str]:
    if exe not in _safe_mode_ok:
        try:
            r = subprocess.run([exe, "--help"], capture_output=True, timeout=30,
                               creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            _safe_mode_ok[exe] = SAFE_MODE.encode() in r.stdout + r.stderr
        except (OSError, subprocess.TimeoutExpired):
            _safe_mode_ok[exe] = False
    return CLAUDE_ISOLATE + ([SAFE_MODE] if _safe_mode_ok[exe] else [])


def find_claude() -> str | None:
    if os.environ.get("CLAUDE_BIN") and os.path.isfile(os.environ["CLAUDE_BIN"]):
        return os.environ["CLAUDE_BIN"]
    for name in ("claude", "claude.exe"):
        p = shutil.which(name)
        if p:
            return p
    # แอป Claude desktop บน Windows เก็บ CLI ไว้ตามเวอร์ชัน → เอาตัวใหม่สุด
    pats = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"),
            os.path.join(os.path.expanduser("~"), ".local", "bin", "claude*")]
    found = [p for pat in pats for p in glob.glob(pat)]
    return max(found, key=os.path.getmtime) if found else None


def fingerprint(data: dict) -> str:
    """เปลี่ยนเมื่องานเปลี่ยนจริง (ไม่ใช่แค่เวลาเดิน)"""
    parts = []
    for p in data["projects"]:
        for s in p["sessions"]:
            if s["state"] != "idle":
                parts.append((p["name"], s["id"], s["state"], s.get("reason"), s.get("last_tool"),
                              s.get("last_assistant", "")[:80], tuple(s.get("flags", []))))
        for w in p["worklogs"]:
            parts.append((p["name"], w.get("mtime")))
        if p["hub"]:
            parts.append((p["name"], p["hub"]["mtime"], tuple(l["mtime"] for l in p["hub"]["logs"])))
    return hashlib.sha1(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


def get_data(max_age: float = 10) -> dict:
    """ข้อมูลล่าสุด · เก็บใหม่ทีละรอบเดียว: คนที่มารอระหว่างอีกตัวกำลังเก็บ ได้ผล (หรือ error) ของรอบนั้นไปด้วย"""
    t0 = time.time()
    with lock:
        if state["data"] and t0 - state["data_at"] < max_age:
            return state["data"]
    with collect_lock:
        with lock:
            # รอบที่จบหลังเรามาถึง = สดพอสำหรับคำขอนี้ (รวม max_age=0 ของปุ่มสรุป)
            if state["data"] and (state["data_at"] >= t0 or time.time() - state["data_at"] < max_age):
                return state["data"]
            fail = state["collect_fail"]
            if fail and fail[0] >= t0:
                raise RuntimeError(fail[1])
        try:
            data = collect.collect(ARGS.root, ARGS.days, ARGS.per_project)
        except Exception as e:
            with lock:
                state["collect_fail"] = (time.time(), f"{type(e).__name__}: {e}"[:500])
            raise
        with lock:
            state.update(data=data, data_at=time.time(), digest=fingerprint(data), collect_fail=None)
        return data


def brief(data: dict) -> dict:
    """ตัด path/ข้อมูลซ้ำ ให้ prompt สั้น"""
    out = []
    for p in data["projects"]:
        if p["last_age_sec"] is not None and p["last_age_sec"] > 36 * 3600 and not p["worklogs"]:
            continue
        out.append({
            "project": p["name"],
            "last_activity_min_ago": None if p["last_age_sec"] is None else p["last_age_sec"] // 60,
            "worklogs": [{k: w.get(k) for k in ("worktree", "goal", "status", "failed", "log", "extra") if w.get(k)}
                         for w in p["worklogs"]],
            "hub": p["hub"] and {"title": p["hub"]["title"], "lanes": p["hub"]["lanes"],
                                 "logs": [{"lane": l["name"], "min_ago": l["age_sec"] // 60, "tail": l["tail"]}
                                          for l in p["hub"]["logs"][:6]]},
            "sessions": [{k: v for k, v in {
                "title": s.get("title"), "state": s["state"], "state_from": s.get("state_source"),
                "reason": s.get("reason"), "min_ago": s.get("state_age_sec", s["age_sec"]) // 60,
                "worktree": s.get("worktree"), "asked": s.get("first_user"),
                "last_user": s.get("last_user"), "last_tool": s.get("last_tool"),
                "last_reply": s.get("last_assistant"),
                "output_tokens": s.get("out_tokens"), "context_tokens": s.get("ctx_tokens"),
                "tool_calls": s.get("tool_calls"), "tool_errors_recent40": s.get("recent_errors"),
                "same_tool_call_repeat_recent40": s.get("repeat_max"),
                "warning_flags": s.get("flags"), "last_error": s.get("last_error"),
                "activity_5min": s.get("activity") if any(s.get("activity") or []) else None,
            }.items() if v not in (None, "", [])} for s in p["sessions"]],
        })
    return {"now": data["generated"], "compact_at": data.get("compact_at"), "projects": out}


PROMPT = """คุณคือผู้ช่วยสรุปสถานะ agent (แชต Claude Code) ของผู้ใช้ ที่วิ่งอยู่หลายโปรเจกต์ในเครื่องเดียว
ข้อมูลด้านล่างเป็น JSON ที่สคริปต์เก็บจาก worklog.md · กระดาน .hub · และ session ล่าสุด
state (state_from=mod คือสถานะจริงจากแชต · mtime คือเดาจากเวลาไฟล์):
  working=กำลังทำงาน · blocked=หยุดรอผู้ใช้ (กดอนุญาต/ตอบคำถาม — reason บอก) · waiting=จบเทิร์นแล้ว รอคำสั่งถัดไป · recent/idle=เงียบ
สัญญาณ: context_tokens (เทียบ compact_at = จุดที่แชตจะถูก compact) · tool_errors_recent40 / same_tool_call_repeat_recent40 สูง = อาจวนหรือติด · warning_flags = สคริปต์เตือนแล้ว · activity_5min = จำนวนก้าวต่อช่อง 5 นาทีย้อนหลัง 1 ชม. (เก่า→ใหม่)

ตอบเป็น JSON ล้วน ๆ อย่างเดียว (ไม่มี ``` ไม่มีข้อความอื่น) ตามโครงนี้:
{
  "overview": "1–2 ประโยค: กี่สายกำลังทำ · มีอะไรรอผู้ใช้ตัดสินใจไหม",
  "projects": [
    {
      "name": "ชื่อโปรเจกต์ตรงตัวตามข้อมูล",
      "health": "good | watch | stuck",
      "doing": "ประโยคเดียว: ตอนนี้ทำอะไรอยู่ (อ้างชื่อแชตสั้น ๆ)",
      "progress": "ประโยคเดียว: คืบ/ติด/วน + หลักฐานสั้น (ตัวเลข ขั้นที่ผ่าน เวลาที่ไม่ขยับ error/ซ้ำ)",
      "failed": "สิ่งที่ลองแล้วไม่เวิร์ก จาก worklog/log — ไม่มีให้ใส่ \"\"",
      "waiting_on": "คำถาม/เรื่องที่รอผู้ใช้ตัดสินใจ — ไม่มีให้ใส่ \"\""
    }
  ],
  "priorities": ["ไม่เกิน 3 ข้อ เรียงตามความเร่ง สั้น ๆ"]
}

กติกา:
- projects: เฉพาะโปรเจกต์ที่ขยับใน 24 ชม. หรือมี worklog/hub · เรียงจากล่าสุด
- health: good = เดินดี · watch = ควรเหลือบดู (ช้า/error/context ใกล้เต็ม/รอผู้ใช้) · stuck = ติดหรือวนอยู่ที่เดิม
- ภาษาไทย น้ำเสียงเพื่อน เรียกผู้ใช้ว่า "นาย" · แต่ละช่องสั้น (≤ 120 ตัวอักษร)
- failed / waiting_on: ไม่มีหรือไม่ชัด ให้ใส่ "" (สตริงว่าง) ห้ามเขียน "ไม่มี" หรือ "ไม่ชัดจากข้อมูล"
- ห้ามเดาเกินข้อมูล — ไม่แน่ใจให้เขียน "ไม่ชัดจากข้อมูล" · ห้ามใส่ path ยาว

ข้อมูล:
"""


def parse_summary(text: str) -> dict | None:
    """ดึง JSON จากคำตอบ (เผื่อโมเดลห่อ ``` มา) · ไม่ได้ → None แล้วหน้าเว็บโชว์ข้อความดิบ"""
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        d = json.loads(text[a:b + 1])
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("projects", []), list):
        return None
    d.setdefault("overview", "")
    d.setdefault("priorities", [])
    return d


def run_claude(argv: list[str], prompt: str) -> tuple[int, str, str]:
    """รัน claude -p แบบไม่มีหน้าต่าง · หมดเวลา → ฆ่าทั้งต้นไม้ process
    (subprocess.run ฆ่าแค่ลูกตรง — ถ้า claude เป็น .cmd หรือมีหลานถือ pipe อยู่ จะค้างเกิน timeout)"""
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=SUM_DIR,
                         env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=flags)
    try:
        out, err = p.communicate(prompt.encode("utf-8"), timeout=SUMMARY_TIMEOUT)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        else:
            p.kill()
        try:
            p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise RuntimeError(f"claude -p ไม่ตอบใน {SUMMARY_TIMEOUT // 60} นาที — ยกเลิกแล้ว")
    return p.returncode, out.decode("utf-8", "replace").strip(), err.decode("utf-8", "replace")


def try_start_summary() -> bool:
    """จองสิทธิ์สรุปใต้ lock · False = มีรอบที่กำลังสรุปอยู่แล้ว"""
    with lock:
        if state["running"]:
            return False
        state["running"] = True
        state["summary_error"] = ""
        return True


def summarize(force: bool = False) -> None:
    """เรียกหลัง try_start_summary() คืน True เท่านั้น"""
    t0 = time.time()
    try:
        data = get_data(max_age=0 if force else 10)
        digest = fingerprint(data)
        exe = find_claude()
        if not exe:
            raise RuntimeError("หา claude CLI ไม่เจอ — ตั้ง env CLAUDE_BIN เป็น path ของ claude.exe")
        os.makedirs(SUM_DIR, exist_ok=True)
        prompt = PROMPT + json.dumps(brief(data), ensure_ascii=False)
        code, text, err = run_claude(
            [exe, "-p", "--model", ARGS.model, "--no-session-persistence", "--output-format", "text", *isolate_flags(exe)],
            prompt)
        if code != 0 or not text:
            raise RuntimeError(f"claude -p exit {code}: {err[-400:] or text[-400:]}")
        summ = {"text": text, "data": parse_summary(text), "generated": collect.iso(time.time()), "digest": digest,
                "model": ARGS.model, "seconds": round(time.time() - t0, 1), "data_generated": data["generated"]}
        with open(SUM_FILE, "w", encoding="utf-8") as f:
            json.dump(summ, f, ensure_ascii=False)
        with lock:
            state.update(summary=summ, summ_digest=digest, summ_at=time.time(), fails=0)
    except Exception as e:  # noqa: BLE001 — โชว์บนหน้าเว็บ
        with lock:
            state["summary_error"] = str(e)[:600]
            state["summ_at"] = time.time()  # กันยิงซ้ำถี่ตอนพัง
            state["fails"] += 1
    finally:
        with lock:
            state["running"] = False


def loop() -> None:
    while True:
        try:
            get_data(max_age=0)
            with lock:
                state["collect_error"] = ""
                changed = state["digest"] != state["summ_digest"]
                # พังติดกัน (CLI หลุดล็อกอิน/โดนจำกัด) → ห่างขึ้นเท่าตัวทุกรอบ สูงสุด 32 เท่า ไม่ยิงซ้ำทุก 3 นาทีไปตลอด
                due = time.time() - state["summ_at"] >= ARGS.min_gap * 2 ** min(state["fails"], 5)
            if ARGS.auto and changed and due and try_start_summary():
                summarize()
        except Exception as e:  # noqa: BLE001
            with lock:
                state["collect_error"] = f"collect: {e}"[:600]
        time.sleep(ARGS.every)


COOKIE_AGE = 400 * 24 * 3600  # เพดานที่ Chrome/Edge ยอม · open_web ต่อ ?t= ให้ทุกครั้งที่เปิดอยู่แล้ว
DENIED_HTML = """<!doctype html>
<html lang="th"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent Dashboard</title>
<style>:root{color-scheme:light dark}body{font-family:system-ui,sans-serif;max-width:34em;margin:4em auto;padding:0 16px;line-height:1.7}
code{font-size:.95em}</style></head>
<body><h1 style="font-size:1.2em">เปิดหน้านี้ตรง ๆ ไม่ได้</h1>
<p>แดชบอร์ดมีข้อความจากแชตของนาย เลยล็อกด้วยรหัส — เปิดผ่าน <code>/agent-web</code> ในแชต
หรือ <code>python open_web.py</code> (ลิงก์ที่มันเปิดมีรหัสต่อท้าย)</p></body></html>
""".encode("utf-8")
DENIED_JSON = {"error": "ไม่มีสิทธิ์ (ไม่มี token) — เปิดหน้าเว็บใหม่ผ่าน /agent-web หรือ python open_web.py"}


def token_ok(value: str) -> bool:
    return bool(TOKEN) and hmac.compare_digest(value.encode("utf-8"), TOKEN.encode("utf-8"))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # เงียบ
        pass

    def end_headers(self) -> None:
        # ใส่ทุกคำตอบ (รวม send_error ของ http.server เอง): เวอร์ชัน + กันโดนฝังใน iframe/เดาชนิดไฟล์
        self.send_header("X-Agent-Dashboard", VERSION)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send(self, code: int, body: bytes, ctype: str, extra: tuple = ()) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def js(self, obj, code: int = 200) -> None:
        self.send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def cookie_name(self) -> str:
        return f"ad_token_{ARGS.port}"  # cookie ไม่แยกพอร์ต → ใส่พอร์ตในชื่อ (สอง server คนละพอร์ตไม่ทับกัน)

    def has_cookie(self) -> bool:
        # แยก Cookie เอง — SimpleCookie ทิ้งทั้งบรรทัดเมื่อเจอ cookie แปลก ๆ ของแอปอื่นบน 127.0.0.1
        name = self.cookie_name()
        for line in self.headers.get_all("Cookie") or []:
            for part in line.split(";"):
                k, _, v = part.strip().partition("=")
                if k == name and token_ok(v.strip()):
                    return True
        return False

    def unauthorized(self, path: str) -> None:
        if path.startswith("/api/"):
            self.js(DENIED_JSON, 401)
        elif path in ("/", "/index.html"):
            self.send(401, DENIED_HTML, "text/html; charset=utf-8")
        else:
            self.send(401, b"unauthorized", "text/plain")

    def summary_payload(self) -> dict:
        with lock:
            err = " · ".join(filter(None, [state["summary_error"], state["collect_error"]]))
            return {"summary": state["summary"], "running": state["running"], "error": err,
                    "stale": bool(state["summary"]) and state["digest"] != state["summ_digest"],
                    "auto": ARGS.auto, "model": ARGS.model}

    def allowed(self) -> bool:
        """กัน DNS rebinding: เว็บอื่นที่ชี้ชื่อโดเมนมา 127.0.0.1 จะส่ง Host เป็นชื่อของมัน → ปฏิเสธ
        คำขอที่เบราว์เซอร์บอกว่ามาจากเว็บอื่น (Sec-Fetch-Site) → ปฏิเสธ · same-site ด้วย: localhost พอร์ตอื่นนับเป็น site เดียวกัน
        แล้วได้ cookie SameSite=Strict ไปด้วย — ทางใช้งานจริงมีแค่ none (เปิดจากลิงก์/แถบ URL) กับ same-origin"""
        if self.headers.get("Host", "") not in (f"127.0.0.1:{ARGS.port}", f"localhost:{ARGS.port}"):
            self.send(403, b"forbidden host", "text/plain")
            return False
        if self.headers.get("Sec-Fetch-Site", "").strip().lower() in ("cross-site", "same-site"):
            self.send(403, b"forbidden: cross-site request", "text/plain")
            return False
        return True

    def do_GET(self) -> None:
        if not self.allowed():
            return
        u = urllib.parse.urlsplit(self.path)
        path = u.path
        if path in ("/", "/index.html"):
            q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
            if "t" in q:   # ลิงก์จาก open_web.py: ถูก → ฝาก cookie แล้วล้าง token ออกจากแถบ URL
                if token_ok(q["t"][0]):
                    cookie = f"{self.cookie_name()}={TOKEN}; HttpOnly; SameSite=Strict; Path=/; Max-Age={COOKIE_AGE}"
                    self.send(303, b"", "text/plain", (("Location", "/"), ("Set-Cookie", cookie)))
                else:
                    self.send(401, DENIED_HTML, "text/html; charset=utf-8")
                return
        if not self.has_cookie():
            self.unauthorized(path)
            return
        if path in ("/", "/index.html"):
            with open(os.path.join(WEB, "index.html"), "rb") as f:
                self.send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/api/data":
            try:
                self.js(dict(get_data(), limits=COUNTER.view()))  # dict ใหม่ — ไม่แตะตัวที่แคชไว้
            except Exception as e:  # noqa: BLE001 — หน้าเว็บโชว์ข้อความนี้ · มีข้อมูลรอบก่อนก็แนบไปด้วย
                with lock:
                    last = state["data"]
                self.js(dict(last or {}, error=f"เก็บข้อมูลไม่สำเร็จ — {e}"[:600]), 500)
        elif path == "/api/summary":
            self.js(self.summary_payload())
        else:
            self.send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        if not self.allowed():
            return
        if not self.has_cookie():
            self.unauthorized(urllib.parse.urlsplit(self.path).path)
            return
        if self.path.split("?")[0] != "/api/summary":
            self.send(404, b"not found", "text/plain")
            return
        # กันเว็บอื่นสั่งสรุป (กินโทเค็น): header ที่ตั้งเองบังคับ preflight และ server ไม่ตอบ CORS → เบราว์เซอร์บล็อก
        origin = self.headers.get("Origin")
        if self.headers.get("X-Agent-Dashboard") != "1" or (
                origin and origin not in (f"http://127.0.0.1:{ARGS.port}", f"http://localhost:{ARGS.port}")):
            self.send(403, b"forbidden", "text/plain")
            return
        if try_start_summary():
            threading.Thread(target=summarize, kwargs={"force": True}, daemon=True).start()
        self.js(self.summary_payload(), 202)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--root", default=collect.DEFAULT_ROOT)
    ap.add_argument("--days", type=float, default=3)
    ap.add_argument("--per-project", type=int, default=6)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--every", type=float, default=60, help="วินาทีระหว่างรอบเก็บข้อมูลพื้นหลัง")
    ap.add_argument("--min-gap", type=float, default=180, help="สรุปเองห่างกันอย่างน้อยกี่วินาที")
    ap.add_argument("--auto", action="store_true", help="ให้ AI สรุปเองเมื่องานเปลี่ยน (กินโทเค็น) · ไม่ใส่ = สรุปเฉพาะตอนกดปุ่ม")
    ap.add_argument("--no-auto", dest="auto", action="store_false", help=argparse.SUPPRESS)  # ค่าเดิมของ shortcut รุ่นก่อน
    return ap.parse_args(argv)


def main() -> None:
    global ARGS, TOKEN
    ARGS = parse_args()
    TOKEN = load_token(collect.STATE_DIR)
    if os.path.isfile(SUM_FILE):
        try:
            with open(SUM_FILE, encoding="utf-8") as f:
                s = json.load(f)
            state.update(summary=s, summ_digest=s.get("digest", ""))
        except ValueError:
            pass
    threading.Thread(target=loop, daemon=True).start()
    COUNTER.start()
    # Windows: SO_REUSEADDR ยอมให้สอง server ฟังพอร์ตเดียวกัน (คำขอเด้งไปตัวไหนก็ได้) → ปิด ให้ตัวที่สองล้มชัดๆ
    ThreadingHTTPServer.allow_reuse_address = os.name != "nt"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", ARGS.port), H)
    except OSError as e:
        sys.exit(f"พอร์ต {ARGS.port} ถูกใช้อยู่แล้ว ({e}) — มี server รันอยู่? ปิดด้วย python open_web.py --stop")
    if sys.stdout is not None:  # pythonw ที่ไม่ได้ redirect ไม่มี stdout
        # ไม่พิมพ์ token ลง log — เปิดผ่าน open_web.py ที่อ่าน token จากไฟล์เอง
        sys.stdout.buffer.write(f"agent-dashboard {VERSION} → http://127.0.0.1:{ARGS.port}  (auto={ARGS.auto} · "
                                f"claude: {find_claude()})\n".encode("utf-8"))
        sys.stdout.flush()
    srv.serve_forever()


ARGS: argparse.Namespace

if __name__ == "__main__":
    main()
