"""模型终端：展示选择菜单与本地对话，服务和监听器由组装层提供。"""

import asyncio
from pathlib import Path
from ..application.models import ModelService
from ..contracts import Listener, QuestionAnswerer
from .console import run_console


def choose_model(models: list[Path], default: Path, models_dir: Path, *, read_line=None, log=print):
    read_line = read_line or input
    log("请选择本次使用的模型：")
    for number, model in enumerate(models, 1):
        label = str(model.relative_to(models_dir)) if model.is_relative_to(models_dir) else str(model)
        log(f"  {number}. {label}{'（默认）' if model == default else ''}")
    while True:
        choice = read_line("输入编号，回车使用默认模型，/exit 退出：").strip()
        if choice == "/exit":
            return None
        if not choice and default.is_file():
            return default
        if choice.isdigit() and 1 <= int(choice) <= len(models):
            return models[int(choice) - 1]
        log("请输入列表中的编号。")


class ModelConsole:
    def __init__(self, service: ModelService, listener: Listener, endpoint: str, log=print,
                 *, answerer: QuestionAnswerer | None = None):
        self.service, self.listener, self.endpoint, self.log = service, listener, endpoint, log
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._history = []
        self.answerer = answerer

    async def wait_ready(self):
        await self._ready.wait()

    def request_stop(self):
        self._stop.set()

    async def run(self):
        try:
            await self.listener.start()
            self._ready.set()
            await self._stop.wait()
        finally:
            try:
                await self.listener.close()
            finally:
                await self.service.close()

    async def handle_line(self, line):
        text = line.strip()
        if not text:
            return True
        if text in ("/exit", "/quit"):
            self.request_stop()
            return False
        if text == "/clear":
            self._history.clear()
            self.log("本地聊天历史已清空。")
        elif text == "/pause":
            self.service.pause()
            self.log("模型组已暂停。")
        elif text == "/resume":
            self.service.resume()
            self.log("模型组已恢复。")
        elif text == "/status":
            self.log(str(self.service.status()))
        else:
            messages = self._history[-12:] + [{"role": "user", "content": text}]
            self.log("正在等待模型完成回答……")
            reply = (await self.answerer.answer(messages, text=text) if self.answerer is not None
                     else await self.service.generate(messages))
            if reply.thinking:
                self.log("\n【思考过程】\n" + reply.thinking)
            self.log("\n【最终回答】\n" + reply.text + "\n")
            self._history = (messages + [{"role": "assistant", "content": reply.text}])[-12:]
        return True

    def start_console(self, read_line=None):
        intro = (
            f"[模型模块就绪] {self.endpoint}，本机 JSON 接口，无 HTTP/网页。\n"
            "/status 状态 | /pause 暂停模型 | /resume 恢复 | /clear 清空本地历史 | /exit 退出\n"
            "QQ 组请在另一个终端运行 qq_bot.py；本终端可以直接聊天。"
        )
        if self.answerer is not None:
            intro += f"\n联网提问：{self.answerer.command_prefix} 问题；需在 Docker 中启动 SearXNG。"
            intro += f"\n普通对话自动判断联网：{'开' if self.answerer.automatic_search else '关'}。"
        run_console(self, self.handle_line, prompt="你：", intro=intro, log=self.log, read_line=read_line)
