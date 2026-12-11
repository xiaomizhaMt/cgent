"""按当前本机 GGUF 为桌面历史估算预算。短对话不启动分词工具。"""

import asyncio
from pathlib import Path
import re
import shutil
import subprocess


def history_budget(window, output, reserve):
    capacity = max(0, window - output - reserve)
    extra_room = min(8000, capacity // 8)
    return max(1, int((capacity - extra_room) * .75)), extra_room


async def measure(journal, cfg, cp, before, window, output, text, extra=0, *, external=False):
    reserve = len((cfg.SYSTEM_PROMPT + text + cp.notes).encode("utf8")) + extra * 4 + 512
    target, extra_room = history_budget(window,output,reserve)
    upper, entries = journal.history_size(cp, before)
    usage = upper
    method = "UTF-8 保守上界"
    if not external and target < upper <= 2_000_000 and entries:
        folder = Path(cfg.PROJECT_DIR) / "tools"
        exe = next(folder.glob("llama-*/llama-tokenize.exe"), None) or shutil.which("llama-tokenize")
        model = Path(cfg.MODELS_DIR) / cfg.MODEL_FILE
        if exe and model.is_file():
            rows = journal.recent_bytes(cp, before, upper)
            body = "\n".join(value for _, value in rows).encode("utf8")

            def count():
                p = subprocess.run(
                    [
                        str(exe),
                        "-m",
                        str(model),
                        "--stdin",
                        "--ids",
                        "--show-count",
                        "--no-bos",
                        "--log-disable",
                    ],
                    input=body,
                    capture_output=True,
                    timeout=6,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                m = re.search(rb"Total number of tokens:\s*(\d+)", p.stdout[-200:])
                return int(m[1]) + entries * 12 if m and not p.returncode else None

            try:
                n = await asyncio.to_thread(count)
            except (OSError, subprocess.TimeoutExpired):
                n = None
            if n is not None:
                usage = n
                method = "本机分词器＋消息格式预留"
    return dict(
        used=usage,
        limit=target,
        method=method,
        pressure=bool(entries and usage > target),
        rawBytes=upper if usage <= target else target,
        extraBytes=extra_room,
    )
