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

from common.pairing import PairingLab, ROOT, USER, client, w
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
            "POST" if body else "GET",
            "/api/v1/" + path,
            w.encode(body) if body else None,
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
                    conn = http.client.HTTPConnection(
                        *self.api.server_address, timeout=4
                    )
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
                page.goto("https://" + HOST + "/")
                if screenshots := os.environ.get("USDBNODE_TEST_SCREENSHOTS"):
                    folder = Path(screenshots)
                    folder.mkdir(parents=True, exist_ok=True)
                    page.get_by_text("连接第一个节点").wait_for()
                    page.screenshot(path=folder / "buckyos-intro.png", full_page=True)
                page.get_by_text("连接第一个节点").click()
                page.locator("#invite").fill(json.dumps(fixture.invite))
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
                fixture.approve(view)
                page.get_by_role("navigation").wait_for()
                page.locator(".hero").wait_for()
                if screenshots:
                    page.screenshot(
                        path=folder / "buckyos-overview.png", full_page=True
                    )
                fixture.data.update(schema_version=w.DIAGNOSTICS, state="blocked", diagnostic="RESOURCE_INVALID")
                fixture.data["mining"].update(state="UNKNOWN", work_available=None)
                fixture.write()
                page.get_by_role("button", name="刷新").click()
                page.get_by_text("资源配置检查未通过", exact=True).wait_for()
                page.get_by_text("154,516", exact=True).first.wait_for()
                self.assertNotIn("正在挖矿", page.inner_text("body"))
                if screenshots:
                    page.screenshot(path=folder / "resource-blocked.png", full_page=True)
                page.evaluate("window.dispatchEvent(new Event('blur'))")
                page.get_by_text("已隐藏节点信息", exact=False).wait_for()
                fixture.node.admin(dict(action="revoke", id=view["claim_id"]))
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                page.get_by_text("授权已失效", exact=False).wait_for()
                self.assertFalse(page.locator(".hero").is_visible())
                self.assertEqual(errors, [])
            finally:
                browser.close()
