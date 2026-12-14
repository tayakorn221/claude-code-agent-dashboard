"""ลิมิตแพ็กเกจ: % ของหน้าต่าง 5 ชม. / สัปดาห์ + โทเค็นที่เครื่องนี้ใช้ในแต่ละหน้าต่าง

% มาจากปลั๊กอิน: ทุกแชตได้ค่าจาก response ล่าสุดของ API (event session.measure) แล้วเขียน
<status dir>/_limits.json · เป็นค่าของทั้งบัญชี (รวมเครื่องอื่นที่ใช้บัญชีเดียวกัน)
โทเค็นนับจาก transcript ในเครื่องนี้เท่านั้น → ใช้หลายเครื่อง โทเค็นจะน้อยกว่าที่ % สะท้อน

นับใน server เท่านั้น (Counter = เธรดเบื้องหลัง): transcript 7 วันล่าสุดอาจหลาย GB (วัด 1 ธ.ค. 69: 4 GB
522 ไฟล์) — แผงข้างแชตรัน collect.py ทุก 30 วิ จึงไม่แตะส่วนนี้ · อ่านต่อจากตำแหน่งเดิมผ่านแคชใน %TEMP%

    python limits.py        # นับรอบเดียวแล้วพิมพ์ JSON (ลองดู/ดีบัก)
"""
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # noqa: E402

LIMITS_FILE = os.path.join(collect.STATUS_DIR, "_limits.json")
with open(os.path.abspath(__file__), "rb") as _f:
    _VER = hashlib.sha1(_f.read()).hexdigest()[:8]
TOK_CACHE = os.path.join(collect.TMP, f"agent-dashboard-tokens-{_VER}.json")

BUCKET = 600          # ช่องละ 10 นาที (ขอบหน้าต่างคลาดได้ไม่เกินนี้)
KEEP = 8 * 86400      # เก็บย้อน 8 วัน = หน้าต่างสัปดาห์ + เผื่อ
SPAN = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
LABEL = {"five_hour": "5 ชั่วโมง", "seven_day": "สัปดาห์ · ทุกโมเดล"}
ASSIST = b'"type":"assistant"'   # transcript เขียน JSON แบบไม่มีช่องว่าง — กรองก่อน json.loads ทั้งบรรทัด
TITLE = b'"type":"custom-title"'
USER = b'"type":"user"'

# ราคา API ต่อ 1M โทเค็น (ป้อนใหม่, เขียนแคช, อ่านแคช, ตอบ) · ตาราง Anthropic 3 พ.ย. 69 · เขียนแคช = 2× ป้อน (TTL 1 ชม. ที่ Claude Code ใช้)
# ลิมิตแพ็กเกจไม่ได้นับเป็นดอลลาร์ แต่โมเดลแพงกินโควตาเร็วกว่า → ใช้ราคาเป็นน้ำหนักเทียบ "แชตไหนกินโควตาเท่าไร" ดีกว่านับโทเค็นดิบ
# (โทเค็นดิบ 95% เป็นอ่านแคชที่ราคาแค่ 1/20–1/40 ของป้อนใหม่ — นับดิบแล้วแชตยาวที่ถูกดูแพงเกินจริง)
HISTORY = os.path.join(collect.STATE_DIR, "limits-history.jsonl")   # ค่า % ทุกครั้งที่ขยับ ไว้เทียบย้อนหลัง
COLD = 100_000   # คำตอบที่เขียนแคช ≥ เท่านี้ = โหลด context ก้อนใหญ่ใหม่ (พักเกิน TTL 1 ชม. · compact · เปลี่ยนโมเดล · subagent เริ่ม)
PRICE = {"fable": (8, 16, 0.20, 40), "opus": (4, 8, 0.20, 20), "sonnet": (2, 4, 0.10, 10), "haiku": (0.10, 0.20, 0.01, 0.50)}


def family(model: str | None) -> str:
    """claude-opus-5-5 → opus · ไม่รู้จัก = ชื่อเดิม"""
    m = (model or "").lower()
    for name in ("opus", "sonnet", "haiku", "fable"):
        if name in m:
            return name
    return m or "?"


