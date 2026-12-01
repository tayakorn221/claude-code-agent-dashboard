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


def family(model: str | None) -> str:
    """claude-opus-5-5 → opus · ไม่รู้จัก = ชื่อเดิม"""
    m = (model or "").lower()
    for name in ("opus", "sonnet", "haiku", "fable"):
        if name in m:
            return name
    return m or "?"


def update_tokens(path: str, cache: dict, side: bool, now: float) -> dict:
    """อ่านต่อจาก offset เดิม · นับคำตอบละครั้ง (บรรทัดที่ message.id เดียวกันมี usage ซ้ำกันทุกบรรทัด)
    ช่อง = {เวลาเริ่มช่อง: {โมเดล: [input, เขียนแคช, อ่านแคช, output]}} · side = ไฟล์ subagent (ทุกบรรทัด sidechain)"""
    size = os.path.getsize(path)
    t = cache.get(path)
    if not t or size < t.get("offset", 0):
        t = {"offset": 0, "last_id": "", "b": {}}
    if size > t["offset"]:
        pos = t["offset"]
        with open(path, "rb") as f:
            f.seek(pos)
            for line in f:
                if not line.endswith(b"\n"):
                    break   # บรรทัดที่ยังเขียนไม่จบ — รอบหน้าอ่านใหม่
                pos += len(line)
                if ASSIST not in line:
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
        t["offset"] = pos
    t["b"] = {k: v for k, v in t["b"].items() if int(k) >= now - KEEP}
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
            "by_model": sorted(([n, sum(r)] for n, r in models.items()), key=lambda x: -x[1])}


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


def view(merged: dict | None, now: float | None = None) -> dict:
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
        if span and w.get("resets_at"):
            w["elapsed"] = round(min(1.0, max(0.0, (now - (w["resets_at"] - span)) / span)), 3)
        windows.append(w)
    return {"windows": windows, "read_at": at, "counted": merged is not None}


class Counter:
    """นับโทเค็นเป็นรอบในเธรดเบื้องหลัง · รอบแรกอาจนานหลายสิบวินาที (อ่านทุกไฟล์ใน 8 วัน) รอบต่อไปอ่านแค่ส่วนที่เพิ่ม"""

    def __init__(self, every: float = 60):
        self.every = every
        self.merged: dict | None = None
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
        while True:
            t0 = time.time()
            try:
                merged = count(cache, t0)
                collect.save_json(TOK_CACHE, cache)
                with self._lock:
                    self.merged, self.took, self.error = merged, time.time() - t0, ""
            except Exception as e:  # noqa: BLE001 — นับพังต้องไม่ล้ม server
                with self._lock:
                    self.error = f"{type(e).__name__}: {e}"
            time.sleep(self.every)

    def view(self) -> dict:
        with self._lock:
            merged, took, err = self.merged, self.took, self.error
        v = view(merged)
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
    v = view(merged)
    v["count_seconds"] = round(time.time() - t0, 1)
    print(json.dumps(v, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
