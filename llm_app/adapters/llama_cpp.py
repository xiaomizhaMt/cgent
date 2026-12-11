"""llama.cpp 适配器：只依赖显式传入的设置与通用数据契约，不读取入口或全局配置。"""
import asyncio
import json
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jinja2 import nodes
from jinja2.ext import Extension
from ..contracts import GenerationOptions, Message, ModelError, ModelInfo, ModelReply, validate_messages
from .gguf import read_chat_template
from .llama_process import LlamaProcess, finish_cleanup
from .llama_server import LocalLlamaServer, ServerUnsupported, server_command
from ..activity import observer, step
from .output_stream import read_completion


@dataclass(frozen=True)
class LlamaSettings:
    """模型调用配置；frozen=True 防止生成途中被其他任务意外修改。"""

    model_path: Path
    work_dir: Path
    executable: str = "llama-completion"
    context_size: int = 8192
    max_tokens: int = 512
    thinking: bool = False
    reasoning_effort: str | None = None
    preserve_thinking: bool = False
    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 20
    min_p: float = 0.0
    gpu_layers: str | int = "auto"
    cpu_threads: int | None = None
    flash_attention: str = "auto"
    timeout: float = 300.0
    seed: int | None = None
    keep_alive_seconds: int = 60

    def engine_args(self):
        args = ["-m", str(self.model_path), "--ctx-size", str(self.context_size),
                "--gpu-layers", str(self.gpu_layers), "--flash-attn", self.flash_attention,
                "--special", "--no-context-shift"]
        if self.cpu_threads is not None:
            args += ["--threads", str(self.cpu_threads)]
        return args

def split_model_output(output: str, thinking_requested: bool, *, cli_footer=True) -> tuple[str, str]:
    """分离思考和最终回答，避免将思考过程直接发送到 QQ。"""
    output = output.strip()
    # 当前 llama-completion 会在正常结束时向 stdout 追加这段终端提示。
    # 只去掉末尾的一次标记，不能全局替换正文中可能出现的同名文字。
    if cli_footer:
        output = output.removesuffix("[end of text]").rstrip()
    # --special 同时显示 Qwen 的思考标签与消息结束 token。
    # 结束 token 属于聊天格式，不属于回答正文；只移除末尾的一个。
    for marker in ("<|im_end|>", "<|endoftext|>"):
        if output.endswith(marker):
            output = output.removesuffix(marker).rstrip()
            break
    thinking = ""
    if thinking_requested or output.startswith("<think>"):
        # Qwen 模板可能已经把 <think> 放在输入结尾，所以输出通常只有结束标签。
        before, separator, after = output.partition("</think>")
        if not separator:
            raise ModelError("模型尚未结束思考，可能已用完输出预算；本轮不发送。")
        thinking = before.removeprefix("<think>").strip()
        output = after.strip()
    elif output.startswith("</think>"):
        output = output[len("</think>"):].strip()
    # 本例只处理一个思考区块。异常格式不猜测、不把未分离的内容发给联系人。
    if "<think>" in output:
        raise ModelError("回答包含额外的思考区块，本轮不发送。")
    if not output:
        raise ModelError("模型没有返回最终回答，本轮不发送。")
    return output, thinking

