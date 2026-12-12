"""WebView2 本地前端。唯一能力入口使用每次启动的新凭证，用户文件从原生对话框选择。"""

import asyncio
from concurrent.futures import CancelledError
import hmac
import json
import base64
from pathlib import Path
import secrets
from threading import Event, Lock, Thread

PUBLIC = frozenset(
    """state start stop cancel_job turn queue_submit queue_action cancel_plan confirm switch_account auto_reply qq_retry work_targets work_choose work_action work_file computer_start computer_command repair_log open_repair_folder
context_preview hardware_sample hardware_options files open_file paragraph edit_draft write detach image remove_image
work_control work_resume work_submit theme model_recommend format_answers selection_help computer_frame
act pointer browser_tabs browser_switch browser_act page_source wx_windows wx_bind
model_view model_read_ui model_apply clear reset_software archive archive_entry
memory_compact memory_toggle memory_options memory_note memory_adjust prompt_library archive_use sidebar message_preset system_preset schedule_create schedule_action schedule_result
collect_mail auto_tasks review_tasks complete_task cancel_task clear_mail reset_tasks wx_auto provider_save provider_test
retry_sync resolve_change task_detail task_listing task_edit task_deadline task_check_materials task_attach_named task_auto task_url task_opened task_open_resource task_link_mail matched_resources task_link_hit mail_source mail_open_qq mail_search delivery_preview""".split()
)


def html_page(token):
    base = Path(__file__).parent / "web"
    nonce = secrets.token_hex(18)
    return (
        (base / "index.html")
        .read_text(encoding="utf-8")
        .replace(
            "__CGENT_LOGO__",
            base64.b64encode((base.parents[2] / "assets" / "cgent-mark.png").read_bytes()).decode("ascii"),
        )
        .replace("__NONCE__", nonce)
        .replace(
            "__STYLE__",
            "\n".join(
                (base / name).read_text(encoding="utf-8")
                for name in ("assistant.css", "activity.css", "workspace.css", "surfaces.css", "conversation.css")
            ),
        )
        .replace("__WORK_UI__", (base / "workspace.js").read_text(encoding="utf-8"))
        .replace("__PREFS_UI__", (base / "personalization.js").read_text(encoding="utf-8"))
        .replace("__MAIL_UI__", (base / "mail.js").read_text(encoding="utf-8"))
        .replace("__ACTIVITY_UI__", (base / "activity.js").read_text(encoding="utf-8"))
        .replace("__CONVERSATION_UI__", (base / "conversation.js").read_text(encoding="utf-8"))
        .replace(
            "__SCRIPT__",
            (base / "assistant.js").read_text(encoding="utf-8").replace("__SESSION_TOKEN__", token),
        )
    )


