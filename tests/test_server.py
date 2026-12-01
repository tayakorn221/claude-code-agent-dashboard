"""เทสต์ server.py — รัน: python -m unittest discover -s tests

collect ทีละรอบ (single-flight) · collect พัง → 500 JSON · header กันฝัง iframe + เวอร์ชัน · token/cookie · --auto เป็น opt-in
server จริงรันในเทสต์นี้บนพอร์ต 8790-8799 (ไม่แตะ 8765/8766)
"""
import argparse
import http.client
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mod"))
import server  # noqa: E402

PORTS = range(8790, 8800)


class Srv(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows: True = แย่งพอร์ตที่มีคนใช้อยู่ได้
    daemon_threads = True


def start_http(handler) -> tuple[Srv, int]:
    for p in PORTS:
        try:
            srv = Srv(("127.0.0.1", p), handler)
        except OSError:
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, p
    raise unittest.SkipTest("พอร์ต 8790-8799 ไม่ว่างเลย")


def fake_collect(delay: float = 0.3, fail: Exception | None = None):
    calls = []

    def f(root, days, per_project):
        calls.append(time.time())
        time.sleep(delay)
        if fail:
            raise fail
        return {"generated": "now", "projects": [], "n": len(calls)}
    return f, calls


class Base(unittest.TestCase):
    srv: Srv
    port: int

    @classmethod
    def setUpClass(cls):
        cls.srv, cls.port = start_http(server.H)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        server.ARGS = argparse.Namespace(port=self.port, root="unused", days=3, per_project=6, model="sonnet",
                                         auto=False, every=60, min_gap=180)
        self.token = secrets.token_urlsafe(24)
        p = mock.patch.object(server, "TOKEN", self.token)
        p.start()
        self.addCleanup(p.stop)
        server.state.update(data=None, data_at=0.0, digest="", collect_fail=None)

    def cookie(self, token: str | None = None) -> str:
        return f"ad_token_{self.port}={token or self.token}"

    def req(self, method: str, path: str, headers: dict | None = None, auth: bool = True):
        h = dict(headers or {})
        if auth:
            h.setdefault("Cookie", self.cookie())
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            c.request(method, path, headers=h)
            r = c.getresponse()
            return r.status, r.headers, r.read()
        finally:
            c.close()


class SingleFlight(Base):
    def test_twenty_concurrent_requests_run_one_collect(self):
        f, calls = fake_collect()
        out = []
        with mock.patch.object(server.collect, "collect", f):
            ts = [threading.Thread(target=lambda: out.append(self.req("GET", "/api/data"))) for _ in range(20)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual([s for s, _, _ in out], [200] * 20)
        self.assertEqual({json.loads(b)["n"] for _, _, b in out}, {1})

    def test_data_carries_the_limits_panel_without_touching_the_cached_data(self):
        f, _ = fake_collect(delay=0)
        panel = {"windows": [{"kind": "five_hour", "percent": 23}], "counted": False}
        with mock.patch.object(server.collect, "collect", f),                 mock.patch.object(server.COUNTER, "view", return_value=panel):
            status, _, body = self.req("GET", "/api/data")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["limits"], panel)
        self.assertNotIn("limits", server.state["data"])   # แคชเป็นของ collect ล้วน (fingerprint ไม่เปลี่ยนตาม %)

    def test_forced_refresh_waiters_share_the_running_collect(self):
        # ปุ่มสรุป = max_age 0 · คนที่มารอระหว่างเก็บ ได้ผลรอบที่จบหลังตัวเองมาถึง ไม่สั่งซ้ำ
        f, calls = fake_collect()
        gate = threading.Barrier(10)
        res = []

        def go():
            gate.wait()
            res.append(server.get_data(max_age=0))
        with mock.patch.object(server.collect, "collect", f):
            ts = [threading.Thread(target=go) for _ in range(10)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len({id(r) for r in res}), 1)

    def test_fresh_cache_is_served_without_collect(self):
        server.state.update(data={"projects": [], "n": 0}, data_at=time.time())
        f, calls = fake_collect()
        with mock.patch.object(server.collect, "collect", f):
            self.assertEqual(server.get_data()["n"], 0)
        self.assertEqual(calls, [])


class CollectError(Base):
    def test_failure_returns_500_json_with_error(self):
        f, _ = fake_collect(delay=0, fail=ValueError("boom"))
        with mock.patch.object(server.collect, "collect", f):
            status, h, body = self.req("GET", "/api/data")
        self.assertEqual(status, 500)
        self.assertIn("application/json", h["Content-Type"])
        self.assertIn("boom", json.loads(body)["error"])

    def test_failure_keeps_the_last_good_data_next_to_the_error(self):
        server.state.update(data={"generated": "old", "projects": [{"name": "p"}]}, data_at=time.time() - 60)
        f, _ = fake_collect(delay=0, fail=OSError("disk"))
        with mock.patch.object(server.collect, "collect", f):
            status, _, body = self.req("GET", "/api/data")
        d = json.loads(body)
        self.assertEqual(status, 500)
        self.assertIn("disk", d["error"])
        self.assertEqual(d["projects"], [{"name": "p"}])

    def test_concurrent_waiters_get_the_same_failure_without_rerunning(self):
        f, calls = fake_collect(delay=0.3, fail=RuntimeError("down"))
        gate = threading.Barrier(8)
        errs = []

        def go():
            gate.wait()
            try:
                server.get_data()
            except Exception as e:  # noqa: BLE001
                errs.append(str(e))
        with mock.patch.object(server.collect, "collect", f):
            ts = [threading.Thread(target=go) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(errs), 8)
        self.assertTrue(all("down" in e for e in errs))


class Headers(Base):
    def check(self, h):
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertEqual(h["Content-Security-Policy"], "frame-ancestors 'none'")
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertEqual(h["X-Agent-Dashboard"], server.VERSION)

    def test_every_kind_of_response_carries_the_headers(self):
        server.state.update(data={"projects": []}, data_at=time.time())
        for method, path, headers, auth, want in [
            ("GET", "/", {}, True, 200),
            ("GET", "/api/data", {}, True, 200),
            ("GET", "/api/summary", {}, True, 200),
            ("GET", "/nope", {}, True, 404),
            ("GET", "/", {}, False, 401),
            ("GET", "/api/data", {"Host": "evil.example:80"}, True, 403),
            ("PUT", "/", {}, True, 501),   # send_error ของ http.server เองก็ต้องมี
        ]:
            with self.subTest(method=method, path=path, want=want):
                status, h, _ = self.req(method, path, headers, auth)
                self.assertEqual(status, want)
                self.check(h)


class Token(Base):
    def test_page_without_cookie_is_401_thai_html(self):
        status, h, body = self.req("GET", "/", auth=False)
        self.assertEqual(status, 401)
        self.assertIn("text/html", h["Content-Type"])
        self.assertIn("/agent-web", body.decode("utf-8"))
        self.assertIn("open_web.py", body.decode("utf-8"))

    def test_api_without_cookie_is_401_json(self):
        for path in ("/api/data", "/api/summary"):
            status, h, body = self.req("GET", path, auth=False)
            self.assertEqual(status, 401)
            self.assertIn("application/json", h["Content-Type"])
            self.assertIn("error", json.loads(body))

    def test_token_link_sets_cookie_and_redirects_home(self):
        status, h, _ = self.req("GET", f"/?t={self.token}", auth=False)
        self.assertEqual(status, 303)
        self.assertEqual(h["Location"], "/")
        c = h["Set-Cookie"]
        self.assertTrue(c.startswith(f"ad_token_{self.port}={self.token};"), c)
        for attr in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(attr, c)

    def test_cookie_opens_page_and_api(self):
        server.state.update(data={"projects": []}, data_at=time.time())
        self.assertEqual(self.req("GET", "/")[0], 200)
        self.assertEqual(self.req("GET", "/api/data")[0], 200)

    def test_cookie_among_other_apps_cookies(self):
        server.state.update(data={"projects": []}, data_at=time.time())
        jar = f'other="a;b"; x=1; ad_token_1={self.token}x; {self.cookie()}; z'
        self.assertEqual(self.req("GET", "/api/data", {"Cookie": jar})[0], 200)

    def test_wrong_token_is_401(self):
        self.assertEqual(self.req("GET", "/?t=wrong", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/data", {"Cookie": self.cookie("x" * 32)})[0], 401)
        # cookie ของ server พอร์ตอื่น ใช้ข้ามพอร์ตไม่ได้
        self.assertEqual(self.req("GET", "/api/data", {"Cookie": f"ad_token_1={self.token}"})[0], 401)

    def test_empty_server_token_lets_nobody_in(self):
        with mock.patch.object(server, "TOKEN", ""):
            self.assertEqual(self.req("GET", "/?t=", auth=False)[0], 401)
            self.assertEqual(self.req("GET", "/api/data", {"Cookie": f"ad_token_{self.port}="})[0], 401)

    def test_cross_site_is_403_even_with_cookie(self):
        for site in ("cross-site", "same-site"):
            with self.subTest(site=site):
                self.assertEqual(self.req("GET", "/api/data", {"Sec-Fetch-Site": site})[0], 403)
                self.assertEqual(self.req("GET", f"/?t={self.token}", {"Sec-Fetch-Site": site}, auth=False)[0], 403)

    def test_same_origin_and_direct_navigation_pass(self):
        server.state.update(data={"projects": []}, data_at=time.time())
        self.assertEqual(self.req("GET", "/api/data", {"Sec-Fetch-Site": "same-origin"})[0], 200)
        self.assertEqual(self.req("GET", f"/?t={self.token}", {"Sec-Fetch-Site": "none"}, auth=False)[0], 303)

    def test_post_needs_cookie_then_header(self):
        ran = threading.Event()

        def fake_summarize(force=False):
            ran.set()
            with server.lock:
                server.state["running"] = False
        with mock.patch.object(server, "summarize", fake_summarize):
            self.assertEqual(self.req("POST", "/api/summary", {"X-Agent-Dashboard": "1"}, auth=False)[0], 401)
            self.assertEqual(self.req("POST", "/api/summary")[0], 403)
            origin = {"X-Agent-Dashboard": "1", "Origin": "http://evil.example"}
            self.assertEqual(self.req("POST", "/api/summary", origin)[0], 403)
            ok = {"X-Agent-Dashboard": "1", "Origin": f"http://127.0.0.1:{self.port}"}
            self.assertEqual(self.req("POST", "/api/summary", ok)[0], 202)
            self.assertTrue(ran.wait(5))


class TokenFile(unittest.TestCase):
    def test_created_once_then_reused(self):
        with tempfile.TemporaryDirectory() as d:
            sd = os.path.join(d, "state")
            a = server.load_token(sd)
            self.assertRegex(a, r"^[A-Za-z0-9_-]{24,}$")
            self.assertEqual(server.load_token(sd), a)
            with open(os.path.join(sd, "token"), encoding="ascii") as f:
                self.assertEqual(f.read().strip(), a)

    def test_broken_old_file_is_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "token")
            with open(p, "w") as f:
                f.write("bad")
            os.utime(p, (time.time() - 60, time.time() - 60))
            self.assertRegex(server.load_token(d), r"^[A-Za-z0-9_-]{24,}$")


class Version(unittest.TestCase):
    def write(self, d: str, obj) -> None:
        os.makedirs(os.path.join(d, ".claude-plugin"))
        with open(os.path.join(d, ".claude-plugin", "plugin.json"), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def test_reads_plugin_json_next_to_server(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, {"version": "1.2.3"})
            self.assertEqual(server.read_version(d), "1.2.3")

    def test_missing_or_odd_version_is_dev(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(server.read_version(d), "dev")
            self.write(d, {"version": "1.0\r\nX-Evil: 1"})
            self.assertEqual(server.read_version(d), "dev")

    def test_repo_version_matches_plugin_json(self):
        with open(os.path.join(server.HERE, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            self.assertEqual(server.VERSION, json.load(f)["version"])


class Flags(unittest.TestCase):
    def test_auto_summary_is_opt_in(self):
        self.assertFalse(server.parse_args([]).auto)
        self.assertTrue(server.parse_args(["--auto"]).auto)
        self.assertFalse(server.parse_args(["--no-auto"]).auto)   # shortcut รุ่นก่อนส่งมา ต้องไม่พัง

    def test_safe_mode_only_when_the_cli_has_it(self):
        def run(help_text):
            return mock.Mock(stdout=help_text, stderr=b"")
        with mock.patch.object(server.subprocess, "run", return_value=run(b"  --safe-mode   Start with ...")):
            self.assertIn("--safe-mode", server.isolate_flags("fake-new-cli"))
        with mock.patch.object(server.subprocess, "run", return_value=run(b"  --print")):
            self.assertNotIn("--safe-mode", server.isolate_flags("fake-old-cli"))
        self.assertNotIn("--bare", server.isolate_flags("fake-new-cli"))


if __name__ == "__main__":
    unittest.main()
