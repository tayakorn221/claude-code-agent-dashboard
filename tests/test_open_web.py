"""เทสต์ open_web.py — รัน: python -m unittest discover -s tests

แยก server ของเรา/รุ่นเก่า/โปรแกรมอื่น จาก header · หา pid แบบไม่อ่านสถานะที่แปลตามภาษา · ตัวเปิดตอนเข้า Windows
เลือกรุ่นใหม่สุดของปลั๊กอิน · --root ที่ลงท้าย \\ ไม่พัง · autostart เทสต์กับโฟลเดอร์ชั่วคราวเท่านั้น (ไม่แตะ Startup จริง)
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mod"))
import open_web  # noqa: E402
import server  # noqa: E402
from test_server import PORTS, Srv, start_http  # noqa: E402

WIN = os.name == "nt"


def handler(status: int, body: bytes, headers: dict | None = None):
    class Hd(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    return Hd


LEGACY = json.dumps({"summary": None, "running": False, "error": "", "stale": False, "auto": False,
                     "model": "sonnet"}).encode()


class Probe(unittest.TestCase):
    def serve(self, h):
        srv, port = start_http(h)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return port

    def test_our_server_is_recognised_by_its_version_header_without_a_token(self):
        port = self.serve(server.H)
        server.ARGS = argparse.Namespace(port=port, auto=False, model="sonnet")
        with mock.patch.object(server, "TOKEN", "x" * 32):
            self.assertEqual(open_web.probe(port), ("ours", server.VERSION))

    def test_headerless_legacy_dashboard_is_old(self):
        port = self.serve(handler(200, LEGACY, {"Content-Type": "application/json"}))
        self.assertEqual(open_web.probe(port), ("old", ""))

    def test_any_other_http_200_is_foreign(self):
        port = self.serve(handler(200, b"<html>hello</html>"))
        self.assertEqual(open_web.probe(port), ("foreign", ""))
        port2 = self.serve(handler(200, b'{"summary": 1}'))
        self.assertEqual(open_web.probe(port2), ("foreign", ""))

    def test_closed_port_is_free(self):
        srv, port = start_http(handler(200, b""))
        srv.shutdown()
        srv.server_close()
        self.assertEqual(open_web.probe(port), ("free", ""))

    def test_stop_never_kills_a_foreign_process(self):
        port = self.serve(handler(200, b"someone else"))
        with mock.patch.object(open_web.subprocess, "run") as run:
            ok, msg = open_web.stop_server(port)
        self.assertFalse(ok)
        self.assertIn(str(port), msg)
        run.assert_not_called()
        self.assertEqual(open_web.probe(port), ("foreign", ""))


class Plan(unittest.TestCase):
    def test_matrix(self):
        P = open_web.plan
        self.assertEqual(P("free", "", "0.9.0"), "start")
        self.assertEqual(P("foreign", "", "0.9.0"), "busy")
        self.assertEqual(P("old", "", "0.9.0"), "restart")
        self.assertEqual(P("ours", "0.9.0", "0.9.0"), "reuse")
        self.assertEqual(P("ours", "0.8.2", "0.9.0"), "restart")
        self.assertEqual(P("ours", "0.10.0", "0.9.0"), "keep")    # ไม่ลดรุ่น (แชตเก่ากด /agent-web)
        self.assertEqual(P("ours", "dev", "0.9.0"), "restart")
        self.assertEqual(P("ours", "0.9.0", "dev"), "restart")


class Netstat(unittest.TestCase):
    GERMAN = """
Aktive Verbindungen

  Proto  Lokale Adresse         Remoteadresse          Status           PID
  TCP    0.0.0.0:135            0.0.0.0:0              ABHÖREN          1104
  TCP    127.0.0.1:8765         0.0.0.0:0              ABHÖREN          4242
  TCP    127.0.0.1:8765         127.0.0.1:51000        HERGESTELLT      4242
  TCP    127.0.0.1:51000        127.0.0.1:8765         HERGESTELLT      777
  TCP    127.0.0.1:87650        0.0.0.0:0              ABHÖREN          99
  TCP    [::1]:8765             [::]:0                 ABHÖREN          5
