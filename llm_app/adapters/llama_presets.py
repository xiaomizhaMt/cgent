"""互通 Llama App 的模型 INI。读取自动扫描的配置，仅写用户覆盖文件的选定节。"""

from pathlib import Path
import codecs
import os
import re
import tempfile
from configparser import ConfigParser

OPTIONS = {
    "ctx-size": ("NUM_CTX", int),
    "n-predict": ("NUM_PREDICT", int),
    "temp": ("TEMPERATURE", float),
    "top-p": ("TOP_P", float),
    "top-k": ("TOP_K", int),
    "min-p": ("MIN_P", float),
    "gpu-layers": ("GPU_LAYERS", lambda v: v if v == "auto" else int(v)),
    "flash-attn": ("FLASH_ATTN", str),
    "threads": ("CPU_THREADS", int),
}


class LlamaPresets:
    def __init__(self, directory):
        self.root = Path(directory)
        self.generated = self.root / "model-context-presets.ini"
        self.user = self.root / "models.user.ini"

    @staticmethod
    def _parse(raw):
        ini = ConfigParser(
            interpolation=None,
            strict=False,
            allow_no_value=True,
            delimiters=("=",),
            inline_comment_prefixes=(";", "#"),
        )
        ini.read_string(raw.decode("utf-8-sig"))
        return ini

    def key(self, path):
        path = Path(path).resolve()
        for source in (self.generated, self.user):
            if not source.exists():
                continue
            ini = self._parse(source.read_bytes())
            for sec in ini.sections():
                stored = ini.get(sec, "model", fallback="") or ""
                if stored and Path(stored).expanduser().resolve() == path:
                    return sec
        return re.sub(r"-\d{5}-of-\d{5}$", "", path.stem)

    def read(self, path):
        key = self.key(path)
        values = {}
        for file in (self.generated, self.user):
            if not file.exists():
                continue
            ini = self._parse(file.read_bytes())
            if not ini.has_section(key):
                continue
            for option, (name, parse) in OPTIONS.items():
                if ini.has_option(key, option):
                    try:
                        values[name] = parse(ini[key][option])
                    except (ValueError, TypeError):
                        continue
        return values

    def write(self, path, profile):
        sec = self.key(path)
        if any(c in sec for c in "\r\n[]"):
            raise ValueError("模型预设名称含有非法字符。")
        orig = self.user.read_bytes() if self.user.exists() else b""
        bom = orig.startswith(codecs.BOM_UTF8)
        text = orig.decode("utf-8-sig")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.splitlines(keepends=True)
        section = None
        positions = []
        for i, line in enumerate(lines):
            header = re.match(r"^\s*\[([^\]]+)\]\s*(?:[;#].*)?$", line.strip())
            if header:
                if section == sec:
                    positions[-1][1] = i
                section = header[1]
                if section == sec:
                    positions.append([i, len(lines)])
        if len(positions) > 1:
            raise ValueError("Llama App 中有重复模型节，请先合并。")
        opts = {opt: profile[name] for opt, (name, _) in OPTIONS.items()}
        opts["model"] = str(Path(path).resolve())
        if positions:
            start, end = positions[0]
            body = lines[start + 1 : end]
            keep = []
            for line in body:
                m = re.match(r"^\s*([\w-]+)\s*=", line)
                if not m or m[1].lower() not in opts:
                    keep.append(line)
            new = lines[: start + 1] + keep
            tail = lines[end:]
        else:
            new = lines[:]
            if new and not new[-1].endswith(("\n", "\r")):
                new[-1] += newline
            new += [newline, f"[{sec}]" + newline]
            tail = []
        if new and not new[-1].endswith(("\n", "\r")):
            new[-1] += newline
        new.extend(f"{k} = {v}" + newline for k, v in opts.items() if v is not None)
        payload = ("".join(new + tail)).encode("utf-8-sig" if bom else "utf-8")
        self._parse(payload)
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".cgent-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            if (self.user.read_bytes() if self.user.exists() else b"") != orig:
                raise ValueError("Llama App 的预设刚刚发生变化，请重新读取。")
            os.replace(tmp, self.user)
        finally:
            Path(tmp).unlink(missing_ok=True)
