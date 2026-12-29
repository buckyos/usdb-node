"""Exercise the self-contained UX prototype without a node, credentials or network."""

import os
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ModuleNotFoundError as exc:
    if exc.name != "playwright":
        raise
    sync_playwright = None


PAGE = (Path(__file__).resolve().parents[1] / "docs/prototype/index.html").as_uri()
WIDTHS = (1280, 768, 390, 320)


@unittest.skipUnless(sync_playwright, "Install Playwright and Chromium to check the prototype")
class TestPrototype(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(
            executable_path=os.environ.get("USDBNODE_TEST_CHROMIUM") or None
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.errors = []
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("console", lambda msg: self.errors.append(msg.text) if msg.type == "error" else None)
        self.page.on("request", lambda req: self.errors.append(req.url) if not req.url.startswith("file:") else None)
        self.page.goto(PAGE)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def click(self, action):
        self.page.locator(f'button[data-action="{action}"]:visible').first.click()

    def content(self):
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        return self.page.locator("#view").inner_text()

    def test_scenarios(self):
        scenes = {
            "sync": "共识检查尚未通过", "waiting": "需要配置同网 Seed",
            "ready": "节点", "blocked": "DEEP_REORG_HALTED",
            "stopped": "节点已停止", "lost": "暂时无法确认节点状态",
        }
        for width in WIDTHS:
            self.page.set_viewport_size({"width": width, "height": 880})
            for mode in ("linux", "native", "app"):
                with self.subTest(width=width, mode=mode):
                    self.page.select_option("#mode", mode)
                    self.page.click("#reset")
                    if mode == "app":
                        self.assertIn("使用示例邀请", self.content())
                    else:
                        self.click("plan")
                        self.assertIn("部署计划 · 不会执行", self.content())
                    for scene, expected in scenes.items():
                        self.page.select_option("#scene", scene)
                        self.assertIn(expected, self.content())
                        if scene == "ready":
                            self.assertIn("154,516", self.content())
                            for tab in ("services", "mining", "manage", "overview"):
                                self.click(tab)
                                self.assertTrue(self.content())
                        if scene == "lost":
                            self.assertNotIn("154,516", self.content())

    def test_pairing_and_revocation(self):
        for width in WIDTHS:
            self.page.set_viewport_size({"width": width, "height": 880})
            self.page.click("#reset")
            for action, expected in (("expire", "已过期"), ("deny", "已拒绝")):
                self.click("claim")
                self.click("submit")
                self.click(action)
                self.assertIn(expected, self.content())
            for mining, offline in ((False, False), (True, True)):
                with self.subTest(width=width, mining=mining, offline=offline):
                    self.click("claim")
                    self.assertIn("核对邀请", self.content())
                    self.assertFalse(self.page.is_checked("#extra"))
                    if mining:
                        self.page.check("#extra")
                    self.click("submit")
                    self.assertIn("等待节点端批准", self.content())
                    self.click("approve")
                    self.assertEqual("正在挖矿" in self.content(), mining)
                    self.click("mining")
                    self.assertIn("正在挖矿" if mining else "未授予", self.content())
                    if offline:
                        self.page.select_option("#scene", "lost")
                    self.click("manage")
                    self.click("disconnect")
                    self.page.keyboard.press("Escape")
                    self.page.locator("#confirm").wait_for(state="hidden")
                    self.click("disconnect")
                    self.page.locator("#confirm .danger").click()
                    self.page.locator("button[data-action=claim]").wait_for(state="visible")
                    self.assertIn("节点端尚未确认撤销" if offline else "节点已撤销授权", self.content())
                    self.assertNotIn("154,516", self.content())
