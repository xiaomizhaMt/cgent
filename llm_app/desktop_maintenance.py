"""本机维护请求、已验证的组件操作和供本人查看的修复记录。"""

import asyncio
import re
import sqlite3
from datetime import datetime
from threading import Event

from playwright.async_api import Error as BrowserError


def maintenance_request(text):
    if not isinstance(text, str):
        return None
    s = re.sub(r"[\s，,。！!]", "", text).casefold()
    if len(s) > 150 or re.search(
        r"[：:“”「」\n]|发给|发送给|转发|有人说|/search|定时", text, re.IGNORECASE
    ):
        return None
    if re.fullmatch(
        r"(?:请|帮我)?(?:查看|看看|显示|给我)?(?:上次|最近|本次)?(?:cgent)?(?:修复|自检|诊断)(?:记录|报告)",
        s,
    ):
        return "records", "diagnose"
    named = (
        ("model", r"模型(?:文件|路径|加载)|本地模型"),
        ("memory", r"记忆检索|记忆索引|历史检索|对话索引"),
        ("browser", r"助手浏览器|浏览器|chrome|edge"),
        ("all", r"cgent|桌面助手|本机助手"),
    )
    scope = next((key for key, pattern in named if re.search(pattern, s)), None)
    if not scope and s not in {"自检", "运行自检", "检查并修复", "自动修复"}:
        return None
    scope = scope or "all"
    if re.search(
        r"只(?:需|要)?(?:诊断|检查|查看)|(?:别|不要|不用)(?:自动)?(?:修|改|动)", s
    ):
        return scope, "diagnose"
    if re.match(
        r"^(?:请帮我|帮我|请|麻烦)?(?:自动|自行)?(?:检查并修复|尝试修复|修复|修好|恢复)(?:cgent|桌面助手|本机助手|本地模型|模型|记忆|历史检索|对话索引|助手浏览器|浏览器|chrome|edge|$)",
        s,
    ):
        return scope, "repair"
    if re.fullmatch(
        r"(?:请|帮我)?(?:检查|自检|诊断|运行自检)(?:cgent|桌面助手|本机助手|本地模型(?:路径)?|模型路径|记忆索引|记忆检索|浏览器|chrome|edge)?(?:故障|状态)?",
        s,
    ) or s.endswith("自检"):
        return scope, "diagnose"
    if re.search(
        r"故障|出错|报错|失败|崩溃|坏了|打不开|失效|找不到|连不上|无法启动|无法加载|不能用|无法使用",
        s,
    ):
        if re.search(r"为什么|怎么回事|怎么修|[?？]|吗$", s):
            return scope, "diagnose"
        if re.search(r"处理|修好|修复|帮我看看|排查|诊断", s):
            return scope, "choose"
    return None


