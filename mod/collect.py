"""เก็บสถานะ agent ทุกโปรเจกต์ → JSON ออก stdout (utf-8)

แหล่งข้อมูล (อ่านอย่างเดียว · เขียนแค่แคชใน %TEMP% และลบไฟล์สถานะของปลั๊กอินที่เก่าเกิน 30 วัน):
  1. <โปรเจกต์>/.claude/worklog.md  (+ worktree ใต้ .claude/worktrees/* และ git worktree ที่อยู่ที่อื่น) — โครงของ orchestrator agent
  2. <โปรเจกต์>/.hub/board.md + .hub/log-*.md                            — โครงของ hub-orchestrator
  3. ~/.claude/projects/<slug>/<session>.jsonl                           — session ล่าสุด + cwd ทุกอันที่เคยมีแชต
     (โปรเจกต์ = ลูกชั้นเดียวของ root ∪ ทุกโฟลเดอร์ที่ Claude Code เคยเปิดแชต ไม่ว่าอยู่ที่ไหน)
  4. ~/.claude/agent-status/<session>.json                               — สถานะจริงที่ปลั๊กอินเขียน

ใช้:  python collect.py [--root ~/Documents] [--days 3] [--per-project 6] [--pretty] [--max-age 25] [--paths]
path ตั้งได้ทาง env: CLAUDE_CONFIG_DIR · AGENT_DASH_ROOT · AGENT_DASH_STATUS_DIR (ดูหัว HOME ข้างล่าง)
ใช้ทั้งแผง mod (agent-dashboard) และ server.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sys
import threading
import time

HOME = os.path.expanduser("~")
# ตั้งค่า path ได้ทาง env (เครื่องอื่น / โฟลเดอร์อื่น) — ค่าเริ่มคือของเครื่องนี้
#   CLAUDE_CONFIG_DIR     โฟลเดอร์ config ของ Claude Code (ค่าเริ่ม ~/.claude) — ตัวแปรเดียวกับที่ Claude Code ใช้
#   AGENT_DASH_ROOT       โฟลเดอร์ที่เก็บโปรเจกต์ (ค่าเริ่ม ~/Documents) · --root ทับได้
#   AGENT_DASH_STATUS_DIR โฟลเดอร์ไฟล์สถานะที่ mod เขียน (ค่าเริ่ม <CLAUDE_CONFIG_DIR>/agent-status)
CLAUDE_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
DEFAULT_ROOT = os.environ.get("AGENT_DASH_ROOT") or os.path.join(HOME, "Documents")
PROJECTS_DIR = os.path.join(CLAUDE_DIR, "projects")
HERE = os.path.dirname(os.path.abspath(__file__))
# ของที่ต้องอยู่รอดข้ามการอัปเดตปลั๊กอิน (ปลั๊กอินถูกก๊อปไป cache ใหม่ทุกเวอร์ชัน)
STATE_DIR = os.environ.get("AGENT_DASH_STATE_DIR") or os.path.join(CLAUDE_DIR, "agent-dashboard")
SUMMARIZER_CWD = os.path.join(STATE_DIR, ".summarizer")  # session ของชั้น AI สรุปเอง — ไม่นับ

TMP = os.environ.get("TEMP") or os.environ.get("TMPDIR") or "/tmp"
# แชตที่เปิดค้างยังรันปลั๊กอินรุ่นเก่า (คนละโฟลเดอร์ cache) → แคชผลลัพธ์/ผลอ่าน session ผูกกับโค้ดรุ่นนี้
# ด้วย hash ของไฟล์เอง — รุ่นเก่าเขียนชื่ออื่น จะได้ไม่เสิร์ฟผลของรุ่นเก่าให้แผงรุ่นใหม่ (เจอจริง 1 ธ.ค. 69)
with open(os.path.abspath(__file__), "rb") as _f:
    CODE_VER = hashlib.sha1(_f.read()).hexdigest()[:8]
CACHE = os.path.join(TMP, f"agent-dashboard-collect-{CODE_VER}.json")   # main() เติม hash ของ root
PARSE_CACHE = os.path.join(TMP, f"agent-dashboard-parse-{CODE_VER}.json")
USAGE_CACHE = os.path.join(TMP, "agent-dashboard-usage.json")
STATUS_DIR = os.environ.get("AGENT_DASH_STATUS_DIR") or os.path.join(CLAUDE_DIR, "agent-status")
# AGENT_DASH_APP_DATA โฟลเดอร์ข้อมูลของแอป Claude desktop (ค่าเริ่ม %LOCALAPPDATA%\Claude-Data) — ใช้ทำลิงก์ "เปิดแชต"
APP_DATA = os.environ.get("AGENT_DASH_APP_DATA") or os.path.join(os.environ.get("LOCALAPPDATA") or HOME, "Claude-Data")

WORKING_SEC = 120      # ไฟล์ session ขยับภายใน 2 นาที = กำลังทำ
RECENT_SEC = 30 * 60   # ภายใน 30 นาที = เพิ่งทำ


def iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def read_text(path: str, limit: int = 400_000) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def tail_lines(text: str, n: int) -> list[str]:
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    return [clip(l, 300) for l in lines[-n:]]


# ---------- worklog.md ----------

SECTION_KEYS = [
    ("goal", ("เป้า", "goal")),
    ("status", ("สถานะ", "status")),
    ("failed", ("ไม่เวิร์ก", "ลองแล้ว", "failed", "dead end")),
    ("log", ("log",)),
]


def split_sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    cur = None
    buf: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^#{2,3}\s+(.*)", line)
        if m:
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1).strip(), []
        elif cur is not None:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def parse_worklog(path: str) -> dict:
    text = read_text(path)
    secs = split_sections(text)
    res: dict = {"path": path, "mtime": iso(os.path.getmtime(path))}
    for key, words in SECTION_KEYS:
        for head, body in secs.items():
            if any(w.lower() in head.lower() for w in words):
                res[key] = body
                break
    if "log" in res:
        res["log"] = tail_lines(res["log"], 6)
    for k in ("goal", "status", "failed"):
        if k in res:
            res[k] = clip(res[k], 900)
    # หัวข้ออื่นที่ไม่รู้จัก (เช่น "ไอเดียให้ดูต่อ") เก็บชื่อ + บรรทัดแรกๆ ไว้
    known = {h for h in secs for _, ws in SECTION_KEYS if any(w.lower() in h.lower() for w in ws)}
    extra = {h: clip(b, 400) for h, b in secs.items() if h not in known and b}
    if extra:
        res["extra"] = extra
    return res


# ---------- .hub ----------

def parse_table(text: str, after_heading: str) -> list[list[str]]:
    rows: list[list[str]] = []
    on = False
    for line in text.splitlines():
        if re.match(r"^##\s+" + re.escape(after_heading), line):
            on = True
            continue
        if on and line.startswith("## "):
            break
        if on and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            rows.append([clip(c, 260) for c in cells])
    return rows


def parse_hub(hub_dir: str) -> dict:
    board = os.path.join(hub_dir, "board.md")
    text = read_text(board)
    title = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), "")
    rows = parse_table(text, "สาย")
    lanes = []
    if len(rows) > 1:
        header = rows[0]
        for r in rows[1:]:
            lanes.append({header[i] if i < len(header) else str(i): v for i, v in enumerate(r)})
    logs = []
    for lp in sorted(glob.glob(os.path.join(hub_dir, "log-*.md"))):
        mt = os.path.getmtime(lp)
        logs.append({
            "name": os.path.basename(lp)[4:-3],
            "path": lp,
            "mtime": iso(mt),
            "age_sec": int(time.time() - mt),
            "tail": tail_lines(read_text(lp), 3),
        })
    logs.sort(key=lambda x: x["age_sec"])
    return {
        "path": board,
        "mtime": iso(os.path.getmtime(board)),
        "title": title,
        "lanes": lanes,
        "logs": logs,
    }


# ---------- sessions ----------

SYS_RE = re.compile(r"<(system-reminder|command-[\w-]+|local-command-[\w-]+)>.*?</\1>", re.S)


def msg_text(message) -> str:
    if not isinstance(message, dict):
        return ""
    c = message.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def last_tool(message) -> str | None:
    c = message.get("content") if isinstance(message, dict) else None
    if not isinstance(c, list):
        return None
    for b in reversed(c):
        if isinstance(b, dict) and b.get("type") == "tool_use":
            inp = b.get("input") or {}
            hint = (inp.get("description") or inp.get("file_path") or inp.get("pattern")
                    or inp.get("command") or inp.get("prompt") or inp.get("skill") or "")
            return clip(f"{b.get('name')}: {hint}", 160)
    return None


def json_lines(blob: bytes):
    for raw in blob.splitlines():
        try:
            yield json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue


TURN_ORIGINS_NOT_USER = ("task-notification", "peer")   # ข้อความที่ระบบ/แชตอื่นส่งเข้ามา ไม่ใช่ผู้ใช้พิมพ์
INTERRUPTED = "[Request interrupted by user"   # "…]" หรือ "… for tool use]"
# ใครเริ่มเทิร์น (ช่อง turnOrigin ของแอปเดสก์ท็อป · นับจริง 2 ธ.ค. 69): human = นายพิมพ์ · host_synthetic = แอปปลุกเพราะแชตที่
# เราเปิดรายงานกลับ · peer = อีกแชตส่งข้อความมา · task_notification = งานเบื้องหลังจบ · scheduled = งานตั้งเวลา
AUTO_ORIGINS = {"host_synthetic": "แชตย่อยรายงาน", "peer": "อีกแชตส่งมา",
                "task_notification": "งานเบื้องหลังจบ", "scheduled": "งานตั้งเวลา"}
ORIGIN_OF_KIND = {"human": "human", "task-notification": "task_notification", "peer": "peer"}
WRAP_UP = "__wrap_up"   # กล่องท้ายเทิร์นของแอป (mcp__ccd_turn__wrap_up): มี ask = รอนายตัดสิน · ไม่มี = ไม่มีอะไรค้าง


def turn_origin(d: dict, txt: str) -> str:
    o = d.get("turnOrigin")
    if isinstance(o, str) and o:
        return o
    kind = d["origin"].get("kind") if isinstance(d.get("origin"), dict) else None
    if kind:
        return ORIGIN_OF_KIND.get(kind, kind)
    return "task_notification" if txt.startswith("<task-notification>") else "human"


def wrap_up_input(message) -> dict | None:
    c = message.get("content") if isinstance(message, dict) else None
    for b in reversed(c if isinstance(c, list) else []):
        if isinstance(b, dict) and b.get("type") == "tool_use" and str(b.get("name", "")).endswith(WRAP_UP):
            return b.get("input") if isinstance(b.get("input"), dict) else {}
    return None


def only_tool_results(message) -> bool:
    c = message.get("content") if isinstance(message, dict) else None
    return isinstance(c, list) and bool(c) and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in c)


def parse_session(path: str, pcache: dict | None = None) -> dict | None:
    """อ่านหัว/ท้าย transcript · ผลที่ไม่ขึ้นกับเวลาปัจจุบันเก็บแคชตาม (ขนาด, mtime) — ไฟล์ไม่เปลี่ยนไม่อ่านซ้ำ"""
    st = os.stat(path)
    ct = os.path.join(path[:-6], "custom-title.json")
    try:
        ct_mt = os.path.getmtime(ct)
    except OSError:
        ct_mt = 0
    key = [st.st_size, st.st_mtime, ct_mt]
    hit = (pcache or {}).get(path)
    if hit and hit[0] == key:
        info = dict(hit[1])
    else:
        info = read_session(path, st, ct)
        if pcache is not None:
            pcache[path] = [key, info]
    if not info:
        return None
    info = dict(info)
    # เวลาของบันทึกล่าสุด ไม่ใช่ mtime: CLI ต่อท้ายไฟล์ด้วยบันทึกไม่มีเวลา (cost-state ฯลฯ) ตอนปิด process
    # วัดจริง: mtime ช้ากว่าบันทึกสุดท้าย 75 นาที → แชตเงียบขึ้นว่า "เพิ่งทำ"
    a = info["age_sec"] = int(time.time() - min(st.st_mtime, info.get("last_ts") or st.st_mtime))
    info["state"] = "working" if a < WORKING_SEC else "recent" if a < RECENT_SEC else "idle"
    info["state_source"] = "mtime"
    # PowerShell: single quote = ตัวอักษรตรงตัว ($ ` ไม่ถูกแปล) · ' ใน path เขียนซ้อนเป็น ''
    info["resume"] = "cd '{}'; claude --resume {}".format(info["cwd"].replace("'", "''"), info["id"])
    return info


def read_session(path: str, st: os.stat_result, ct: str) -> dict | None:
    info: dict = {"id": os.path.basename(path)[:-6], "path": path, "mtime": iso(st.st_mtime)}
    with open(path, "rb") as f:
        head = f.read(600_000)
        f.seek(max(0, st.st_size - 900_000))
        tail = f.read()
    first_user = None
    for d in json_lines(head):
        if "cwd" in d and "cwd" not in info:
            info["cwd"] = d["cwd"]
            info["branch"] = d.get("gitBranch")
        if d.get("type") == "user" and first_user is None and not d.get("isSidechain"):
            t = SYS_RE.sub("", msg_text(d.get("message"))).strip()
            if t and not t.startswith("Caveat:"):
                first_user = t
        if d.get("type") == "custom-title":
            info["title"] = d.get("customTitle")
        if "cwd" in info and first_user:
            break
    last_asst = last_user = None
    tool = None
    turn_end = asst_ts = last_ts = None   # เทียบกับไฟล์สถานะของปลั๊กอิน (apply_status) — จับเทิร์นที่ปลั๊กอินไม่ได้บันทึก
    aborted = False
    # เทิร์นล่าสุด: ใครเริ่ม · เรียกกล่องท้ายเทิร์นไหม · คำถามที่ยังค้าง (ล้างเมื่อนายพิมพ์เทิร์นใหม่เท่านั้น —
    # เทิร์นที่ระบบปลุกทีหลังไม่ได้ตอบคำถามแทนนาย) · ข้อความผู้ใช้เป็นแค่ "ผู้สมัคร" จนกว่าโมเดลจะตอบ:
    # คำสั่งในเครื่อง (/agent-board) ไม่มีเทิร์นตามมา จึงไม่ล้างผลของเทิร์นก่อน
    origin = pending = None
    wrapped = wrap_blocked = False
    ask = recap = ""
    for d in json_lines(tail):
        t = d.get("type")
        last_ts = rec_ts(d) or last_ts
        if t == "custom-title":
            info["title"] = d.get("customTitle")
        elif t == "assistant" and not d.get("isSidechain"):
            m = d.get("message") or {}
            if pending:
                origin, pending, wrapped = pending, None, False
                if origin == "human":
                    ask, wrap_blocked = "", False
            w = wrap_up_input(m)
            if w is not None:
                wrapped = True
                ask = str(w.get("ask") or "").strip() or ask
                wrap_blocked = wrap_blocked or bool(w.get("blocked"))
                recap = str(w.get("recap") or "").strip()
            txt = msg_text(m).strip()
            if txt:
                last_asst = txt
            if m.get("model") == "<synthetic>":
                # ข้อความที่แอปแทรกเอง (ติดลิมิต · ไม่ได้ล็อกอิน) = เทิร์นจบ ไม่ใช่ก้าวของโมเดล
                turn_end = rec_ts(d) or turn_end
                continue
            info["model"] = m.get("model") or info.get("model")
            asst_ts = rec_ts(d) or asst_ts
            if m.get("stop_reason") == "end_turn":
                turn_end = asst_ts or turn_end
                aborted = False
            tool = last_tool(m) or tool
            if "cwd" not in info and d.get("cwd"):
                info["cwd"] = d["cwd"]
        elif t == "system" and d.get("subtype") == "stop_hook_summary" and not d.get("isSidechain"):
            turn_end = rec_ts(d) or turn_end
        elif t == "user" and not d.get("isSidechain"):
            txt = SYS_RE.sub("", msg_text(d.get("message"))).strip()
            if txt.startswith(INTERRUPTED):
                # กด Esc / ปฏิเสธ tool: ไม่มี end_turn / stop_hook_summary · ข้อความนี้คือจุดจบเทิร์น
                turn_end = rec_ts(d) or turn_end
                aborted = True
                continue
            if d.get("isMeta") or d.get("isCompactSummary"):
                continue   # เนื้อสกิลที่โหลด · สรุปตอน compact — ไม่ใช่สิ่งที่นายพิมพ์
            if not only_tool_results(d.get("message")):
                pending = turn_origin(d, txt)
            kind = (d.get("origin") or {}).get("kind") if isinstance(d.get("origin"), dict) else None
            if txt and d.get("turnOrigin") != "host_synthetic" and kind not in TURN_ORIGINS_NOT_USER:
                last_user = txt
    if "cwd" not in info:
        return None
    # ปลั๊กอินที่ติดตั้งรันจาก cache จึงเทียบด้วยชื่อโฟลเดอร์ ไม่ใช่ path เต็ม
    if ".summarizer" in os.path.normcase(os.path.normpath(info["cwd"])).split(os.sep):
        return None
    if not info.get("title") and os.path.isfile(ct):
        try:
            info["title"] = json.loads(read_text(ct)).get("customTitle")
        except ValueError:
            pass
    info["first_user"] = clip(first_user or "", 240)
    info["last_user"] = clip(last_user or "", 240)
    info["last_assistant"] = clip(last_asst or "", 500)
    info["last_tool"] = tool
    info["turn_end_ts"] = turn_end
    info["turn_aborted"] = aborted
    info["turn_origin"] = origin or "human"
    info["wrapped"] = wrapped
    info["ask"] = clip(ask, 200)
    info["wrap_blocked"] = wrap_blocked
    info["wrap_recap"] = clip(recap, 200)
    info["asst_ts"] = asst_ts
    info["last_ts"] = last_ts
    return info


# ---------- สถานะจริงจาก mod (~/.claude/agent-status/<session>.json) ----------
# mod agent-dashboard ในทุกแชตเขียนไฟล์นี้ตอน turn.start / turn.complete / ขอสิทธิ์ / ถามผู้ใช้ / session.end

BLOCKED = {"permission": "รอนายกดอนุญาต", "asking": "รอนายตอบคำถาม"}
WAITING_MAX_SEC = 24 * 3600   # จบเทิร์นเกินนี้ = idle
STALE_WORKING_SEC = 15 * 60   # "working" แต่ไฟล์ไม่ขยับเกินนี้ = น่าจะปิดแอปกลางเทิร์น
QUESTION_RE = re.compile(r"(\?|？|ไหม|มั้ย|หรือเปล่า|เอาแบบไหน|เลือก)\s*[\"'”)]*\s*$")
# คำถามกลางประโยคท้าย ๆ ("…เปิดเพจแยกไหม ตอบพร้อมข้อ 4 ได้เลย") · ? ที่ตามด้วยตัวอักษร (URL ?q= · a ? b) ไม่นับ
QUESTION_MID_RE = re.compile(r"[?？](?=[\s\"'”)\]]|$)|(ไหม|มั้ย|หรือเปล่า|หรือไม่)(?=[\s\"'”)\],.!…]|$)")


def is_question(tail: str) -> bool:
    """จบเทิร์นด้วยคำถาม: ท้ายสุดเป็นคำถาม หรือ 2 บรรทัดท้ายมีคำถาม
    วัด 1 ธ.ค. 69 (คำตอบท้าย 3,074): ยึดท้ายสุดอย่างเดียวจับได้ 108 หลุด 54"""
    tail = (tail or "").strip()
    if QUESTION_RE.search(tail):
        return True
    lines = [x.strip() for x in tail.splitlines() if x.strip()]
    return bool(QUESTION_MID_RE.search(" ".join(lines[-2:])[-200:]))


def judge_turn(s: dict, tail: str) -> tuple[bool, bool, str]:
    """เทิร์นที่จบแล้วรอนายจริงไหม → (ต้องตอบ, จบแล้วไม่มีอะไรรอ, เหตุผล)
    เจอจริง 2 ธ.ค. 69: คิวขึ้น 25 แชต ส่วนใหญ่กดเข้าไปแล้วไม่มีอะไรให้ทำ (งานจบ · แชตหลักรับรายงานจากแชตย่อย)
    ส่วนคำถามจริงที่อยู่ในกล่องท้ายเทิร์น ตัวจับคำถามจากท้ายข้อความมองไม่เห็นเลย"""
    if s.get("ask"):
        return True, False, f"ถาม: {s['ask']}"
    if s.get("wrap_blocked"):
        return True, False, "ติดอยู่ รอนาย" + (f": {s['wrap_recap']}" if s.get("wrap_recap") else "")
    origin = s.get("turn_origin") or "human"
    if s.get("wrapped") or origin in AUTO_ORIGINS:
        # กล่องบอกว่าไม่มีอะไรค้าง / ไม่มีใครพิมพ์ → นับเป็นคำถามเฉพาะเมื่อข้อความจบด้วยคำถามจริง ๆ
        # ("ไหม" กลางบรรทัด เช่น "ถ้าจะให้แก้ไหม บอกได้" ไม่นับ)
        if QUESTION_RE.search(tail):
            return True, False, "จบเทิร์นด้วยคำถาม"
        if s.get("wrapped"):
            return False, True, "จบงานแล้ว ไม่มีอะไรรอ"
        return False, True, f"อัปเดตอัตโนมัติ ({AUTO_ORIGINS[origin]}) ไม่ได้ถามนาย"
    q = is_question(tail)
    return q, False, "จบเทิร์นด้วยคำถาม" if q else "จบเทิร์นแล้ว"


STATUS_KEEP_SEC = 30 * 86400   # ไฟล์สถานะเก่ากว่านี้ลบทิ้ง (แชตละไฟล์ ไม่มีใครลบ → บวมเรื่อย ๆ)


def load_status(since: float) -> dict[str, dict]:
    """อ่านเฉพาะไฟล์ที่ขยับหลัง since (ช่วงที่สแกน) · ไฟล์เก่าเกิน 30 วันลบ"""
    out = {}
    old = time.time() - STATUS_KEEP_SEC
    for p in glob.glob(os.path.join(STATUS_DIR, "*.json")):
        if os.path.basename(p).startswith("_"):   # _limits.json ฯลฯ ไม่ใช่สถานะแชต (limits.py อ่านเอง)
            continue
        try:
            mt = os.path.getmtime(p)
            if mt < old:
                os.remove(p)
                continue
            if mt < since:
                continue
            d = json.loads(read_text(p, 20_000))
            out[d.get("id") or os.path.basename(p)[:-5]] = d
        except (ValueError, OSError):
            continue
    return out


def reconcile(s: dict, state: str, since: float) -> tuple[str, float, bool]:
    """ไฟล์สถานะขัดกับ transcript → เชื่อ transcript · คืน (สถานะ, ตั้งแต่, เปลี่ยนไหม)
    เจอจริง: เทิร์นที่งานเบื้องหลังปลุก ปลั๊กอินไม่ได้เขียนสถานะ (ค้าง "รอนาย" ทั้งที่ทำงาน) ·
    ปลั๊กอินรุ่นเก่า/โหลดใหม่กลางเทิร์น พลาด turn.complete (ค้าง "ทำงาน" ทั้งที่จบเทิร์นแล้ว)"""
    end, act = s.get("turn_end_ts"), s.get("asst_ts")
    if not since:
        return state, since, False
    if state == "working":
        # จบเทิร์นหลังจากเขียน working และไม่มีก้าวใหม่หลังจบ = จบเทิร์นแล้วจริง
        if end and end > since and (not act or act <= end + 1):
            return "waiting", end, True
    elif state in ("waiting", "permission", "asking"):
        # โมเดลขยับหลังจากที่ไฟล์บอกว่ารอ = มีเทิร์นใหม่ที่ปลั๊กอินไม่ได้บันทึก (หรือกดอนุญาต/ตอบไปแล้ว)
        if act and act > since + 2:
            if end and end >= act - 1:
                return "waiting", end, True
            return "working", act, True
    return state, since, False


def parked(s: dict, st: dict, in_app: bool) -> float | None:
    """แชตในแอปเดสก์ท็อปที่จบเทิร์นแล้วโดนแอปพัก process (session.end reason other) → เวลาจบเทิร์น
    แชตยังอยู่ในแถบข้าง กดต่อได้ = ยังรอนาย · เจอจริง 1 ธ.ค.: 7 แชตใน 80 นาทีหลุดคิวเพราะถูกนับเป็น "ปิดแล้ว"
    /exit (prompt_input_exit) · /clear · logout = ปิดจริง · แชตเทอร์มินัลที่ปิดหน้าต่างก็ถือว่าปิด"""
    if st.get("state") != "ended" or st.get("endReason") != "other" or not in_app:
        return None
    end, act = s.get("turn_end_ts"), s.get("asst_ts")
    if end and (not act or act <= end + 1):
        return end
    return None


def apply_status(s: dict, st: dict | None, in_app: bool = False) -> None:
    if not st:
        return
    now = time.time()
    since = (st.get("since") or 0) / 1000
    from_transcript = {"state": "waiting", "answerTail": (s.get("last_assistant") or "")[-240:],
                       "aborted": s.get("turn_aborted")}
    end = parked(s, st, in_app)
    if end:
        st, since = from_transcript, end
    state, since, fixed = reconcile(s, st.get("state"), since)
    if fixed:   # คำตอบท้ายจาก transcript แทน answerTail เก่าในไฟล์สถานะ
        st = dict(from_transcript, state=state)
    elif state == "waiting" and not end:
        # ปลั๊กอินโหลดใหม่/แอปปลุก process → เขียน waiting since=ตอนนี้ answerTail ว่าง ทับของเดิม
        # เทิร์นจบก่อนนั้นและไม่มีก้าวใหม่ = รอมาตั้งแต่จบเทิร์น (ไม่ใช่เพิ่งรอ) · คำถามดูจาก transcript
        t_end, act = s.get("turn_end_ts"), s.get("asst_ts")
        if t_end and t_end < since and (not act or act <= t_end + 1):
            since = t_end
            if not (st.get("answerTail") or "").strip():
                st = dict(st, answerTail=from_transcript["answerTail"], aborted=st.get("aborted") or s.get("turn_aborted"))
    age = int(now - since) if since else s["age_sec"]
    s["state_source"] = "transcript" if fixed or end else "mod"
    s["state_age_sec"] = age
    if state == "working":
        # subagent แบบรอผล (foreground) วิ่งนานได้โดย transcript หลักไม่ขยับ — ยังทำงานอยู่ ไม่ใช่ค้าง
        stale = age > STALE_WORKING_SEC and s["age_sec"] > STALE_WORKING_SEC and not s.get("subagents_running")
        s["state"] = "idle" if stale else "working"
        if stale:
            s["reason"] = "ค้างสถานะทำงาน (แอปอาจปิดกลางเทิร์น)"
    elif state in BLOCKED:
        if age < WAITING_MAX_SEC:
            s["state"] = "blocked"
            s["reason"] = BLOCKED[state] + (f" · {st['tool']}" if st.get("tool") else "")
        else:   # รอเกินวัน = แชตน่าจะปิดไปทั้งที่กล่องยังค้าง (session.end ไม่ได้ยิง) — ไม่ค้างคิวตลอดไป
            s["state"] = "idle"
            s["reason"] = "ค้างรอนายเกิน 24 ชม. (แชตอาจปิดไปแล้ว)"
    elif state == "waiting":
        tail = (st.get("answerTail") or "").strip()
        if st.get("aborted"):
            s["question"], s["settled"], s["reason"] = False, False, "นายหยุดกลางเทิร์น"
        else:
            s["question"], s["settled"], s["reason"] = judge_turn(s, tail)
        s["state"] = "waiting" if age < WAITING_MAX_SEC else "idle"
        if tail and not s.get("last_assistant"):
            s["last_assistant"] = clip(tail, 500)
    elif state == "ended":
        s["state"] = "idle"
        s["reason"] = "ปิดแชตแล้ว"


# ---------- โทเค็น / context / สัญญาณวน (อ่านต่อจากตำแหน่งเดิม ไม่อ่านไฟล์ใหม่ทั้งไฟล์) ----------

RECENT_TOOLS = 40
ACT_WINDOW = 3600   # กราฟกิจกรรมย้อนหลัง 1 ชม.
ACT_BUCKET = 300    # ช่องละ 5 นาที → 12 ช่อง


def rec_ts(d: dict) -> float | None:
    ts = d.get("timestamp")
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def bump(u: dict, ts: float | None, err: bool = False, tok: int = 0) -> None:
    """นับก้าว (คำตอบของโมเดลหนึ่งครั้ง) / error / โทเค็น ลงนาทีที่เกิด · เก็บแค่ชั่วโมงล่าสุด
    แถว = [นาที, ก้าว, error, โทเค็น]"""
    if ts is None or ts < time.time() - ACT_WINDOW:
        return
    m = int(ts // 60) * 60
    act = u.setdefault("act", [])
    if not act or act[-1][0] != m:
        act.append([m, 0, 0, 0])
    row = act[-1]
    if err:
        row[2] += 1
    else:
        row[1] += 1
        row[3] += tok


def weigh(us: dict) -> int:
    """โทเค็นที่กินในคำตอบหนึ่งครั้ง · อ่านจากแคชคิด 1/10 (ราคาอ่านแคชคือ 1/10 ของ input)"""
    g = lambda key: us.get(key, 0) or 0
    return g("input_tokens") + g("cache_creation_input_tokens") + g("output_tokens") + g("cache_read_input_tokens") // 10


def compact_window() -> int:
    """จุด auto-compact ของเครื่องนี้ (settings.json autoCompactWindow) — ไม่มีก็ถือ 400k"""
    try:
        with open(os.path.join(CLAUDE_DIR, "settings.json"), encoding="utf-8") as f:
            return int(json.load(f).get("autoCompactWindow") or 400_000)
    except (OSError, ValueError, TypeError):
        return 400_000


COMPACT_AT = compact_window()
# tool จดงาน/รอ ที่เรียกซ้ำด้วย input เดิมเป็นเรื่องปกติ (update_plan {"advance": true}) — ไม่นับเป็นสัญญาณวน
NOT_LOOP = ("mcp__ccd_", "TodoWrite", "Task", "ScheduleWakeup", "Monitor")


def tool_sig(b: dict) -> str:
    inp = json.dumps(b.get("input"), sort_keys=True, ensure_ascii=False)
    return f"{b.get('name')}:{hashlib.sha1(inp.encode()).hexdigest()[:8]}"


def update_usage(path: str, cache: dict) -> dict:
    size = os.path.getsize(path)
    u = cache.get(path)
    if not u or size < u.get("offset", 0):
        u = {"offset": 0, "out": 0, "ctx": 0, "tools": 0, "errors": 0, "last_id": "", "recent": [], "last_error": ""}
    if size > u["offset"]:
        with open(path, "rb") as f:
            f.seek(u["offset"])
            blob = f.read()
        end = blob.rfind(b"\n") + 1  # เฉพาะบรรทัดที่เขียนจบแล้ว
        for d in json_lines(blob[:end]):
            if d.get("isSidechain"):
                continue
            t = d.get("type")
            m = d.get("message") if isinstance(d.get("message"), dict) else {}
            if t == "assistant":
                if m.get("model") == "<synthetic>":   # ข้อความที่แอปแทรก (ติดลิมิต ฯลฯ) usage เป็น 0 — อย่ารีเซ็ต context
                    continue
                us = m.get("usage") or {}
                if m.get("id") and m.get("id") != u["last_id"] and us:
                    u["last_id"] = m["id"]
                    u["out"] += us.get("output_tokens", 0) or 0
                    u["ctx"] = sum(us.get(k, 0) or 0 for k in
                                   ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                for b in m.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        u["tools"] += 1
                        if not str(b.get("name", "")).startswith(NOT_LOOP):
                            u["recent"].append([tool_sig(b), 0])
            elif t == "user":
                c = m.get("content")
                if isinstance(c, list):
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                            u["errors"] += 1
                            for r in reversed(u["recent"]):
                                if r[1] == 0:
                                    r[1] = 1
                                    break
                            txt = b.get("content")
                            if isinstance(txt, list):
                                txt = " ".join(x.get("text", "") for x in txt if isinstance(x, dict))
                            u["last_error"] = clip(str(txt or ""), 200)
        u["recent"] = u["recent"][-RECENT_TOOLS:]
        u["offset"] += end
        cache[path] = u
    return u


def usage_view(u: dict) -> dict:
    sigs = [r[0] for r in u["recent"]]
    repeat = max((sigs.count(x) for x in set(sigs)), default=0)
    errs = sum(r[1] for r in u["recent"])
    v = {"out_tokens": u["out"], "ctx_tokens": u["ctx"], "tool_calls": u["tools"],
         "tool_errors": u["errors"], "recent_errors": errs, "repeat_max": repeat}
    flags = []
    if repeat >= 5:
        flags.append(f"เรียก tool เดิมซ้ำ {repeat} ครั้งใน {len(sigs)} ครั้งล่าสุด")
    if errs >= 5:
        flags.append(f"tool error {errs} ใน {len(sigs)} ครั้งล่าสุด")
    if u["ctx"] >= COMPACT_AT * 0.85:
        flags.append(f"context {u['ctx'] // 1000}k ใกล้จุด compact {COMPACT_AT // 1000}k")
    if flags:
        v["flags"] = flags
        if errs and u.get("last_error"):
            v["last_error"] = u["last_error"]
    # ป้ายสุขภาพ: loop = เรียกคำสั่งเดิมซ้ำ · warn = error เยอะ / context ใกล้ compact · ok
    v["health"] = "loop" if repeat >= 5 else "warn" if flags else "ok"
    return v


# ---------- กราฟกิจกรรม: แคช + ตำแหน่งอ่านแยกจากโทเค็น ----------
# แชตที่เปิดค้างอยู่อาจยังรัน collect.py รุ่นเก่า (ปลั๊กอินอัปเดตแล้วต้องเปิดแชตใหม่) — ถ้าใช้ offset ร่วม
# รุ่นเก่าจะอ่านบรรทัดใหม่ไปก่อนโดยไม่นับกราฟ แล้วกราฟขาดเงียบ ๆ → แยกไฟล์ ให้รุ่นเก่าแตะไม่ถึง

# เปลี่ยนรูปแถวเมื่อไร ต้องเปลี่ยนชื่อไฟล์ด้วย (-v2 → -v3) — รุ่นเก่าที่ยังรันอยู่จะได้ไม่เลื่อนตำแหน่งอ่านของรุ่นใหม่
ACT_CACHE = os.path.join(TMP, "agent-dashboard-activity-v2.json")
ACT_FIRST_READ = 8_000_000  # ไฟล์ที่ไม่เคยเห็น อ่านแค่ท้าย ~8 MB (ชั่วโมงล่าสุดอยู่ท้ายไฟล์)


def load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def atomic_write(path: str, data: bytes) -> None:
    """เขียนไฟล์ชั่วคราวแล้วสลับเข้าที่ · ชื่อชั่วคราวต่างกันทั้ง process และเธรด (แผงหลายแชต + server เขียนพร้อมกัน)
    Windows: ปลายทางที่ process อื่นเปิดอ่านอยู่ → PermissionError (วัด: พลาด 30 ใน 84 ครั้ง) → ลองซ้ำ · ไฟล์ชั่วคราวลบเสมอ"""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        for i in range(3):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.05 * (i + 1))
    except OSError:
        pass
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def save_json(path: str, data: dict) -> None:
    atomic_write(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))


def update_activity(path: str, acache: dict, side: bool = False) -> dict:
    """side=True = ไฟล์ของ subagent (ทุกบรรทัดเป็น sidechain) — ไม่ข้าม"""
    size = os.path.getsize(path)
    a = acache.get(path)
    cut = False
    if not a or size < a.get("offset", 0):
        a = {"offset": max(0, size - ACT_FIRST_READ), "last_id": "", "act": []}
        cut = a["offset"] > 0
    if size > a["offset"]:
        with open(path, "rb") as f:
            f.seek(a["offset"])
            blob = f.read()
        start = blob.find(b"\n") + 1 if cut else 0  # เริ่มกลางบรรทัด → ข้ามเศษ
        end = blob.rfind(b"\n") + 1
        for d in json_lines(blob[start:end]):
            if d.get("isSidechain") and not side:
                continue
            m = d.get("message") if isinstance(d.get("message"), dict) else {}
            if m.get("model") == "<synthetic>":   # ข้อความที่แอปแทรก ไม่ใช่ก้าวของโมเดล
                continue
            if d.get("type") == "assistant" and m.get("id") and m["id"] != a["last_id"]:
                a["last_id"] = m["id"]
                bump(a, rec_ts(d), tok=weigh(m.get("usage") or {}))
            elif d.get("type") == "user" and isinstance(m.get("content"), list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                        bump(a, rec_ts(d), err=True)
        a["act"] = [x for x in a["act"] if x[0] >= time.time() - ACT_WINDOW - 60]
        a["offset"] += end
        acache[path] = a
    return a


def activity_view(a: dict | None) -> dict:
    """เก่า → ใหม่ ช่องละ ACT_BUCKET วิ · steps = คำตอบของโมเดล · err = tool error"""
    n = ACT_WINDOW // ACT_BUCKET
    steps, errb = [0] * n, [0] * n
    now = time.time()
    for m, st, er, *_ in (a or {}).get("act", []):
        i = int((now - m) // ACT_BUCKET)
        if 0 <= i < n:
            steps[n - 1 - i] += st
            errb[n - 1 - i] += er
    return {"activity": steps, "activity_err": errb, "tokens_1h": tokens_in_window(a)}


def tokens_in_window(a: dict | None) -> int:
    since = time.time() - ACT_WINDOW
    return sum(r[3] for r in (a or {}).get("act", []) if r[0] >= since)


# ---------- subagent + โทเค็นหนัก ----------
SUB_RUNNING = 150     # ไฟล์ subagent ขยับภายใน 2.5 นาที = ยังทำงาน
HEAVY_TOP = 3         # ติดป้าย "กินหนัก" ได้มากสุดกี่แชต
HEAVY_MIN = 2_000_000  # และต้องกินอย่างน้อยเท่านี้ใน 1 ชม. (โทเค็นตาม weigh · แชตทำงานปกติ ~1–2M/ชม. วัด 1 ธ.ค. 69)


def scan_subagents(main_path: str, acache: dict, since: float, seen: set) -> tuple[int, int]:
    """(subagent ที่ยังทำงาน, โทเค็น 1 ชม. ของ subagent ทั้งหมด) · ไฟล์อยู่ที่ <session>/subagents/agent-*.jsonl"""
    running = tok = 0
    now = time.time()
    for sp in glob.glob(os.path.join(os.path.splitext(main_path)[0], "subagents", "agent-*.jsonl")):
        try:
            mt = os.path.getmtime(sp)
            if mt < since:
                continue
            running += now - mt <= SUB_RUNNING
            tok += tokens_in_window(update_activity(sp, acache, side=True))
            seen.add(sp)
        except OSError:
            continue
    return running, tok


# ---------- งานเบื้องหลัง (Bash / Agent ที่สั่งแบบ background) ----------
# แชตที่จบเทิร์นแล้วแต่ยังมีงานเบื้องหลังวิ่ง = ยังไม่ได้รอนาย (งานเสร็จแล้วแชตตื่นทำต่อเอง) → นับเป็นกำลังทำ
# เริ่ม: toolUseResult มี backgroundTaskId (Bash) หรือ isAsync + agentId (Agent) · SendMessage to=<agentId> = ปลุก agent ต่อ
# จบ: <task-id> ในข้อความ task-notification (มาได้ 3 ทาง: user ที่ origin.kind=task-notification ·
#     queue-operation · attachment queued_command เมื่อแชตกำลังทำงานอยู่) · TaskStop
# attachment task_status บอกสถานะตรง ๆ (running / completed / …) — เชื่อตัวล่าสุด
# วัด 1 ธ.ค. 69 (60 แชตล่าสุด): Bash เบื้องหลัง ~1 ใน 3 ไม่มีข้อความจบเลย ส่วนมากเป็น server ที่เปิดค้าง → ไม่นับคำสั่งแนว server
BG_CACHE = os.path.join(TMP, "agent-dashboard-bg-v1.json")
BG_AGENT_MAX = 6 * 3600     # agent ค้างเกินนี้ไม่นับ (แอปปิดกลางทาง → ไม่มีข้อความจบ)
BG_AGENT_QUIET = 30 * 60    # ไฟล์ของ agent ไม่ขยับเกินนี้ = น่าจะตายไปแล้ว
BG_BASH_MAX = 2 * 3600      # คำสั่งเบื้องหลังเกินนี้ = น่าจะเป็นของค้าง ไม่ใช่งานที่แชตรออยู่
TASK_ID_RE = re.compile(r"<task-id>([^<]+)</task-id>")
SERVER_RE = re.compile(r"http\.server|\bserve(r)?(\.py|\.js)?\b|npm run (dev|start|serve|preview)|\bvite\b|next (dev|start)"
                       r"|uvicorn|flask run|--watch\b|\btail -f\b|\bwhile true\b", re.I)


def block_text(c) -> str:
    if isinstance(c, str):
        return c
    out = []
    for b in c if isinstance(c, list) else []:
        if isinstance(b, dict):
            v = b.get("text") if b.get("type") == "text" else b.get("content")
            out.append(block_text(v) if isinstance(v, list) else v if isinstance(v, str) else "")
    return " ".join(out)


TS_RE = re.compile(rb'"timestamp":"([^"]{10,40})"')
BG_FIRST_MAX = 64_000_000   # อ่านย้อนครั้งแรกได้ไม่เกินนี้


def first_read_offset(path: str, size: int, horizon: float) -> int:
    """ไฟล์ที่ไม่เคยอ่าน: ถอยจากท้ายทีละเท่าตัว (8 → 16 → 32 MB …) จนเจอบันทึกที่เก่ากว่า horizon
    แชตงานหนัก 8 MB ท้ายไฟล์ครอบแค่ 41–69 นาที (วัด 1 ธ.ค. 69) แต่คำสั่งเบื้องหลังนับได้ถึง 2 ชม. / agent 6 ชม."""
    step = ACT_FIRST_READ
    off = max(0, size - step)
    with open(path, "rb") as f:
        while off > 0 and size - off < BG_FIRST_MAX:
            f.seek(off)
            m = TS_RE.search(f.read(512_000))
            ts = rec_ts({"timestamp": m.group(1).decode("ascii", "ignore")}) if m else None
            if ts and ts < horizon:
                break
            step *= 2
            off = max(0, size - step)
    return off


def update_bg(path: str, bcache: dict) -> dict:
    """อ่านต่อจากตำแหน่งเดิม · tasks = {id: [ชนิด agent|bash, เวลาเริ่ม, ป้าย, กำลังวิ่งไหม]}"""
    size = os.path.getsize(path)
    b = bcache.get(path)
    cut = False
    if not b or size < b.get("offset", 0):
        b = {"offset": first_read_offset(path, size, time.time() - BG_AGENT_MAX), "tasks": {}, "cmds": {}}
        cut = b["offset"] > 0
    if size > b["offset"]:
        with open(path, "rb") as f:
            f.seek(b["offset"])
            blob = f.read()
        start = blob.find(b"\n") + 1 if cut else 0
        end = blob.rfind(b"\n") + 1
        tasks, cmds = b["tasks"], b["cmds"]

        def done(text: str) -> None:
            for tid in TASK_ID_RE.findall(text or ""):
                if tid in tasks:
                    tasks[tid][3] = False

        for d in json_lines(blob[start:end]):
            if d.get("isSidechain"):
                continue
            ts = rec_ts(d) or time.time()
            kind = d.get("type")
            m = d.get("message") if isinstance(d.get("message"), dict) else {}
            if kind == "assistant":
                for c in m.get("content") or []:
                    if not isinstance(c, dict) or c.get("type") != "tool_use":
                        continue
                    inp = c.get("input") or {}
                    if c.get("name") in ("Bash", "PowerShell"):
                        # ทุกคำสั่ง ไม่ใช่แค่ run_in_background — คำสั่งที่รันนานจนถูกย้ายไปเบื้องหลังเองก็ได้ป้าย/แยก server ได้
                        cmds[c.get("id", "")] = (inp.get("command") or "")[:300]
                    elif c.get("name") == "SendMessage" and inp.get("to") in tasks:
                        t = tasks[inp["to"]]
                        t[1], t[3] = ts, True
                    elif c.get("name") == "TaskStop" and inp.get("task_id") in tasks:
                        tasks[inp["task_id"]][3] = False
            elif kind == "user":
                tur = d.get("toolUseResult")
                if isinstance(tur, dict) and tur.get("backgroundTaskId"):
                    tu = next((c.get("tool_use_id") for c in m.get("content") or []
                               if isinstance(c, dict) and c.get("type") == "tool_result"), "")
                    cmd = cmds.pop(tu, "")
                    tasks[tur["backgroundTaskId"]] = ["server" if SERVER_RE.search(cmd) else "bash", ts, cmd[:80], True]
                elif isinstance(tur, dict) and tur.get("isAsync") and tur.get("agentId"):
                    tasks[tur["agentId"]] = ["agent", ts, (tur.get("description") or "")[:80], True]
                if (d.get("origin") or {}).get("kind") == "task-notification":
                    done(block_text(m.get("content")))
            elif kind == "queue-operation":
                done(d.get("content") if isinstance(d.get("content"), str) else "")
            elif kind == "attachment" and isinstance(d.get("attachment"), dict):
                at = d["attachment"]
                if at.get("type") == "queued_command":
                    done(at.get("prompt") if isinstance(at.get("prompt"), str) else "")
                elif at.get("type") == "task_status" and at.get("taskId") in tasks:
                    tasks[at["taskId"]][3] = at.get("status") == "running"
        # เก็บที่ยังวิ่ง + agent ที่จบแล้วใน 6 ชม. (SendMessage ปลุกต่อได้) · ไฟล์แคชไม่บวม
        now = time.time()
        b["tasks"] = {k: v for k, v in tasks.items() if v[3] or (v[0] == "agent" and now - v[1] < BG_AGENT_MAX)}
        b["cmds"] = dict(list(cmds.items())[-20:])
        b["offset"] += end
        bcache[path] = b
    return b


def agent_meta(sub_dir: str, aid: str) -> dict:
    """<session>/subagents/agent-<id>.meta.json: {spawnDepth, requestShape, finished?} — finished: true ตั้งเมื่อ agent จบ"""
    try:
        with open(os.path.join(sub_dir, f"agent-{aid}.meta.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def background_view(main_path: str, b: dict, turn_end: float) -> dict:
    """งานเบื้องหลังที่น่าจะยังวิ่งจริง: {"agents": n, "commands": n, "servers": n, "labels": [...]}
    agents + commands = งานที่จบเองแล้วแชตตื่นทำต่อ · servers = เปิดค้างไว้ ไม่มีวันจบ (แจ้งให้รู้เฉย ๆ)
    turn_end = เวลาที่แชตจบเทิร์น · ไฟล์ agent ที่ยังขยับหลังจากนั้น = agent เบื้องหลังที่ยังวิ่ง
    (กันพลาดตอนจุดเริ่มอยู่ก่อนช่วงที่อ่าน ~8 MB ท้ายไฟล์)"""
    now = time.time()
    agents = cmds = servers = 0
    labels = []
    tasks = (b or {}).get("tasks", {})
    sub_dir = os.path.join(os.path.splitext(main_path)[0], "subagents")
    for sp in glob.glob(os.path.join(sub_dir, "agent-*.jsonl")):
        aid = os.path.basename(sp)[len("agent-"):-len(".jsonl")]
        if aid in tasks:
            continue
        meta = agent_meta(sub_dir, aid)
        # agent ที่ agent เบื้องหลังสั่งต่อ (depth 2+) = ตัวแม่นับไปแล้ว · meta บอกจบแล้ว = จบจริง
        if meta.get("finished") or (meta.get("spawnDepth") or 1) > 1:
            continue
        try:
            mt = os.path.getmtime(sp)
        except OSError:
            continue
        if mt > turn_end + 2 and now - mt <= BG_AGENT_QUIET:
            agents += 1
    for tid, (kind, ts, label, running) in tasks.items():
        if not running:
            continue
        if kind == "agent":
            if agent_meta(sub_dir, tid).get("finished"):
                continue
            try:
                quiet = now - os.path.getmtime(os.path.join(sub_dir, f"agent-{tid}.jsonl"))
            except OSError:
                quiet = now - ts
            if now - ts > BG_AGENT_MAX or quiet > BG_AGENT_QUIET:
                continue
            agents += 1
        elif kind == "server":
            servers += 1   # ไม่มีข้อความจบ → นับไว้แค่บอก ไม่ตัดอายุ
            continue
        else:
            if now - ts > BG_BASH_MAX:
                continue
            cmds += 1
        if label:
            labels.append(label)
    return {"agents": agents, "commands": cmds, "servers": servers, "labels": labels[:4]}


def apply_background(s: dict, bg: dict) -> None:
    """จบเทิร์นแล้วแต่งานเบื้องหลังยังวิ่ง → ไม่ใช่รอนาย · blocked (ต้องกดอนุญาต/ตอบ) ยังรอนายจริง ไม่แตะ
    server ที่เปิดค้างไม่นับ — แชตไม่ได้รอมัน ยังรอนายอยู่จริง"""
    s["background"] = bg if (bg["agents"] or bg["commands"] or bg["servers"]) else None
    if (bg["agents"] or bg["commands"]) and s["state"] == "waiting":
        parts = [f"agent {bg['agents']}" if bg["agents"] else "", f"คำสั่ง {bg['commands']}" if bg["commands"] else ""]
        s["state"] = "working"
        s["question"] = False
        s["reason"] = "จบเทิร์นแล้ว รองานเบื้องหลัง: " + " · ".join(filter(None, parts))
    elif bg["servers"] and s["state"] == "waiting":
        s["reason"] = (s.get("reason") or "จบเทิร์นแล้ว") + f" · server เปิดค้าง {bg['servers']}"


def mark_heavy(sessions: list[dict]) -> None:
    ranked = sorted((s for s in sessions if s.get("tokens_1h", 0) >= HEAVY_MIN), key=lambda s: -s["tokens_1h"])
    for i, s in enumerate(ranked[:HEAVY_TOP]):
        s["heavy_rank"] = i + 1


# ---------- ลิงก์เปิดแชตในแอป Claude desktop ----------
# แอปเก็บแชตละไฟล์ที่ <APP_DATA>/<บัญชีแอป>/claude-code-sessions/<บัญชี>/<org>/local_<id>.json
# มี cliSessionId = ชื่อไฟล์ .jsonl ของ Claude Code · เปิดแชตด้วย claude://code/continue?session=local_<id>
APP_CACHE = os.path.join(TMP, "agent-dashboard-applinks.json")


def app_links(since: float) -> tuple[dict[str, str], set[str]]:
    """(cliSessionId → local_…, cliSessionId ที่ผู้ใช้ archive ในแอปแล้ว)
    อ่านเฉพาะไฟล์ที่ขยับหลัง since และเปลี่ยนจากรอบก่อน"""
    cache, keep, out, late, archived = load_json(APP_CACHE), {}, {}, {}, set()
    for f in glob.glob(os.path.join(APP_DATA, "*", "claude-code-sessions", "*", "*", "local_*.json")):
        try:
            mt = os.path.getmtime(f)
            if mt < since:
                continue
            c = cache.get(f)
            if not c or c[0] != mt or len(c) < 5:
                with open(f, encoding="utf-8") as fh:
                    d = json.load(fh)
                c = [mt, d.get("sessionId") or "", d.get("cliSessionId") or "", d.get("lastAssistantCliSessionId") or "",
                     bool(d.get("isArchived"))]
        except (OSError, ValueError):
            continue
        keep[f] = c
        if c[1].startswith("local_"):
            out.setdefault(c[2], c[1])
            late.setdefault(c[3], c[1])
            if c[4]:
                archived.update(x for x in (c[2], c[3]) if x)
    save_json(APP_CACHE, keep)
    for cid, lid in late.items():   # cliSessionId ตรงตัวมาก่อน · lastAssistant… เติมช่องที่ว่าง
        out.setdefault(cid, lid)
    out.pop("", None)
    return out, archived


# ---------- โปรเจกต์ ----------
# ชุดโฟลเดอร์ = ลูกชั้นเดียวของ root (เดิม) ∪ cwd ทุกอันที่ Claude Code เคยบันทึกไว้ใน ~/.claude/projects/*/*.jsonl
# (0.9.1: โปรเจกต์นอก root เช่น ~/dev/* เคยขึ้นแค่ชื่อโฟลเดอร์ท้าย ไม่อ่าน worklog/.hub · worktree แยกเป็นการ์ดของตัวเอง)
# ชื่อโฟลเดอร์ใน projects/ เข้ารหัสแบบเสียข้อมูล (ไทย/เว้นวรรค/จุด → -) จึงใช้ cwd ที่อยู่ในไฟล์ ไม่ถอดชื่อโฟลเดอร์

def mtime_or_zero(p: str) -> float:
    try:
        return os.path.getmtime(p)
    except OSError:   # ถูกลบระหว่าง glob กับ stat
        return 0


def same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def is_under(path: str, base: str) -> bool:
    """path อยู่ใต้ base (หรือคือ base) · คนละไดรฟ์ = ไม่ใช่"""
    try:
        rel = os.path.relpath(path, base)
    except ValueError:
        return False
    return rel != os.pardir and not rel.startswith(os.pardir + os.sep)


CWD_CACHE = os.path.join(TMP, "agent-dashboard-cwds-v1.json")
CWD_RE = re.compile(rb'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"')
CWD_HEAD = 256_000


def first_cwd(path: str) -> str | None:
    """cwd แรกในไฟล์ · อ่านทีละ 16 KB (ส่วนมากอยู่บรรทัดต้น ๆ) ไม่เกิน CWD_HEAD"""
    buf = b""
    try:
        with open(path, "rb") as f:
            while len(buf) < CWD_HEAD:
                chunk = f.read(16_384)
                if not chunk:
                    break
                buf += chunk
                m = CWD_RE.search(buf)
                if m:
                    return json.loads(b'"' + m.group(1) + b'"')
    except (OSError, ValueError):
        pass
    return None


def known_cwds() -> set[str]:
    """cwd ทุกอันที่เคยมีแชต (ทุกไฟล์ ไม่ตัดตาม --days) · แคชต่อโฟลเดอร์ใน projects/:
    mtime ของโฟลเดอร์ไม่ขยับ (ไม่มีไฟล์ใหม่) = ใช้ของเดิม · ขยับ = อ่านเฉพาะไฟล์ที่ยังไม่เคยเห็น
    ไฟล์ที่ยังไม่มี cwd (เพิ่งสร้าง) จำขนาดไว้ อ่านใหม่เมื่อไฟล์โต"""
    cache = load_json(CWD_CACHE)
    keep: dict = {}
    out: set[str] = set()
    for d in glob.glob(os.path.join(PROJECTS_DIR, "*")):
        mt = mtime_or_zero(d)
        if not mt or not os.path.isdir(d):
            continue
        hit = cache.get(d)
        known, pending = (dict(hit[1]), dict(hit[2])) if isinstance(hit, list) and len(hit) == 3 else ({}, {})
        if not hit or hit[0] != mt:
            names = {os.path.basename(p) for p in glob.glob(os.path.join(d, "*.jsonl"))}
            known = {n: c for n, c in known.items() if n in names}
            pending = {n: s for n, s in pending.items() if n in names}
            for n in names - known.keys() - pending.keys():
                pending[n] = -1
        for n, size in list(pending.items()):
            cur = os.path.getsize(os.path.join(d, n)) if os.path.isfile(os.path.join(d, n)) else -2
            if cur == size:
                continue
            c = first_cwd(os.path.join(d, n))
            if c:
                known[n] = c
                del pending[n]
            elif cur == -2:
                del pending[n]
            else:
                pending[n] = cur
        keep[d] = [mt, known, pending]
        out.update(known.values())
    if keep != cache:
        save_json(CWD_CACHE, keep)
    return out


# ไฟล์ .git ของ worktree ชี้ไป <repo หลัก>/.git/worktrees/<ชื่อ> · อ่านไฟล์เอง ไม่เรียก git (โปรเซสละ ~50 ms × หลายสิบ cwd)
# แคชตาม mtime ของไฟล์ .git — server ที่รันยาวเห็นการเปลี่ยนแปลง แผงที่รันใหม่ทุกรอบแค่ stat ไฟล์เดียวต่อโฟลเดอร์
_GIT_MAIN: dict[str, tuple[float, str | None]] = {}


def git_main(path: str) -> str | None:
    """path เป็น git worktree (ไม่ใช่ repo หลัก) → path ของ repo หลัก · อย่างอื่น (repo หลัก · submodule · ไม่ใช่ git) → None"""
    g = os.path.join(path, ".git")
    mt = mtime_or_zero(g) if os.path.isfile(g) else 0
    key = os.path.normcase(os.path.normpath(path))
    hit = _GIT_MAIN.get(key)
    if hit and hit[0] == mt:
        return hit[1]
    main = None
    text = read_text(g, 4096).strip() if mt else ""
    if text.startswith("gitdir:"):
        gd = text[len("gitdir:"):].strip()
        gd = os.path.normpath(gd if os.path.isabs(gd) else os.path.join(path, gd))
        common = read_text(os.path.join(gd, "commondir"), 4096).strip()   # submodule ไม่มีไฟล์นี้
        if common:
            common = os.path.normpath(common if os.path.isabs(common) else os.path.join(gd, common))
            if os.path.basename(common).lower() == ".git" and os.path.isdir(os.path.dirname(common)):
                main = os.path.dirname(common)
    _GIT_MAIN[key] = (mt, main)
    return main


def wt_label(wt: str, main: str) -> str:
    """ชื่อ worktree ที่โชว์ · โฟลเดอร์สายข้าง repo (my-app-lane-b) ตัดชื่อ repo ออก → lane-b"""
    b, m = os.path.basename(os.path.normpath(wt)), os.path.basename(os.path.normpath(main))
    return b[len(m) + 1:] if b.startswith(m + "-") and len(b) > len(m) + 1 else b


WT_RE = re.compile(r"[\\/]\.claude[\\/]worktrees[\\/]([^\\/]+)")


def project_home(path: str, root: str) -> tuple[str, str | None]:
    """(path ของโปรเจกต์, ชื่อ worktree หรือ None) จาก cwd ของแชต
    ใต้ root: ลูกชั้นแรกของ root (เหมือนเดิม) · นอก root: cwd เอง
    worktree พับเข้าโปรเจกต์แม่: <โปรเจกต์>/.claude/worktrees/<ชื่อ> · git worktree ที่อยู่ที่อื่น (อ่านไฟล์ .git) ·
    โฟลเดอร์สายที่ลบไปแล้ว (my-app-B4 ข้าง my-app → my-app / B4)"""
    path = os.path.normpath(path)
    if same(path, root):
        return (root, None)
    if is_under(path, root):
        parts = re.split(r"[\\/]", os.path.relpath(path, root))
        base = os.path.join(root, parts[0])
        if len(parts) >= 4 and parts[1] == ".claude" and parts[2] == "worktrees":
            return (base, parts[3])
        parent, name = root, parts[0]
    else:
        m = WT_RE.search(path)
        if m and m.start() > 0:
            return (path[:m.start()], m.group(1))
        base = path
        parent, name = os.path.split(path)
    if os.path.isdir(base):
        main = git_main(base)
        if main and not same(main, base):
            return (main, wt_label(base, main))
        return (base, None)
    try:
        sibs = os.listdir(parent) if name else []
    except OSError:
        sibs = []
    for cand in sorted(sibs, key=len, reverse=True):
        if name.startswith(cand + "-") and os.path.isdir(os.path.join(parent, cand)):
            return (os.path.join(parent, cand), name[len(cand) + 1:])
    return (base, None)


def home_name(path: str, root: str) -> str:
    if same(path, root):
        return "(Documents)"
    return os.path.basename(os.path.normpath(path)) or path


def project_of(path: str, root: str) -> tuple[str, str | None]:
    """คืน (ชื่อโฟลเดอร์ของโปรเจกต์, ชื่อ worktree หรือ None) — ชื่อการ์ดจริงอาจเติมโฟลเดอร์แม่ (name_projects)"""
    home, wt = project_home(path, root)
    return (home_name(home, root), wt)


def skip_folder(path: str, root: str) -> bool:
    """โฟลเดอร์ที่ไม่ใช่โปรเจกต์: root เอง (การ์ด "(Documents)") · ราก drive · home · ใต้ %TEMP% / ~/.claude"""
    p = os.path.normpath(path)
    if same(p, root) or same(p, HOME) or os.path.dirname(p) == p:
        return True
    return any(is_under(p, b) for b in (TMP, CLAUDE_DIR))


def git_worktrees(base: str) -> list[tuple[str, str]]:
    """worktree ของ repo นี้ที่ยังมีอยู่ ไม่ว่าอยู่ที่ไหน — <repo>/.git/worktrees/<ชื่อ>/gitdir ชี้ไป <worktree>/.git"""
    out = []
    for gd in glob.glob(os.path.join(base, ".git", "worktrees", "*")):
        p = read_text(os.path.join(gd, "gitdir"), 4096).strip()
        if not p:
            continue
        wt = os.path.dirname(os.path.normpath(p if os.path.isabs(p) else os.path.join(gd, p)))
        if os.path.isdir(wt):
            out.append((wt, wt_label(wt, base)))
    return out


def folder_files(base: str) -> tuple[list[dict], dict | None]:
    """worklog ของโปรเจกต์ + ของ worktree ทุกตัว (.claude/worktrees/* และ git worktree ที่อยู่ที่อื่น) · .hub/board.md"""
    cands = [(base, None)] + [(w, os.path.basename(w)) for w in glob.glob(os.path.join(base, ".claude", "worktrees", "*"))]
    cands += git_worktrees(base)
    seen, worklogs = set(), []
    for path, wt in cands:
        k = os.path.normcase(os.path.normpath(path))
        if k in seen:
            continue
        seen.add(k)
        wl = os.path.join(path, ".claude", "worklog.md")
        if os.path.isfile(wl):
            w = parse_worklog(wl)
            w["worktree"] = wt
            worklogs.append(w)
    hub = os.path.join(base, ".hub")
    return worklogs, parse_hub(hub) if os.path.isfile(os.path.join(hub, "board.md")) else None


def path_tail(path: str, depth: int) -> str:
    parts = [x for x in re.split(r"[\\/]", os.path.normpath(path)) if x]
    return "/".join(parts[-depth:])


def name_projects(projs: list[dict]) -> None:
    """ชื่อการ์ด = ชื่อโฟลเดอร์ · ซ้ำกัน (ไม่สนตัวพิมพ์) → เติมโฟลเดอร์แม่ทีละชั้นจนไม่ซ้ำ เช่น dev/database
    ถ้าในกลุ่มที่ซ้ำมีโปรเจกต์ใต้ root ตัวเดียว ตัวนั้นคงชื่อสั้นเดิม (ผลสรุป AI ที่เก็บไว้ผูกกับชื่อ)"""
    groups: dict[str, list[dict]] = {}
    for p in projs:
        groups.setdefault(p["name"].casefold(), []).append(p)
    for g in groups.values():
        if len(g) < 2:
            continue
        inside = [p for p in g if not p.get("outside_root")]
        keep = inside[0] if len(inside) == 1 else None
        rest = [p for p in g if p is not keep]
        taken = {keep["name"].casefold()} if keep else set()
        depth = {id(p): 2 for p in rest}
        for _ in range(64):   # เติมชั้นเฉพาะตัวที่ยังชนกัน — ตัวที่ไม่ชนแล้วคงชื่อสั้นไว้
            labels = {id(p): path_tail(p["path"], depth[id(p)]) for p in rest}
            folded = [labels[id(p)].casefold() for p in rest]
            clash = [p for p, f in zip(rest, folded) if folded.count(f) > 1 or f in taken]
            if not clash:
                break
            for p in clash:
                depth[id(p)] += 1
        else:
            labels.update({id(p): p["path"] for p in clash})
        for p in rest:
            p["name"] = labels[id(p)]


def collect(root: str, days: float, per_project: int) -> dict:
    root = os.path.normpath(os.path.abspath(os.path.expanduser(root)))
    projects: dict[str, dict] = {}   # คีย์ = path ของโปรเจกต์ (normcase) — ชื่อตั้งทีหลังใน name_projects

    def proj(path: str) -> dict:
        k = os.path.normcase(os.path.normpath(path))
        if k not in projects:
            projects[k] = {"name": home_name(path, root), "path": path, "outside_root": not is_under(path, root),
                           "worklogs": [], "hub": None, "sessions": []}
        return projects[k]

    homes: list[str] = []
    for d in sorted(glob.glob(os.path.join(root, "*"))):
        if os.path.isdir(d):
            homes.append(project_home(d, root)[0])

    cutoff = time.time() - days * 86400
    files = [p for p in glob.glob(os.path.join(PROJECTS_DIR, "*", "*.jsonl")) if mtime_or_zero(p) >= cutoff]
    status = load_status(cutoff)
    ucache = load_json(USAGE_CACHE)
    acache = load_json(ACT_CACHE)
    bcache = load_json(BG_CACHE)
    pcache = load_json(PARSE_CACHE)
    act_from = time.time() - ACT_WINDOW
    links, archived = app_links(cutoff)
    seen = set(files)
    everyone = []
    hidden_archived = 0
    for p in files:
        try:
            s = parse_session(p, pcache)
            if not s:
                continue
            s.update(usage_view(update_usage(p, ucache)))
            # ไฟล์ที่ไม่ขยับในชั่วโมงนี้ = กราฟว่าง ไม่ต้องอ่าน
            s.update(activity_view(update_activity(p, acache) if mtime_or_zero(p) >= act_from else None))
            running, sub_tok = scan_subagents(p, acache, act_from, seen)
            s["subagents_running"] = running
            s["tokens_1h"] += sub_tok
            apply_status(s, status.get(s["id"]), in_app=s["id"] in links)
            s["background"] = None
            if s["state"] == "waiting":   # อ่านงานเบื้องหลังเฉพาะแชตที่จบเทิร์น — ที่อื่นไม่มีผลกับคิว
                bg = background_view(p, update_bg(p, bcache), time.time() - s.get("state_age_sec", 0))
                apply_background(s, bg)
        except Exception as e:  # noqa: BLE001 — ไฟล์เดียวพัง (ถูกลบกลางทาง/รูปแบบแปลก) ต้องไม่ล้มทั้งแดชบอร์ด
            print(f"collect: ข้าม {os.path.basename(p)}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        # archive ในแอปแล้ว = ผู้ใช้เก็บแชตนี้แล้ว · ยังโชว์ถ้ายังทำงาน/รอกดอนุญาต (archive ไม่ได้หยุดงาน)
        # ตรวจหลังงานเบื้องหลัง: จบเทิร์นแต่ agent ยังวิ่ง = working ต้องยังเห็น
        if s["id"] in archived and s["state"] not in ("working", "blocked"):
            hidden_archived += 1
            continue
        if links.get(s["id"]):
            s["app_id"] = links[s["id"]]
        home, wt = project_home(s["cwd"], root)
        s["worktree"] = wt
        proj(home)["sessions"].append(s)
        homes.append(home)
        everyone.append(s)

    # worklog / .hub ของทุกโฟลเดอร์ที่เคยมีแชต (ไม่ใช่แค่ใต้ root) · โฟลเดอร์ที่ไม่มีแล้วข้าม (แชตยังโชว์ตาม cwd เดิม)
    try:
        homes += [project_home(c, root)[0] for c in known_cwds()]
    except Exception as e:  # noqa: BLE001 — อ่านประวัติพังต้องไม่ล้มทั้งแดชบอร์ด (ยังมีลูกของ root + แชตล่าสุด)
        print(f"collect: อ่าน cwd จากประวัติไม่ได้: {type(e).__name__}: {e}", file=sys.stderr)
    scanned: set[str] = set()
    for h in homes:
        k = os.path.normcase(os.path.normpath(h))
        if k in scanned:
            continue
        scanned.add(k)
        if skip_folder(h, root) or not os.path.isdir(h):
            continue
        wls, hub = folder_files(h)
        if wls or hub:
            p = proj(h)
            p["worklogs"], p["hub"] = wls, hub
    name_projects(list(projects.values()))

    mark_heavy(everyone)
    save_json(USAGE_CACHE, {k: v for k, v in ucache.items() if k in seen})
    save_json(ACT_CACHE, {k: v for k, v in acache.items() if k in seen})
    save_json(BG_CACHE, {k: v for k, v in bcache.items() if k in seen})
    save_json(PARSE_CACHE, {k: v for k, v in pcache.items() if k in seen})
    order = {"blocked": 0, "working": 1, "waiting": 2, "recent": 3, "idle": 4}
    attention = []
    out = []
    for p in projects.values():
        for s in p["sessions"]:
            if s["state"] == "blocked" or (s["state"] == "waiting" and s.get("question")) or s.get("flags"):
                if s["state"] != "idle":
                    attention.append({"project": p["name"], "id": s["id"], "title": s.get("title") or s["first_user"][:60],
                                      "state": s["state"], "reason": "; ".join(filter(None, [s.get("reason")] + s.get("flags", []))),
                                      "age_sec": s.get("state_age_sec", s["age_sec"]), "resume": s["resume"]})
        p["sessions"].sort(key=lambda s: (order.get(s["state"], 9), s["age_sec"]))
        p["session_count"] = len(p["sessions"])
        # แชตที่ยังมีเรื่อง (ทำงาน/รอนาย) ไม่ถูกตัดเลย · per_project จำกัดเฉพาะแชตที่เงียบแล้ว
        live = [s for s in p["sessions"] if s["state"] in ("blocked", "working", "waiting")]
        rest = [s for s in p["sessions"] if s["state"] not in ("blocked", "working", "waiting")]
        p["sessions"] = live + rest[:max(0, per_project - len(live))]
        ages = [s["age_sec"] for s in p["sessions"]]
        p["working"] = sum(1 for s in p["sessions"] if s["state"] == "working")
        p["blocked"] = sum(1 for s in p["sessions"] if s["state"] == "blocked")
        p["waiting"] = sum(1 for s in p["sessions"] if s["state"] == "waiting")
        p["last_age_sec"] = min(ages) if ages else None
        out.append(p)
    out.sort(key=lambda p: (p["last_age_sec"] is None, p["last_age_sec"] or 0))
    return {
        "generated": iso(time.time()),
        "root": root,
        "compact_at": COMPACT_AT,
        "days": days,
        "totals": {
            "projects": len(out),
            "sessions": sum(p["session_count"] for p in out),
            "listed": sum(len(p["sessions"]) for p in out),
            "archived_hidden": hidden_archived,
            "working": sum(p["working"] for p in out),
            "blocked": sum(p["blocked"] for p in out),
            "waiting": sum(p["waiting"] for p in out),
            "attention": len(attention),
        },
        "attention": sorted(attention, key=lambda a: (order.get(a["state"], 9), a["age_sec"])),
        "projects": out,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--days", type=float, default=3)
    ap.add_argument("--per-project", type=int, default=6)
    ap.add_argument("--pretty", action="store_true")
    ap.add_argument("--max-age", type=float, default=0,
                    help="ใช้ผลแคปที่อายุไม่เกินกี่วินาที (หลายแชตเปิดแผงพร้อมกันจะสแกนรอบเดียว)")
    ap.add_argument("--paths", action="store_true", help="พิมพ์ path ที่ใช้อยู่เป็น JSON แล้วจบ (mod ใช้หา status_dir)")
    a = ap.parse_args()
    global CACHE
    # แคชแยกตาม root — mod ที่ตั้ง root ต่างกันจะไม่ได้ข้อมูลผิดชุด
    root_key = hashlib.sha1(os.path.normcase(os.path.abspath(os.path.expanduser(a.root))).encode()).hexdigest()[:8]
    CACHE = os.path.join(TMP, f"agent-dashboard-collect-{CODE_VER}-{root_key}.json")
    if a.paths:
        info = {"claude_dir": CLAUDE_DIR, "projects_dir": PROJECTS_DIR, "status_dir": STATUS_DIR,
                "state_dir": STATE_DIR, "root": os.path.abspath(os.path.expanduser(a.root)), "cache": CACHE,
                "compact_at": COMPACT_AT, "app_data": APP_DATA}
        sys.stdout.buffer.write(json.dumps(info, ensure_ascii=False).encode("utf-8") + b"\n")
        return
    if a.max_age > 0 and not a.pretty:
        try:
            if time.time() - os.path.getmtime(CACHE) < a.max_age:
                with open(CACHE, "rb") as f:
                    sys.stdout.buffer.write(f.read())
                return
        except OSError:
            pass
    data = collect(a.root, a.days, a.per_project)
    s = json.dumps(data, ensure_ascii=False, indent=2 if a.pretty else None)
    out = s.encode("utf-8")
    if not a.pretty:
        atomic_write(CACHE, out)
    sys.stdout.buffer.write(out)


if __name__ == "__main__":
    main()