def cost(name: str, row: list) -> float:
    """ดอลลาร์เทียบราคา API ของแถว [ป้อน, เขียนแคช, อ่านแคช, ตอบ] · โมเดลที่ไม่รู้จักคิดราคา opus"""
    p = PRICE.get(name, PRICE["opus"])
    return sum(row[i] * p[i] for i in range(4)) / 1e6


def first_prompt(line: bytes) -> str:
    """ข้อความแรกที่นายพิมพ์ (ไม่ใช่ tool result / system-reminder / คำสั่งในเครื่อง) — ใช้เป็นชื่อแชตสำรอง"""
    if len(line) > 200_000:
        return ""
    try:
        d = json.loads(line)
    except ValueError:
        return ""
    if d.get("isSidechain") or d.get("isMeta"):
        return ""
    t = collect.SYS_RE.sub("", collect.msg_text(d.get("message"))).strip()
    return "" if not t or t.startswith("Caveat:") or t.startswith("<") else " ".join(t.split())[:90]


def update_tokens(path: str, cache: dict, side: bool, now: float) -> dict:
    """อ่านต่อจาก offset เดิม · นับคำตอบละครั้ง (บรรทัดที่ message.id เดียวกันมี usage ซ้ำกันทุกบรรทัด)
    ช่อง = {เวลาเริ่มช่อง: {โมเดล: [input, เขียนแคช, อ่านแคช, output]}} · side = ไฟล์ subagent (ทุกบรรทัด sidechain)"""
    size = os.path.getsize(path)
    t = cache.get(path)
    if not t or size < t.get("offset", 0):
        t = {"offset": 0, "last_id": "", "b": {}, "n": {}, "ctx": 0}
    if size > t["offset"]:
        pos = t["offset"]
        with open(path, "rb") as f:
            f.seek(pos)
            for line in f:
                if not line.endswith(b"\n"):
                    break   # บรรทัดที่ยังเขียนไม่จบ — รอบหน้าอ่านใหม่
                pos += len(line)
                if ASSIST not in line:
                    if side:
                        continue
                    if TITLE in line:
                        try:
                            t["title"] = str(json.loads(line).get("customTitle") or "")[:90]
                        except ValueError:
                            pass
                    elif not t.get("first") and USER in line:
                        t["first"] = first_prompt(line)
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("isSidechain") and not side:
                    continue   # transcript หลักรุ่นเก่ามีบรรทัดของ subagent ปน — นับจากไฟล์ subagent แทน
                m = d.get("message") if isinstance(d.get("message"), dict) else {}
                mid, us = m.get("id"), m.get("usage")
                if not mid or mid == t["last_id"] or not isinstance(us, dict) or m.get("model") == "<synthetic>":
                    continue
                t["last_id"] = mid
                ts = collect.rec_ts(d)
                if not ts or ts < now - KEEP:
                    continue
                g = lambda k: int(us.get(k) or 0)   # noqa: E731
                row = t["b"].setdefault(str(int(ts // BUCKET * BUCKET)), {}).setdefault(family(m.get("model")), [0, 0, 0, 0])
                row[0] += g("input_tokens")
                row[1] += g("cache_creation_input_tokens")
                row[2] += g("cache_read_input_tokens")
                row[3] += g("output_tokens")
                k = str(int(ts // BUCKET * BUCKET))
                t.setdefault("n", {})[k] = t.get("n", {}).get(k, 0) + 1
                if g("cache_creation_input_tokens") >= COLD:
                    t.setdefault("cold", {})[k] = t.get("cold", {}).get(k, 0) + 1
                t["ctx"] = max(t.get("ctx", 0), g("input_tokens") + g("cache_creation_input_tokens") + g("cache_read_input_tokens"))
        t["offset"] = pos
    t["b"] = {k: v for k, v in t["b"].items() if int(k) >= now - KEEP}
    t["n"] = {k: v for k, v in t.get("n", {}).items() if int(k) >= now - KEEP}
    t["cold"] = {k: v for k, v in t.get("cold", {}).items() if int(k) >= now - KEEP}
    cache[path] = t
    return t


def transcripts(since: float) -> list[tuple[str, bool]]:
    """(path, เป็นไฟล์ subagent ไหม) ที่ขยับหลัง since · ไฟล์หลัก + <session>/subagents/agent-*.jsonl"""
    out = []
    for pattern, side in ((os.path.join(collect.PROJECTS_DIR, "*", "*.jsonl"), False),
                          (os.path.join(collect.PROJECTS_DIR, "*", "*", "subagents", "agent-*.jsonl"), True)):
        for p in glob.glob(pattern):
            try:
                if os.path.getmtime(p) >= since:
                    out.append((p, side))
            except OSError:
                continue
    return out


def count(cache: dict, now: float | None = None) -> dict:
    """รวมช่องของทุกไฟล์ → {เวลาเริ่มช่อง: {โมเดล: [4 ค่า]}} · ไฟล์ที่ไม่ขยับใน KEEP ทิ้งจากแคช"""
    now = now or time.time()
    files = transcripts(now - KEEP)
    keep = {p for p, _ in files}
    for p in [p for p in cache if p not in keep]:
        del cache[p]
    merged: dict = {}
    for p, side in files:
        try:
            t = update_tokens(p, cache, side, now)
        except OSError:
            continue
        for k, models in t["b"].items():
            dst = merged.setdefault(k, {})
            for name, row in models.items():
                acc = dst.setdefault(name, [0, 0, 0, 0])
                for i in range(4):
                    acc[i] += row[i]
    return merged


def tokens_between(merged: dict, start: float, end: float) -> dict:
    """รวมช่องที่ทับช่วง [start, end) · ขอบคลาดได้ไม่เกิน BUCKET"""
    tot = [0, 0, 0, 0]
    models: dict = {}
    for k, ms in merged.items():
        b = int(k)
        if b + BUCKET <= start or b >= end:
            continue
        for name, row in ms.items():
            acc = models.setdefault(name, [0, 0, 0, 0])
            for i in range(4):
                acc[i] += row[i]
                tot[i] += row[i]
    return {"input": tot[0], "cache_write": tot[1], "cache_read": tot[2], "output": tot[3], "total": sum(tot),
            "by_model": sorted(([n, sum(r)] for n, r in models.items()), key=lambda x: -x[1]),
            "usd": round(sum(cost(n, r) for n, r in models.items()), 2)}


def session_of(path: str) -> tuple[str, str]:
    """(session id, โฟลเดอร์โปรเจกต์) · ไฟล์หลัก <proj>/<sid>.jsonl · subagent <proj>/<sid>/subagents/agent-*.jsonl"""
    rel = os.path.relpath(path, collect.PROJECTS_DIR).replace(os.sep, "/").split("/")
    return (rel[1][:-6] if len(rel) == 2 else rel[1]), rel[0]


def project_label(folder: str) -> str:
    """C--Users-<ชื่อ>-Documents-myapp--claude-worktrees-fix-a → myapp ⎇ fix-a"""
    rest = re.sub(r"^[A-Za-z]--Users-[^-]+(-Documents)?(-|$)", "", folder)
    if not rest:
        return "Documents" if folder.endswith("-Documents") else "~"
    folder = rest
    return folder.replace("--claude-worktrees-", " ⎇ ")


def chats_between(files: dict, start: float, end: float, top: int = 12, rates: dict | None = None) -> dict:
    """แชตที่กินโควตามากสุดในช่วง [start, end) · รวมไฟล์ subagent เข้ากับแชตแม่
    files = {path: {"side", "b", "n", "title", "first", "ctx"}} · น้ำหนัก = ดอลลาร์เทียบราคา API (PRICE)"""
    agg: dict = {}
    total = 0.0
    for path, f in files.items():
        c = sub = 0.0
        toks = turns = cold = 0
        models: dict = {}
        for k, ms in f["b"].items():
            b = int(k)
            if b + BUCKET <= start or b >= end:
                continue
            turns += f["n"].get(k, 0)
            cold += f.get("cold", {}).get(k, 0)
            for name, row in ms.items():
                v = cost(name, row)
                c += v
                toks += sum(row)
                models[name] = models.get(name, 0) + v
        if not c:
            continue
        total += c
        sid, folder = session_of(path)
        a = agg.setdefault(sid, {"id": sid, "project": project_label(folder), "title": "", "first": "", "cost": 0.0,
                                 "sub_cost": 0.0, "subagents": 0, "tokens": 0, "turns": 0, "cold": 0, "ctx": 0, "models": {}})
        a["cost"] += c
        a["tokens"] += toks
        a["turns"] += turns
        if not f["side"]:
            a["cold"] += cold
        a["ctx"] = max(a["ctx"], f.get("ctx", 0))
        for n, v in models.items():
            a["models"][n] = a["models"].get(n, 0) + v
        if f["side"]:
            a["sub_cost"] += c
            a["subagents"] += 1
        else:
            a["title"] = f.get("title") or a["title"]
            a["first"] = f.get("first") or a["first"]
    # rates = ตัวคูณจาก calibrate → % โควตารายแชต แล้วเรียงตามนั้น (Fable กินโควตาหนักกว่าราคา)
    for r in agg.values():
        fab = r["models"].get("fable", 0)
        r["quota"] = rates["base"] * (r["cost"] - fab) + rates["fable"] * fab if rates else None
    rows = sorted(agg.values(), key=lambda r: -(r["quota"] if rates else r["cost"]))
    out = []
    for r in rows[:top]:
        out.append({"id": r["id"], "project": r["project"], "title": r["title"] or r["first"] or "(ไม่มีชื่อ)",
                    "share": round(r["cost"] / total, 4) if total else 0, "usd": round(r["cost"], 2),
                    "sub_share": round(r["sub_cost"] / r["cost"], 3) if r["cost"] else 0, "subagents": r["subagents"],
                    "tokens": r["tokens"], "turns": r["turns"], "cold": r["cold"], "ctx": r["ctx"],
                    "models": [[n, round(v / r["cost"], 3)] for n, v in sorted(r["models"].items(), key=lambda x: -x[1])],
                    "quota": None if r["quota"] is None else round(r["quota"], 1)})
    return {"rows": out, "usd": round(total, 2), "count": len(agg),
            "rest_share": round(1 - sum(r["share"] for r in out), 4) if out else 0}


def iso_to_epoch(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def load_reading() -> dict:
    """ค่าล่าสุดที่ปลั๊กอินเขียน: {at: ms, rateLimits: [{kind, percentUsed, resetsAt}]}"""
    d = collect.load_json(LIMITS_FILE)
    return d if isinstance(d.get("rateLimits"), list) else {}


def view(merged: dict | None, now: float | None = None, files: dict | None = None) -> dict:
    """ข้อมูลแผงลิมิตสำหรับหน้าเว็บ · merged = None แปลว่ายังนับโทเค็นไม่เสร็จรอบแรก"""
    now = now or time.time()
    reading = load_reading()
    at = (reading.get("at") or 0) / 1000 or None
    by_kind = {r.get("kind"): r for r in reading.get("rateLimits", []) if isinstance(r, dict)}
    windows = []
    for kind in list(SPAN) + [k for k in by_kind if k not in SPAN]:
        span = SPAN.get(kind)
        r = by_kind.get(kind) or {}
        pct = r.get("percentUsed")
        resets = iso_to_epoch(r.get("resetsAt"))
        w = {"kind": kind, "label": LABEL.get(kind, kind), "span": span, "percent": pct, "resets_at": resets, "note": ""}
        if resets and now >= resets:
            # หน้าต่างหมุนไปแล้วหลังค่าที่อ่านได้ — % ของรอบใหม่ยังไม่รู้จนกว่าจะมีคำตอบใหม่
            w["percent"] = None
            w["note"] = "รีเซ็ตแล้ว · รอค่าใหม่จากคำตอบถัดไป"
            w["start"] = resets
            # สัปดาห์รีเซ็ตเป็นรอบตายตัว · 5 ชม. เริ่มนับใหม่ตอนส่งข้อความแรกหลังรีเซ็ต จึงเดาไม่ได้
            w["resets_at"] = resets + span if kind == "seven_day" else None
        elif resets and span:
            w["start"] = resets - span
        elif span:
            w["start"] = now - span   # ยังไม่มีค่าจากปลั๊กอิน → โทเค็นนับย้อนหลังตามความยาวหน้าต่าง
            w["note"] = "ยังไม่มี % จากแอป · โทเค็นนับย้อนหลัง " + LABEL[kind].split(" ·")[0]
        if span and merged is not None:
            w["tokens"] = tokens_between(merged, w["start"], now + BUCKET)
        cal = calibrate(merged, now, w.get("resets_at")) if kind == "seven_day" and merged is not None and w.get("start") else None
        if span and files is not None:
            w["chats"] = chats_between(files, w["start"], now + BUCKET, rates=cal)
        if cal:
            # เครื่องนี้ใช้ไปกี่ % = ยอดของเครื่องนี้ × ตัวคูณ · ส่วนที่เหลือของ % ทั้งบัญชี = เครื่องอื่น/เว็บ/มือถือ
            x = spend(merged, w["start"], now + BUCKET)
            mine = cal["base"] * x[0] + cal["fable"] * x[1]
            w["calib"] = {**{k: v for k, v in cal.items() if k not in ("base", "fable")},
                          "mine": round(mine, 1),
                          "elsewhere": None if w.get("percent") is None else round(max(0.0, w["percent"] - mine), 1),
                          "tok_per_usd": round(w["tokens"]["total"] / sum(x)) if sum(x) else 0}
        if span and w.get("resets_at"):
            w["elapsed"] = round(min(1.0, max(0.0, (now - (w["resets_at"] - span)) / span)), 3)
        windows.append(w)
    return {"windows": windows, "read_at": at, "counted": merged is not None}


APP_HISTORY = "plan-usage-history.json"   # แอป Claude desktop จดค่า % (fh = 5 ชม. · sd = สัปดาห์) ไว้เองวันละหลายครั้ง
WEEK = 7 * 86400


def readings(now: float) -> list[tuple[float, int]]:
    """(เวลา, % สัปดาห์) ทุกค่าที่หาได้ในเครื่องนี้ · จากไฟล์ของแอป + HISTORY ที่ server จดเอง + ค่าล่าสุดของปลั๊กอิน
    เป็นค่าของทั้งบัญชี (ทุกเครื่อง) แต่ไม่ต้องไปอ่านอะไรจากเครื่องอื่น"""
    pts = []
    for f in glob.glob(os.path.join(collect.APP_DATA, "*", APP_HISTORY)):
        samples = collect.load_json(f).get("samples") or []
        orgs = [x.get("org") for x in samples if isinstance(x, dict)]
        org = orgs[-1] if orgs else None   # บัญชีที่ใช้ล่าสุด · เคยสลับบัญชีก็ไม่ปนกัน
        for x in samples:
            sd = (x.get("u") or {}).get("sd") if isinstance(x, dict) else None
            if x.get("org") == org and isinstance(sd, (int, float)):
                pts.append((x["t"] / 1000, int(sd)))
    try:
        with open(HISTORY, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                for r in d.get("rateLimits") or []:
                    if r.get("kind") == "seven_day" and d.get("at") and r.get("percentUsed") is not None:
                        pts.append((d["at"] / 1000, int(r["percentUsed"])))
    except OSError:
        pass
    r = load_reading()
    for x in r.get("rateLimits") or []:
        if x.get("kind") == "seven_day" and x.get("percentUsed") is not None and r.get("at"):
            pts.append((r["at"] / 1000, int(x["percentUsed"])))
    return sorted(set(p for p in pts if p[0] <= now + 60))


def spend(merged: dict, start: float, end: float) -> list[float]:
    """[ดอลลาร์เทียบ API ของโมเดลอื่น, ของ Fable] ในช่วง [start, end)"""
    out = [0.0, 0.0]
    for k, ms in merged.items():
        b = int(k)
        if start <= b < end:
            for name, row in ms.items():
                out[name == "fable"] += cost(name, row)
    return out


def calibrate(merged: dict, now: float, resets: float | None) -> dict | None:
    """% โควตาต่อดอลลาร์เทียบ API — แยก Fable เพราะวัดได้ว่ากินโควตาหนักกว่าราคาของมัน
    ใช้ช่วงระหว่างค่า % สองค่าติดกันที่อยู่ในรอบเดียวกันและเครื่องนี้ใช้ ≥ $20 · fit แบบผ่านจุดศูนย์ (least squares)
    ถ้าเครื่องอื่นใช้พร้อมกันในช่วงไหน ตัวคูณจะเฟ้อขึ้นเล็กน้อย — ช่วงที่ใช้แต่เครื่องนี้ fit ลงตัวกว่า"""
    if not merged:
        return None
    first = min(int(k) for k in merged)
    pts = readings(now)
    X, Y = [], []
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t0 < first or p1 < p0:
            continue
        if resets and int((resets - t0) // WEEK) != int((resets - t1) // WEEK):
            continue   # ข้ามรอบรีเซ็ต
        x = spend(merged, t0 - BUCKET, t1)   # ช่องที่มีจุดเริ่มอยู่ = ใช้ไปก่อนค่า p0 บางส่วน → ปัดไปทางรวม
        if sum(x) < 20:
            continue
        X.append(x)
        Y.append(p1 - p0)
    if len(X) < 3:
        return None
    s11 = sum(x[0] * x[0] for x in X)
    s22 = sum(x[1] * x[1] for x in X)
    s12 = sum(x[0] * x[1] for x in X)
    b1 = sum(x[0] * y for x, y in zip(X, Y))
    b2 = sum(x[1] * y for x, y in zip(X, Y))
    fable_usd = sum(x[1] for x in X)
    det = s11 * s22 - s12 * s12
    if fable_usd >= 50 and det > 0:
        a, b = (b1 * s22 - b2 * s12) / det, (s11 * b2 - s12 * b1) / det
    else:   # ข้อมูล Fable น้อย → ให้ Fable คิดตามราคาเหมือนโมเดลอื่น
        a = b = (b1 + b2) / (s11 + 2 * s12 + s22) if (s11 + s22) else 0
    if a <= 0 or b <= 0:
        return None
    fit = [a * x[0] + b * x[1] for x in X]
    err = sum(abs(f - y) for f, y in zip(fit, Y)) / sum(Y) if sum(Y) else 0
    return {"base": a, "fable": b, "n": len(X), "err": round(err, 3), "full_usd": round(100 / a),
            "fable_x": round(b / a, 1), "fable_measured": fable_usd >= 50}


def log_reading(last: list) -> None:
    """ต่อท้าย HISTORY เมื่อค่าที่ปลั๊กอินเขียนเปลี่ยน · last = [at ล่าสุดที่จดแล้ว]"""
    r = load_reading()
    if not r or r.get("at") == last[0]:
        return
    last[0] = r.get("at")
    try:
        with open(HISTORY, "a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    except OSError:
        pass


def snapshot(cache: dict) -> dict:
    """สำเนาตื้นของแคชต่อไฟล์สำหรับ chats_between (แคชตัวจริงถูกเธรดนับแก้ต่อ)"""
    return {p: {"side": "/subagents/" in p.replace(os.sep, "/"), "b": dict(t.get("b", {})), "n": dict(t.get("n", {})),
                "cold": dict(t.get("cold", {})), "title": t.get("title", ""), "first": t.get("first", ""),
                "ctx": t.get("ctx", 0)} for p, t in cache.items()}


class Counter:
    """นับโทเค็นเป็นรอบในเธรดเบื้องหลัง · รอบแรกอาจนานหลายสิบวินาที (อ่านทุกไฟล์ใน 8 วัน) รอบต่อไปอ่านแค่ส่วนที่เพิ่ม"""

    def __init__(self, every: float = 60):
        self.every = every
        self.merged: dict | None = None
        self.files: dict | None = None
        self.took = 0.0
        self.error = ""
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self._thread:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="limits-counter")
            self._thread.start()

    def _loop(self) -> None:
        cache = collect.load_json(TOK_CACHE)
        last: list = [None]
        while True:
            t0 = time.time()
            try:
                merged = count(cache, t0)
                collect.save_json(TOK_CACHE, cache)
                files = snapshot(cache)
                log_reading(last)
                with self._lock:
                    self.merged, self.files, self.took, self.error = merged, files, time.time() - t0, ""
            except Exception as e:  # noqa: BLE001 — นับพังต้องไม่ล้ม server
                with self._lock:
                    self.error = f"{type(e).__name__}: {e}"
            time.sleep(self.every)

    def view(self) -> dict:
        with self._lock:
            merged, files, took, err = self.merged, self.files, self.took, self.error
        v = view(merged, files=files)
        v["count_seconds"] = round(took, 1)
        if err:
            v["error"] = err
        return v


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    cache = collect.load_json(TOK_CACHE)
    t0 = time.time()
    merged = count(cache, t0)
    collect.save_json(TOK_CACHE, cache)
    v = view(merged, files=snapshot(cache))
    v["count_seconds"] = round(time.time() - t0, 1)
    print(json.dumps(v, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
