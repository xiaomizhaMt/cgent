"""桌面 QQ 连接诊断与端口修复，共用于本机对话和 QQ 生命周期。"""

import asyncio
from contextlib import contextmanager
from dataclasses import asdict
from urllib.parse import urlsplit

from .adapters.assistant_accounts import account_choices
from .adapters.onebot_ports import (
    PortMove,
    apply_account_ports,
    plan_account_ports,
    restore_account_ports,
)


class QQConnectionRepair:
    verification_timeout = 60

    def __init__(self, app):
        self.app = app
        self.last_change = None
        self.state = app.store.load("qq-port-recovery", {})

    def save(self, value):
        self.app.store.save("qq-port-recovery", value)
        self.state = value

    @property
    def pending(self):
        return self.state.get("stage") in {"verify", "undo"}

    def retry(self):
        if self.state.get("stage") == "reverted":
            self.save({})

    @contextmanager
    def lifecycle(self):
        try:
            yield
        except (Exception, asyncio.CancelledError):
            if self.state.get("stage") == "verify":
                self.rollback("桥接进程启动中断，未完成核验")
            raise

    async def prepare(self, guard):
        app = self.app
        account = app.account
        if self.pending:
            return False
        plan = await asyncio.to_thread(
            plan_account_ports, app.cfg.SNOWLUMA_DIR, account
        )
        if not plan.moves or app.account != account or not guard():
            return False
        moves = [asdict(m) for m in plan.moves]
        if (
            self.state.get("stage") == "reverted"
            and self.state.get("uid") == account[0]
            and self.state.get("old") == account[1]
        ):
            previous = {
                (m["section"], m["index"], m["old"])
                for m in self.state.get("moves", ())
            }
            if previous == {(m.section, m.index, m.old) for m in plan.moves}:
                return False
        # 回到持有 onebot 实例锁的事件循环后复核身份，再写入和更新所选端点。
        self.save(
            {
                "stage": "verify",
                "uid": account[0],
                "old": account[1],
                "new": plan.endpoint,
                "moves": moves,
                "preferences": {
                    key: app.prefs[key]
                    for key in ("account", "endpoint")
                    if key in app.prefs
                },
            }
        )
        try:
            updated, changes = apply_account_ports(app.cfg.SNOWLUMA_DIR, account, plan)
        except (OSError, ValueError):
            self.save({})
            raise
        app.account = updated
        detail = "已迁移 Windows 保留端口 · " + "，".join(
            f"{protocol} {old} → {new}" for protocol, old, new in changes
        )
        self.last_change = updated, detail
        app.maintenance.record("QQ", detail + "，等待账号核验。")
        app.choices = account_choices(app.cfg)
        try:
            app.settings(account=updated[0], endpoint=updated[1])
        except OSError:
            app.log("QQ 接口配置已更新，保存桌面偏好失败。下次连接时将按账号重新核验。")
        return True

    def rollback(self, reason):
        state, app = self.state, self.app
        old = state["uid"], state["old"]
        new = state["uid"], state["new"]
        self.save({**state, "stage": "undo"})
        try:
            restore_account_ports(
                app.cfg.SNOWLUMA_DIR, old, [PortMove(**row) for row in state["moves"]]
            )
            if app.account in (new, old):
                app.account = old
                if (app.prefs.get("account"), app.prefs.get("endpoint")) == new:
                    prefs = {
                        k: v
                        for k, v in app.prefs.items()
                        if k not in {"account", "endpoint"}
                    }
                    prefs.update(
                        state.get(
                            "preferences", {"account": old[0], "endpoint": old[1]}
                        )
                    )
                    app.store.save("preferences", prefs)
                    app.prefs = prefs
            app.choices = account_choices(app.cfg)
        except (TypeError, ValueError, OSError) as exc:
            app.maintenance.record("QQ", f"{reason}。端口回退未完成 · {exc}")
            return False
        self.last_change = None
        self.save({**state, "stage": "reverted"})
        app.maintenance.record("QQ", f"{reason}。已回退本次端口变更。")
        return True

    async def supervise(self, runtime):
        if not self.pending:
            await runtime.run()
            return
        app, session = self.app, self.app.session
        current = self.state["uid"], self.state["new"]
        if self.state["stage"] == "undo" or app.account != current:
            self.rollback("上次修复中断或所选接口已变化")
            await runtime.run()
            return
        running = asyncio.create_task(runtime.run())
        verified = asyncio.create_task(session.qq_verified.wait())
        try:
            done, _ = await asyncio.wait(
                (running, verified),
                timeout=self.verification_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if verified in done and app.account == current and self.online(current):
                self.save({})
                app.maintenance.record("QQ", self.online(current))
            else:
                runtime.request_stop()
                try:
                    await running
                finally:
                    self.rollback("新接口未通过登录身份和在线核验")
                    session.qq_wake.set()
                return
            await running
        except asyncio.CancelledError:
            if self.pending:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
                self.rollback("端口修复的核验被中断")
            raise
        finally:
            verified.cancel()
            if not running.done():
                running.cancel()
            await asyncio.gather(verified, running, return_exceptions=True)

    def online(self, account):
        app = self.app
        if (
            not app.session.qq_verified.is_set()
            or not app.mail.qq_connected()
            or app.account[0] != account[0]
        ):
            return ""
        try:
            uid, _ = app.session.identity()
        except RuntimeError:
            return ""
        if uid != account[0]:
            return ""
        port = urlsplit(app.account[1]).port or 80
        status = f"QQ 尾号 {str(uid)[-4:]} 已核验在线，当前接口端口为 {port}。"
        if self.last_change and self.last_change[0] == app.account:
            return self.last_change[1] + "。" + status
        return status

    async def run(self, text, intent):
        app = self.app
        session = app.session
        if app.no_qq or session.demo or not session.started:
            return "本次未连接真实 QQ，请用正常模式启动 Cgent。"
        if app.cfg.ONEBOT_TOKEN_SOURCE != "snowluma":
            return "当前使用自定义 OneBot 接口。" + (
                app.retry_qq() if intent == "repair" else session.snapshot()[1]
            )
        requested = app.account
        online = self.online(requested)
        if online:
            return online
        if intent == "choose":
            try:
                choice = await session.editor.suggest_control(
                    text,
                    [
                        "查看本机 QQ 连接故障，仅诊断",
                        "修复本机 QQ 连接并重新核验登录状态",
                    ],
                )
            except (ValueError, RuntimeError, OSError, TimeoutError):
                choice = 0
            intent = "repair" if choice == 1 else "diagnose"
        if not requested[0] or not requested[1]:
            return "当前还没有可核验的 QQ 账号接口，请先在 SnowLuma 接入已登录的账号。"
        try:
            plan = await asyncio.to_thread(
                plan_account_ports, app.cfg.SNOWLUMA_DIR, requested
            )
        except (OSError, ValueError) as exc:
            return "QQ 本机接口检查未完成 · " + str(exc)
        if app.account[0] != requested[0]:
            return "检查期间所选 QQ 账号已变化，请在消息页核对当前账号。"
        ports = "、".join(f"{m.protocol} {m.old}" for m in plan.moves)
        evidence = f"Windows 保留了 {ports}，本机绑定被拒绝。" if ports else ""
        if intent == "diagnose":
            return self.online(requested) or (
                (evidence or "本次未检测到可自动迁移的保留端口。")
                + session.snapshot()[1]
            )
        self.retry()
        session.request_qq_check()
        runtime = session.qq
        external = not app.cfg.AUTO_START_SNOWLUMA or (
            runtime
            and (
                runtime.bridge is None or getattr(runtime.bridge, "reused_port", False)
            )
        )
        if ports and external:
            return (
                evidence + "SnowLuma 由外部进程管理，请在该实例调整端口并重新加载配置。"
            )
        if session.qq_task and not session.qq_task.done():
            expect_restart = bool(
                ports or (self.last_change and self.last_change[0] == app.account)
            )
            event = session.qq_verified if expect_restart else session.qq_checked
            try:
                await asyncio.wait_for(
                    event.wait(), self.verification_timeout + 5 if expect_restart else 8
                )
            except TimeoutError:
                pass
        online = self.online(requested)
        if online:
            return online
        if app.account[0] != requested[0]:
            return "所选 QQ 账号已变化，原账号仍待核验。"
        if self.last_change and self.last_change[0] == app.account:
            evidence = self.last_change[1] + "。"
        if self.state.get("uid") == requested[0] and self.state.get("stage") in {
            "reverted",
            "undo",
        }:
            return app.maintenance.latest("QQ")
        return evidence + "QQ 仍待核验。" + session.snapshot()[1]
