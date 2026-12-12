"""本机工具组装。桌面/WebView 是唯一调用方，QQ 消息和网页正文不能触发动作。"""

import asyncio
from pathlib import Path
import secrets

from .adapters.assistant_browser import AssistantBrowser
from .adapters.local_files import LocalFiles
from .adapters.file_finder import FileFinder, standard_roots
from .adapters.user_settings import WindowsSettings
from .adapters.vision import LocalVision, decode_image
from .adapters.wechat_desktop import WeChatDesktop
from .adapters.windows_desktop import WindowsDesktop
from .application.desktop import Source


class WorkTools:
    def __init__(self, cfg, *, headless=False):
        self.files = LocalFiles()
        self.finder = FileFinder(standard_roots(cfg.PROJECT_DIR))
        self.desktop, self.wechat = WindowsDesktop(), WeChatDesktop()
        self.browser = AssistantBrowser(headless=headless)
        self.browser_channels={"msedge":self.browser}
        self.headless=headless
        self.vision = LocalVision.for_profile(cfg)
        self.settings = WindowsSettings()
        self.source = self.opened = self.paragraph = None
        self.images = []
        self.windows = []
        self.wechat_windows = []
        self.controls = []
        self.plans = {}
        self.shot = None

    def plan(self, title, detail, execute):
        self.plans.clear()  # 只保留屏幕上最近一次预览，旧按钮无法执行。
        token = secrets.token_urlsafe(20)

        async def perform():
            from .activity import step

            with step(title, detail.splitlines()[0][:240] if detail else "") as report:
                result = await execute()
                message = result.get("message") if isinstance(result, dict) else result
                if isinstance(message, str) and message:
                    report("执行结果", message)
                return result

        self.plans[token] = perform
        return dict(plan=token, title=title, detail=detail)

    async def confirm(self, token):
        execute = self.plans.pop(token, None)
        if execute is None:
            raise ValueError("这份预览已失效，请重新操作。")
        return await execute()

    async def list_files(self, rel="", offset=0):
        return await asyncio.to_thread(self.files.listing, rel, offset)

    def use_browser(self,channel):
        if channel not in {"chrome","msedge"}:raise ValueError("请选择 Chrome 或 Edge。")
        if channel not in self.browser_channels:self.browser_channels[channel]=AssistantBrowser(headless=self.headless,channel=channel)
        self.browser=self.browser_channels[channel]
        return self.browser

    async def find(self, query, scope="common"):
        return await self.finder.search(query, scope, self.files.root)

    async def open_hit(self, key):
        path = self.finder.resolve_hit(key)
        result = await self.open_file(path=path)
        result["path"] = str(path)
        return result

    async def open_file(self, rel=None, path=None):
        selected = path if path is not None else self.files.resolve(rel)
        data = await asyncio.to_thread(self.files.open, selected)
        self.opened, self.paragraph = data, None
        self.source = Source(data.path.name, data.text[:12000], len(data.text) > 12000)
        return dict(
            name=data.path.name,
            path=str(data.path),
            text=data.text,
            word=data.encoding == "docx",
            paragraphs=[p[:100] for p in data.paragraphs],
        )

    def choose_paragraph(self, idx):
        data = self.opened
        if not data or data.encoding != "docx" or type(idx) is not int or not 0 <= idx < len(data.paragraphs):
            raise ValueError("请选择有效的 Word 正文段落。")
        self.paragraph = idx
        content = data.paragraphs[idx]
        self.source = Source(f"{data.path.name} · 第 {idx + 1} 段", content[:12000], len(content) > 12000)
        return content

    def save_plan(self, text, *, dest=None, overwrite=False, use_opened=True):
        data, para = (self.opened, self.paragraph) if use_opened else (None, None)
        if overwrite and not data:
            raise ValueError("尚未打开文件。")
        target = data.path if overwrite else Path(dest)
        if data and data.encoding == "docx" and para is None and overwrite:
            raise ValueError("请先选择一个 Word 段落。")
        before = (data.paragraphs[para] if para is not None else data.text) if data else ""
        diff = self.files.diff(before, text) if data else text[:12000]

        async def commit():
            filename = await asyncio.to_thread(
                self.files.save, data, target, text, overwrite=overwrite, paragraph=para
            )
            if overwrite:
                await self.open_file(path=filename)
                if para is not None:
                    self.choose_paragraph(para)
            return "已保存 " + filename

        plan = self.plan("保存原件" if overwrite else "另存副本", str(target) + "\n\n" + diff, commit)
        if data:
            plan["diff"] = True
        return plan

    async def attach_image(self, name, encoded):
        if len(self.images) >= 3:
            raise ValueError("本轮最多选择三张图片。")
        image = await asyncio.to_thread(decode_image, name, encoded)
        if len(self.images) >= 3:
            raise ValueError("本轮最多选择三张图片。")
        self.images.append(image)
        return dict(name=image.name, preview=image.preview, key=image.key)

    async def refresh_windows(self):
        self.windows = await self.desktop.windows()
        self.controls = []
        return [w.label for w in self.windows]

    @staticmethod
    def item(items, i):
        if type(i) is not int or not 0 <= i < len(items):
            raise ValueError("请重新选择目标。")
        return items[i]

    async def capture(self, idx):
        title, content, partial = await self.desktop.page(self.item(self.windows, idx))
        self.source = Source(title, content, partial)
        return dict(title=title, text=content, truncated=partial)

    async def inspect(self, idx):
        self.controls = await self.desktop.controls(self.item(self.windows, idx))
        return [x.label for x in self.controls]

    def action_plan(self, idx, value):
        item = self.item(self.controls, idx)

        async def act():
            await self.desktop.act(item, value)
            return "已执行 · " + item.label

        return self.plan(
            "操作窗口",
            item.window.label
            + "\n"
            + item.label
            + ("\n将填写\n" + value if item.kind == "edit" else "\n点击一次"),
            act,
        )

    def browser_plan(self, idx, value):
        el, role, name, p = self.item(self.browser.refs, idx)
        captured = self.browser.refs

        async def act():
            if self.browser.refs is not captured or self.browser.page is not p:
                raise ValueError("网页已经变化，请重新读取。")
            result = await self.browser.act(idx, value)
            return {"message": "网页操作已执行", "page": result}

        return self.plan(
            "操作网页",
            p.url
            + "\n"
            + role
            + " · "
            + name
            + ("\n将填写\n" + value if role in ("textbox", "searchbox") else "\n点击一次"),
            act,
        )

    def settings_plan(self, key, value):
        data = self.settings.plan(key, value)

        async def change():
            return await asyncio.to_thread(self.settings.apply, data)

        return self.plan(
            "修改 Windows 设置",
            f"{data['name']}   {data['old']} → {value}\n只修改当前用户的这一项设置。",
            change,
        )

    async def screenshot(self, index):
        win = self.item(self.windows, index)
        photo = await self.desktop.capture(win)
        self.shot = win, photo, secrets.token_urlsafe(12)
        return {**photo, "token": self.shot[2], "title": win.title}

    def pointer_plan(self, token, x, y, action):
        if not self.shot or self.shot[2] != token or action not in {"click", "up", "down"}:
            raise ValueError("请重新截取目标窗口。")
        win, photo, _ = self.shot
        if not all(type(v) in (int, float) and 0 <= v < 1 for v in (x, y)):
            raise ValueError("坐标必须落在截图内。")
        point = dict(rect=photo["rect"], x=int(x * photo["width"]), y=int(y * photo["height"]))

        async def perform():
            if not self.shot or self.shot[2] != token:
                raise ValueError("截图已过期。")
            self.shot = None
            await self.desktop.pointer(win, point, action)
            return "已在选中的窗口执行一次操作。"

        return self.plan(
            "确认截图操作",
            f"{win.title}\n坐标 ({point['x']}, {point['y']}) · "
            + {"click": "单击", "up": "向上滚动", "down": "向下滚动"}[action],
            perform,
        )

    async def close(self):
        self.plans.clear()
        self.finder.hits.clear()
        self.images.clear()
        self.source = self.opened = self.paragraph = None
        self.shot = None
        self.wechat.window = None
        self.wechat.target = ""
        self.wechat.seen.clear()
        for browser in {self.browser,*self.browser_channels.values()}:await browser.close()
