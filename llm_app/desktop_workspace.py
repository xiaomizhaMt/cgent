"""对话中的文件及窗口上下文。窗口选择标识只在这一批候选内有效。"""

import asyncio
import re
import secrets
from .activity import step
from .application.desktop import Source
from .application.computer_steps import request as computer_request
from .adapters.computer_surfaces import PageSurface,WindowSurface

BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"}
ALIASES = {
    "chrome": "chrome.exe",
    "谷歌浏览器": "chrome.exe",
    "edge": "msedge.exe",
    "火狐": "firefox.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "记事本": "notepad.exe",
}


class ChatWorkspace:
    def __init__(self, owner):
        self.app = owner
        self.target = None
        self.mode = ""
        self.offer = {}
        self.intent = ("", "")
        self.last_files = None
        self.last_edit = False
        self.multi_each=False
        self.multi_restore = None
        self.last_summary = ""

    def clear(self):
        self.target = None
        self.mode = ""
        self.offer.clear()
        self.last_files = None
        self.last_summary = ""

    async def open_result(self, key, edit=False):
        if not self.last_files or not any(x["key"] == key for x in self.last_files["items"]):
            raise ValueError("查找结果已过期，请重新查找。")
        opened = await self.app.tools.open_hit(key)
        self.app.add("tool", "已读取「" + opened["name"] + "」。")
        summary, self.last_summary = self.last_summary, ""
        return {"openedFile": opened, "editFile": edit, "summarize": summary if not edit else ""}

    def _record(self, text, work=None):
        self.app.add("tool", text)
        return {"message": text, **({"work": work} if work else {})}

    async def targets(self, action="choose", instruction=""):
        t = self.app.tools
        self.offer.clear()
        try:
            await t.refresh_windows()
        except OSError as exc:
            if getattr(exc, "winerror", None) != 0:
                raise
            t.windows = []
            t.controls = []
        match = next((exe for word, exe in ALIASES.items() if word in instruction.casefold()), None)
        title = re.search(r"[「“]([^」”]{1,100})[」”](?:的)?窗口", instruction)
        ws = [
            w
            for w in t.windows
            if (action not in {"read", "summarize"} or w.exe.casefold() in BROWSERS)
            and (not match or w.exe.casefold() == match)
            and (not title or title[1].casefold() in w.title.casefold())
        ]
        self.intent = (action, instruction)
        self.offer = {secrets.token_hex(8): w for w in ws}
        if len(ws) == 1:
            return await self.choose(next(iter(self.offer)))
        labels = {
            "choose": "选择要操作的窗口",
            "read": "要读取哪个浏览器窗口？",
            "summarize": "要总结哪个浏览器窗口？",
            "shot": "要截取哪个窗口？",
            "controls": "要操作哪个应用？",
            "suggest": "要在哪个窗口执行？",
            "multi":"选择本次多步任务的目标窗口",
        }
        heading = labels.get(action, "选择窗口")
        return self._record(
            f"找到 {len(ws)} 个匹配窗口，请确认本次目标。"
            if ws
            else "没有找到匹配的可见窗口。打开或还原目标应用后可以重试。",
            {
                "kind": "targets",
                "title": heading,
                "action": action,
                "instruction": instruction,
                "items": [{"key": k, "name": w.title, "app": w.exe} for k, w in self.offer.items()],
            },
        )

    async def choose(self, key):
        win = self.offer.get(key)
        if win is None:
            raise ValueError("窗口列表已更新，请重新选择目标。")
        action, instruction = self.intent
        self.offer.clear()
        self.target = win
        self.mode = "window"
        self.app.tools.controls = []
        self.app.tools.shot = None
        return await self.window_action(action, instruction)

    async def window_action(self, action, instruction=""):
        win = self.target
        t = self.app.tools
        if not win:
            return await self.targets(action, instruction)
        if win not in t.windows:
            return await self.targets(action, instruction)
        idx = t.windows.index(win)
        if action=="multi":
            return await self.app.computer.start(instruction, WindowSurface(t.desktop, win),
                                                  confirm_each=self.multi_each, restore=self.multi_restore)
        if action in {"read", "summarize"}:
            with step("读取当前网页", win.exe):
                data = await t.capture(idx)
            result = self._record("已读取「" + data["title"] + "」，正文已带入对话。")
            if action == "summarize":
                result["summarize"] = instruction or "总结这页的主要内容。"
            return result
        if action == "shot":
            photo = await t.screenshot(idx)
            return {"work": {"kind": "shot", "title": win.title, **photo}}
        if action in {"controls", "suggest"}:
            labels = await t.inspect(idx)
            if action == "suggest" and labels:
                pick = await self.app.session.editor.suggest_control(instruction, labels)
                value = instruction.partition("为")[2] if instruction.startswith("填写") else ""
                if instruction.startswith("填写") and not value:
                    raise ValueError("请写明要填入的文字。")
                return t.action_plan(pick, value)
            return {
                "work": {
                    "kind": "controls",
                    "title": win.title,
                    "items": [
                        {"name": c.name or c.label, "kind": c.kind, "index": i}
                        for i, c in enumerate(t.controls)
                    ],
                }
            }
        return {
            "work": {
                "kind": "window",
                "title": win.title,
                "app": win.exe,
                "web": win.exe.casefold() in BROWSERS,
            }
        }

    async def route(self, text):
        s = text.strip()
        spec=computer_request(s)
        if spec:
            if self.app.computer.active:raise ValueError("已有电脑任务，可以先停止再开始新的目标。")
            if spec["owned"]:
                b=self.app.tools.use_browser(spec["browser"]) if spec["url"] else self.app.tools.browser
                if spec["url"]:
                    await b.navigate(spec["url"])
                if not b.page:raise ValueError("请提供要操作的 HTTP 或 HTTPS 网页地址。")
                self.mode="browser"
                return await self.app.computer.start(s,PageSurface(b))
            self.multi_each=False
            self.multi_restore = None
            return await self.targets("multi",s)
        url = re.fullmatch(
            r"(?:/打开网页|/浏览|(?:请|帮我)?(?:用\s*(?:Chrome|Edge|助手浏览器)\s*|在(?:助手)?浏览器中)?(?:打开|浏览|访问)(?:网页|网址|链接)?)\s*(https?://\S+)",
            s,
            re.I,
        )
        if url:
            b=self.app.tools.use_browser("chrome" if re.search(r"用\s*chrome",s,re.I) else "msedge")
            with step("打开网页"):
                p = await b.open(url[1])
            self.mode = "browser"
            self.app.tools.source = Source(p["title"], p["text"], p.get("truncated", False))
            self.app.add("tool", "已在独立 "+("Chrome" if b.channel=="chrome" else "Edge")+" 打开「" + p["title"] + "」，正文已带入对话。")
            return {"webContext": p}
        if s in {"/文件", "查找文件", "找文件", "浏览本地文件", "浏览文件", "打开文件夹"}:
            return self._record(
                "直接输入文件名或完整路径。例如「读取桌面上的实验报告」或「列出 D:\\课程」。",
                {"kind": "prompt", "value": "帮我找 "},
            )
        folder = re.fullmatch(
            r"(?:帮我|请)?(?:列出|浏览|查看目录|打开文件夹)\s*(?:目录|文件夹)?\s*([A-Za-z]:[\\/][^\n]*)", s
        )
        if folder:
            p = self.app.tools.finder.explicit_folder(folder[1].strip(' 「」“”"'))
            listing = await asyncio.to_thread(self.app.tools.files.select, p)
            return self._record("已列出 " + str(p), {"kind": "folder", **listing})
        order = re.fullmatch(r"(?:请|帮我)?(打开|读取|编辑)(?:第)?\s*([1-9]\d?)\s*(?:个|项|份)(?:文件)?", s)
        if order and self.last_files:
            rows = self.last_files["items"]
            n = int(order[2]) - 1
            if not 0 <= n < len(rows):
                raise ValueError("没有这个编号，请核对上一次的查找结果。")
            return await self.open_result(rows[n]["key"], order[1] == "编辑" or self.last_edit)
        if s in {"编辑当前文件", "编辑这份文件", "编辑这份文档"} and self.app.tools.opened:
            return {"work": {"kind": "editCurrent"}}
        if s in {"/窗口", "操作电脑", "查看电脑窗口", "查看窗口", "选择窗口", "查看浏览器"}:
            return await self.targets()
        if s in {"操作助手浏览器", "查看助手浏览器", "切换标签页"}:
            self.mode = "browser"
            return {"work": {"kind": "browser", "page": await self.app.tools.browser.state()}}
        simple = re.sub(r"^(?:(?:请|请你|帮我|请帮我)\s*)+", "", s)
        if re.match(r"^(读取|查看|总结|概括)", simple) and re.search(
            r"当前网页|当前页面|打开的网页|浏览器.*(?:页|标签)|(?:Chrome|Edge|Firefox|Brave|谷歌浏览器).*(?:页|标签)",
            simple,
            re.I,
        ):
            action = "summarize" if simple.startswith(("总结", "概括")) else "read"
            if (
                self.mode == "browser"
                and self.app.tools.browser.page
                and not any(a in simple.casefold() for a in ALIASES)
            ):
                p = await self.app.tools.browser.state()
                self.app.tools.source = Source(p["title"], p["text"], p.get("truncated", False))
                v = self._record("已读取「" + p["title"] + "」，正文已带入对话。")
                if action == "summarize":
                    v["summarize"] = s
                return v
            specified = any(a in simple.casefold() for a in ALIASES)
            if (
                self.mode == "window"
                and self.target
                and self.target.exe.casefold() in BROWSERS
                and not specified
            ):
                return await self.window_action(action, s)
            return await self.targets(action, s)
        if re.match(r"^(截取|截图|看一下|查看|操作)", simple) and (
            "窗口" in simple or simple.endswith("截图")
        ):
            action = "shot" if re.search(r"截取|截图", simple) else "controls"
            if self.target and simple in {"截取当前窗口", "当前窗口截图", "操作当前窗口"}:
                return await self.window_action(action)
            return await self.targets(action, s)
        if simple.startswith(("点击窗口里的", "点击窗口中的", "填写窗口里的", "填写窗口中的")):
            return await self.window_action("suggest", simple)
        return None
