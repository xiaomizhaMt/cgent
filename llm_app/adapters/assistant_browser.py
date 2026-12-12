"""助手自己的浏览器会话；不接管日常浏览器配置，不注入任意脚本。"""

import asyncio
from urllib.parse import urlsplit
from playwright.async_api import Error as BrowserError, async_playwright


# 在浏览器内截断候选集。refs 只在本次调用的 JSHandle 中使用，不在页面上添加标记。
_DESCRIBE = """(elements, {refs, role, limit}) => elements.slice(0, limit).map((e, index) => {
    if (!e.isConnected || e.matches(':disabled')) return null;
    const tag = e.localName, type = String(e.type || '').toLowerCase();
    if (['password', 'file', 'hidden'].includes(type) ||
        /password|one-time-code|cc-|otp/i.test(e.autocomplete || '')) return null;
    const style = getComputedStyle(e);
    const contents = style.display === 'contents';
    if (!contents) {
        const rect = e.getBoundingClientRect();
        if (!rect.width || !rect.height || style.visibility !== 'visible' || e.checkVisibility?.() === false) return null;
    }
    const check = contents || !e.checkVisibility || !!e.closest('[aria-disabled]') || !!e.getRootNode().host;
    const aria = e.getAttribute('aria-label');
    refs[index] = e;
    if (role) {
        const name = aria || e.innerText || e.placeholder || e.title || role;
        return {check, name: name.trim().slice(0, 120)};
    }
    const explicit = e.getAttribute('role') || '';
    const label = aria || [...(e.labels || [])].map(l => l.innerText).join(' ') ||
        (e.getAttribute('aria-labelledby') || '').split(' ')
            .map(k => document.getElementById(k)?.innerText || '').join(' ').trim() ||
        (tag === 'input' && ['button','submit'].includes(type) ? e.value : '') ||
        e.innerText || e.placeholder || e.title || e.name || explicit || tag;
    let kind = 'button';
    if (tag === 'select') kind = 'select';
    else if (type === 'checkbox' || explicit === 'checkbox') kind = 'checkbox';
    else if (type === 'radio') kind = 'radio';
    else if (tag === 'a' || explicit === 'link') kind = 'link';
    else if (tag === 'textarea' || e.isContentEditable || ['textbox','searchbox'].includes(explicit) ||
             (tag === 'input' && !['button','submit','reset','image'].includes(type))) kind = 'edit';
    const data = {name:label.trim().slice(0,130), kind, check,
        form_submit: !!e.form && ['submit','image','reset'].includes(type),
        href: tag === 'a' ? e.href : '', new_tab: e.target === '_blank'};
    if (kind === 'select') data.options = [...e.options].filter(o => !o.disabled).slice(0,32).map(o => o.label);
    return data;
})"""


async def release_controls(handles):
    # 切换或关闭页面时浏览器也会销毁句柄，允许对已释放的旧引用做清理。
    await asyncio.gather(*(el.dispose() for el in handles), return_exceptions=True)


async def read_controls(page, locator, limit, role=""):
    batch = await page.evaluate_handle("() => []")
    try:
        descriptions = await locator.evaluate_all(_DESCRIBE, {"refs": batch, "role": role, "limit": limit})
        elements = await batch.get_properties() if descriptions else {}
    finally:
        await batch.dispose()
    result = []
    discarded = []
    for index, data in enumerate(descriptions):
        if data is None:
            continue
        element = elements[str(index)]
        if data.pop("check") and (not await element.is_visible() or not await element.is_enabled()):
            discarded.append(element)
            continue
        result.append((element, data))
    await release_controls(discarded)
    return result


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

    async def navigate(self, address):
        url = self.safe_url(address)
        await self.ensure_connected()
        await self._clear_controls()
        self.page = await self.context.new_page()
        await self.page.goto(url, wait_until="domcontentloaded", timeout=25000)

    async def open(self, address):
        await self.navigate(address)
        return await self.state()

    async def switch(self, idx):
        pages = self.context.pages if self.context else []
        if type(idx) is not int or not 0 <= idx < len(pages):
            raise ValueError("标签页已关闭。")
        self.page = pages[idx]
        await self.page.bring_to_front()
        return await self.state()

    async def _clear_controls(self):
        previous = self.refs
        self.refs = []
        await release_controls(el for el, *_ in previous)

    async def state(self):
        pages = self.context.pages if self.context and self.browser.is_connected() else []
        await self._clear_controls()
        if not pages:
            return dict(tabs=[], controls=[], text="", title="", active=-1)
        if self.page not in pages:
            self.page = pages[-1]
        p = self.page
        text, titles = await asyncio.gather(
            p.locator("body").evaluate("el => el.innerText.slice(0, 24002)", timeout=5000),
            asyncio.gather(*(tab.title() for tab in pages)),
        )
        refs = []
        for role in ("link", "button", "textbox", "searchbox"):
            remaining = 90 - len(refs)
            if not remaining:
                break
            controls = await read_controls(p, p.get_by_role(role), 60, role)
            refs.extend((el, role, item["name"], p) for el, item in controls[:remaining])
            await release_controls(el for el, _ in controls[remaining:])
        if self.page is not p or p.is_closed():
            await release_controls(el for el, *_ in refs)
            raise ValueError("标签页已变化，请重新读取。")
        self.refs = refs
        index = pages.index(p)
        return dict(
            tabs=titles,
            active=index,
            title=titles[index],
            text=text[:12000],
            truncated=len(text) > 12000,
            controls=[f"{r} · {n}" for _, r, n, _ in refs],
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
