"""助手自己的浏览器会话；不接管日常浏览器配置，不注入任意脚本。"""

from urllib.parse import urlsplit
from playwright.async_api import Error as BrowserError, async_playwright


class AssistantBrowser:
    def __init__(self, *, headless=False, channel="msedge"):
        if channel not in {"chrome","msedge"}:raise ValueError("未知浏览器。")
        self.channel=channel
        self.driver = self.browser = self.context = self.page = None
        self.headless = headless
        self.refs = []

    async def ensure_connected(self):
        if self.browser and self.browser.is_connected():
            return False
        driver = await async_playwright().start()
        browser = None
        try:
            browser = await driver.chromium.launch(channel=self.channel, headless=self.headless)
            context = await browser.new_context(accept_downloads=False)
            context.set_default_timeout(5000)
            page = await context.new_page()
            await page.title()
            await page.close()
        except BaseException:
            try:
                if browser:
                    await browser.close()
            finally:
                await driver.stop()
            raise
        previous = self.driver
        self.driver, self.browser, self.context = driver, browser, context
        self.page, self.refs = None, []
        if previous:
            try:
                await previous.stop()
            except BrowserError:
                pass  # 已断开的旧驱动可能已经退出。
        return True

    @staticmethod
    def safe_url(raw):
        u = urlsplit(raw)
        if (
            u.scheme not in ("http", "https")
            or not u.hostname
            or u.username is not None
            or u.password is not None
        ):
            raise ValueError("请输入完整的 HTTP 或 HTTPS 网页地址。")
        return raw

    async def open(self, address):
        url = self.safe_url(address)
        await self.ensure_connected()
        self.page = await self.context.new_page()
        self.refs = []
        await self.page.goto(url, wait_until="domcontentloaded", timeout=25000)
        return await self.state()

    async def switch(self, idx):
        pages = self.context.pages if self.context else []
        if type(idx) is not int or not 0 <= idx < len(pages):
            raise ValueError("标签页已关闭。")
        self.page = pages[idx]
        self.refs = []
        await self.page.bring_to_front()
        return await self.state()

    async def state(self):
        if not self.context or not self.browser.is_connected():
            return dict(tabs=[], controls=[], text="", title="", active=-1)
        pages = self.context.pages
        if not pages:
            return dict(tabs=[], controls=[], text="", title="", active=-1)
        if self.page not in pages:
            self.page = pages[-1]
        p = self.page
        text = await p.locator("body").inner_text(timeout=5000)
        self.refs = []
        for role in ("link", "button", "textbox", "searchbox"):
            loc = p.get_by_role(role)
            for i in range(min(await loc.count(), 60)):
                if len(self.refs) >= 90:
                    break
                el = await loc.nth(i).element_handle()
                if not el or not await el.is_visible() or not await el.is_enabled():
                    continue
                if (await el.get_attribute("type") or "").lower() in ("password", "file"):
                    continue
                name = (
                    await el.get_attribute("aria-label")
                    or await el.inner_text()
                    or await el.get_attribute("placeholder")
                    or await el.get_attribute("title")
                    or role
                )
                self.refs.append((el, role, name.strip()[:120], p))
        return dict(
            tabs=[await tab.title() for tab in pages],
            active=pages.index(p),
            title=await p.title(),
            text=text[:12000],
            truncated=len(text) > 12000,
            controls=[f"{r} · {n}" for _, r, n, _ in self.refs],
        )

    async def act(self, idx, value=None):
        if type(idx) is not int or not 0 <= idx < len(self.refs):
            raise ValueError("请重新读取网页中的控件。")
        el, role, _, page = self.refs[idx]
        if page is not self.page or page.is_closed():
            raise ValueError("标签页已变化。")
        if role in ("textbox", "searchbox"):
            if value is None or len(value) > 3000:
                raise ValueError("请指定要填写的文字。")
            if (await el.get_attribute("type") or "").lower() in ("password", "file"):
                raise ValueError("不能代填此字段。")
            await el.fill(value)
        else:
            await el.click()
        self.refs = []
        return await self.state()

    async def close(self):
        try:
            if self.browser:
                await self.browser.close()
        finally:
            if self.driver:
                await self.driver.stop()
            self.driver = self.browser = self.context = self.page = None
            self.refs = []