class DesktopMaintenance:
    def __init__(self, app):
        self.app = app
        self.events = app.store.load("maintenance-records", [])

    def record(self, component, result):
        when = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.events = (
            self.events + [{"time": when, "component": component, "result": result}]
        )[-30:]
        self.app.log(component + " · " + result)
        try:
            self.app.store.save("maintenance-records", self.events)
        except OSError:
            self.app.log("修复记录暂存于本次运行。")
        return result

    def latest(self, component):
        return next(
            (
                row["result"]
                for row in reversed(self.events)
                if row["component"] == component
            ),
            "",
        )

    def failure(self, operation, exc):
        # 记录失败的位置与系统错误码即可复查，避免把原始请求、模型回复或凭据夹带进报告。
        where = ""
        trace = exc.__traceback__
        while trace:
            module = trace.tb_frame.f_globals.get("__name__", "")
            if module.startswith("llm_app."):
                where = (
                    f"{module}.{trace.tb_frame.f_code.co_name} 第 {trace.tb_lineno} 行"
                )
            trace = trace.tb_next
        code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        detail = type(exc).__name__ + (f"（系统错误 {code}）" if code else "")
        return self.record(
            operation, f"操作失败 · {detail}" + (f" · {where}" if where else "")
        )

    async def model(self, repair):
        try:
            result = await self.app.models.recover_path(repair)
        except (OSError, RuntimeError, ValueError) as exc:
            result = (
                f"模型路径检查或试运行失败（{type(exc).__name__}）。原路径设置保留。"
            )
        return self.record("模型", result)

    async def memory(self, repair):
        cancelled = Event()
        task = asyncio.create_task(
            asyncio.to_thread(
                self.app.journal.check_recall_index, repair=repair, cancelled=cancelled
            )
        )
        try:
            count = await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled.set()
            (outcome,) = await asyncio.gather(task, return_exceptions=True)
            if repair:
                note = (
                    "重建已取消，索引事务未提交。"
                    if isinstance(outcome, BaseException)
                    else "取消请求到达时，索引核验已完成。"
                )
                self.record("记忆检索", note)
            raise
        except sqlite3.Error as exc:
            return self.record(
                "记忆检索",
                f"检索索引核验失败（{type(exc).__name__}），数据库事务未提交。",
            )
        except ValueError as exc:
            return self.record("记忆检索", str(exc))
        if count and repair:
            return self.record(
                "记忆检索", f"发现 {count} 条索引差异，已根据本机原文重建并核验。"
            )
        if count:
            return self.record("记忆检索", f"检索索引与本机原文有 {count} 条差异。")
        return self.record("记忆检索", "检索索引与可参与记忆的原文一致。")

    async def browser(self, text, repair, *, explicit):
        tools = self.app.tools
        channel = next(
            (
                c
                for word, c in (("chrome", "chrome"), ("edge", "msedge"))
                if word in text.lower()
            ),
            tools.browser.channel,
        )
        name = "Chrome" if channel == "chrome" else "Edge"
        b = tools.browser_channels.get(channel)
        if b and b.browser and b.browser.is_connected():
            return self.record(name, "助手浏览器已连接。")
        if not explicit and (not b or not b.driver):
            return name + " 助手浏览器尚未启动。"
        if not repair:
            return self.record(name, "助手浏览器当前没有可用连接。")
        from .adapters.assistant_browser import AssistantBrowser

        candidate = b or AssistantBrowser(headless=tools.headless, channel=channel)
        try:
            await candidate.ensure_connected()
        except (BrowserError, RuntimeError, OSError) as exc:
            return self.record(
                name,
                f"助手浏览器启动或空白页核验失败（{type(exc).__name__}）。保留原会话选择。",
            )
        tools.browser_channels[channel] = candidate
        if explicit:
            tools.browser = candidate
        return self.record(name, "已启动助手浏览器，通过本机空白页读取核验。")

    async def run(self, text, request):
        scope, intent = request
        if scope == "records":
            return (
                "\n".join(
                    f"{r['time']} · {r['component']} · {r['result']}"
                    for r in self.events[-10:]
                )
                or "还没有本机修复记录。"
            )
        if intent == "choose" and self.app.session.editor:
            try:
                choice = await self.app.session.editor.suggest_control(
                    text,
                    [
                        "仅诊断指定组件，查看本机状态",
                        "尝试修复指定组件并核验结果",
                    ],
                )
                intent = "repair" if choice == 1 else "diagnose"
            except (RuntimeError, ValueError, OSError):
                intent = "diagnose"
        repair = intent == "repair"
        result = []
        # 泛指 Cgent 的具体故障先采集证据，只有明确的整机维护请求才修复多个组件。
        scoped_unknown = scope == "all" and not re.fullmatch(
            r"(?:请帮我|请|帮我)?(?:自动|自行)?(?:检查并修复|尝试修复|修复|修好|检查|诊断|运行自检|自检)"
            r"(?:cgent|桌面助手|本机助手)?(?:的问题|故障|问题)?|(?:cgent|桌面助手|本机助手)自检|自动修复",
            re.sub(r"[\s，,。！!]", "", text).casefold(),
        )
        if scoped_unknown:
            repair = False
        if scope in {"model", "all"}:
            result.append(await self.model(repair))
        if scope in {"memory", "all"}:
            result.append(await self.memory(repair))
        if scope in {"browser", "all"}:
            result.append(await self.browser(text, repair, explicit=scope == "browser"))
        if scope == "all" and not self.app.no_qq and not self.app.session.demo:
            qq = await self.app.qq_repair.run(text, "repair" if repair else "diagnose")
            result.append(self.record("QQ", qq))
        if scoped_unknown:
            result.append(
                self.record(
                    "诊断",
                    "以上是组件自检结果。这项具体故障仍待定位，可结合发生时的操作和失败记录复查。",
                )
            )
        return "\n".join(result)
