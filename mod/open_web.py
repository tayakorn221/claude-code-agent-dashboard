"""เปิดหน้าเว็บแดชบอร์ด (แบบ B) ในคลิกเดียว

1. server ยังไม่รัน → เปิดแบบแยกตัว ไม่ผูกกับแชต/หน้าต่างไหน (ปิดแชตแล้ว server ยังอยู่)
   server ของเรารุ่นอื่นรันอยู่ (header X-Agent-Dashboard ไม่ตรงเวอร์ชันนี้) → ปิดตัวเก่าแล้วเปิดตัวนี้แทน
2. เปิดหน้าต่างเบราว์เซอร์แบบแอป (ไม่มีแถบแท็บ/ช่อง URL) ที่ http://127.0.0.1:<port>/?t=<token>

ใช้:  python open_web.py [--port 8765] [--root DIR] [--auto] [--no-browser] [--browser PATH]

- ค่าเริ่มต้น AI สรุปเฉพาะตอนกดปุ่ม "สรุปใหม่" ไม่กินโทเค็นเอง · --auto = ให้สรุปเองเมื่องานเปลี่ยน
- token อยู่ใน <state_dir>/token (สร้างครั้งแรก ใช้ซ้ำ) · server ตั้ง cookie ให้แล้วล้าง token ออกจาก URL
  ผล JSON ที่พิมพ์ออกมาไม่มี token (คำสั่ง /agent-web เอาไปโชว์ในแชต → ไม่ให้ token ไปค้างใน transcript)
- เบราว์เซอร์: --browser / env AGENT_DASH_BROWSER → Edge → Chrome → เบราว์เซอร์หลักของเครื่อง
- พิมพ์ผล JSON บรรทัดเดียว (คำสั่ง /agent-web ในแชตเอาไปโชว์) · รันด้วย pythonw (ไอคอน Desktop) แล้วพลาด → เด้งกล่องข้อความแทน
- log ของ server: <state_dir>/server.log (ดู `python collect.py --paths`)
- หยุด server: `python open_web.py --stop` (ปิดเฉพาะ process ที่ฟัง 127.0.0.1:<port> และตอบ header ของแดชบอร์ด)
- เปิดเองตอนเข้า Windows: `python open_web.py --autostart on` (ถอด: `off` · ดู: `status`)
  = เขียนตัวเปิดถาวร <state_dir>/autostart_launcher.py + shortcut ในโฟลเดอร์ Startup ที่รันมันด้วย pythonw
  ตัวเปิดหา open_web.py รุ่นใหม่สุดของปลั๊กอินทุกครั้ง (โฟลเดอร์ปลั๊กอินมีเลขเวอร์ชัน — ชี้ตรงจะค้างรุ่นเก่าหลังอัปเดต)
  สั่ง on จาก clone นอก cache ของปลั๊กอิน = ปักไว้ที่ clone นั้น
- ไอคอนบนเดสก์ท็อป: `python open_web.py --desktop on` (ถอด: `off` · ดู: `status`)
  = ตัวเปิดแบบเดียวกัน (<state_dir>/desktop_launcher.py · เปิดหน้าต่างด้วย) + "Agent Dashboard.lnk" บน Desktop
- shortcut ทั้งสองใช้ไอคอน web/icon.ico ที่ก๊อปไปไว้ <state_dir>/icon.ico (อยู่รอดเมื่อลบรุ่นเก่าของปลั๊กอิน)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import collect  # noqa: E402  (ใช้ STATE_DIR ร่วมกับ server)
import server  # noqa: E402  (VERSION · load_token ตัวเดียวกับ server)

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000  # หลุดจาก job ของแอปที่เรียก — ไม่งั้นปิดแชตแล้ว server ตายตาม
CREATE_NO_WINDOW = 0x08000000
LEGACY_KEYS = {"summary", "running", "auto", "model"}  # /api/summary ของ server รุ่นก่อนมี header (≤ 0.8.2)
# ไม่ผ่าน proxy ของระบบ (HTTP_PROXY) — คุยกับ 127.0.0.1 ตรง ๆ
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe(port: int) -> tuple[str, str]:
    """ใครฟังพอร์ตนี้อยู่ → (สถานะ, เวอร์ชัน)
    ours = server ของเรา (header X-Agent-Dashboard บอกเวอร์ชัน) · old = แดชบอร์ดรุ่นก่อนมี header (หน้าตา JSON ตรงรุ่นเก่า)
    foreign = มีอะไรฟังอยู่แต่ไม่ใช่เรา (ห้ามปิด) · free = ว่าง
    ไม่ส่ง token/cookie ไปด้วย — server ใหม่ตอบ 401 พร้อม header ก็รู้เวอร์ชันแล้ว · โปรแกรมอื่นไม่ควรได้ token"""
    status, hdr, body = 0, "", b""
    try:
        with _opener.open(f"http://127.0.0.1:{port}/api/summary", timeout=3) as r:
            status, hdr, body = r.status, r.headers.get("X-Agent-Dashboard", ""), r.read(65536)
    except urllib.error.HTTPError as e:
        status, hdr = e.code, e.headers.get("X-Agent-Dashboard", "")
    except urllib.error.URLError as e:
        if isinstance(e.reason, ConnectionRefusedError):
            return "free", ""
    except Exception:
        pass
    if hdr:
        return "ours", hdr.strip()
    if status == 200:
        try:
            d = json.loads(body.decode("utf-8"))
        except ValueError:
            d = None
        if isinstance(d, dict) and LEGACY_KEYS <= d.keys():
            return "old", ""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return "foreign", ""
    except OSError:
        return "free", ""


def vkey(v: str) -> tuple[int, ...] | None:
    return tuple(int(x) for x in v.split(".")) if re.fullmatch(r"\d+(\.\d+)*", v or "") else None


def plan(state: str, running: str, mine: str) -> str:
    """ตัดสินว่าจะทำอะไรกับพอร์ต: start · reuse · restart · keep (มีรุ่นใหม่กว่ารันอยู่ ใช้ตัวนั้น) · busy (โปรแกรมอื่น)"""
    if state == "free":
        return "start"
    if state == "foreign":
        return "busy"
    if state == "old":
        return "restart"
    if running == mine:
        return "reuse"
    a, b = vkey(running), vkey(mine)
    if a and b and a > b:
        # แชตเก่าที่ยังโหลดปลั๊กอินรุ่นก่อนกด /agent-web → ไม่ลดรุ่น server (กันสลับไปมา)
        return "keep"
    return "restart"


def python_no_console() -> str:
    """pythonw.exe ข้าง python ที่รันอยู่ — server จะได้ไม่มีหน้าต่างดำค้าง"""
    exe = sys.executable
    if os.name == "nt":
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(w):
            return w
    return exe


def spawn(argv: list[str], log_path: str | None = None, env: dict | None = None) -> subprocess.Popen:
    out = open(log_path, "ab") if log_path else subprocess.DEVNULL
    kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True, env=env)
    if os.name != "nt":
        return subprocess.Popen(argv, start_new_session=True, **kw)
    base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(argv, creationflags=base | CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError:
        # job ที่ห้าม breakaway → เปิดธรรมดา (ยังแยกจากหน้าต่าง แต่อาจตายตามแอปที่เรียก)
        return subprocess.Popen(argv, creationflags=base, **kw)


def find_browser(pref: str | None) -> str | None:
    cands = [pref, os.environ.get("AGENT_DASH_BROWSER")]
    for base in filter(None, (os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"))):
        cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for base in filter(None, (os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"))):
        cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    cands += [shutil.which(n) for n in ("msedge", "google-chrome", "chromium", "chrome")]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def open_browser(url: str, pref: str | None) -> str:
    exe = find_browser(pref)
    if exe:
        spawn([exe, f"--app={url}", "--window-size=1100,900"])
        return os.path.splitext(os.path.basename(exe))[0]
    webbrowser.open(url)
    return "เบราว์เซอร์หลัก"


def listening_pids(port: int, netstat_out: str | None = None) -> set[str]:
    """pid ที่ฟัง 127.0.0.1:<port> (server เราผูกแค่ address นี้) — ไม่อ่านคอลัมน์สถานะ เพราะแปลตามภาษาเครื่อง
    (เยอรมัน ABHÖREN · ไทย ฯลฯ) · แถวที่ฟังอยู่คือแถวที่ปลายทางเป็น 0.0.0.0:0"""
    if netstat_out is None:
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                           creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        netstat_out = r.stdout.decode("utf-8", "replace")
    pids = set()
    for ln in netstat_out.splitlines():
        f = ln.split()
        if len(f) >= 4 and f[0].upper() == "TCP" and f[1] == f"127.0.0.1:{port}" and f[2] == "0.0.0.0:0" \
                and f[-1].isdigit() and f[-1] != "0":
            pids.add(f[-1])
    return pids


def wait_free(port: int, secs: float = 8) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if probe(port)[0] == "free":
            return True
        time.sleep(0.25)
    return False


def stop_server(port: int) -> tuple[bool, str]:
    """ปิด server ของแดชบอร์ดที่ฟัง port (รวม claude -p ที่กำลังสรุปอยู่) · ยืนยันด้วย header ก่อนเสมอ
    โปรแกรมอื่นที่ใช้พอร์ตนี้ไม่แตะ"""
    state, ver = probe(port)
    if state == "free":
        return True, "ไม่มี server ของแดชบอร์ดรันอยู่"
    if state == "foreign":
        return False, f"พอร์ต {port} มีโปรแกรมอื่นใช้อยู่ (ไม่ตอบเป็นแดชบอร์ด) — ไม่ได้ปิดให้ ใช้ --port อื่นแทน"
    if os.name != "nt":
        return False, "--stop ใช้ได้บน Windows เท่านั้น — ปิด process server.py เอง"
    pids = sorted(listening_pids(port))
    if not pids:
        return False, f"server ตอบอยู่แต่หา pid ที่ฟัง 127.0.0.1:{port} ไม่เจอ — ปิดเองใน Task Manager"
    for pid in pids:
        subprocess.run(["taskkill", "/T", "/F", "/PID", pid], capture_output=True, creationflags=CREATE_NO_WINDOW)
    if not wait_free(port):
        return False, f"สั่งปิด pid {', '.join(pids)} แล้วแต่พอร์ต {port} ยังไม่ว่าง"
    return True, f"ปิด server {ver or 'รุ่นเก่า'} แล้ว (pid {', '.join(pids)})"


def log_tail(path: str, n: int = 300) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - n))
            return f.read().decode("utf-8", "replace").strip().replace("\n", " ⏎ ")[-n:]
    except OSError:
        return "(ไม่มี log)"


# ---------- เปิดเองตอนเข้า Windows ----------

AUTOSTART_NAME = "Agent Dashboard server.lnk"
LAUNCHER_NAME = "autostart_launcher.py"
DESKTOP_NAME = "Agent Dashboard.lnk"
DESKTOP_LAUNCHER_NAME = "desktop_launcher.py"
ICON_NAME = "icon.ico"
HEAD_AUTOSTART = "ตัวเปิด agent-dashboard ตอนเข้า Windows — เขียนโดย `open_web.py --autostart on`"
HEAD_DESKTOP = "ตัวเปิดหน้าเว็บ agent-dashboard จากไอคอนบน Desktop — เขียนโดย `open_web.py --desktop on`"
LAUNCHER = '''# -*- coding: utf-8 -*-
"""@HEAD@ (สั่ง on ซ้ำ = เขียนทับ · อย่าแก้มือ)

