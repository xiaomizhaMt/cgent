"""WebView 状态增量。保留最后一次状态和各字段的版本，落后的窗口可重新同步。"""

import time
from uuid import uuid4


class DesktopUpdates:
    def __init__(self):
        self.instance = uuid4().hex
        self.cursor = 0
        self.values = {}
        self.changed_at = {}
        self.history_delta = None
        self.frame = None

    def poll(self, values, run, request):
        since = request.get("since")
        full = (
            request.get("instance") != self.instance
            or type(since) is not int
            or not 0 <= since <= self.cursor
        )
        changed = [k for k, v in values.items()
                   if k not in self.values or (self.values[k] is not v and self.values[k] != v)]
        if changed:
            self.cursor += 1
            if "history" in changed:
                previous = {row["id"]: row for row in self.values.get("history", ())}
                rows = values["history"]
                self.history_delta = (
                    self.changed_at.get("history", 0),
                    {
                        "ids": [r["id"] for r in rows],
                        "rows": [r for r in rows if previous.get(r["id"]) != r],
                    },
                )
            for key in changed:
                self.changed_at[key] = self.cursor
            self.values = values
        fields = (
            dict(values)
            if full
            else {k: values[k] for k, version in self.changed_at.items() if version > since}
        )
        reply = {}
        if not full and "history" in fields and since >= self.history_delta[0]:
            del fields["history"]
            reply["historyDelta"] = self.history_delta[1]
        if fields:
            reply["changes"] = fields
        self._progress(reply, run, request, full)
        if not reply:
            return None
        return {
            **reply,
            "instance": self.instance,
            "cursor": self.cursor,
            "rev": values["rev"],
            "full": full,
        }

    def _progress(self, reply, run, request, full):
        if run is None:
            self.frame = None
            if full or request.get("runId"):
                reply["liveRun"] = None
            return
        same = not full and request.get("runId") == run.key
        version = request.get("runVersion")
        if same and version == run.version:
            seconds = int(time.monotonic() - run.started)
            if seconds != request.get("runSecond"):
                reply["liveDelta"] = {"seconds": seconds}
            return
        old = self.frame
        frame = run.view(live=True)
        self.frame = frame
        if (
            not same
            or not old
            or old["id"] != run.key
            or old["version"] != version
            or old.keys() - frame.keys()
        ):
            reply["liveRun"] = frame
            return
        delta = {k: v for k, v in frame.items() if old.get(k) != v}
        for key in ("text", "thought"):
            if key in delta and frame[key].startswith(old[key]):
                delta[key + "Append"] = delta.pop(key)[len(old[key]) :]
        reply["liveDelta"] = delta
