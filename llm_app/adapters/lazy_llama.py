"""使用 API 时延迟打开本地权重，只有选到本地任务才加载。"""

from .llama_cpp import LlamaCppBackend
from ..contracts import ModelInfo


class DeferredLlama:
    supports_json_schema = True
    def __init__(self, settings):
        self.settings = settings
        self.instance = None

    @property
    def info(self):
        s = self.settings
        return ModelInfo(s.model_path.name, s.context_size, s.max_tokens, s.thinking)

    def runtime_parameters(self):
        if self.instance:
            return self.instance.runtime_parameters()
        return {
            "MODEL_FILE": str(self.settings.model_path),
            "NUM_CTX": self.settings.context_size,
            "NUM_PREDICT": self.settings.max_tokens,
            "TEMPERATURE": self.settings.temperature,
            "executable": self.settings.executable,
            "loaded": False,
        }

    async def generate(self, messages, options=None, *, json_schema=None):
        if self.instance is None:
            self.instance = LlamaCppBackend(self.settings)
        return await self.instance.generate(messages, options, json_schema=json_schema)

    async def close(self):
        if self.instance:
            await self.instance.close()

    async def release_weights(self):
        if self.instance:
            await self.instance.release_weights()
