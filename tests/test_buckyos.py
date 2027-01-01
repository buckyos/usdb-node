"""Private HTTP contract and optional Chromium against a real backend with stubbed VerifyHub."""

import base64
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from common.evidence import recovery
from common.pairing import PairingLab, ROOT, USER, client, w
import lan
import main as app

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = ROOT / "web/dist-buckyos"
HOST = "usdbnode.lab.example.test"


def token(**extra):
    claims = dict(principal_kind="user", sub="lab", exp=w.now() + 600)
    claims.update(extra)
    return (
        "mock."
        + base64.urlsafe_b64encode(w.encode(claims)).decode().strip("=")
        + ".signature"
    )


class AppTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.verify = Mock(return_value=True)
        self.root = Path(folder.name)
        web = self.root / "web"
        web.mkdir()
        (web / "index.html").write_text("USDBNode")
        self.connections = client.Connections(self.root, USER, ("10.1.2.3", 28441))
        self.api = app.create(
            ("127.0.0.1", 0),
            self.connections,
            self.verify,
            "lab.example.test",
            WEB if WEB.is_dir() else web,
        )
        threading.Thread(
            target=self.api.serve_forever, args=(0.03,), daemon=True
        ).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.cookie = token()

    def call(self, path="session", body=None, **headers):
        h = {
            "Cookie": app.SESSION + self.cookie,
            "Host": HOST,
            "Content-Type": "application/json",
        }
        h.update(headers)
        conn = http.client.HTTPConnection(*self.api.server_address, timeout=3)
        conn.request(
            "POST" if body is not None else "GET",
            "/api/v1/" + path,
            w.encode(body) if body is not None else None,
            h,
        )
        response = conn.getresponse()
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        data = json.loads(response.read())
        conn.close()
        self.assertNotIn(self.cookie, json.dumps(data))
        return response.status, data

    def test_auth(self):
        self.assertEqual(self.call(Cookie="")[0], 401)
        self.assertEqual(self.call(Host="127.0.0.1")[0], 403)
        self.assertEqual(self.call(Cookie="buckyos_session_token=x")[0], 401)
        self.assertEqual(self.call(Origin="https://other")[0], 403)
        self.assertEqual(self.call(Cookie=app.SESSION + token(sub="outsider"))[0], 403)
        self.assertEqual(self.call(Cookie=app.SESSION + token(restricted=True))[0], 403)
        self.assertEqual(self.call(Cookie=app.SESSION + token(exp=w.now() - 1))[0], 403)
        self.assertEqual(
            self.call(Cookie=app.SESSION + token(principal_kind="app"))[0], 403
        )
        status, session = self.call()
        self.assertEqual(status, 200)
        self.verify.assert_called_with(
            self.cookie, dict(kind="app", app_instance_id=USER["app_instance_id"])
        )
        proof = {"X-USDBNode-Proof": session["proof"]}
        self.assertEqual(self.call("connections")[0], 403)
        self.assertEqual(self.call("connections", **proof), (200, []))
        self.assertEqual(
            self.call("connections", Cookie=app.SESSION + token(jti=2), **proof)[0], 403
        )
        self.assertEqual(self.call("pairings", {"any": 1}, **proof)[0], 403)
        self.assertEqual(
            self.call("pairings", {"any": 1}, Origin="https://" + HOST, **proof)[0], 400
        )
        self.assertEqual(self.call("node/v1/snapshot", **proof)[0], 404)
        self.assertEqual(self.call("connections?node=xyz", **proof)[0], 404)
        self.verify.return_value = False
        self.assertEqual(self.call("connections", **proof)[0], 401)
        self.verify.side_effect = w.Fault("AUTH_UNAVAILABLE", 503)
        self.assertEqual(self.call("connections", **proof)[0], 503)

    def provision_http(self):
        data = json.loads((ROOT / "contracts/examples/ready.json").read_bytes())
        data.update(observed_at_ms=w.now() * 1000, served_at_ms=w.now() * 1000)
        self.api.lan = lan.Source(
            dict(
                origin="http://192.168.1.119:28041",
                node_id=data["node_id"],
                network=data["network"],
            )
        )
        return data

    def test_http_owner_session(self):
        login = "connections/lan/login"
        snapshot = "connections/lan/snapshot"
        ticket = dict(ticket="a" * 64)
        auth = {
            "Origin": "https://" + HOST,
            "X-USDBNode-Proof": self.call()[1]["proof"],
        }
        self.assertEqual(self.call(login, ticket, **auth)[0], 404)
        data = self.provision_http()
        upstream = dict(cookie="usdbnode=" + "b" * 64, proof="c" * 64)
        with patch.object(lan, "exchange", side_effect=[upstream, data, None]) as send:
            self.assertEqual(self.call(login, ticket)[0], 403)
            self.assertEqual(
                self.call(login, dict(ticket, origin="http://example.com"), **auth)[0],
                400,
            )
            self.assertEqual(self.call(snapshot, **auth)[0], 401)
            send.assert_not_called()
            self.assertEqual(
                self.call(login, ticket, **auth), (200, {"status": "connected"})
            )
            self.assertEqual(self.call(login, ticket, **auth)[0], 409)
            row = self.call("connections", **auth)[1][0]
            self.assertEqual(
                set(row), {"id", "alias", "status", "transport", "expires_at"}
            )
            self.assertEqual(row["status"], "active")
            other = {"Cookie": app.SESSION + token(jti=2)}
            other["X-USDBNode-Proof"] = self.call(**other)[1]["proof"]
            self.assertEqual(
                self.call("connections", **other)[1][0]["status"], "locked"
            )
            self.assertEqual(self.call(snapshot, **other)[0], 401)
            self.assertEqual(self.call(snapshot, **auth), (200, data))
            self.assertEqual(
                self.call("connections/lan/logout", {}, **auth),
                (200, {"status": "signed_out"}),
            )
            self.assertEqual(self.call(snapshot, **auth)[0], 401)
            self.assertEqual(send.call_count, 3)

    def test_http_stale_or_changed_node(self):
        data = self.provision_http()
        src = self.api.lan
        ticket = dict(ticket="a" * 64)
        changed = dict(data, node_id="node_" + "d" * 32)
        with patch.object(lan, "exchange", side_effect=[{}, changed, {}]) as send:
            src.login("one", 9000, ticket)
            self.assertLessEqual(src.view("one")["expires_at"], w.now() + 900)
            with self.assertRaisesRegex(w.Fault, "BINDING_MISMATCH"):
                src.snapshot("one")
            self.assertEqual(src.view("one")["status"], "locked")
            src.login("two", 60, ticket)
            with patch.object(w, "now", return_value=w.now() + 61):
                with self.assertRaisesRegex(w.Fault, "LAN_LOGIN_REQUIRED"):
                    src.snapshot("two")
            self.assertEqual(send.call_count, 3)

    def test_http_bridge_requires_explicit_ood_in_same_subnet(self):
        self.provision_http()
        policy = self.api.lan.policy
        for host in [
            "192.168.2.204",
            "example.test",
            "192.168.1.119",
            "192.168.1.0",
            "127.0.0.1",
        ]:
            with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
                lan.Source(dict(policy, ood_ipv4=host))
        src = lan.Source(dict(policy, ood_ipv4="192.168.1.204"))
        with (
            patch.object(lan.socket, "socket") as create,
            patch.dict(os.environ, BUCKYOS_HOST_GATEWAY="host.docker.internal"),
            patch.object(lan.Path, "is_file", return_value=True),
        ):
            sock = create.return_value
            sock.getsockname.return_value = ("172.17.0.5", 42000)
            with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
                lan.direct_connection(src.ip)
            sock.setsockopt.assert_called_once_with(
                lan.socket.SOL_SOCKET, lan.socket.SO_DONTROUTE, 1
            )
            sock.reset_mock()
            conn = lan.direct_connection(src.ip, src.ood_ipv4)
            sock.setsockopt.assert_called_once_with(
                lan.socket.IPPROTO_IP, lan.socket.IP_TTL, 2
            )
            sock.connect.assert_called_once_with(("192.168.1.119", 28041))
            conn.close()
            sock.getsockname.return_value = ("192.168.1.5", 42000)
            with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
                lan.direct_connection(src.ip, src.ood_ipv4)

    def test_http_only_direct_local_origins(self):
        for host in ["127.0.0.1", "192.168.1.119", "172.16.5.9", "10.2.3.4"]:
            self.assertEqual(str(lan.target(f"http://{host}:28041")), host)
        for host in [
            "127.0.0.2",
            "localhost",
            "10.0.0.1@8.8.8.8",
            "169.254.169.254",
            "1.1.1.1",
            "100.64.1.2",
            "192.168.1.255",
            "[::1]",
            "0.0.0.0",
        ]:
            with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
                lan.target(f"http://{host}:28041")
        for origin in [
            "http://10.0.0.1:80",
            "http://192.168.1.1:28041/path",
            "http://user@127.0.0.1:28041",
            "https://127.0.0.1:28041",
        ]:
            with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
                lan.target(origin)
        ip = lan.target("http://192.168.1.119:28041")
        with patch.object(lan.socket, "socket") as create:
            sock = create.return_value
            sock.getsockname.return_value = ("192.168.2.204", 3456)
            with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
                lan.exchange(ip, "login", ticket="a" * 64)
            sock.setsockopt.assert_called_once_with(
                lan.socket.SOL_SOCKET, lan.socket.SO_DONTROUTE, 1
            )
            sock.sendall.assert_not_called()
            sock.close.assert_called_once()
        with patch.object(lan, "direct_connection") as connect:
            conn = connect.return_value
            conn.getresponse.return_value.status = 307
            with self.assertRaisesRegex(w.Fault, "NODE_REFUSED"):
                lan.exchange(ip, "login", ticket="a" * 64)
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    def test_verify_hub_request_is_targeted_and_fails_closed(self):
        verify = app.VerifyHub("host.docker.internal")
        target = dict(kind="app", app_instance_id=USER["app_instance_id"])
        with patch.object(http.client, "HTTPConnection") as http_client:
            conn = http_client.return_value
            response = conn.getresponse.return_value
            response.status = 200

            def reply(_limit):
                method, path, raw, headers = conn.request.call_args.args
                self.assertEqual((method, path), ("POST", "/kapi/verify-hub"))
                self.assertEqual(headers, {"Content-Type": "application/json"})
                query = json.loads(raw)
                self.assertEqual(query["method"], "verify_token")
                self.assertEqual(
                    query["params"],
                    dict(session_token=self.cookie, expected_target=target),
                )
                return w.encode(dict(sys=query["sys"], result=True))

            response.read.side_effect = reply
            self.assertTrue(verify(self.cookie, target))
            http_client.assert_called_once_with("host.docker.internal", 3180, timeout=2)
            response.read.side_effect = lambda _: w.encode(dict(sys=[-1], result=True))
            with self.assertRaisesRegex(w.Fault, "AUTH_UNAVAILABLE"):
                verify(self.cookie, target)
            response.status = 302
            with self.assertRaisesRegex(w.Fault, "AUTH_UNAVAILABLE"):
                verify(self.cookie, target)
            conn.request.side_effect = TimeoutError()
            with self.assertRaisesRegex(w.Fault, "AUTH_UNAVAILABLE"):
                verify(self.cookie, target)

    def test_no_stale_result_after_owner_session_invalidated(self):
        proof = {"X-USDBNode-Proof": self.call()[1]["proof"]}
        self.verify.side_effect = [True, False]
        with patch.object(
            self.connections, "route", return_value=(200, {"private": True})
        ):
            status, data = self.call("connections/opaque/snapshot", **proof)
            self.assertEqual(status, 401)
            self.assertNotIn("private", data)

    def test_identity(self):
        env = {
            "BUCKYOS_APP_DID": USER["app_id"],
            "BUCKYOS_OWNER_USER_ID": "lab",
            "BUCKYOS_APP_INSTANCE_ID": USER["app_instance_id"],
            "BUCKYOS_ZONE_CONFIG": json.dumps(
                {
                    "zone_document": json.dumps(
                        dict(hostname="lab.example.test", id=USER["zone_id"])
                    )
                }
            ),
        }
        policy = dict(zone="lab.example.test", owner="lab", app_did=USER["app_id"])
        self.assertEqual(app.runtime(env, policy), USER)
        env["BUCKYOS_APP_INSTANCE_ID"] = "different"
        with self.assertRaisesRegex(w.Fault, "INSTANCE_MISMATCH"):
            app.runtime(env, policy)

    def gateway(self, page):
        page.context.add_cookies(
            [
                dict(
                    name="buckyos_session_token",
                    value=self.cookie,
                    url="https://" + HOST,
                )
            ]
        )

        def proxy(route):
            req = route.request
            self.assertTrue(req.url.startswith("https://" + HOST + "/"))
            url = req.url.partition(HOST)[2]
            conn = http.client.HTTPConnection(*self.api.server_address, timeout=4)
            headers = dict(req.all_headers())
            headers["host"] = HOST
            conn.request(req.method, url, req.post_data_buffer, headers)
            res = conn.getresponse()
            route.fulfill(
                status=res.status,
                body=res.read(),
                headers=dict(res.getheaders()),
            )
            conn.close()

        page.route("**/*", proxy)
        return proxy

    @unittest.skipUnless(
        sync_playwright and WEB.is_dir(),
        "Build the App and install Playwright to run browser checks",
    )
    def test_browser_node_settings(self):
        # The production Worker currently pins a single HTTPS endpoint. Model
        # two authorized bindings to exercise the UI, without adding a host.
        rows = [
            dict(id=digit * 32, alias="usdb-testnet-v1 · " + digit * 8,
                 status="active", expires_at=w.now() + 600, last_contact=w.now() - 30 + last)
            for digit, last in (("a", 10), ("b", 20))
        ]
        reads = []

        def respond(method, path, body):
            self.assertEqual(method, "GET")
            if path == "connections":
                return 200, rows
            key = path.split("/")[1]
            self.assertIn(key, [row["id"] for row in rows if row["status"] == "active"])
            reads.append(key)
            sample = json.loads((ROOT / "contracts/examples/ready.json").read_bytes())
            sample.update(node_id="node_" + key, observed_at_ms=w.now() * 1000, served_at_ms=w.now() * 1000)
            return 200, sample

        with patch.object(self.connections, "route", side_effect=respond), sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("USDBNODE_TEST_CHROMIUM") or None)
            try:
                page = browser.new_page(viewport=dict(width=1120, height=780))
                page.set_default_timeout(5000)
                self.gateway(page)
                page.goto("https://" + HOST + "/")
                page.locator(".hero").wait_for()
                self.assertEqual(reads, ["b" * 32])
                self.assertNotIn("我的节点", page.inner_text("body"))
                settings = page.get_by_role("button", name="节点设置")
                settings.click()
                self.assertIn("bbbbbbbb", page.locator(".connection[aria-current]").inner_text())
                if folder := os.environ.get("USDBNODE_TEST_SCREENSHOTS"):
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=Path(folder) / "node-settings.png")
                page.get_by_role("button", name="仅从本地移除").click()
                page.get_by_role("button", name="取消", exact=True).click()
                held = []
                page.route("**/snapshot", lambda route: held.append(route))
                with page.expect_request("**/snapshot"):
                    page.locator(".connection").filter(has_text="aaaaaaaa").click()
                self.assertFalse(page.locator(".hero").is_visible())
                self.assertNotIn("bbbbbbbb", page.inner_text("body"))
                held.pop().fallback()
                page.unroute("**/snapshot")
                page.locator(".hero").wait_for()
                self.assertEqual(page.evaluate("localStorage.getItem('usdbnode.default')"), "a" * 32)
                page.reload()
                page.locator(".hero").wait_for()
                self.assertEqual(reads, ["b" * 32, "a" * 32, "a" * 32])
                settings.click()
                page.get_by_role("button", name="添加节点").click()
                page.locator(".getting-started").wait_for()
                page.get_by_role("button", name="已有邀请，连接节点").click()
                page.locator("#invite").wait_for()
                page.get_by_role("button", name="返回接入指引").click()
                page.get_by_role("button", name="返回节点").click()
                page.locator(".hero").wait_for()
                # Losing focus or briefly hiding a tab is not a logout. An
                # actual session failure must still remove data on resume.
                page.evaluate("""() => {
                    Object.defineProperty(document, 'hidden', {value:true, configurable:true})
                    document.dispatchEvent(new Event('visibilitychange'))
                }""")
                self.assertTrue(page.locator(".hero").is_visible())
                self.verify.return_value = False
                page.evaluate("""() => {
                    delete document.hidden
                    document.dispatchEvent(new Event('visibilitychange'))
                }""")
                page.get_by_text("请从 BuckyOS 桌面", exact=False).wait_for()
                self.assertFalse(page.locator(".hero").is_visible())
                self.verify.return_value = True
                rows[0]["status"] = "revoked"
                page.reload()
                page.locator(".hero").wait_for()
                self.assertEqual(reads[-1], "b" * 32)
                # An embedded browser may forbid local preferences.
                page.add_init_script("""Object.defineProperty(window, "localStorage", {
                    get() { throw new DOMException("blocked", "SecurityError") }
                })""")
                page.reload()
                page.locator(".hero").wait_for()
                self.assertEqual(reads[-1], "b" * 32)
                rows.clear()
                page.reload()
                page.locator(".getting-started").wait_for()
                page.locator("summary").click()
                page.get_by_text("usdb-node setup", exact=True).wait_for()
                if folder := os.environ.get("USDBNODE_TEST_SCREENSHOTS"):
                    page.screenshot(path=Path(folder) / "node-guide.png", full_page=True)
                for width in (320, 390, 538, 860):
                    page.set_viewport_size(dict(width=width, height=600))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                settings.click()
                page.keyboard.press("Escape")
                self.assertFalse(page.locator("dialog").is_visible())
            finally:
                browser.close()

    @unittest.skipUnless(
        sync_playwright and WEB.is_dir(),
        "Build the App and install Playwright to run browser checks",
    )
    def test_browser_refresh(self):
        from datetime import datetime, timedelta, timezone

        fixture = PairingLab()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.api.connections = fixture.client
        fixture.activate()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("USDBNODE_TEST_CHROMIUM") or None
            )
            try:
                page = browser.new_page(viewport=dict(width=538, height=346))
                page.set_default_timeout(5000)
                proxy = self.gateway(page)
                start = datetime.now(timezone.utc)
                page.clock.install(time=start)
                page.goto("https://" + HOST + "/")
                page.clock.pause_at(start + timedelta(seconds=1))
                hero = page.locator(".hero")
                hero.wait_for()
                # Normal renewal should update the content in place. Monitor
                # DOM removal too, since a final screenshot misses a flash.
                page.evaluate("""() => {
                    const hero = document.querySelector('.hero')
                    window.removed = false
                    new MutationObserver(() => {
                        if (!hero.isConnected) window.removed = true
                    }).observe(document.body, {subtree: true, childList: true})
                }""")
                page.evaluate("window.dispatchEvent(new Event('blur'))")
                self.assertTrue(hero.is_visible())
                fixture.data["components"]["usdb_chain"].update(
                    current=154517, target=154517
                )
                fixture.write()
                with page.expect_response("**/snapshot"):
                    page.clock.fast_forward(12_000)
                page.get_by_text("154,517", exact=True).first.wait_for()
                self.assertFalse(page.evaluate("window.removed"))
                self.assertNotIn("连接授权", page.inner_text("body"))
                # Hold the next response past the display deadline. Navigation
                # and retry must never extend the lifetime of the old data.
                held = []
                page.route("**/snapshot", lambda route: held.append(route))
                with page.expect_request("**/snapshot"):
                    page.clock.fast_forward(12_000)
                self.assertTrue(hero.is_visible())
                self.assertEqual(len(held), 1)
                page.get_by_role("button", name="刷新").click()
                page.clock.fast_forward(2999)
                self.assertTrue(hero.is_visible())
                page.clock.fast_forward(1)
                page.get_by_text("正在读取节点状态", exact=False).wait_for()
                self.assertFalse(hero.is_visible())
                self.assertNotIn("连接授权", page.inner_text("body"))
                self.assertEqual(len(held), 1)
                proxy(held.pop())
                hero.wait_for()
                page.unroute("**/snapshot")
                # An actual collector error must not unmount the selected tab
                # or require a new grant. Do not retain heights on failure.
                page.get_by_role("button", name="同步与网络", exact=True).click()
                w.save(
                    fixture.source,
                    w.encode(
                        dict(error="PROBE_TIMEOUT", attempted_at_ms=w.now() * 1000)
                    ),
                )
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("节点状态采集超时", exact=False).wait_for()
                self.assertEqual(
                    page.locator("nav [aria-current]").inner_text(), "同步与网络"
                )
                self.assertNotIn("154,517", page.inner_text("body"))
                self.assertFalse(page.locator(".binding").is_visible())
                self.assertTrue(
                    page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                )
                if folder := os.environ.get("USDBNODE_TEST_SCREENSHOTS"):
                    page.screenshot(
                        path=Path(folder) / "buckyos-retry.png", full_page=True
                    )
                fixture.write()
                page.clock.fast_forward(15_000)
                page.get_by_text("154,517", exact=False).first.wait_for()
                self.assertFalse(page.locator("[role=alert]").is_visible())
                self.assertEqual(
                    page.locator("nav [aria-current]").inner_text(), "同步与网络"
                )
                page.get_by_role("button", name="维护", exact=True).click()
                self.assertNotIn("连接授权", page.inner_text("body"))
                page.get_by_role("button", name="节点设置").click()
                page.get_by_text("连接授权", exact=True).wait_for()
                page.keyboard.press("Escape")
                # A changed desktop identity must not inherit the current data.
                self.verify.return_value = False
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("请从 BuckyOS 桌面", exact=False).wait_for()
                self.assertFalse(page.locator(".binding").is_visible())
                self.assertFalse(page.locator("nav").is_visible())
            finally:
                browser.close()

    @unittest.skipUnless(
        sync_playwright and WEB.is_dir(),
        "Build the App and install Playwright to run browser checks",
    )
    def test_browser(self):
        fixture = PairingLab()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.api.connections = fixture.client
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("USDBNODE_TEST_CHROMIUM") or None
            )
            try:
                page = browser.new_page(viewport=dict(width=390, height=800))
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                self.gateway(page)
                page.goto("https://" + HOST + "/")
                if screenshots := os.environ.get("USDBNODE_TEST_SCREENSHOTS"):
                    folder = Path(screenshots)
                    folder.mkdir(parents=True, exist_ok=True)
                    page.get_by_text("已有邀请，连接节点").wait_for()
                    page.screenshot(path=folder / "buckyos-intro.png", full_page=True)
                page.get_by_text("已有邀请，连接节点").click()
                page.locator("#invite").fill(json.dumps(fixture.invite))
                page.evaluate("window.dispatchEvent(new Event('blur'))")
                self.assertEqual(page.locator("#invite").input_value(), json.dumps(fixture.invite))
                page.get_by_text("核对邀请").click()
                page.get_by_text(fixture.invite["ca_sha256"]).wait_for()
                for width in (320, 390, 1200):
                    page.set_viewport_size(dict(width=width, height=830))
                    self.assertTrue(
                        page.evaluate(
                            "document.documentElement.scrollWidth<=innerWidth"
                        )
                    )
                if screenshots:
                    page.screenshot(path=folder / "buckyos-review.png", full_page=True)
                page.get_by_role("checkbox").check()
                page.get_by_text("提交配对申请").click()
                page.get_by_text("等待节点批准", exact=True).wait_for()
                view = fixture.client.route("GET", "connections", None)[1][0]
                page.get_by_text(view["fingerprint"], exact=True).wait_for()
                page.reload()
                page.get_by_text(view["fingerprint"], exact=True).wait_for()
                fixture.approve(view)
                page.get_by_role("navigation").wait_for()
                page.locator(".hero").wait_for()
                fixture.data.update(schema_version=w.ACTIVITY, activity=dict(
                    source="monitor", duration_ms=8422, lifecycle_ms=8410, monitor_ms=12750,
                    processes={k: dict(state="running", health="healthy", restarts=0, uptime_secs=14537)
                               for k in fixture.data["components"]},
                    background=dict(height=832533, target=935000),
                    lifecycle_probe=dict(outcome="ok", duration_ms=7521, method="getblockchaininfo", method_ms=7277)))
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("832,533 / 935,000 区块", exact=True).wait_for()
                page.get_by_text("容器运行状态", exact=True).click()
                page.get_by_text("已运行 4 小时 2 分钟").first.wait_for()
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                if screenshots:
                    page.screenshot(
                        path=folder / "buckyos-overview.png", full_page=True
                    )
                    page.set_viewport_size(dict(width=1200, height=900))
                    page.screenshot(path=folder / "activity.png", full_page=True)
                healthy = json.loads(json.dumps(fixture.data))
                fixture.data.update(state="unknown", diagnostic="BITCOIN_RPC_TIMEOUT", bitcoin_history="unknown")
                fixture.data["components"]["bitcoin"].update(state="unknown", current=None, target=None)
                fixture.data["components"]["balance_history"].update(state="syncing", current=966500,
                                                                       target=967951, consensus_ready=False)
                fixture.data["mining"].update(state="UNKNOWN", work_available=None)
                activity = fixture.data["activity"]
                activity.pop("background")
                activity.pop("monitor_ms")
                activity.update(source="inline", duration_ms=22450, lifecycle_ms=22442,
                                lifecycle_probe=dict(outcome="timeout", duration_ms=20720,
                                                     method="getblockchaininfo", method_ms=18000))
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("Bitcoin RPC 响应超时", exact=True).first.wait_for()
                page.get_by_text("还差 1,451 块", exact=True).wait_for()
                page.get_by_text("已运行 4 小时 2 分钟").first.wait_for()
                self.assertNotIn("832,533", page.inner_text("body"))
                if screenshots:
                    page.screenshot(path=folder / "activity-timeout.png", full_page=True)
                page.set_viewport_size(dict(width=320, height=740))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                activity.update(startup="verifying_blocks", startup_percent=42, startup_secs=165,
                                duration_ms=1221, lifecycle_ms=1220)
                activity.pop("lifecycle_probe")
                fixture.data.pop("diagnostic")
                fixture.data.update(state="starting")
                fixture.data["components"]["bitcoin"].update(state="starting")
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("Bitcoin 正在初始化", exact=True).wait_for()
                page.get_by_text("校验近期区块 · 42% · 已持续 2 分钟", exact=True).wait_for()
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.set_viewport_size(dict(width=390, height=800))
                if screenshots:
                    page.screenshot(path=folder / "activity-startup.png", full_page=True)
                fixture.data = healthy
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("832,533 / 935,000 区块", exact=True).wait_for()
                self.assertNotIn("部分采样超时", page.inner_text("body"))
                saved_activity = fixture.data.pop("activity")
                fixture.data.update(
                    schema_version=w.DIAGNOSTICS,
                    state="blocked",
                    diagnostic="RESOURCE_INVALID",
                )
                fixture.data["mining"].update(state="UNKNOWN", work_available=None)
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("资源配置检查未通过", exact=True).wait_for()
                page.get_by_text("154,516", exact=True).first.wait_for()
                self.assertNotIn("正在挖矿", page.inner_text("body"))
                if screenshots:
                    page.screenshot(
                        path=folder / "resource-blocked.png", full_page=True
                    )
                fixture.data.update(schema_version=w.DISK, recovery=recovery(), activity=saved_activity,
                                    disk=dict(status="unavailable", at_ms=fixture.data["observed_at_ms"],
                                              reason="JOURNAL_PERMISSION"))
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("内存缩减，需重新分配资源", exact=True).wait_for()
                page.get_by_text("154,516", exact=True).first.wait_for()
                page.get_by_text("采集不可用", exact=True).wait_for()
                self.assertIn("监控服务无权读取系统日志", page.inner_text("body"))
                self.assertIn("17.26 GB", page.inner_text("body"))
                self.assertIn("-21.5%", page.inner_text("body"))
                for width, suffix in ((320, "-small"), (1280, "")):
                    page.set_viewport_size(dict(width=width, height=1000))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    if screenshots:
                        page.screenshot(path=folder / f"resource-rebudget{suffix}.png", full_page=True)
                page.set_viewport_size(dict(width=390, height=800))
                page.evaluate("window.dispatchEvent(new Event('blur'))")
                self.assertTrue(page.locator(".hero").is_visible())
                self.assertNotIn("已隐藏节点信息", page.inner_text("body"))
                fixture.node.admin(dict(action="revoke", id=view["claim_id"]))
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("授权已失效", exact=False).wait_for()
                self.assertFalse(page.locator(".hero").is_visible())
                page.get_by_role("button", name="节点设置").click()
                page.get_by_role("button", name="仅从本地移除").click()
                page.get_by_role("button", name="确认移除").click()
                page.locator(".getting-started").wait_for()
                self.assertEqual(fixture.client.route("GET", "connections", None)[1], [])
                # A separately provisioned HTTP origin uses the same verified
                # Desktop session but never asks for a pairing invitation.
                sample = self.provision_http()
                sample.update(schema_version=w.RECOVERY, state="blocked", diagnostic="RESOURCE_INVALID",
                              recovery=recovery(action="up", active_services=[]))
                page.reload()
                page.get_by_role("button", name="用临时 HTTP 票据登录").click()
                page.locator("#ticket").wait_for()
                self.assertTrue(
                    page.get_by_text("usdbnode ticket", exact=True).is_visible()
                )
                for width in (320, 538, 1200):
                    page.set_viewport_size(dict(width=width, height=740))
                    self.assertTrue(
                        page.evaluate(
                            "document.documentElement.scrollWidth<=innerWidth"
                        )
                    )
                if screenshots:
                    page.screenshot(path=folder / "buckyos-ticket.png", full_page=True)
                page.locator("#ticket").fill("invalid")
                page.get_by_role("button", name="查看节点状态").click()
                page.get_by_text("票据无效", exact=False).wait_for()
                self.assertEqual(page.locator("#ticket").input_value(), "")
                ticket = "f" * 64
                session = dict(cookie="usdbnode=" + "d" * 64, proof="e" * 64)
                with patch.object(lan, "exchange", side_effect=[session, sample, None]):
                    page.locator("#ticket").fill(ticket)
                    page.get_by_role("button", name="查看节点状态").click()
                    page.get_by_text("内存预算待更新", exact=True).wait_for()
                    self.assertNotIn("usdb-node down", page.inner_text("body"))
                    self.assertIn("usdb-node up", page.inner_text("body"))
                    self.assertFalse(
                        page.evaluate(
                            "values => values.some(v => [location.href, JSON.stringify(sessionStorage), "
                            "JSON.stringify(localStorage), document.body.innerText].some(s => s.includes(v)))",
                            [ticket, *session.values()],
                        )
                    )
                    page.get_by_role("button", name="节点设置").click()
                    page.get_by_role("button", name="退出 HTTP 节点").click()
                    page.get_by_text("已退出 HTTP 节点。", exact=True).wait_for()
                    page.get_by_role("button", name="用临时 HTTP 票据登录").wait_for()
                    self.assertFalse(page.locator(".hero").is_visible())
                self.assertEqual(errors, [])
            finally:
                browser.close()
