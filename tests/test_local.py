"""Isolated Linux collector, HTTP session and browser tests. No live node required."""

import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from common.evidence import ROOT, PRIVATE, fixture_kit, recovery

try:
    from playwright.sync_api import sync_playwright
except ModuleNotFoundError:
    sync_playwright = None


BINARY = ROOT / "target/debug/usdbnode"
SNAPSHOT = "/api/v1/connections/local/snapshot"
BUILT = BINARY.is_file() and (ROOT / "web/dist/index.html").is_file()
KIT = os.environ.get("USDBNODE_TEST_KIT_CLI")


@unittest.skipUnless(BUILT, "Build the Rust service and web assets first")
class LocalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="m1-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state = root / "private"
        self.file = root / "observations/current.json"
        self.calls = root / "kit/calls"
        cli, env = fixture_kit(root, int(time.time()*1000))
        self.collect(cli, env)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.host = f"127.0.0.1:{self.port}"
        self.url = "http://" + self.host
        self.process = subprocess.Popen([BINARY, "--state-dir", self.state, "serve",
                                         "--port", str(self.port), "--snapshot", self.file, "--mining"],
                                        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop)
        for _ in range(100):
            if self.process.poll() is not None:
                self.fail("server startup failed")
            if (self.state / "ticket.sock").exists():
                break
            time.sleep(.02)
        self.assertTrue((self.state / "ticket.sock").exists())
        self.ticket = subprocess.check_output([BINARY, "--state-dir", self.state, "ticket"],
                                              text=True).strip()
        self.assertEqual(len(self.ticket), 64)
        self.headers = {}

    def collect(self, cli, env):
        root = self.state.parent
        subprocess.run([sys.executable, "-B", ROOT / "collector/collect.py", "--once",
                        "--output-dir", self.file.parent, "--node-env", env, "--cli", cli],
                       cwd=root, check=True, capture_output=True,
                       env={"HOME":str(root), "PATH":str(root / "no-external-tools")})

    def stop(self):
        self.process.terminate()
        out, err = self.process.communicate(timeout=5)
        if hasattr(self, "ticket"):
            self.assertNotIn(self.ticket, (out + err).decode())
        self.assertNotIn(PRIVATE, (out + err).decode())

    def http(self, method, path, expected, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(method, path, body, {"Host":self.host, "Origin":self.url,
                                             "Content-Type":"application/json",
                                             **self.headers, **headers})
            response = conn.getresponse()
            text = response.read().decode()
            self.assertEqual(response.status, expected, path)
            self.assertNotIn(PRIVATE, text)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response, text
        finally:
            conn.close()

    def login(self):
        body = json.dumps({"ticket":self.ticket})
        response, text = self.http("POST", "/api/v1/login", 200, body)
        cookie = response.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.headers = {"Cookie":cookie.split(";")[0], "X-USDBNode-Proof":json.loads(text)["proof"]}

    def test_lan_http_requires_a_private_host_and_direct_browser_port(self):
        for args in (["0.0.0.0"], ["127.0.0.1"], ["::"], ["203.0.113.1"], ["169.254.0.1"],
                     ["192.168.1.0"], ["192.168.1.255"], ["192.168.1.2", "--browser-port", "38041"]):
            result = subprocess.run([BINARY, "serve", "--lan-http", *args], cwd=self.state.parent,
                                    capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 2, args)
        self.http("GET", "/", 403, Host="192.168.1.2", **{"X-Forwarded-For": "127.0.0.1"})

    def test_session_boundary(self):
        body = json.dumps({"ticket":self.ticket})
        self.http("GET", SNAPSHOT, 401)
        self.http("POST", "/api/v1/login", 403, body, Origin="http://localhost:1")
        self.http("POST", "/api/v1/login", 403, body, Host="localhost:1")
        self.login()
        self.http("POST", "/api/v1/login", 401, body)
        self.http("GET", SNAPSHOT, 401, **{"X-USDBNode-Proof":"invalid"})
        self.http("GET", "/api/v1/connections", 200)
        self.http("GET", "/api/v1/session", 200)
        self.http("GET", "/api/v1/connections/other/snapshot", 404)
        self.http("POST", "/api/v1/operations", 404)
        self.http("GET", "/api/v1/session?ticket=hidden", 403)
        self.http("POST", SNAPSHOT, 405)
        for _ in range(3):
            _, data = self.http("GET", SNAPSHOT, 200)
            self.assertEqual(json.loads(data)["state"], "ready")
        self.assertEqual(self.calls.read_text(), "--json\n--progress-json\n")
        self.http("POST", "/api/v1/logout", 403, Origin="http://localhost:1")
        self.http("POST", "/api/v1/logout", 204)
        self.http("GET", SNAPSHOT, 401)

    def test_untrusted_projection(self):
        self.login()
        original = json.loads(self.file.read_text())
        self.http("GET", SNAPSHOT, 200)
        self.file.write_text(json.dumps({**original, "node_id":"node_"+"0"*32}))
        _, error = self.http("GET", SNAPSHOT, 409)
        self.assertEqual(json.loads(error)["code"], "BINDING_MISMATCH")
        for extra, status in (({"observed_at_ms":1},503), ({"served_at_ms":1},503),
                              ({"extra":PRIVATE},502), ({"schema_version":"unknown"},409)):
            self.file.write_text(json.dumps({**original,**extra}))
            self.http("GET", SNAPSHOT, status)
        self.file.chmod(0o644)
        self.http("GET", SNAPSHOT, 503)
        self.file.unlink()
        self.http("GET", SNAPSHOT, 503)
        self.file.symlink_to(self.calls)
        self.http("GET", SNAPSHOT, 503)
        self.http("GET", "/", 200)

    def test_negotiated_diagnostic_retains_v1_for_existing_clients(self):
        self.login()
        sample = json.loads(self.file.read_text())
        self.assertEqual(sample["schema_version"], "usdbnode.snapshot.v3")
        full = dict(sample, schema_version="usdbnode.snapshot.v4", state="blocked",
                    diagnostic="RESOURCE_INVALID", recovery=recovery())
        self.file.write_text(json.dumps(dict(full, recovery=recovery(current_bytes=24000000000))))
        self.http("GET", SNAPSHOT, 502)
        self.file.write_text(json.dumps(full))
        _, text = self.http("GET", SNAPSHOT, 200, **{"X-USDBNode-Accept-Recovery": "usdbnode.snapshot.v4"})
        self.assertEqual(json.loads(text)["recovery"], recovery())
        headers = {"X-USDBNode-Accept-Disk": "usdbnode.snapshot.v5"}
        full.update(schema_version="usdbnode.snapshot.v5", disk=dict(status="available", at_ms=full["observed_at_ms"],
                    counts={"io_error": 1}, truncated=False))
        full["activity"]["source"] = "monitor"
        self.file.write_text(json.dumps(full))
        _, text = self.http("GET", SNAPSHOT, 200, **headers)
        self.assertEqual(json.loads(text)["disk"], full["disk"])
        v6 = dict(full, schema_version="usdbnode.snapshot.v6", txindex=dict(state="DISABLED"))
        self.file.write_text(json.dumps(v6))
        _, text = self.http("GET", SNAPSHOT, 200, **headers)
        response = json.loads(text)
        self.assertGreaterEqual(response["served_at_ms"], full["served_at_ms"])
        self.assertEqual(response, dict(full, served_at_ms=response["served_at_ms"]))
        _, text = self.http("GET", SNAPSHOT, 200, **{"X-USDBNode-Accept-Txindex": "usdbnode.snapshot.v6"})
        response = json.loads(text)
        self.assertGreaterEqual(response["served_at_ms"], v6["served_at_ms"])
        self.assertEqual(response, dict(v6, served_at_ms=response["served_at_ms"]))
        v6["txindex"] = dict(state="READY", core_height=123, index_height=100)
        self.file.write_text(json.dumps(v6))
        self.http("GET", SNAPSHOT, 502)
        self.file.write_text(json.dumps(full))
        _, text = self.http("GET", SNAPSHOT, 200, **{"X-USDBNode-Accept-Recovery": "usdbnode.snapshot.v4"})
        self.assertEqual(json.loads(text)["recovery"], recovery())
        self.assertNotIn("disk", json.loads(text))
        full["disk"]["at_ms"] = 1
        self.file.write_text(json.dumps(full))
        _, text = self.http("GET", SNAPSHOT, 200, **headers)
        self.assertEqual(json.loads(text)["disk"], {"status": "stale"})
        _, text = self.http("GET", SNAPSHOT, 200)
        self.assertNotIn("recovery", json.loads(text))
        _, text = self.http("GET", SNAPSHOT, 200, **{"X-USDBNode-Accept-Activity": "usdbnode.snapshot.v3"})
        self.assertEqual(json.loads(text)["activity"], sample.pop("activity"))
        sample.update(schema_version="usdbnode.snapshot.v2", state="blocked", diagnostic="RESOURCE_INVALID")
        self.file.write_text(json.dumps(sample))
        _, text = self.http("GET", SNAPSHOT, 200)
        old = json.loads(text)
        self.assertEqual((old["state"], old["schema_version"]), ("blocked", "usdbnode.snapshot.v1"))
        self.assertNotIn("diagnostic", old)
        _, text = self.http("GET", SNAPSHOT, 200, **{"X-USDBNode-Accept-Snapshot":"usdbnode.snapshot.v2"})
        self.assertEqual(json.loads(text)["diagnostic"], "RESOURCE_INVALID")
        self.file.write_text(json.dumps(dict(sample, diagnostic=PRIVATE)))
        self.http("GET", SNAPSHOT, 502)

    @unittest.skipUnless(KIT, "Set USDBNODE_TEST_KIT_CLI to test a trusted release kit")
    def test_isolated_kit(self):
        # Fresh private state. Missing and malformed files stop before Docker probes.
        self.file.unlink()
        (self.file.parent / ".identity").unlink()
        cli = Path(KIT).resolve(strict=True)
        # Signed kits verify their public release artifacts using OpenSSL.
        # Keep Docker, systemctl and every other host command off this PATH.
        tools = self.state.parent / "no-external-tools"
        tools.mkdir(exist_ok=True)
        (tools / "openssl").symlink_to(Path("/usr/bin/openssl").resolve(strict=True))
        env = self.state.parent / "isolated/node.env"
        env.parent.mkdir()
        self.login()
        self.http("GET", SNAPSHOT, 503)
        self.collect(cli, env)
        _, text = self.http("GET", SNAPSHOT, 200)
        initial = json.loads(text)
        self.assertEqual(initial["state"], "unconfigured")
        self.assertFalse(env.exists())
        env.write_text(PRIVATE)
        self.collect(cli, env)
        _, text = self.http("GET", SNAPSHOT, 200)
        current = json.loads(text)
        self.assertEqual(current["state"], "blocked")
        self.assertEqual(current["node_id"], initial["node_id"])
        self.assertEqual(env.read_text(), PRIVATE)

    @unittest.skipUnless(sync_playwright, "Install Playwright to test the real web app")
    def test_browser(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("USDBNODE_TEST_CHROMIUM") or None)
            page = browser.new_page(viewport={"width":1280,"height":900})
            page.set_default_timeout(3500)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda req: errors.append(req.url) if not req.url.startswith(self.url+"/") else None)
            page.goto(self.url)
            page.fill("#ticket", self.ticket)
            page.click("button[type=submit], form button")
            page.get_by_text("节点已入网，可以使用").wait_for()
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            self.assertTrue(page.locator(".hero").is_visible())
            page.reload()
            page.get_by_text("154,516", exact=True).first.wait_for()
            for width in (1280, 390, 320):
                page.set_viewport_size({"width":width, "height":900})
                for title in ("同步与网络", "挖矿", "维护", "概览"):
                    page.get_by_role("button", name=title, exact=True).click()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertEqual(self.calls.read_text().splitlines(), ["--json", "--progress-json"])
            sample = json.loads(self.file.read_text())
            page.get_by_text("未报告", exact=True).first.wait_for()
            index = dict(state="INDEXING", core_height=982740, index_height=900000)
            latest = dict(sample, schema_version="usdbnode.snapshot.v6", txindex=index)
            self.file.write_text(json.dumps(latest))
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("正在建索引", exact=True).wait_for()
            page.get_by_text("900,000 / 982,740", exact=True).wait_for()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            full = dict(sample, schema_version="usdbnode.snapshot.v4", recovery=recovery(),
                        diagnostic="RESOURCE_INVALID", state="blocked")
            if "mining" in full:
                full["mining"] = dict(full["mining"], state="UNKNOWN", work_available=None)
            self.file.write_text(json.dumps(full))
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("内存缩减，需重新分配资源", exact=True).wait_for()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            page.get_by_role("button", name="维护", exact=True).click()
            page.get_by_text("usdb-node down", exact=True).wait_for()
            page.get_by_role("button", name="概览", exact=True).click()
            full["activity"]["source"] = "monitor"
            full.update(schema_version="usdbnode.snapshot.v5", disk=dict(status="available", at_ms=full["observed_at_ms"],
                        counts={"io_error": 3}, truncated=True))
            self.file.write_text(json.dumps(full))
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("发现内核错误", exact=True).wait_for()
            self.assertIn("块设备 I/O 错误 × 3", page.inner_text("body"))
            self.assertIn("128 条上限", page.inner_text("body"))
            full["disk"].update(counts={}, truncated=False)
            self.file.write_text(json.dumps(full))
            page.get_by_role("button", name="刷新").click()
            page.get_by_role("button", name="维护", exact=True).click()
            page.get_by_text("未发现匹配错误", exact=True).wait_for()
            page.get_by_role("button", name="概览", exact=True).click()
            full["recovery"] = recovery(reason="RESOURCE_CAPACITY_INSUFFICIENT", action="review",
                                        current_bytes=14000000000)
            self.file.write_text(json.dumps(full))
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("有效内存不足", exact=True).wait_for()
            self.assertNotIn("usdb-node down", page.inner_text("body"))
            sample.update(state="syncing")
            sample["components"]["bitcoin"].update(state="syncing", current=967960)
            self.file.write_text(json.dumps(sample))
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("Bitcoin 正在同步").wait_for()
            self.assertFalse(page.locator(".recovery").is_visible())
            page.get_by_text("距离已知链头还差 1 个区块", exact=False).wait_for()
            sample.pop("activity")
            sample.update(state="unknown", schema_version="usdbnode.snapshot.v2", bitcoin_history="unknown")
            sample["components"]["bitcoin"].update(state="unknown", current=None, target=None)
            for code, title in (("BITCOIN_RPC_TIMEOUT", "Bitcoin RPC 响应超时"),
                                ("BITCOIN_PROBE_TIMEOUT", "Bitcoin 采样程序超时"),
                                ("COLLECTION_TIMEOUT", "本轮采集超时")):
                sample.update(diagnostic=code)
                self.file.write_text(json.dumps(sample))
                page.get_by_role("button", name="刷新").click()
                page.get_by_role("heading", name=title).wait_for()
                page.get_by_text("154,516", exact=True).first.wait_for()
                self.assertNotIn("967,960", page.inner_text("body"))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                if folder := os.environ.get("USDBNODE_TEST_SCREENSHOTS"):
                    Path(folder).mkdir(exist_ok=True, parents=True)
                    page.set_viewport_size({"width":1280, "height":900})
                    page.screenshot(path=Path(folder) / (code + ".png"), full_page=True)
                    page.set_viewport_size({"width":320, "height":900})
            sample.pop("diagnostic")
            sample["schema_version"] = "usdbnode.snapshot.v1"
            sample.update(state="blocked", incident="DATA_READ_ONLY")
            sample["components"]["usdb_chain"]["state"] = "failed"
            self.file.write_text(json.dumps(sample))
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("节点数据盘已只读").wait_for()
            page.get_by_role("button", name="查看诊断信息").click()
            page.get_by_text("DATA_READ_ONLY", exact=True).wait_for()
            self.assertNotIn("正在挖矿", page.inner_text("body"))
            page.get_by_role("button", name="概览", exact=True).click()
            # Expire in this tab before its next 15s refresh, even if the collector stops.
            sample = json.loads(self.file.read_text())
            now = int(time.time() * 1000)
            sample.update(observed_at_ms=now-118000, served_at_ms=now)
            self.file.write_text(json.dumps(sample))
            with page.expect_response(lambda response: response.url == self.url + SNAPSHOT) as loaded:
                page.get_by_role("button", name="刷新").click()
            self.assertEqual(loaded.value.status, 200)
            page.get_by_text("OBSERVATION_STALE", exact=False).wait_for()
            self.assertNotIn("154,516", page.inner_text("body"))
            self.file.write_text('{"error":"BINDING_MISMATCH"}')
            page.get_by_role("button", name="刷新").click()
            page.get_by_text("BINDING_MISMATCH", exact=False).wait_for()
            page.get_by_text("暂时无法确认节点状态").wait_for()
            self.assertNotIn("154,516", page.inner_text("body"))
            page.get_by_role("button", name="退出登录").click()
            page.locator("#ticket").wait_for()
            page.fill("#ticket", self.ticket)
            page.click("form button")
            page.get_by_text("票据无效", exact=False).wait_for()
            self.assertEqual(errors, [])
            browser.close()