shortcut ชี้มาที่ไฟล์นี้ (ที่อยู่คงที่) ไม่ชี้ open_web.py ของปลั๊กอินตรง ๆ
เพราะโฟลเดอร์ปลั๊กอินมีเลขเวอร์ชัน — อัปเดตแล้วรุ่นเก่ายังค้างใน cache ถ้าชี้ตรงจะเปิด server รุ่นเก่าทุกครั้ง
ทุกครั้งที่รัน: ใช้ clone ที่ปักไว้ (PINNED) ถ้ายังอยู่ · ไม่งั้นหา agent-dashboard รุ่นใหม่สุดที่ติดตั้งอยู่
  python <ไฟล์นี้> --which   พิมพ์ว่าจะรัน open_web.py ตัวไหน แล้วจบ
"""
import glob
import json
import os
import re
import runpy
import sys

PINNED = @PINNED@
PLUGINS = @PLUGINS@
ARGS = @ARGS@
NAME = "agent-dashboard"


def vkey(v):
    return tuple(int(x) for x in re.findall(r"\\d+", str(v)))


def ok(d):
    return bool(d) and os.path.isfile(os.path.join(d, "open_web.py"))


def find():
    if ok(PINNED):
        return os.path.join(PINNED, "open_web.py")
    found = []
    try:   # ทะเบียนปลั๊กอินที่ติดตั้งอยู่ (ทุก marketplace)
        with open(os.path.join(PLUGINS, "installed_plugins.json"), encoding="utf-8") as f:
            reg = json.load(f).get("plugins", {})
        for key, entries in reg.items():
            if key.split("@")[0] == NAME and isinstance(entries, list):
                for e in entries:
                    d = e.get("installPath") or ""
                    if ok(d):
                        found.append((vkey(e.get("version") or os.path.basename(d)), d))
    except (OSError, ValueError, AttributeError):
        pass
    if not found:   # ไม่มีทะเบียน → ไล่ cache เอง ข้ามรุ่นที่ถูกถอดแล้ว (.orphaned_at)
        for d in glob.glob(os.path.join(glob.escape(PLUGINS), "cache", "*", NAME, "*")):
            if ok(d) and not os.path.exists(os.path.join(d, ".orphaned_at")):
                found.append((vkey(os.path.basename(d)), d))
    return os.path.join(max(found)[1], "open_web.py") if found else None


def main():
    target = find()
    if "--which" in sys.argv[1:]:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
        print(target or "")
        return
    if not target:
        msg = "หา open_web.py ของ agent-dashboard ไม่เจอ — ติดตั้งปลั๊กอินใหม่ หรือสั่ง open_web.py --autostart on อีกครั้ง"
        if sys.stdout is not None:
            print(msg)
        elif os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Agent Dashboard", 0x10)
        sys.exit(1)
    sys.argv = [target] + list(ARGS)
    runpy.run_path(target, run_name="__main__")


if __name__ == "__main__":
    main()
'''


def startup_dir() -> str:
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def plugins_dir() -> str:
    return os.path.join(collect.CLAUDE_DIR, "plugins")


def inside(child: str, parent: str) -> bool:
    c, p = (os.path.normcase(os.path.realpath(x)) for x in (child, parent))
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:   # คนละไดรฟ์
        return False


def launcher_args(port: int, root: str, auto: bool) -> list[str]:
    return ["--no-browser", "--port", str(port)] + (["--root", root] if root else []) + (["--auto"] if auto else [])


def write_launcher(path: str, pinned: str, plugins: str, args: list[str], head: str = HEAD_AUTOSTART) -> None:
    # ค่าทั้งหมดฝังเป็น literal ของ Python (repr) — path ที่ลงท้าย \ หรือมีภาษาไทย/ช่องว่างไม่พัง
    src = (LAUNCHER.replace("@HEAD@", head).replace("@PINNED@", repr(pinned)).replace("@PLUGINS@", repr(plugins))
           .replace("@ARGS@", repr(list(args))))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(src)
    os.replace(tmp, path)


def install_icon(state_dir: str) -> str:
    """ก๊อป web/icon.ico ไปไว้ state_dir — shortcut ชี้ไฟล์นี้ ไม่ชี้โฟลเดอร์ปลั๊กอินที่มีเลขเวอร์ชัน
    (ลบรุ่นเก่าออกจาก cache แล้วไอคอนไม่หาย) · ไม่มีไฟล์ต้นทาง → "" (shortcut ใช้ไอคอนของ python ตามเดิม)"""
    src = os.path.join(HERE, "web", ICON_NAME)
    if not os.path.isfile(src):
        return ""
    dst = os.path.join(state_dir, ICON_NAME)
    try:
        os.makedirs(state_dir, exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError:
        return dst if os.path.isfile(dst) else ""
    return dst


def write_shortcut(lnk: str, exe: str, args: str, workdir: str, icon: str = "",
                   desc: str = "Agent Dashboard server at sign-in (127.0.0.1 only)", window: int = 7) -> tuple[bool, str]:
    # ส่งค่าผ่าน env — กันปัญหา quote/ภาษาไทยในบรรทัดคำสั่งของ PowerShell
    # WScript.Shell เก็บคำอธิบายไทยเป็น ??? → desc เป็นอังกฤษ · window 7 = ย่อ (ไม่มีหน้าต่างอยู่แล้ว) 1 = ปกติ
    env = dict(os.environ, AD_LNK=lnk, AD_EXE=exe, AD_ARGS=args, AD_DIR=workdir, AD_DESC=desc,
               AD_ICON=f"{icon},0" if icon else "", AD_WIN=str(window))
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AD_LNK);"
          "$s.TargetPath=$env:AD_EXE;$s.Arguments=$env:AD_ARGS;$s.WorkingDirectory=$env:AD_DIR;"
          "if($env:AD_ICON){$s.IconLocation=$env:AD_ICON};"
          "$s.Description=$env:AD_DESC;$s.WindowStyle=[int]$env:AD_WIN;$s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       env=env, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0 or not os.path.exists(lnk):
        return False, (r.stderr or r.stdout).strip()[-200:]
    return True, ""


def autostart(mode: str, port: int, root: str, auto: bool = False,
              startup: str | None = None, state_dir: str | None = None) -> tuple[bool, str]:
    """on = เขียนตัวเปิดถาวรใน state_dir + วาง shortcut ในโฟลเดอร์ Startup ที่รันมัน (เข้า Windows แล้วเปิด server เอง ไม่เปิดหน้าต่าง)
    off = ถอดทั้งคู่ · status = ดูว่าติดตั้งอยู่ไหม และตอนนี้จะเปิดรุ่นไหน
    startup/state_dir ให้เทสต์ชี้ไปโฟลเดอร์ชั่วคราว (ห้ามแตะ Startup จริงตอนเทสต์)"""
    if os.name != "nt":
        return False, "--autostart ใช้ได้บน Windows เท่านั้น"
    startup = startup or startup_dir()
    state_dir = state_dir or collect.STATE_DIR
    lnk = os.path.join(startup, AUTOSTART_NAME)
    launcher = os.path.join(state_dir, LAUNCHER_NAME)
    if mode == "off":
        had = os.path.exists(lnk)
        for p in (lnk, launcher):
            if os.path.exists(p):
                os.remove(p)
        return True, "ถอดการเปิดเองตอนเข้า Windows แล้ว" if had else "ไม่ได้ติดตั้งไว้อยู่แล้ว"
    if mode == "status":
        if not os.path.exists(lnk):
            return True, "ยังไม่ได้ติดตั้ง"
        if not os.path.exists(launcher):
            return True, f"ติดตั้งแบบเก่า (shortcut ชี้ open_web.py ตรง ๆ — ค้างรุ่นเดิมหลังอัปเดต) · สั่ง --autostart on ใหม่: {lnk}"
        r = subprocess.run([sys.executable, launcher, "--which"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        target = r.stdout.decode("utf-8", "replace").strip()
        return True, f"ติดตั้งอยู่: {lnk} → {launcher} → " + (target or "หา open_web.py ไม่เจอ!")
    plugins = plugins_dir()
    pinned = "" if inside(HERE, os.path.join(plugins, "cache")) else HERE
    write_launcher(launcher, pinned, plugins, launcher_args(port, root, auto))
    # อาร์กิวเมนต์ของ shortcut สร้างด้วย list2cmdline — path ที่ลงท้าย \ ไม่กลืน quote ปิด
    ok, err = write_shortcut(lnk, python_no_console(), subprocess.list2cmdline([launcher]), state_dir,
                             icon=install_icon(state_dir))
    if not ok:
        return False, f"สร้าง shortcut ไม่ได้: {err}"
    where = f"ปักไว้ที่ clone นี้ ({HERE})" if pinned else "เปิดรุ่นใหม่สุดของปลั๊กอินที่ติดตั้งอยู่เสมอ"
    return True, f"ตั้งให้เปิด server เองตอนเข้า Windows แล้ว · {where} ({lnk})"


def desktop_dir() -> str:
    """โฟลเดอร์ Desktop จริงของผู้ใช้ (ย้ายไป OneDrive ได้ · ชื่อมีอักษรพิเศษได้) — ถาม Windows ตรง ไม่เดาจาก ~/Desktop"""
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:   # CSIDL_DESKTOPDIRECTORY
        return buf.value
    return os.path.join(os.path.expanduser("~"), "Desktop")


def desktop(mode: str, port: int, root: str, auto: bool = False,
            folder: str | None = None, state_dir: str | None = None) -> tuple[bool, str]:
    """ไอคอน "Agent Dashboard" บน Desktop: ดับเบิลคลิก = เปิด server (ถ้ายังไม่รัน) + หน้าต่างแดชบอร์ด
    ชี้ตัวเปิด <state_dir>/desktop_launcher.py แบบเดียวกับ autostart — อัปเดตปลั๊กอินแล้วไอคอนยังเปิดรุ่นใหม่สุด
    folder/state_dir ให้เทสต์ชี้ไปโฟลเดอร์ชั่วคราว (ห้ามแตะ Desktop จริงตอนเทสต์)"""
    if os.name != "nt":
        return False, "--desktop ใช้ได้บน Windows เท่านั้น"
    folder = folder or desktop_dir()
    state_dir = state_dir or collect.STATE_DIR
    lnk = os.path.join(folder, DESKTOP_NAME)
    launcher = os.path.join(state_dir, DESKTOP_LAUNCHER_NAME)
    if mode == "off":
        had = os.path.exists(lnk)
        for p in (lnk, launcher):
            if os.path.exists(p):
                os.remove(p)
        return True, "เอาไอคอนออกจาก Desktop แล้ว" if had else "ไม่มีไอคอนบน Desktop อยู่แล้ว"
    if mode == "status":
        if not os.path.exists(lnk):
            return True, "ยังไม่มีไอคอนบน Desktop"
        r = subprocess.run([sys.executable, launcher, "--which"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        target = r.stdout.decode("utf-8", "replace").strip()
        return True, f"มีไอคอนอยู่: {lnk} → {launcher} → " + (target or "หา open_web.py ไม่เจอ!")
    plugins = plugins_dir()
    pinned = "" if inside(HERE, os.path.join(plugins, "cache")) else HERE
    args = [a for a in launcher_args(port, root, auto) if a != "--no-browser"]
    write_launcher(launcher, pinned, plugins, args, head=HEAD_DESKTOP)
    ok, err = write_shortcut(lnk, python_no_console(), subprocess.list2cmdline([launcher]), state_dir,
                             icon=install_icon(state_dir), desc="Open Agent Dashboard (127.0.0.1 only)", window=1)
    if not ok:
        return False, f"สร้าง shortcut ไม่ได้: {err}"
    where = f"ปักไว้ที่ clone นี้ ({HERE})" if pinned else "เปิดรุ่นใหม่สุดของปลั๊กอินที่ติดตั้งอยู่เสมอ"
    return True, f"วางไอคอน Agent Dashboard บน Desktop แล้ว · {where} ({lnk})"


def report(ok: bool, **data) -> None:
    data["ok"] = ok
    if sys.stdout is not None:
        try:   # pipe บน Windows เป็น cp1252 → พิมพ์ไทยแล้วล้ม (เจอจริง 1 ธ.ค. 69: --autostart status)
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
        sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    elif not ok and os.name == "nt":
        # pythonw (ไอคอน Desktop) ไม่มีที่พิมพ์ → เด้งกล่องให้เห็น
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, data.get("message", ""), "Agent Dashboard", 0x10)


def start_server(port: int, root: str, auto: bool, wait: float) -> tuple[bool, str]:
    os.makedirs(collect.STATE_DIR, exist_ok=True)
    log = os.path.join(collect.STATE_DIR, "server.log")
    argv = [python_no_console(), os.path.join(HERE, "server.py"), "--port", str(port)]
    if root:
        argv += ["--root", root]
    if auto:
        argv.append("--auto")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = spawn(argv, log, env)
    deadline = time.time() + wait
    while time.time() < deadline and proc.poll() is None and probe(port) != ("ours", server.VERSION):
        time.sleep(0.25)
    if probe(port) != ("ours", server.VERSION):
        why = f"server ล้มทันที (exit {proc.returncode})" if proc.poll() is not None else f"server ไม่ขึ้นใน {wait:.0f} วิ"
        return False, f"{why} — {log_tail(log)} · log เต็ม: {log}"
    return True, ""


def main() -> None:
    ap = argparse.ArgumentParser(description="เปิดหน้าเว็บแดชบอร์ด (server แยกตัว + หน้าต่างแอป)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--root", default="", help="ส่งต่อให้ server (ว่าง = ค่าของ collect.py)")
    ap.add_argument("--auto", action="store_true", help="ให้ AI สรุปเองเมื่องานเปลี่ยน (กินโทเค็น)")
    ap.add_argument("--no-browser", action="store_true", help="เปิดแค่ server")
    ap.add_argument("--browser", default=None, help="path ของเบราว์เซอร์ที่จะใช้")
    ap.add_argument("--wait", type=float, default=30, help="รอ server ขึ้นกี่วินาที")
    ap.add_argument("--stop", action="store_true", help="ปิด server ที่รันอยู่แล้วจบ")
    ap.add_argument("--autostart", choices=("on", "off", "status"), help="ให้ server เปิดเองตอนเข้า Windows (on/off/status)")
    ap.add_argument("--desktop", choices=("on", "off", "status"), help="ไอคอน Agent Dashboard บน Desktop (on/off/status)")
    a = ap.parse_args()
    url = f"http://127.0.0.1:{a.port}"

    if a.stop:
        ok, msg = stop_server(a.port)
        report(ok, url=url, message=msg)
        sys.exit(0 if ok else 1)
    if a.autostart:
        ok, msg = autostart(a.autostart, a.port, a.root, a.auto)
        report(ok, url=url, message=msg)
        sys.exit(0 if ok else 1)
    if a.desktop:
        ok, msg = desktop(a.desktop, a.port, a.root, a.auto)
        report(ok, url=url, message=msg)
        sys.exit(0 if ok else 1)

    state, running = probe(a.port)
    action = plan(state, running, server.VERSION)
    if action == "busy":
        report(False, url=url, message=f"พอร์ต {a.port} มีโปรแกรมอื่นใช้อยู่ (ไม่ตอบเป็นแดชบอร์ด) — ปิดโปรแกรมนั้น หรือใช้ --port อื่น")
        sys.exit(1)
    head = ""
    if action == "restart":
        ok, msg = stop_server(a.port)
        if not ok:
            report(False, url=url, message=f"มี server รุ่น {running or 'เก่า'} รันอยู่ ปิดให้ไม่ได้: {msg}")
            sys.exit(1)
        head = f"เปลี่ยน server {running or 'รุ่นเก่า'} → {server.VERSION} แล้ว"
    if action in ("start", "restart"):
        token = server.load_token(collect.STATE_DIR)   # สร้างก่อนเปิด server — สองตัวไม่แย่งกันสุ่ม
        ok, msg = start_server(a.port, a.root, a.auto, a.wait)
        if not ok:
            report(False, url=url, message=msg)
            sys.exit(1)
        head = head or "เปิด server แล้ว"
        if not a.auto:
            head += " (AI สรุปเฉพาะตอนกดปุ่ม)"
    else:
        token = server.load_token(collect.STATE_DIR)
        head = "server รันอยู่แล้ว" if action == "reuse" else f"server รุ่นใหม่กว่า ({running}) รันอยู่ — ใช้ตัวนั้น"

    browser = "" if a.no_browser else open_browser(f"{url}/?t={token}", a.browser)
    tail = f" · เปิดหน้าต่าง {browser}" if browser else f" · {url}"
    report(True, url=url, started=action in ("start", "restart"), browser=browser, version=server.VERSION,
           message=head + tail)


if __name__ == "__main__":
    main()
