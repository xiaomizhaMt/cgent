"""桌面入口的组装及资源所有权。所有方法在同一个 asyncio 循环内调用。"""

import asyncio
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from .adapters.gguf import resolve_model_path
from .adapters.instance_lock import InstanceLock
from .adapters.model_rpc import ModelRPCClient, ModelRPCServer
from .application.desktop import ConfirmedOutbox, DesktopEditor
from .bootstrap import build_answerer, build_model_service, build_qq_runtime
from .contracts import ChatTarget


async def listening(host, port):
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 0.5)
    except (OSError, TimeoutError):
        return False
    writer.close()
    await writer.wait_closed()
    return True


class DesktopSession:
    def __init__(self, config, log, incoming, *, demo=False, reply_persona=None, vault=None):
        self.cfg, self.log, self.incoming, self.demo = config, log, incoming, demo
        self.reply_persona = reply_persona
        self.vault = vault
        self.owned_service = None
        self.service = self.listener = self.client = self.qq = self.qq_task = None
        self.editor = self.outbox = self.answerer = None
        self.model_label = self.qq_error = ""
        self.started = False
        self.external_context = None
        self.configure_qq = None
        self.qq_repair = None
        self.qq_preferences = None
        self.qq_wake = asyncio.Event()
        self.qq_checked = asyncio.Event()
        self.qq_verified = asyncio.Event()
        self.next_qq_port_check = 0.0
        self._lifecycle = asyncio.Lock()

    @asynccontextmanager
    async def vision_slot(self):
        from .application.models import ModelService
        service = self.service or self.owned_service
        if isinstance(service, ModelService):
            async with service.vision_slot():
                yield
        else:
            yield

    async def start(self, account, *, auto_reply, auto_attach, use_qq=True):
        async with self._lifecycle:
            if self.started:
                return
            cfg = self.cfg
            self.qq_error = ""
            try:
                self.client = ModelRPCClient(cfg.MODEL_HOST, cfg.MODEL_PORT, timeout=cfg.MODEL_TIMEOUT + 30)
                if await listening(cfg.MODEL_HOST, cfg.MODEL_PORT):
                    info = await self.client.status()
                    if (
                        not isinstance(info, dict)
                        or not isinstance(info.get("model"), str)
                        or "enabled" not in info
                    ):
                        raise RuntimeError("模型端口没有返回本项目的模型状态。")
                    self.model_label = "复用 " + info["model"]
                    self.external_context = (int(info["context_size"]), int(info["max_tokens"]))
                    if not info["enabled"]:
                        self.model_label += "（已暂停，请在原终端恢复）"
                    generator = self.client
                    if self.vault:
                        from .adapters.provider_route import RemoteLlamaProxy, ProviderRoute
                        from .application.models import ModelService

                        self.owned_service = ModelService(
                            ProviderRoute(RemoteLlamaProxy(self.client, info), self.vault),
                            cfg.SYSTEM_PROMPT,
                            cfg.MODEL_QUEUE_LIMIT,
                            reply_persona=self.reply_persona,
                        )
                        generator = self.owned_service
                else:
                    path = resolve_model_path(cfg.MODEL_FILE, cfg.MODELS_DIR)
                    self.service = build_model_service(
                        cfg, path, reply_persona=self.reply_persona, vault=self.vault
                    )
                    self.listener = ModelRPCServer(self.service, cfg.MODEL_HOST, cfg.MODEL_PORT)
                    await self.listener.start()
                    self.model_label = "本次启动 " + Path(path).name
                    generator = self.service
                # 让桌面指令也从同一服务获取状态和默认模型。视觉使用独立匹配的 projector。
                self.editor = DesktopEditor(
                    generator, input_limit=12000, output_tokens=min(1200, cfg.NUM_PREDICT)
                )
                self.answerer = build_answerer(cfg, generator, self.log)
                self.started = True
                if use_qq:
                    self.qq_task = asyncio.create_task(self._maintain_qq(account, auto_reply, auto_attach))
                else:
                    self.qq_error = "本次未启用"
            except BaseException:
                await self._close()
                raise

    async def change_account(self, account, auto_reply, auto_attach):
        async with self._lifecycle:
            if not self.started:
                raise ValueError("请先启动助手。")
            await self._stop_qq()
            self.qq_error = ""
            self.qq_task = asyncio.create_task(self._maintain_qq(account, auto_reply, auto_attach))

    async def _maintain_qq(self, account, auto_reply, auto_attach):
        while self.started:
            self.qq_error = "正在连接本机 QQ 接口…"
            if self.qq_preferences:
                account, auto_reply = self.qq_preferences()
            await self._run_qq(account, auto_reply, auto_attach)
            if self.demo or not self.started:
                return
            self.qq_error = (self.qq_error or "QQ 接入未就绪") + " · 稍后自动重试"
            try:
                await asyncio.wait_for(self.qq_wake.wait(), 15)
            except TimeoutError:
                pass
            self.qq_wake.clear()

    def request_qq_check(self):
        self.next_qq_port_check = 0.0
        self.qq_checked.clear()
        self.qq_wake.set()
        if self.qq:
            self.qq.retry_connection()

    async def _try_port_repair(self, guard):
        if not self.qq_repair or not guard():
            return False
        try:
            return bool(await self.qq_repair.prepare(guard))
        except (OSError, ValueError, TimeoutError) as exc:
            self.log("QQ 端口检测暂缓 · " + str(exc)[:200])
            return False

    async def _on_qq_unavailable(self, runtime):
        def owned():
            return (self.started and self.qq is runtime and runtime.bridge is not None
                    and getattr(runtime.bridge, "owns_running_process", False))

        now = asyncio.get_running_loop().time()
        if not owned() or now < self.next_qq_port_check:
            return False
        self.next_qq_port_check = now + 30
        if not await self._try_port_repair(owned):
            return False
        # 让旧实例走正常的退出清理，监督循环随后用新地址启动同一账号。
        self.qq_wake.set()
        runtime.request_stop()
        return True

    async def _run_qq(self, account, auto_reply, auto_attach):
        cfg = self.cfg
        verified_gateway = None
        try:
            lock = InstanceLock(cfg.PROJECT_DIR, "onebot")
            repair = self.qq_repair if not self.demo and cfg.ONEBOT_TOKEN_SOURCE == "snowluma" else None
            with lock, repair.lifecycle() if repair else nullcontext():
                uin, url = account
                options = {key: value for key, value in vars(cfg).items() if key.isupper()}
                options.update(EXPECTED_SELF_ID=uin, ONEBOT_WS_URL=url, AUTO_REPLY_ENABLED=auto_reply)
                parsed = urlsplit(url)
                auto_discovery = self.configure_qq and cfg.ONEBOT_TOKEN_SOURCE == "snowluma" and not self.demo
                if (
                    not auto_discovery
                    and parsed.hostname
                    and await listening(parsed.hostname, parsed.port or 80)
                ):
                    # 复用独立启动的 OneBot，不接管它的进程。
                    options["AUTO_START_SNOWLUMA"] = False
                runtime = build_qq_runtime(
                    SimpleNamespace(**options),
                    demo=self.demo,
                    log=self._qq_log,
                    on_incoming=self.incoming,
                    autoload=True if auto_attach else None,
                )
                self.qq = runtime
                if runtime.chat:
                    if self.configure_qq and not self.demo:
                        verified_gateway = self.configure_qq(runtime)
                    if self.owned_service:
                        from .adapters.provider_route import DesktopMessageModel
                        from .contracts import GenerationOptions

                        runtime.model = DesktopMessageModel(
                            self.owned_service,
                            GenerationOptions(cfg.BOT_THINK, cfg.BOT_MAX_TOKENS, "message_reply"),
                        )
                        runtime.chat.model = runtime.model
                        runtime.chat.answerer = build_answerer(
                            cfg,
                            runtime.model,
                            self.log,
                            reply_char_limit=runtime.chat.policy.max_reply_chars
                            - len(runtime.chat.policy.reply_prefix),
                            for_messages=True,
                        )
                    self.outbox = ConfirmedOutbox(
                        self,
                        runtime.chat.policy.allows,
                        limit=cfg.MAX_REPLY_CHARS,
                        dry_run=runtime.chat.policy.dry_run,
                    )
                if runtime.bridge and verified_gateway and await verified_gateway.prime():
                    runtime.bridge = None
                elif runtime.bridge and verified_gateway and self.qq_repair:
                    # 只在即将启动本组的桥接器时调整，运行中的外部实例由原启动者管理。
                    ui = urlsplit(runtime.bridge.webui_url)
                    if ui.hostname and not await listening(ui.hostname, ui.port or 80):
                        await self._try_port_repair(lambda: self.started and self.qq is runtime)
                if verified_gateway:
                    runtime.on_connection_failure = lambda: self._on_qq_unavailable(runtime)
                if verified_gateway and self.qq_repair:
                    await self.qq_repair.supervise(runtime)
                else:
                    await runtime.run()
                if self.started:
                    self.qq_error = "QQ 服务已退出，详见运行记录"
        except Exception as exc:
            self.qq_error = str(exc)
            self.qq_checked.set()
            self.log("QQ 未启动 · " + self.qq_error)
        finally:
            self.qq_verified.clear()
            self.qq_checked.set()
            if verified_gateway:
                await verified_gateway.close()
            if self.outbox:
                self.outbox.cancel()
            self.qq = self.outbox = None

    def _qq_log(self, line):
        if line.startswith(("[连接中断]", "[账号不符]")):
            self.qq_error = line.split("]", 1)[-1].strip()
            self.qq_verified.clear()
            self.qq_checked.set()
        elif line.startswith("[已连接]"):
            self.qq_error = ""
            if self.qq and self.qq.chat and self.qq.chat.connected and self.qq.gateway.connected:
                self.qq_verified.set()
                self.qq_checked.set()
        # SnowLuma 的原始控制台可能含初始口令和未筛选的聊天；面板只转发项目状态。
        if line.startswith(
            (
                "[连接中断]",
                "[账号不符]",
                "[已连接]",
                "[SnowLuma 管理页面]",
                "[失败，未重试]",
                "[预览，不发送]",
                "[已发送]",
                "[收到]",
                "[取消]",
                "[丢弃]",
                "[人工接管]",
            )
        ):
            self.log(line)

    def identity(self):
        r = self.qq
        if not self.started or not r or not r.chat or not r.chat.connected or not r.gateway.connected:
            raise RuntimeError("QQ 尚未识别指定账号，请核对账号、端口和登录状态。")
        if r.chat.policy.expected_self_id and r.chat.self_id != r.chat.policy.expected_self_id:
            raise RuntimeError("登录账号已变化，已取消此次发送。")
        return r.chat.self_id, r.chat.epoch

    async def send(self, target: ChatTarget, text: str):
        self.identity()
        return await self.qq.gateway.send_text(target, text)

    def snapshot(self):
        r = self.qq
        if r and r.chat and r.chat.connected and r.gateway and r.gateway.connected:
            prefix = "演示" if self.demo else "在线"
            state = f"{prefix} {r.chat.self_id} · 自动回复{'开' if r.chat.enabled else '关'}"
        else:
            state = self.qq_error or ("正在检测已登录的 QQ" if self.started else "已停止")
        url = r.bridge.webui_url if r and r.bridge else self.cfg.SNOWLUMA_WEBUI_URL
        model = self.model_label
        if self.started and self.vault and self.vault.remote:
            model = "API · " + self.vault.remote.model
        return model or "已停止", state, url

    def toggle_reply(self, enable):
        if not self.qq or not self.qq.chat:
            raise RuntimeError("QQ 模块未就绪。")
        (self.qq.chat.resume if enable else self.qq.chat.pause)()

    async def _stop_qq(self):
        self.qq_verified.clear()
        self.qq_checked.set()
        if self.outbox:
            self.outbox.cancel()
        if self.qq:
            self.qq.request_stop()
        if self.qq_task and not self.qq_task.done():
            self.qq_task.cancel()
        if self.qq_task:
            await asyncio.gather(self.qq_task, return_exceptions=True)
        self.qq_task = None

    async def _close(self):
        self.started = False
        try:
            await self._stop_qq()
        finally:
            try:
                if self.listener:
                    await self.listener.close()
            finally:
                try:
                    if self.service:
                        await self.service.close()
                    if self.owned_service:
                        await self.owned_service.close()
                finally:
                    if self.client:
                        await self.client.close()
                    self.qq_task = self.qq = self.listener = self.service = self.client = None
                    self.outbox = self.answerer = self.editor = None
                    self.model_label, self.qq_error = "", ""
                    self.external_context = None
                    self.owned_service = None

    async def stop(self):
        async with self._lifecycle:
            await self._close()
