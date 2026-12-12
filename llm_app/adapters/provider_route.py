"""同一模型服务的两种适配器。收到私人消息和内部任务默认继续使用本地模型。"""

from dataclasses import replace
from ..contracts import ModelInfo


class RemoteLlamaProxy:
    forwards_purpose = True

    def __init__(self, client, status):
        self.client = client
        self.info = ModelInfo(
            status["model"], status["context_size"], status["max_tokens"], status["thinking"]
        )

    async def generate(self, messages, options=None):
        return await self.client.generate(messages, options)

    async def close(self):
        pass


class DesktopMessageModel:
    def __init__(self, service, options):
        self.service, self.options = service, options

    async def generate(self, messages, options=None):
        return await self.service.generate(
            messages, replace(self.options, **options.as_dict()) if options else self.options
        )

    async def status(self):
        return self.service.status()

    async def close(self):
        pass


class ProviderRoute:
    CLASSIFICATION = {"chat_tool", "inbox_target", "desktop_pick", "search_decision", "message_search_decision"}

    def __init__(self, local, vault, light=None):
        self.local, self.vault = local, vault
        self.light = light

    @property
    def info(self):
        return self.local.info

    def for_task(self, purpose):
        remote = self.vault.remote
        public = purpose in (None, "chat", "desktop_edit", "search_decision")
        private = purpose in ("message_reply", "message_search_decision") and self.vault.allow_private
        if remote and (public or private):
            return remote
        if self.light is not None and purpose in self.CLASSIFICATION:
            return self.light
        return self.local

    async def prepare(self, backend):
        # 服务锁内切换，仅保留当前需要的本机权重。
        if self.light is not None and backend in (self.local, self.light):
            other = self.light if backend is self.local else self.local
            await other.release_weights()

    async def release_weights(self):
        if self.light is not None:
            await self.light.release_weights()
        release = getattr(self.local, "release_weights", None)
        if release:
            await release()

    def runtime_parameters(self):
        fn = getattr(self.local, "runtime_parameters", None)
        return fn() if fn else {}

    async def generate(self, messages, options=None):
        return await self.local.generate(messages, options)

    async def close(self):
        if self.light is not None:
            await self.light.close()
        await self.local.close()
