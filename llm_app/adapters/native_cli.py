"""可选的 llama.cpp 原生终端入口，参数通过设置对象传入。"""

import json
import shutil
import subprocess
from pathlib import Path
from .gguf import read_chat_template
from .process_guard import ProcessGuard
from .llama_cpp import LlamaSettings, validate_llama_settings


def prepare_chat_template(settings: LlamaSettings):
    template = read_chat_template(settings.model_path)
    # b10883 的原生交互模式会先单独格式化 system。只调整内存中的模板副本。
    template = template.replace("{{- raise_exception('No user query found in messages.') }}", "")
    template = template.replace('{{- raise_exception("No user query found in messages.") }}', "")
    options = {"enable_thinking": settings.thinking, "preserve_thinking": settings.preserve_thinking}
    if settings.thinking and settings.reasoning_effort is not None:
        options["reasoning_effort"] = settings.reasoning_effort
    prefix = "".join("{%- set " + key + " = " + json.dumps(value) + " -%}" for key, value in options.items())
    return prefix + template


def build_command(settings: LlamaSettings, system_prompt: str, *, simple_io=True, debug=False):
    validate_llama_settings(settings)
    executable = shutil.which(settings.executable)
    if not executable:
        raise RuntimeError("找不到 llama-completion，请检查 config.py 中的 LLAMA_EXE。")
    command = [executable] + (["completion"] if Path(executable).stem.lower()=="llama" else []) + [
        "--conversation", "--interactive-first", "--jinja",
        "--chat-template", prepare_chat_template(settings), "--no-display-prompt",
        "-m", str(settings.model_path), "--ctx-size", str(settings.context_size),
        "--n-predict", str(settings.max_tokens), "--system-prompt", system_prompt,
        "--temp", str(settings.temperature), "--top-p", str(settings.top_p),
        "--top-k", str(settings.top_k), "--min-p", str(settings.min_p),
        "--gpu-layers", str(settings.gpu_layers), "--flash-attn", settings.flash_attention,
        "--reasoning", "on" if settings.thinking else "off",
        "--log-verbosity", "5" if debug else "2", "--perf" if debug else "--no-perf",
    ]
    if settings.cpu_threads is not None:
        command += ["--threads", str(settings.cpu_threads)]
    if settings.thinking and settings.reasoning_effort is not None:
        command += ["--reasoning-effort", settings.reasoning_effort]
    if simple_io:
        command.append("--simple-io")
    return command


def run_native_chat(settings: LlamaSettings, system_prompt: str, *, simple_io=True, debug=False, log=print):
    command = build_command(settings, system_prompt, simple_io=simple_io, debug=debug)
    log("原生终端模式不提供 QQ 可连接的模型接口；按 Ctrl+C 退出。")
    if debug:
        log(subprocess.list2cmdline(command))
    process = subprocess.Popen(command, cwd=settings.work_dir)
    guard = ProcessGuard()
    try:
        guard.attach(process.pid)
        code = process.wait()
        return 0 if code in (130, -2, 0xC000013A) else code
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        finally:
            guard.close()
