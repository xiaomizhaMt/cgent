"""GGUF 文件目录与元数据适配器，只负责读取文件，不涉及终端交互。"""
import os
import re
import struct
from functools import lru_cache
from pathlib import Path


def resolve_model_path(model_file, models_dir):
    path = Path(model_file).expanduser()
    if not path.is_absolute():
        path = Path(models_dir) / path
    return path.resolve()


def _is_main_model_file(path: Path) -> bool:
    """按 GGUF 文件头识别，兼容未以 .gguf 结尾的模型名。"""
    name = path.name.lower()
    if not path.is_file() or name.startswith(("mmproj", "imatrix", "mtp-")):
        return False
    if name.endswith((".part", ".partial", ".tmp", ".download", ".crdownload", ".filepart", ".incomplete")):
        return False
    shard = re.search(r"-(\d{5})-of-\d{5}(?:\.[^.]+)?$", name)
    if shard and shard.group(1) != "00001":
        return False
    try:
        with path.open("rb") as model_file:
            header = model_file.read(8)  # 只读文件头，不把权重加载进内存。
    except OSError:
        return False
    return len(header) == 8 and header[:4] == b"GGUF" and struct.unpack("<I", header[4:])[0] in (2, 3)


def list_models(models_dir: Path, default: Path):
    models, seen = [], set()
    candidates = []
    for folder, subdirs, files in os.walk(models_dir):
        subdirs[:] = [name for name in subdirs if name.lower() != "mtp"]
        base = Path(folder)
        for name in files:
            path = base / name
            if _is_main_model_file(path):
                candidates.append(path)
    for path in sorted(candidates):
        resolved = path.resolve()
        if resolved not in seen:
            models.append(resolved)
            seen.add(resolved)
    default = default.resolve()
    if default not in seen and _is_main_model_file(default):
        models.append(default)
    if not models:
        raise RuntimeError(f"没有找到主模型，请将 GGUF 文件放入：{models_dir}")
    return models


def read_chat_template(model_path):
    """只提取 GGUF 头部的 tokenizer.chat_template，跳过其他元数据与权重。"""
    path = Path(model_path).resolve()
    # Windows 的路径 stat 与句柄 fstat 对 ctime 的定义不同，版本统一取自文件句柄。
    with path.open("rb") as handle:
        version = _revision(os.fstat(handle.fileno()))
    return _read_template(path, version)


def _revision(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=8)
def _read_template(model_path, revision):
    scalar_sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    formats = {"I": struct.Struct("<I"), "Q": struct.Struct("<Q")}
    with model_path.open("rb") as model_file:
        stat = os.fstat(model_file.fileno())
        if _revision(stat) != revision:
            raise ValueError("GGUF 文件在读取期间已更换，请重新读取。")
        file_size = stat.st_size
        position = block_start = 0
        block = b""

        def take(size):
            nonlocal position, block_start, block
            if position + size > file_size:
                raise ValueError("GGUF 元数据不完整，请检查模型是否下载完成。")
            if position + size > block_start + len(block):
                # 词表以大量短字符串组成。按块读取长度字段，跳过字符串时只移动逻辑游标。
                model_file.seek(position)
                block_start = position
                block = model_file.read(max(size, 65536))
                if len(block) < size:
                    raise ValueError("GGUF 元数据不完整，请检查模型是否下载完成。")
            offset = position - block_start
            position += size
            return offset

        def read_exact(size):
            offset = take(size)
            return block[offset:offset + size]

        def number(fmt):
            parser = formats[fmt]
            offset = take(parser.size)
            return parser.unpack_from(block, offset)[0]

        def skip(size):
            nonlocal position
            position += size
            if position > file_size:
                raise ValueError("GGUF 元数据长度超出文件范围。")

        def string():
            size = number("Q")
            if size > 1024 * 1024:
                raise ValueError("GGUF 名称或聊天模板过长，请检查文件。")
            return read_exact(size).decode("utf-8")

        def skip_value(kind):
            if kind in scalar_sizes:
                skip(scalar_sizes[kind])
            elif kind == 8:  # 字符串：先存长度，再存 UTF-8 字节。
                skip(number("Q"))
            elif kind == 9:  # 数组：先存元素类型和数量。
                element_type, count = number("I"), number("Q")
                if element_type in scalar_sizes:
                    skip(scalar_sizes[element_type] * count)
                elif element_type == 8 and count <= 10_000_000:
                    for _ in range(count):
                        skip(number("Q"))
                else:
                    raise ValueError("遇到当前读取器不支持的 GGUF 数组。")
            else:
                raise ValueError(f"未知 GGUF 元数据类型：{kind}")

        if read_exact(4) != b"GGUF" or number("I") not in (2, 3):
            raise ValueError("需要 GGUF v2 或 v3 模型。")
        number("Q")  # 张量数量，此处不读取张量内容。
        key_count = number("Q")
        if key_count > 100_000:
            raise ValueError("GGUF 元数据条目数量异常。")
        for _ in range(key_count):
            key, kind = string(), number("I")
            if key == "tokenizer.chat_template" and kind == 8:
                result = string()
                if _revision(os.fstat(model_file.fileno())) != revision:
                    raise ValueError("GGUF 文件在读取期间已更新，请重新读取。")
                return result
            skip_value(kind)
    raise ValueError("模型没有内置聊天模板，请使用带模板的 Qwen GGUF。")
