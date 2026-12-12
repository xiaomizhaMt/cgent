"""持久化的模型默认值共用于三个入口。文件内容绝不被当作 Python 代码执行。"""

import json
import math
import os
import re
from pathlib import Path
import tempfile

FIELDS = (
    "MODELS_DIR",
    "MODEL_FILE",
    "NUM_CTX",
    "NUM_PREDICT",
    "TEMPERATURE",
    "TOP_P",
    "TOP_K",
    "MIN_P",
    "THINK",
    "BOT_THINK",
    "GPU_LAYERS",
    "FLASH_ATTN",
    "CPU_THREADS",
)
NUMBERS = {
    "NUM_CTX": (2048, 1048576, int),
    "NUM_PREDICT": (1, 131072, int),
    "TEMPERATURE": (0, 2, float),
    "TOP_P": (0, 1, float),
    "TOP_K": (0, 1000, int),
    "MIN_P": (0, 1, float),
}


def model_profile(cfg):
    return {k: str(getattr(cfg, k)) if k == "MODELS_DIR" else getattr(cfg, k) for k in FIELDS}


def overlay_model_profile(target, profile, *, validate_files=False):
    """连带预算只在存在用户覆盖时重算，模型路径和启动参数在组装前已确定。"""
    if profile is None:
        return
    if not isinstance(profile, dict) or set(profile) != set(FIELDS):
        raise ValueError("本地模型设置不完整，请检查 config.local.json 的 model_profile。")
    checked = dict(profile)
    for key, (lo, hi, cls) in NUMBERS.items():
        v = checked[key]
        if (
            type(v) not in ((int,) if cls is int else (int, float))
            or not math.isfinite(v)
            or not lo <= v <= hi
        ):
            raise ValueError(f"{key} 应为 {lo} 到 {hi} 之间的有效值。")
    if checked["NUM_PREDICT"] >= checked["NUM_CTX"] - 512:
        raise ValueError("上下文至少要比输出上限多 513 个 token。")
    if any(type(checked[k]) is not bool for k in ("THINK", "BOT_THINK")):
        raise ValueError("思考选项无效。")
    gpu = checked["GPU_LAYERS"]
    if not (gpu == "auto" or type(gpu) is int and 0 <= gpu <= 1000):
        raise ValueError("GPU 层数使用 auto 或非负整数。")
    cpu = checked["CPU_THREADS"]
    if cpu is not None and (type(cpu) is not int or not 1 <= cpu <= 512):
        raise ValueError("CPU 线程数须留空或填写正整数。")
    if checked["FLASH_ATTN"] not in ("auto", "on", "off"):
        raise ValueError("Flash Attention 选项无效。")
    folder = Path(checked["MODELS_DIR"]).expanduser().resolve()
    path = Path(checked["MODEL_FILE"])
    if not path.is_absolute():
        path = folder / path
    path = path.resolve()
    if (
        not path.is_relative_to(folder)
        or path.suffix.lower() != ".gguf"
        or path.name.lower().startswith(("mmproj", "mtp-", "imatrix"))
    ):
        raise ValueError("请选择模型目录中的主 GGUF 文件。")
    shard = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", path.name, re.I)
    if validate_files and not path.is_file():
        raise ValueError("所选模型已移动，请重新扫描目录。")
    if validate_files and shard and (
        shard[1] != "00001"
        or any(
            not path.with_name(path.name[: shard.start()] + f"-{i:05}-of-{shard[2]}.gguf").is_file()
            for i in range(1, int(shard[2]) + 1)
        )
    ):
        raise ValueError("分片模型需要从第一片开始，且所有分片必须在同一目录。")
    checked["MODELS_DIR"], checked["MODEL_FILE"] = folder, path.relative_to(folder).as_posix()
    ctx, pred = checked["NUM_CTX"], checked["NUM_PREDICT"]
    # 小上下文也能直接聊天；检索优先裁剪资料，预算不足时给出明确说明。
    room = (ctx - pred) // 4 - len(target.get("SYSTEM_PROMPT", "")) - 200
    target["WEB_SEARCH_BUDGET_OK"] = room >= 2200
    room = max(2200, room)
    target.update(checked)
    target.update(
        BOT_MAX_TOKENS=pred,
        MAX_INPUT_CHARS=max(100, ctx // 16),
        MAX_REPLY_CHARS=max(100, ctx // 16),
        MAX_HISTORY_TURNS=max(1, ctx // 1024),
        MAX_HISTORY_CHARS=max(150, ctx // 16 * 3 // 2),
        WEB_SEARCH_PROMPT_CHARS=room,
        WEB_SEARCH_CONTEXT_CHARS=min(6000, room - 1500),
        WEB_SEARCH_DECISION_CONTEXT_CHARS=min(4000, room),
    )


def save_profile(project, profile, sync_ui=True, **options):
    update_local_config(project, model_profile=profile, sync_llama_ui=bool(sync_ui), **options)


_ANY_REVISION = object()


def update_local_config(project, *, expected_raw=_ANY_REVISION, **updates):
    p = Path(project) / "config.local.json"
    original = p.read_bytes() if p.exists() else None
    if expected_raw is not _ANY_REVISION and original != expected_raw:
        raise ValueError("检查期间模型设置已更改，请重新诊断。")
    data = json.loads(original.decode("utf-8-sig")) if original is not None else {}
    data.update(updates)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".cgent-prefs-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        if expected_raw is not _ANY_REVISION and (p.read_bytes() if p.exists() else None) != original:
            raise ValueError("模型设置已被其他操作更新。")
        os.replace(tmp, p)
    finally:
        Path(tmp).unlink(missing_ok=True)
