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
    def __init__(self, local, vault):
        self.local, self.vault = local, vault

    @property
    def info(self):
        return self.local.info

    def for_task(self, purpose):
        remote = self.vault.remote
        public = purpose in (None, "chat", "desktop_edit", "search_decision")
        private = purpose in ("message_reply", "message_search_decision") and self.vault.allow_private
        if remote and (public or private):
            return remote
        return self.local

    def runtime_parameters(self):
        fn = getattr(self.local, "runtime_parameters", None)
        return fn() if fn else {}

    async def generate(self, messages, options=None):
        return await self.local.generate(messages, options)

    async def close(self):
        await self.local.close()
