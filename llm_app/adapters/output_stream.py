"""转发模型进程公开输出的片段和计数，不将诊断日志或提示正文送到界面。"""

import asyncio
import codecs
import re
from ..activity import emit

_REMAIN = re.compile(rb"\bn_remain:\s*(\d+)\s*$")
_EVAL_RATE = re.compile(rb":\s+eval time\s*=[^(]+\([^,]+,\s*([\d.]+) tokens per second")


class OutputParts:
    markers = ("<think>", "</think>", "<|im_end|>", "<|endoftext|>", "[end of text]")

    def __init__(self, thinking=False, *, cli_footer=True):
        if not cli_footer:
            self.markers = self.markers[:-1]
        self.part = "thought" if thinking else "text"
        self.tail = ""

    def feed(self, delta, final=False):
        buf = self.tail + delta
        self.tail = ""
        while buf:
            positions = [(i, m) for m in self.markers if (i := buf.find(m)) >= 0]
            if positions:
                i, mark = min(positions)
                if i:
                    emit(self.part, delta=buf[:i])
                if mark == "<think>":
                    self.part = "thought"
                elif mark == "</think>":
                    self.part = "text"
                    emit("thought_end")
                buf = buf[i + len(mark) :]
            else:
                keep = (
                    0
                    if final
                    else max(
                        (k for m in self.markers for k in range(1, len(m)) if buf.endswith(m[:k])),
                        default=0,
                    )
                )
                self.tail = buf[-keep:] if keep else ""
                piece = buf[:-keep] if keep else buf
                if piece:
                    emit(self.part, delta=piece)
                break


async def read_completion(process, settings):
    async def output():
        parts = OutputParts(settings.thinking)
        decoder = codecs.getincrementaldecoder("utf-8")()
        items = []
        while data := await process.stdout.read(4096):
            v = decoder.decode(data)
            items.append(v)
            parts.feed(v)
        v = decoder.decode(b"", final=True)
        items.append(v)
        parts.feed(v, final=True)
        return "".join(items).encode("utf-8")

    async def diagnostics():
        def observe_line(line):
            count = _REMAIN.search(line)
            if count:
                emit("count", tokens=settings.max_tokens - int(count[1]))
            match = _EVAL_RATE.search(line)
            if match:
                emit("rate", value=float(match[1]))

        tail = b""
        while data := await process.stderr.read(8192):
            lines = (tail + data).split(b"\n")
            tail = lines.pop()[-8192:]
            for line in lines:
                observe_line(line)
        if tail:
            observe_line(tail)

    async with asyncio.TaskGroup() as tasks:
        stdout = tasks.create_task(output())
        tasks.create_task(diagnostics())
        tasks.create_task(process.wait())
    return stdout.result(), b""
