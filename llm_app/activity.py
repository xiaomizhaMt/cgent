"""请求内的桌面展示事件。没有观察者时后台任务、QQ 和普通终端保持原有行为。"""

import asyncio
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

observer = ContextVar("cgent_display_observer", default=None)
INSERT_PAUSE = "pause_for_insert"


def emit(event, **values):
    callback = observer.get()
    if callback:
        callback(event, values)


@contextmanager
def metrics_only():
    """内部模型任务只向展示层传计数和计时，结构化结果由调用方消费。"""
    parent = observer.get()
    if parent is None:
        yield
        return
    started = False
    def forward(event, values):
        nonlocal started
        if event in {"count", "rate", "decode_start", "timings", "context_usage"}:
            parent(event, values)
        elif event in {"text", "thought"} and values.get("delta") and not started:
            started = True
            parent("decode_start", {})
    token = observer.set(forward)
    try:
        yield
    finally:
        observer.reset(token)


@contextmanager
def step(label, detail=""):
    key = uuid4().hex[:12]
    emit("step", key=key, label=label, detail=detail)
    outcome = "done"
    def record(title, output="", *, sources=(), status="done", item="result", step_status=None):
        nonlocal outcome
        if step_status in {"empty","partial","failed"}:
            outcome = step_status
        data = dict(id=str(item)[:100], title=str(title)[:220], output=str(output)[:2200],
                    sources=list(sources)[:12], status=status)
        emit("step_record", key=key, record=data)
        return data
    try:
        yield record
    except asyncio.CancelledError as exc:
        if exc.args == (INSERT_PAUSE,):
            emit("ended", key=key, ok=True, status="paused")
        else:
            emit("ended", key=key, ok=False, cancelled=True)
        raise
    except BaseException:
        emit("ended", key=key, ok=False)
        raise
    else:
        emit("ended", key=key, ok=True, status=outcome)


class RunActivity:
    def __init__(self, label):
        self.key = uuid4().hex
        self.version = 0
        self.started = time.monotonic()
        self.label = label
        self.model = self.text = self.thought = ""
        self.thought_done = False
        self.images = []
        self.image_count = 0
        self.status = "running"
        self.first = self.rate = self.tokens = None
        self.base_tokens = self.last_count = 0
        self.first_count = 1
        self.backend_rate = False
        self.steps = []
        self._display_steps = None
        self.context_usage = None
        self.elapsed = None
        self.timing = {}
        self.previous_calls = []
        self.model_started = None
        self.is_plan = False

    def call_timing(self):
        values = {**self.timing, "model": self.model}
        if self.first is not None:
            values["first"] = round(self.first - self.model_started, 3)
        return values

    def event(self, event, p):
        if self.status != "running":
            return
        self.version += 1
        if event in {"step", "step_record", "ended"}:
            self._display_steps = None
        now = time.monotonic()
        if event == "model":
            if self.model_started is not None:
                self.previous_calls = [*self.previous_calls[-11:], self.call_timing()]
            self.model_started = now
            self.timing = {"queue": round(p.get("queue", 0), 3)}
            self.model = p["name"]
            self.base_tokens = self.tokens or 0
            self.first = self.rate = None
            self.backend_rate = False
            self.first_count, self.last_count = 1, 0
            self.context_usage = None
        elif event == "timings":
            for key in ("load", "prompt", "decode"):
                value = p.get(key)
                if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                    self.timing[key] = round(value, 3)
        elif event == "context_usage" and all(type(p.get(k)) is int and p[k]>=0 for k in ("window","input","output")) and p["window"]>0:
            self.context_usage = {k:p[k] for k in ("window","input","output")}
        elif event == "decode_start":
            if self.first is None:
                self.first = now
        elif event in ("text", "thought"):
            if p["delta"] and self.first is None:
                self.first = now
            if event == "thought":
                self.thought = (self.thought + p["delta"])[-32000:]
            else:
                if self.thought and p["delta"].strip():
                    self.thought_done = True
                self.text = (self.text + p["delta"])[-120000:]
        elif event == "thought_end":
            self.thought_done = True
        elif event == "count":
            n = p["tokens"]
            if type(n) is int and n >= self.last_count:
                self.last_count = n
                self.tokens = self.base_tokens + n
                if n and self.first is None:
                    self.first = now
                    self.first_count = n
                if not self.backend_rate and self.first is not None and n > self.first_count and now - self.first >= 0.1:
                    self.rate = (n - self.first_count) / (now - self.first)
        elif event == "rate":
            value = p.get("value")
            if type(value) in (int,float) and math.isfinite(value) and value>0:
                self.rate = value
                self.backend_rate = True
        elif event == "step" and len(self.steps) < 40:
            self.steps.append(
                dict(key=p["key"], label=p["label"], detail=p.get("detail", ""), begin=now, status="running")
            )
        elif event == "step_record":
            for s in reversed(self.steps):
                if s["key"] == p["key"]:
                    entry = p["record"]
                    records = [v for v in s.get("records", []) if v["id"] != entry["id"]] + [entry]
                    if len(records) > 40:
                        s["omitted"] = s.get("omitted", 0) + 1
                    s["records"] = records[-40:]
                    break
        elif event == "ended":
            for s in reversed(self.steps):
                if s["key"] == p["key"] and s["status"] == "running":
                    s.update(
                        status="cancelled" if p.get("cancelled") else p.get("status","done") if p["ok"] else "failed",
                        seconds=round(now - s["begin"], 2),
                    )
                    if s.get("records") and s["status"] != "done":
                        s["records"] = [dict(r, status=s["status"]) if r["status"] == "running" else r for r in s["records"]]
                    break

    def finish(self, status):
        self.elapsed = time.monotonic() - self.started
        self.status = status
        self._display_steps = None
        for s in self.steps:
            if s["status"] == "running":
                s.update(status=status, seconds=round(time.monotonic() - s["begin"], 2))

    def view(self, *, live=False):
        # 步骤记录按整组替换。流式 token 与计时更新可沿用上一帧的只读副本。
        if self._display_steps is None:
            self._display_steps = [{k: v for k, v in s.items() if k != "begin"} for s in self.steps]
        data = dict(
            label=self.label,
            model=self.model,
            status=self.status,
            seconds=round(self.elapsed if self.elapsed is not None else time.monotonic() - self.started, 2),
            rate=round(self.rate, 1) if self.rate is not None else None,
            tokens=self.tokens,
            steps=self._display_steps,
        )
        if live:
            data["images"] = self.images
            data.update(
                id=self.key,
                version=self.version,
                text=self.text,
                thought=self.thought,
                thoughtDone=self.thought_done,
                decodeStarted=self.first is not None,
            )
        if self.image_count:
            data["imageCount"] = self.image_count
        if getattr(self,"research",None):
            data["research"] = self.research
        if self.context_usage:
            data["contextUsage"] = self.context_usage
        if self.is_plan:
            data["isPlan"] = True
        if self.model_started is not None:
            data["timing"] = self.call_timing()
            if self.previous_calls and not live:
                data["earlierTimings"] = self.previous_calls
        if self.rate is not None:
            data["rateSource"] = "backend" if self.backend_rate else "estimated"
        return data
