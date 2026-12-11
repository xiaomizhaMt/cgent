"""桌面 QQ 连接诊断与端口修复，共用于本机对话和 QQ 生命周期。"""

import asyncio
from urllib.parse import urlsplit

from .adapters.assistant_accounts import account_choices
from .adapters.onebot_ports import apply_account_ports, plan_account_ports


class QQConnectionRepair:
    def __init__(self, app):
        self.app = app
        self.last_change = None

    async def prepare(self, guard):
        app = self.app
        account = app.account
        plan = await asyncio.to_thread(plan_account_ports, app.cfg.SNOWLUMA_DIR, account)
        if not plan.moves or app.account != account or not guard():
            return False
        # 回到持有 onebot 实例锁的事件循环后复核身份，再写入和更新所选端点。
        updated, changes = apply_account_ports(app.cfg.SNOWLUMA_DIR, account, plan)
        app.account = updated
        detail = "已迁移 Windows 保留端口 · " + "，".join(
            f"{protocol} {old} → {new}" for protocol, old, new in changes
        )
        self.last_change = updated, detail
        app.log(detail)
        app.choices = account_choices(app.cfg)
        try:
            app.settings(account=updated[0], endpoint=updated[1])
        except OSError:
            app.log("QQ 接口配置已更新，保存桌面偏好失败。下次连接时将按账号重新核验。")
        return True

    def online(self, account):
        app = self.app
        if (not app.session.qq_verified.is_set() or not app.mail.qq_connected()
                or app.account[0] != account[0]):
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
                choice = await session.editor.suggest_control(text, [
                    "查看本机 QQ 连接故障，仅诊断",
                    "修复本机 QQ 连接并重新核验登录状态",
                ])
            except (ValueError, RuntimeError, OSError, TimeoutError):
                choice = 0
            intent = "repair" if choice == 1 else "diagnose"
        if not requested[0] or not requested[1]:
            return "当前还没有可核验的 QQ 账号接口，请先在 SnowLuma 接入已登录的账号。"
        try:
            plan = await asyncio.to_thread(plan_account_ports, app.cfg.SNOWLUMA_DIR, requested)
        except (OSError, ValueError) as exc:
            return "QQ 本机接口检查未完成 · " + str(exc)
        if app.account[0] != requested[0]:
            return "检查期间所选 QQ 账号已变化，请在消息页核对当前账号。"
        ports = "、".join(f"{m.protocol} {m.old}" for m in plan.moves)
        evidence = f"Windows 保留了 {ports}，本机绑定被拒绝。" if ports else ""
        if intent == "diagnose":
            return self.online(requested) or (
                (evidence or "本次未检测到可自动迁移的保留端口。") + session.snapshot()[1]
            )
        session.request_qq_check()
        runtime = session.qq
        external = not app.cfg.AUTO_START_SNOWLUMA or (
            runtime and (runtime.bridge is None or getattr(runtime.bridge, "reused_port", False))
        )
        if ports and external:
            return evidence + "SnowLuma 由外部进程管理。退出该实例后由 Cgent 启动，即可自动迁移并重新连接。"
        if session.qq_task and not session.qq_task.done():
            expect_restart = bool(ports or (self.last_change and self.last_change[0] == app.account))
            event = session.qq_verified if expect_restart else session.qq_checked
            try:
                await asyncio.wait_for(event.wait(), 40 if expect_restart else 8)
            except TimeoutError:
                pass
        online = self.online(requested)
        if online:
            return online
        if app.account[0] != requested[0]:
            return "所选 QQ 账号已变化，原账号仍待核验。"
        if self.last_change and self.last_change[0] == app.account:
            evidence = self.last_change[1] + "。"
        return evidence + "QQ 仍待核验。" + session.snapshot()[1]