def validate_llama_settings(s: LlamaSettings):
    if not s.work_dir.is_dir():
        raise ModelError(f"工作目录不存在：{s.work_dir}")
    if not s.model_path.is_file():
        raise ModelError(f"模型不存在：{s.model_path}")
    if s.context_size <= 0 or s.max_tokens <= 0 or s.timeout <= 0:
        raise ValueError("上下文、输出上限和超时必须为正数。")
    if s.temperature < 0 or not 0 <= s.top_p <= 1 or not 0 <= s.min_p <= 1 or s.top_k < 0:
        raise ValueError("采样参数不合法。")
    if s.gpu_layers not in ("auto", "all") and (
        not isinstance(s.gpu_layers, int) or s.gpu_layers < 0
    ):
        raise ValueError("gpu_layers 必须为 auto、all 或非负整数。")
    for label, value in (("上下文", s.context_size), ("输出上限", s.max_tokens)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{label}必须为正整数。")
    if s.cpu_threads is not None and (isinstance(s.cpu_threads, bool) or not isinstance(s.cpu_threads, int) or s.cpu_threads <= 0):
        raise ValueError("CPU_THREADS 必须为 None 或正整数。")
    if s.flash_attention not in ("auto", "on", "off"):
        raise ValueError("FLASH_ATTN 必须为 auto、on 或 off。")
    if type(s.keep_alive_seconds) is not int or not 0 <= s.keep_alive_seconds <= 2**31 - 1:
        raise ValueError("模型空闲释放时间应为非负整数秒。")


class _GenerationSpan(Extension):
    """Qwen4 模板用 generation 标记训练掩码。推理只需原样渲染区块内容。"""
    tags = {"generation"}

    def parse(self, parser):
        line = next(parser.stream).lineno
        return nodes.Scope(parser.parse_statements(("name:endgeneration",), drop_needle=True)).set_lineno(line)


class LlamaCppBackend:
    """异步模型客户端。锁使同一个实例一次只运行一个模型进程。"""

    supports_json_schema = True

    def __init__(self, settings: LlamaSettings):
        self.settings = settings
        self.cli = LlamaProcess()
        self._lock = asyncio.Lock()
        self._active = None
        self._closing = False
        validate_llama_settings(settings)
        self.executable = shutil.which(settings.executable)
        if not self.executable:
            raise ModelError("找不到 llama-completion，请检查 config.py 中的 LLAMA_EXE。")
        command = server_command(self.executable) if settings.keep_alive_seconds else None
        self.server = LocalLlamaServer(command, settings) if command else None

        # 这里只读取 GGUF 的模板元数据，不把整份权重加载进 Python。
        template_text = read_chat_template(settings.model_path)
        environment = ImmutableSandboxedEnvironment(
            trim_blocks=True, lstrip_blocks=True, autoescape=False, extensions=[_GenerationSpan]
        )
        # 这些帮助函数与常见 Hugging Face 聊天模板的约定一致。
        def raise_exception(message):
            raise ModelError(f"聊天模板拒绝输入：{message}")
        environment.globals["raise_exception"] = raise_exception
        environment.globals["strftime_now"] = lambda fmt: datetime.now().strftime(fmt)
        self._template = environment.from_string(template_text)

    def runtime_parameters(self):
        s = self.settings
        return {"MODEL_FILE": str(s.model_path), "NUM_CTX": s.context_size, "NUM_PREDICT": s.max_tokens,
                "TEMPERATURE": s.temperature, "TOP_P": s.top_p, "TOP_K": s.top_k, "MIN_P": s.min_p,
                "THINK": s.thinking, "GPU_LAYERS": s.gpu_layers, "FLASH_ATTN": s.flash_attention,
                "CPU_THREADS": s.cpu_threads, "executable": self.server.command[0] if self.server else self.executable,
                "transport": "server" if self.server else "completion", "keep_alive_seconds": s.keep_alive_seconds if self.server else 0}

    def render_prompt(self, messages: list[Message], settings=None) -> str:
        """把角色消息转换成 Qwen 真正接收的文本；历史由调用者维护。"""
        settings = settings or self.settings
        cleaned = validate_messages(messages)

        variables = {
            "messages": cleaned,
            "add_generation_prompt": True,
            "enable_thinking": settings.thinking,
            "preserve_thinking": settings.preserve_thinking,
            "tools": None,
            "add_vision_id": False,
        }
        if settings.reasoning_effort is not None:
            variables["reasoning_effort"] = settings.reasoning_effort
        # 这里一次提供完整的 system + 历史 + user，不需要旧启动器的模板兼容修改。
        return self._template.render(**variables)

    def _command(self, prompt_file: Path, settings=None) -> list[str]:
        s = settings or self.settings
        prefix = [self.executable]
        if Path(self.executable).stem.lower() == "llama":
            prefix.append("completion")  # Llama App 安装的是统一入口。
        command = [
            *prefix, *s.engine_args(),
            "--no-conversation", "--no-jinja",  # Python 已经完成聊天模板渲染。
            "--no-display-prompt", "--simple-io", "--color", "off",
            "--no-escape",  # 保留用户文本中的反斜杠，不把字面的 \n 再次解释。
            "--file", str(prompt_file),
            "--n-predict", str(s.max_tokens),
            "--temp", str(s.temperature), "--top-p", str(s.top_p),
            "--top-k", str(s.top_k), "--min-p", str(s.min_p),
            "--log-verbosity", "2", "--no-perf",
        ]
        if s.seed is not None:
            command += ["--seed", str(s.seed)]
        return command

    async def generate(self, messages: list[Message], options: GenerationOptions | None = None, *, json_schema=None) -> ModelReply:
        """调用模型并返回结构化结果；超时或取消时清理自己启动的进程。"""
        async with self._lock:
            if self._closing:
                raise ModelError("本地模型正在关闭。")
            settings = replace(self.settings, **options.as_dict()) if options is not None else self.settings
            validate_llama_settings(settings)
            prompt = self.render_prompt(messages, settings)
            started = time.monotonic()
            self._active = asyncio.current_task()
            try:
                async with asyncio.timeout(settings.timeout):
                    output = await self._complete(prompt, settings, json_schema)
                text, thinking = split_model_output(output, settings.thinking, cli_footer=self.server is None)
                return ModelReply(text, thinking, time.monotonic() - started)
            except TimeoutError as exc:
                raise ModelError("模型生成超时，本轮不发送。") from exc
            finally:
                self._active = None

    async def _complete(self, prompt, settings, json_schema=None):
        if self.server is not None:
            try:
                with step("运行本地模型", "llama-server · " + settings.model_path.name) as report:
                    output = await self.server.complete(prompt, settings, json_schema=json_schema)
                    report("本机推理", f"模型已完成生成 · 上下文 {settings.context_size} · 输出上限 {settings.max_tokens} token")
                    return output
            except ServerUnsupported:
                self.server = None  # 旧版只支持 completion，此时还未提交提示。
        # completion 模式用临时文件避开 Windows 命令行长度限制。
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(prefix="llm-prompt-", dir=temp_root) as directory:
            folder = Path(directory).resolve()
            if folder.parent != temp_root:
                raise ModelError("临时目录位置异常。")
            prompt_file = folder / "prompt.txt"
            prompt_file.write_text(prompt, encoding="utf-8")
            command = self._command(prompt_file, settings)
            if json_schema:
                command += ["--json-schema", json.dumps(json_schema, ensure_ascii=False, separators=(",", ":"))]
            live = observer.get() is not None
            if live:
                command[command.index("--log-verbosity") + 1] = "5"
                command[command.index("--no-perf")] = "--perf"
            process = await self.cli.start(command, settings.work_dir)
            try:
                shown = command.copy()
                shown[0] = Path(shown[0]).name
                shown[shown.index("-m") + 1] = settings.model_path.name
                shown[shown.index("--file") + 1] = "<本轮临时输入文件>"
                with step("运行本地模型", subprocess.list2cmdline(shown)) as report:
                    stdout, stderr = await (read_completion(process, settings) if live else process.communicate())
                    report("进程结果", f"退出码 {process.returncode} · 收到 {len(stdout)} 字节标准输出",
                           status="failed" if process.returncode else "done")
                    if process.returncode:
                        detail = stderr.decode("utf-8", errors="replace").strip()[-1800:]
                        raise ModelError(f"本地模型进程退出，退出码 {process.returncode}。" + detail)
                return stdout.decode("utf-8")
            finally:
                await finish_cleanup(self.cli.close())

    async def close(self):
        """供机器人退出时调用；不会结束其他终端或程序启动的模型。"""
        self._closing = True
        try:
            if self._active is not None and self._active is not asyncio.current_task():
                self._active.cancel()
            async with self._lock:
                if self.server is not None:
                    await finish_cleanup(self.server.close())
                await finish_cleanup(self.cli.close())
        finally:
            self._closing = False

    async def release_weights(self):
        async with self._lock:
            if self.server is not None:
                await finish_cleanup(self.server.close())

    @property
    def info(self) -> ModelInfo:
        return ModelInfo(self.settings.model_path.name, self.settings.context_size,
                         self.settings.max_tokens, self.settings.thinking)
