"""附件与同名联系人核对。候选由本机目录和账号通讯录产生，最终确认绑定到该份文件。"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
import re
import secrets
import time
from .contracts import ChatTarget
from .adapters.file_finder import FileFinder


@dataclass(frozen=True)
class Attachment:
    path: Path
    size: int
    mtime: int
    digest: str


def inspect_file(path):
    p = FileFinder.explicit_file(str(path))
    stat = p.stat()
    with p.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if (stat.st_size, stat.st_mtime_ns) != (p.stat().st_size, p.stat().st_mtime_ns):
        raise ValueError("附件正在修改，请稍后选择。")
    return Attachment(p, stat.st_size, stat.st_mtime_ns, digest)


class Delivery:
    def __init__(self, app):
        self.app = app
        self.batch = ""
        self.files = []
        self.targets = []

    def parse(self, text):
        m = re.fullmatch(
            r"(?:请|帮我|请帮我)?(?:用|通过)?(QQ|微信)?(?:把|将)(.{1,90}?)(?:用QQ)?(?:发给|发送给)\s*(.{1,64})[。]?",
            text.strip(),
            re.I,
        )
        if (
            not m
            or re.search("刚才|上一条|草稿|这份总结|上面的回答|不要|别发", m[2])
            or "？" in text
            or "?" in text
        ):
            return None
        channel = (m[1] or "").upper()
        who = m[3].strip().removesuffix("。")
        explicit = re.fullmatch(r"(QQ|微信)\s*(?:[「“]([^」”]+)[」”]|([1-9]\d{4,11}))", who, re.I)
        if explicit:
            destination = explicit[1].upper()
            if channel and channel != destination:
                raise ValueError("指令中的发送通道不一致，请指定 QQ 或微信。")
            channel, who = destination, explicit[2] or explicit[3]
        return m[2].strip("「」“” "), who.strip("「」“” "), channel

    def recipients(self, who, channel):
        a = self.app
        own = [("QQ", str(n)) for n, _ in a.choices if n] + [("微信", a.mail.wx_profile)]
        rows = a.mail.db.match_contacts(own, who)
        if a.tools.wechat.target == who and a.tools.wechat.window:
            rows.append(dict(channel="微信", account=a.mail.wx_profile, kind="current", target=who, name=who))
        if (
            who.isdigit()
            and not any(r["channel"] == "QQ" and r["target"] == who for r in rows)
            and a.account[0]
        ):
            rows.append(dict(channel="QQ", account=str(a.account[0]), target=who, kind="private", name=""))
        uniq = {
            (r["channel"], r["account"], r["kind"], r["target"]): r
            for r in rows
            if not channel or channel == r["channel"]
        }
        return list(uniq.values())

    async def candidates(self, who, query, channel="", path=None):
        if not isinstance(who, str) or not who.strip():
            raise ValueError("请输入联系人名称或 QQ 号。")
        self.batch = ""
        self.files = []
        self.targets = []
        result = None
        if path:
            paths = [FileFinder.explicit_file(str(path))]
        else:
            result = await self.app.tools.find(query, "common")
            paths = [Path(x["path"]) for x in result["items"]]
        self.files = paths
        self.targets = self.recipients(who.strip(), channel)
        self.batch = secrets.token_hex(16)

        def describe(p):
            s = p.stat()
            return dict(
                path=str(p),
                name=p.name,
                modified=datetime.fromtimestamp(s.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                size=s.st_size,
            )

        return dict(
            batch=self.batch,
            people=self.targets,
            files=[describe(p) for p in paths],
            partial=bool(result and (result["partial"] or result["unreadable"])),
        )

    def selection(self, d):
        if not self.batch or d.get("batch") != self.batch:
            raise ValueError("候选已变化，请重新核对。")
        return self.app.tools.item(self.targets, d["person"]), self.app.tools.item(self.files, d["file"])

    async def preview(self, d):
        a = self.app
        t, p = self.selection(d)
        channel = t["channel"]
        f = await asyncio.to_thread(inspect_file, p)
        if channel == "QQ":
            acct = next((x for x in a.choices if str(x[0]) == t["account"]), None)
            if not acct:
                raise ValueError("发件账号不再可用。")
            dest = ChatTarget(t["kind"], int(t["target"]))
            ids = a.cfg.ALLOWED_PRIVATE_IDS if dest.kind == "private" else a.cfg.ALLOWED_GROUP_IDS
            if ids and dest.number not in ids:
                raise ValueError("收件人不在该类型的白名单中。")
        else:
            wx = a.tools.wechat
            if a.mail.wx_profile != t["account"] or wx.target != t["target"] or not wx.window:
                raise ValueError("请重新绑定对应账号的微信会话。")
            gen = wx.generation
        batch = self.batch
        original = a.account

        async def send():
            if self.batch != batch or a.account != original:
                raise ValueError("候选或发件账号已变化，请重新核对。")
            if await asyncio.to_thread(inspect_file, p) != f:
                raise ValueError("附件已被修改，本次未发送。请重新预览。")
            if a.cfg.DRY_RUN:
                return "仅预览，未发送附件。"
            if channel == "微信":
                if gen != wx.generation or wx.target != t["target"] or a.mail.wx_profile != t["account"]:
                    raise ValueError("微信身份或会话已变化。")
                return await wx.send_file(t["target"], f.path)
            if a.account != acct:
                await a.session.change_account(acct, a.auto_reply, True)
                a.account = acct
                a.settings(account=acct[0], endpoint=acct[1])
                a.mail.refresh()
            until = time.monotonic() + 20
            while True:
                try:
                    n, _ = a.session.identity()
                except RuntimeError:
                    n = None
                if str(n) == t["account"]:
                    break
                if time.monotonic() >= until:
                    raise ValueError("未连上所选发件账号，未调用发送。")
                await asyncio.sleep(0.2)
            if not a.session.qq.chat.policy.allows(dest):
                raise ValueError("收件范围已变化。")
            if await asyncio.to_thread(inspect_file, p) != f or a.session.identity()[0] != n:
                raise ValueError("文件或账号已变化，未发送。")
            gw = a.session.qq.gateway
            action = "upload_private_file" if dest.kind == "private" else "upload_group_file"
            res = await gw.call_action(
                action,
                {
                    "user_id" if dest.kind == "private" else "group_id": dest.number,
                    "file": str(p),
                    "name": p.name,
                },
            )
            return (
                "QQ 已接受附件上传，文件编号 " + str(res["file_id"])
                if res.get("file_id")
                else "已调用 QQ 上传，未收到文件编号，送达情况未知。"
            )

        return a.tools.plan(
            "核对并发送附件",
            f"{channel} 发件账号 {t['account']} → {t['name']}（{t['target']}）\n{p}\n{f.size} 字节 · 修改于 {datetime.fromtimestamp(f.mtime / 1e9):%Y-%m-%d %H:%M:%S}",
            send,
        )