"""
    ENGLISH = "  TCP    127.0.0.1:8765         0.0.0.0:0              LISTENING       31337\r\n"

    def test_listener_found_without_reading_the_localised_state(self):
        self.assertEqual(open_web.listening_pids(8765, self.GERMAN), {"4242"})
        self.assertEqual(open_web.listening_pids(8765, self.ENGLISH), {"31337"})
        self.assertEqual(open_web.listening_pids(8766, self.GERMAN), set())

    @unittest.skipUnless(WIN, "Windows netstat")
    def test_real_netstat_sees_a_listener_in_this_process(self):
        srv, port = start_http(handler(200, b""))
        try:
            self.assertEqual(open_web.listening_pids(port), {str(os.getpid())})
        finally:
            srv.shutdown()
            srv.server_close()


@unittest.skipUnless(WIN, "taskkill/netstat บน Windows")
class StopReal(unittest.TestCase):
    """server จริงใน process แยก (ข้อมูลว่างใน temp) → --stop ยืนยัน header แล้วปิดได้"""

    def test_stop_kills_our_server_only_after_the_header_check(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        env = dict(os.environ, CLAUDE_CONFIG_DIR=tmp, AGENT_DASH_STATE_DIR=os.path.join(tmp, "state"),
                   AGENT_DASH_ROOT=tmp, PYTHONIOENCODING="utf-8")
        port = next(p for p in PORTS if open_web.probe(p)[0] == "free")
        proc = subprocess.Popen([sys.executable, os.path.join(open_web.HERE, "server.py"), "--port", str(port)],
                                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            end = time.time() + 20
            while time.time() < end and open_web.probe(port)[0] != "ours":
                time.sleep(0.2)
            self.assertEqual(open_web.probe(port), ("ours", server.VERSION))
            ok, msg = open_web.stop_server(port)
            self.assertTrue(ok, msg)
            self.assertIn(str(proc.pid), msg)
            proc.wait(10)
            self.assertEqual(open_web.probe(port)[0], "free")
        finally:
            if proc.poll() is None:
                proc.kill()


def fake_plugin(root: str, version: str, orphaned: bool = False) -> str:
    d = os.path.join(root, "cache", "mk", "agent-dashboard", version)
    os.makedirs(d)
    with open(os.path.join(d, "open_web.py"), "w", encoding="utf-8") as f:
        f.write("import json, os, sys\n"
                "open(os.environ['AD_TEST_OUT'], 'w', encoding='utf-8').write("
                "json.dumps([os.path.dirname(os.path.abspath(__file__)), sys.argv[1:]]))\n")
    if orphaned:
        open(os.path.join(d, ".orphaned_at"), "w").close()
    return d


class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.plugins = os.path.join(self.tmp, "plugins")
        self.v082 = fake_plugin(self.plugins, "0.8.2")
        self.v0100 = fake_plugin(self.plugins, "0.10.0")
        fake_plugin(self.plugins, "0.11.0", orphaned=True)
        self.launcher = os.path.join(self.tmp, "state", open_web.LAUNCHER_NAME)
        self.out = os.path.join(self.tmp, "out.json")

    def which(self) -> str:
        r = subprocess.run([sys.executable, self.launcher, "--which"], capture_output=True, check=True)
        return r.stdout.decode("utf-8").strip()

    def test_picks_newest_non_orphaned_version_numerically(self):
        open_web.write_launcher(self.launcher, "", self.plugins, ["--no-browser"])
        self.assertEqual(self.which(), os.path.join(self.v0100, "open_web.py"))

    def test_registry_of_installed_plugins_wins_over_cache_scan(self):
        with open(os.path.join(self.plugins, "installed_plugins.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 2, "plugins": {"agent-dashboard@mk": [
                {"scope": "user", "installPath": self.v082, "version": "0.8.2"}]}}, f)
        open_web.write_launcher(self.launcher, "", self.plugins, ["--no-browser"])
        self.assertEqual(self.which(), os.path.join(self.v082, "open_web.py"))

    def test_pinned_clone_wins_and_gone_clone_falls_back(self):
        clone = os.path.join(self.tmp, "clone", "mod")
        os.makedirs(clone)
        open(os.path.join(clone, "open_web.py"), "w").close()
        open_web.write_launcher(self.launcher, clone, self.plugins, [])
        self.assertEqual(self.which(), os.path.join(clone, "open_web.py"))
        os.remove(os.path.join(clone, "open_web.py"))
        self.assertEqual(self.which(), os.path.join(self.v0100, "open_web.py"))

    def test_runs_open_web_with_exact_args_even_root_ending_in_backslash(self):
        root = "D:\\projects\\ไทย มีวรรค\\"
        args = open_web.launcher_args(8765, root, True)
        open_web.write_launcher(self.launcher, "", self.plugins, args)
        subprocess.run([sys.executable, self.launcher], check=True, env=dict(os.environ, AD_TEST_OUT=self.out))
        with open(self.out, encoding="utf-8") as f:
            where, argv = json.load(f)
        self.assertEqual(os.path.normcase(where), os.path.normcase(self.v0100))
        self.assertEqual(argv, ["--no-browser", "--port", "8765", "--root", root, "--auto"])

    def test_nothing_installed_exits_nonzero(self):
        open_web.write_launcher(self.launcher, "", os.path.join(self.tmp, "none"), [])
        r = subprocess.run([sys.executable, self.launcher], capture_output=True)
        self.assertEqual(r.returncode, 1)


@unittest.skipUnless(WIN, "shortcut ของ Windows")
class Autostart(unittest.TestCase):
    """ใช้โฟลเดอร์ชั่วคราวแทน Startup จริงเสมอ"""

    def lnk_props(self, lnk: str) -> dict:
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AD_LNK);"
              "@{t=$s.TargetPath;a=$s.Arguments;w=$s.WorkingDirectory;i=$s.IconLocation;s=$s.WindowStyle} | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           env=dict(os.environ, AD_LNK=lnk), capture_output=True, check=True)
        return json.loads(r.stdout.decode("utf-8", "replace"))

    @staticmethod
    def argv_of(cmdline: str) -> list[str]:
        import ctypes
        from ctypes import wintypes
        f = ctypes.windll.shell32.CommandLineToArgvW
        f.argtypes, f.restype = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)], ctypes.POINTER(wintypes.LPWSTR)
        n = ctypes.c_int()
        arr = f("prog " + cmdline, ctypes.byref(n))
        out = [arr[i] for i in range(1, n.value)]
        ctypes.windll.kernel32.LocalFree(arr)
        return out

    def test_on_status_off_in_temp_folders(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        startup = os.path.join(tmp, "Startup")
        state = os.path.join(tmp, "state dir\\")   # ลงท้าย \ + มีวรรค: เคสที่ quote เดิมพัง
        os.makedirs(startup)
        real_startup = os.path.normcase(open_web.startup_dir())
        with mock.patch.object(open_web, "startup_dir", side_effect=AssertionError("ห้ามแตะ Startup จริง")), \
                mock.patch.object(open_web, "plugins_dir", return_value=os.path.join(tmp, "plugins")):
            ok, msg = open_web.autostart("on", 8799, "D:\\projects\\", startup=startup, state_dir=state)
            self.assertTrue(ok, msg)
            lnk = os.path.join(startup, open_web.AUTOSTART_NAME)
            launcher = os.path.join(state, open_web.LAUNCHER_NAME)
            self.assertNotEqual(os.path.normcase(os.path.dirname(lnk)), real_startup)
            self.assertTrue(os.path.isfile(launcher))
            p = self.lnk_props(lnk)
            self.assertEqual(os.path.normcase(p["t"]), os.path.normcase(open_web.python_no_console()))
            self.assertEqual(self.argv_of(p["a"]), [launcher])   # อาร์กิวเมนต์ shortcut แยกกลับได้ตรงตัว
            # ไอคอนชี้สำเนาใน state_dir (ไม่ชี้โฟลเดอร์ปลั๊กอินที่มีเลขเวอร์ชัน)
            self.assertEqual(os.path.normcase(p["i"]), os.path.normcase(os.path.join(state, open_web.ICON_NAME) + ",0"))
            self.assertTrue(os.path.isfile(os.path.join(state, open_web.ICON_NAME)))
            # clone นอก cache → ปักไว้ที่ clone นี้
            r = subprocess.run([sys.executable, launcher, "--which"], capture_output=True, check=True)
            self.assertEqual(r.stdout.decode("utf-8").strip(), os.path.join(open_web.HERE, "open_web.py"))
            ok, msg = open_web.autostart("status", 8799, "", startup=startup, state_dir=state)
            self.assertIn(os.path.join(open_web.HERE, "open_web.py"), msg)
            ok, msg = open_web.autostart("off", 8799, "", startup=startup, state_dir=state)
            self.assertTrue(ok)
            self.assertFalse(os.path.exists(lnk) or os.path.exists(launcher))

    def test_desktop_icon_opens_the_window_with_our_icon(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        desk = os.path.join(tmp, "OneDrive - ไทย’s Desktop")   # Desktop ที่ย้ายไป OneDrive: ไทย + อักษร ’
        state = os.path.join(tmp, "state")
        os.makedirs(desk)
        real_desk = os.path.normcase(open_web.desktop_dir())
        with mock.patch.object(open_web, "desktop_dir", side_effect=AssertionError("ห้ามแตะ Desktop จริง")), \
                mock.patch.object(open_web, "plugins_dir", return_value=os.path.join(tmp, "plugins")):
            ok, msg = open_web.desktop("on", 8799, "", folder=desk, state_dir=state)
            self.assertTrue(ok, msg)
            lnk = os.path.join(desk, open_web.DESKTOP_NAME)
            launcher = os.path.join(state, open_web.DESKTOP_LAUNCHER_NAME)
            self.assertNotEqual(os.path.normcase(desk), real_desk)
            p = self.lnk_props(lnk)
            self.assertEqual(self.argv_of(p["a"]), [launcher])
            self.assertEqual(os.path.normcase(p["i"]), os.path.normcase(os.path.join(state, open_web.ICON_NAME) + ",0"))
            self.assertEqual(p["s"], 1)
            with open(launcher, encoding="utf-8") as f:
                src = f.read()
            self.assertIn("ARGS = ['--port', '8799']", src)   # ไม่มี --no-browser = เปิดหน้าต่างด้วย
            self.assertIn("--desktop on", src)
            ok, msg = open_web.desktop("status", 8799, "", folder=desk, state_dir=state)
            self.assertIn(os.path.join(open_web.HERE, "open_web.py"), msg)
            ok, msg = open_web.desktop("off", 8799, "", folder=desk, state_dir=state)
            self.assertTrue(ok)
            self.assertFalse(os.path.exists(lnk) or os.path.exists(launcher))

    def test_inside_cache_is_not_pinned(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertTrue(open_web.inside(os.path.join(tmp, "a", "b"), tmp.upper() if WIN else tmp))
        self.assertFalse(open_web.inside(tmp + "-other", tmp))


if __name__ == "__main__":
    unittest.main()