class LocalBridge:
    def __init__(self, controller, place):
        self._c = controller
        self._place = place
        self._token = secrets.token_hex(32)
        self._w = None
        self._loop = asyncio.new_event_loop()
        self._ready = Event()
        self._lock = Lock()
        self._closed = False
        self._thread = Thread(target=self._run, name="assistant-services")
        self._thread.start()
        self._ready.wait()

    def _run(self):
        loop = self._loop
        asyncio.set_event_loop(loop)
        def unhandled(current_loop, context):
            exc = context.get("exception")
            monitor = self._c.faults
            if isinstance(exc, Exception) and context.get("future") is not monitor.task and not self._closed:
                monitor.notice("后台协程", exc)
            current_loop.default_exception_handler(context)
        loop.set_exception_handler(unhandled)
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            remaining = asyncio.all_tasks(loop)
            for task in remaining:
                task.cancel()
            loop.run_until_complete(asyncio.gather(*remaining, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor(timeout=6))
            loop.close()

    def _submit(self, coroutine):
        if self._closed:
            coroutine.close()
            raise ValueError("助手已关闭。")
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    async def _layout(self, action):
        current = self._c.prefs.get("mode", "full")
        corner = self._c.prefs.get("corner", "br")
        if action == "minimize":
            self._place(self._w, "minimize")
            return current
        if action == "toggle":
            mode = "full" if current == "dock" else "dock"
        elif action == "snap":
            if current != "dock":
                return current
            mode = "dock"
        else:
            raise ValueError("不支持的窗口操作。")
        actual = self._place(self._w, mode, preferred=corner) or corner
        if mode != current or actual != corner:
            self._c.settings(mode=mode, corner=actual)
        return mode

    def call(self, token, name, data=None):
        # 未将工具挂到 HTTP 或模型 RPC。外部页面即使能加载也没有本次启动凭证。
        if not isinstance(token, str) or not hmac.compare_digest(self._token, token):
            return {"ok": False, "error": "此页面没有本机操作权限。"}
        try:
            import webview

            data = data or {}
            if not isinstance(data, dict):
                raise ValueError("请求参数格式错误。")
            w = self._w
            if name in (
                "pick_file",
                "pick_save",
                "pick_models",
                "pick_task_file",
                "pick_ics",
                "pick_delivery",
            ):
                mode = {
                    "pick_file": webview.FileDialog.OPEN,
                    "pick_save": webview.FileDialog.SAVE,
                    "pick_models": webview.FileDialog.FOLDER,
                    "pick_task_file": webview.FileDialog.OPEN,
                    "pick_delivery": webview.FileDialog.OPEN,
                    "pick_ics": webview.FileDialog.SAVE,
                }[name]
                choices = (
                    {}
                    if name not in ("pick_save", "pick_ics")
                    else {
                        "save_filename": "事项.ics"
                        if name == "pick_ics"
                        else Path(data.get("filename") or "助手草稿.docx").name,
                        "file_types": ("日历 (*.ics)",) if name == "pick_ics" else ("所有文件 (*.*)",),
                    }
                )
                result = w.create_file_dialog(mode, allow_multiple=False, **choices)
                if not result:
                    return {"ok": True, "value": None}
                data = {**data, "path": result[0]}
                name = {
                    "pick_file": "open_picked",
                    "pick_save": "save_as",
                    "pick_models": "model_folder",
                    "pick_task_file": "task_file",
                    "pick_delivery": "delivery_pick",
                    "pick_ics": "ics_save",
                }[name]
            elif name == "window":
                return {"ok": True, "value": self._submit(self._layout(data["mode"]))}
            elif name == "quit":
                Thread(target=w.destroy, daemon=True).start()
                return {"ok": True, "value": None}
            elif name not in PUBLIC:
                raise ValueError("未提供这个本机动作。")
            value = self._submit(self._c.execute(name, data))
            return {"ok": True, "value": value}
        except CancelledError:
            return {"ok": False, "error": "操作已取消。"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:420] or type(exc).__name__}

    def _shutdown(self):
        with self._lock:
            if self._closed:
                return
            try:
                self._submit(self._c.stop())
            finally:
                self._closed = True
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._thread.join()


def run_window(controller, place, *, ready_callback=None):
    import webview

    bridge = LocalBridge(controller, place)
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    w = webview.create_window(
        "Cgent 桌面助手",
        html=html_page(bridge._token),
        js_api=bridge,
        width=1110,
        height=750,
        min_size=(365, 360),
        frameless=True,
        easy_drag=False,
        shadow=True,
        text_select=True,
        background_color="#f8f7f4",
    )
    bridge._w = w

    def show_selection(text):
        if bridge._closed:
            return
        w.restore()
        w.show()
        w.evaluate_js("window.cgentSelect(" + json.dumps(text) + ")")

    def loaded():
        if controller.shortcut is None:
            controller.install_shortcut(show_selection)
        p = controller.prefs
        try:
            place(w, p.get("mode", "full"), p.get("corner", "br"))
        except Exception:
            pass

    w.events.loaded += loaded
    w.events.closing += bridge._shutdown
    try:
        webview.start(
            (lambda: ready_callback(w, bridge)) if ready_callback else None,
            gui="edgechromium",
            debug=False,
            private_mode=True,
            icon=str(Path(__file__).resolve().parents[2] / "assets" / "cgent.ico"),
        )
    finally:
        if controller.shortcut:
            controller.shortcut.close()
        bridge._shutdown()
