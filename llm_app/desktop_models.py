"""桌面设置页和命令行共用配置。区分磁盘默认值、外部服务和当前实例。"""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

from .adapters.gguf import list_models, resolve_model_path
from .adapters.llama_presets import LlamaPresets
from .model_preferences import FIELDS, model_profile, overlay_model_profile, save_profile, update_local_config
from .bootstrap import build_answerer, desktop_route, llama_settings
from .adapters.llama_cpp import LlamaCppBackend


class ModelPanel:
    def __init__(self, controller):
        self.owner = controller
        self.cfg = controller.cfg
        self.presets = LlamaPresets(self.cfg.LLAMA_PRESETS_DIR)
        self.folder = self.cfg.MODELS_DIR
        self.items = []
        self.lock = asyncio.Lock()

    def defaults(self):
        return dict(saved=model_profile(self.cfg), sync=self.cfg.SYNC_LLAMA_UI,
                    light=getattr(self.cfg, "LIGHT_MODEL_FILE", ""),
                    idle=getattr(self.cfg, "MODEL_KEEP_ALIVE_SECONDS", 60))

    async def recommend(self, name, usage):
        if usage not in {"chat", "document", "reason"} or not isinstance(name, str):
            raise ValueError("请选择有效的任务类型和模型。")
        model = (self.folder / name).resolve()
        if model not in self.items:
            raise ValueError("请重新读取模型列表。")
        shard = re.search(r"-00001-of-(\d{5})\.gguf$", model.name, re.I)
        paths = [model]
        if shard:
            paths = list(model.parent.glob(model.name[:shard.start()] + "-?????-of-" + shard[1] + ".gguf"))
            if len(paths) != int(shard[1]):
                raise ValueError("模型分片不全，无法估算占用。")
        size = sum(path.stat().st_size for path in paths) / 2**30
        async with self.owner.hardware_lock:
            sample = await asyncio.to_thread(self.owner.hardware.read, ("memory", "vram"))

        def available(key):
            used, total = sample.get(key, (0, 0))
            return max(0, total - used) / 2**30

        ram, vram = available("memory"), available("vram")
        # 文件大小仅提供压力参考，不等同于 KV 缓存或实际权重驻留量。
        room = ram + vram - size
        ceiling = 8192 if room < 2 else 16384 if room < 5 else 32768 if room < 10 else 65536
        wanted, output, think = {"chat": (16384, 2048, False), "document": (65536, 4096, False),
                                 "reason": (32768, 8192, True)}[usage]
        window = min(wanted, ceiling)
        return dict(values=dict(NUM_CTX=window, NUM_PREDICT=min(output, window // 4),
                                GPU_LAYERS="auto", FLASH_ATTN="auto", THINK=think),
                    note=f"可用内存 {ram:.1f} GiB · 可用显存 {vram:.1f} GiB · 模型文件 {size:.1f} GiB。" +
                         ("当前空间较紧，可先释放其他占用或选择较小模型。" if room < 2 else "按当前余量估算，已加载的权重也计入占用。"))

    def save_prompt(self, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError("普通对话提示词需填写 1～4000 个字符。")
        text = text.strip()
        values = dict(vars(self.cfg), SYSTEM_PROMPT=text)
        overlay_model_profile(values, model_profile(self.cfg))
        update_local_config(self.cfg.PROJECT_DIR, SYSTEM_PROMPT=text)
        self.cfg.SYSTEM_PROMPT = text
        for key in (
            "WEB_SEARCH_BUDGET_OK",
            "WEB_SEARCH_PROMPT_CHARS",
            "WEB_SEARCH_CONTEXT_CHARS",
            "WEB_SEARCH_DECISION_CONTEXT_CHARS",
        ):
            setattr(self.cfg, key, values[key])
        session = self.owner.session
        for service in (session.service, session.owned_service):
            if service is not None:
                service.system_prompt = text
        if session.started:
            session.answerer = build_answerer(
                self.cfg, session.service or session.owned_service or session.client, self.owner.log
            )
        self.owner.rev += 1
        return (
            "已保存。独立运行的 chat.py 服务需重启才能使用新提示词。"
            if session.external_context
            else "已保存，下次普通对话生效。"
        )

    async def catalog(self, folder=None):
        folder = Path(folder or self.cfg.MODELS_DIR).expanduser().resolve()
        if not folder.is_dir():
            raise ValueError("请选择包含 GGUF 的文件夹。")
        guess = resolve_model_path(self.cfg.MODEL_FILE, folder)
        try:
            paths = await asyncio.to_thread(
                list_models,
                folder,
                guess if guess.is_relative_to(folder) else folder / "default.gguf",
            )
        except RuntimeError as exc:
            if "没有找到主模型" not in str(exc):
                raise
            paths = []
        self.folder = folder
        self.items = [p for p in paths if p.is_relative_to(folder)]
        return {
            "folder": str(self.folder),
            "models": [p.relative_to(self.folder).as_posix() for p in self.items],
        }

    async def view(self):
        session = self.owner.session
        runtime = None
        if session.started:
            if session.service:
                runtime = session.service.status()
            elif session.client:
                try:
                    runtime = await session.client.status()
                except RuntimeError:
                    pass
        return dict(
            **self.defaults(),
            executable=self.cfg.LLAMA_EXE,
            vision=self.owner.tools.vision.model.name if getattr(self.owner, "tools", None) else "",
            external=bool(session.started and not session.service),
            runtime=runtime.get("runtime_parameters") if runtime else None,
            **(
                await self.catalog(self.folder)
                if Path(self.folder).is_dir()
                else {"folder": str(self.folder), "models": []}
            ),
        )

    async def read_ui(self, name):
        model = (self.folder / name).resolve()
        if model not in self.items:
            raise ValueError("请先从目录列表选择模型。")
        return self.presets.read(model)

    async def recover_path(self, repair):
        """只认同一文件名的唯一主模型。用临时后端做本地推理后才提交路径。"""
        from .adapters.vision import LocalVision
        from .contracts import GenerationOptions

        cfg, session = self.cfg, self.owner.session
        folder = Path(cfg.MODELS_DIR).resolve()
        source = resolve_model_path(cfg.MODEL_FILE, folder)
        if source.is_file():
            return "配置的本地模型文件存在。"
        prefs = cfg.PROJECT_DIR / "config.local.json"
        original = prefs.read_bytes() if prefs.is_file() else None
        if not folder.is_dir():
            return "配置的模型目录不存在，请在设置中指定 GGUF 所在目录。"
        try:
            available = await asyncio.to_thread(list_models, folder, source)
        except RuntimeError as exc:
            if "没有找到主模型" in str(exc):
                return "配置的目录中未找到有效主模型，请在设置中选择包含 GGUF 的目录。"
            raise
        matches = [p for p in available if p.is_relative_to(folder) and p.name.casefold() == source.name.casefold()]
        if len(matches) != 1:
            return f"配置的模型路径失效，模型目录里有 {len(matches)} 个同名候选，需要手动选择。"
        if not repair:
            return "配置的模型路径失效，模型目录中找到了唯一同名 GGUF。"
        profile = {**model_profile(cfg), "MODEL_FILE": matches[0].relative_to(folder).as_posix()}
        values = dict(vars(cfg))
        overlay_model_profile(values, profile, validate_files=True)
        proposed = SimpleNamespace(**values)
        trial = await asyncio.to_thread(LlamaCppBackend, llama_settings(proposed, matches[0]))
        service = session.service
        try:
            if service and service.status()["pending"]:
                return "本地模型正在处理其他请求，路径修复已暂缓。"
            await trial.generate([{"role": "user", "content": "只回答数字 1。"}], GenerationOptions(False, 8))
            vision = LocalVision.for_profile(proposed)
            if service is not session.service or (service and service.status()["pending"]):
                return "模型状态已变化，请稍后重新诊断。"
            update_local_config(cfg.PROJECT_DIR, expected_raw=original, model_profile=profile)
            cfg.MODEL_FILE = profile["MODEL_FILE"]
            self.owner.tools.vision = vision
            if service:
                route = service.backend
                if hasattr(route, "for_task"):
                    old, route.local = route.local, trial
                else:
                    old, service.backend = route, trial
                trial = None
                session.model_label = "本次启动 " + matches[0].name
                try:
                    await old.close()
                except (RuntimeError, OSError):
                    self.owner.log("新模型路径已验证并生效，旧后端退出时报告异常。")
        finally:
            if trial is not None:
                await trial.close()
        return "已找回原模型文件，本地短回答验证通过，已保存新路径。"

    async def apply(self, data):
        from .application.desktop import DesktopEditor
        from .presentation.qq_console import make_thinking_logger
        from .bootstrap import bot_policy

        profile = {k: data[k] for k in FIELDS}
        profile["MODELS_DIR"] = str(self.folder)
        model = (self.folder / profile["MODEL_FILE"]).resolve()
        if model not in self.items:
            raise ValueError("请重新扫描并选定有效模型。")
        values = {k: v for k, v in vars(self.cfg).items() if k.isupper()}
        overlay_model_profile(values, profile, validate_files=True)
        idle = data.get("idle", getattr(self.cfg, "MODEL_KEEP_ALIVE_SECONDS", 60))
        light = data.get("light", getattr(self.cfg, "LIGHT_MODEL_FILE", ""))
        if type(idle) is not int or not 0 <= idle <= 86400:
            raise ValueError("空闲释放时间应为 0～86400 秒。")
        if not isinstance(light, str):
            raise ValueError("请从列表中选择轻量模型。")
        if light:
            other = (self.folder / light).resolve()
            if other not in self.items or other == model:
                raise ValueError("请指定另一个可用的分类模型，或选择仅使用主模型。")
            light = other.relative_to(self.folder).as_posix()
            overlay_model_profile(dict(values), {**profile, "MODEL_FILE": light}, validate_files=True)
        values.update(MODEL_KEEP_ALIVE_SECONDS=idle, LIGHT_MODEL_FILE=light)
        prospective = SimpleNamespace(**values)
        # 先解析真实 GGUF 模板并验证推理参数，再动持久化或当前服务。
        backend = await asyncio.to_thread(LlamaCppBackend, llama_settings(prospective, model))
        session = self.owner.session
        is_owned = session.service is not None
        if is_owned and session.service.status()["pending"]:
            raise ValueError("模型正在处理请求，请等本轮完成后保存。")
        if session.started and is_owned:
            # 模型组在同一事件循环中原子替换，无需关闭已登录的 QQ 或浏览器。
            build_answerer(prospective, session.service, self.owner.log)
        sync = data.get("sync") is True
        if sync:
            self.presets.write(model, profile)
        save_profile(self.cfg.PROJECT_DIR, profile, sync, LIGHT_MODEL_FILE=light, MODEL_KEEP_ALIVE_SECONDS=idle)
        for k, v in values.items():
            setattr(self.cfg, k, v)
        self.cfg.SYNC_LLAMA_UI = sync
        if getattr(self.owner, "tools", None):
            from .adapters.vision import LocalVision

            self.owner.tools.vision = LocalVision.for_profile(self.cfg)
        if is_owned:
            old = session.service.backend
            if hasattr(old, "for_task"):
                session.service.backend = desktop_route(self.cfg, backend, old.vault)
            else:
                session.service.backend = backend
            session.model_label = "本次启动 " + model.name
            session.answerer = build_answerer(self.cfg, session.service, self.owner.log)
            session.editor = DesktopEditor(
                session.service, input_limit=12000, output_tokens=min(1200, self.cfg.NUM_PREDICT)
            )
            await old.close()
        if session.qq and session.qq.model and session.qq.chat:
            from .contracts import GenerationOptions
            from dataclasses import replace

            new_limits = bot_policy(self.cfg)
            # 只更新模型相关预算，保留当前账号、暂停状态和演示模式的限制。
            session.qq.chat.policy = replace(
                session.qq.chat.policy,
                max_input_chars=new_limits.max_input_chars,
                max_reply_chars=new_limits.max_reply_chars,
                history_turns=new_limits.history_turns,
                history_chars=new_limits.history_chars,
            )
            session.qq.model.options = GenerationOptions(
                self.cfg.BOT_THINK, self.cfg.BOT_MAX_TOKENS, "message_reply"
            )
            session.qq.chat.answerer = build_answerer(
                self.cfg,
                session.qq.model,
                self.owner.log,
                reply_char_limit=session.qq.chat.policy.max_reply_chars
                - len(session.qq.chat.policy.reply_prefix),
                for_messages=True,
            )
            if session.outbox:
                session.outbox.limit = new_limits.max_reply_chars
            if self.cfg.BOT_SHOW_THINKING:
                session.qq.chat.on_model_reply = make_thinking_logger(
                    session._qq_log, thinking_requested=self.cfg.BOT_THINK
                )
        return (
            "默认值已保存，当前模型已应用。"
            if is_owned
            else "默认值已保存。正在复用外部服务，请重新启动原模型入口。"
            if session.started
            else "默认值已保存，下次启动生效。"
        )
