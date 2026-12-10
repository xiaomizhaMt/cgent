"""两个终端入口共用的事件循环桥接器，只负责输入与线程生命周期。"""

import asyncio
import threading
from concurrent.futures import CancelledError
from ..contracts import ConsoleRuntime, ModelError, SearchError


def run_console(runtime: ConsoleRuntime, handle_line, *, prompt, intro, log=print, read_line=None):
    read_line = read_line or input
    loop = asyncio.new_event_loop()

    def loop_thread():
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor(timeout=5))
            loop.close()

    thread = threading.Thread(target=loop_thread, name="llm-console-loop", daemon=True)
    thread.start()
    running = asyncio.run_coroutine_threadsafe(runtime.run(), loop)
    readiness = asyncio.run_coroutine_threadsafe(runtime.wait_ready(), loop)
    command = None
    try:
        while not readiness.done():
            if running.done():
                running.result()
                return
            try:
                readiness.result(timeout=0.1)
            except TimeoutError:
                if readiness.done():
                    raise
        readiness.result()
        if running.done():
            running.result()
            return
        log(intro)
        while not running.done():
            line = read_line(prompt)
            command = asyncio.run_coroutine_threadsafe(handle_line(line), loop)
            try:
                while True:
                    try:
                        keep_running = command.result(timeout=0.2)
                        break
                    except TimeoutError:
                        if command.done():
                            raise  # 区分“等待超时”和业务函数真正抛出的 TimeoutError。
                        if running.done():
                            running.result()
                            keep_running = False
                            break
                if not keep_running:
                    break
            except (ValueError, ModelError, SearchError) as exc:
                log(f"本轮未完成：{exc}")
            except CancelledError:
                log("本轮已取消。")
        if running.done():
            running.result()
    except (KeyboardInterrupt, EOFError):
        log("\n正在停止当前进程组……")
    finally:
        readiness.cancel()
        if command is not None and not command.done():
            command.cancel()
        loop.call_soon_threadsafe(runtime.request_stop)
        try:
            running.result(timeout=20)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=8)
        if thread.is_alive():
            raise RuntimeError("后台任务未能按时结束，请检查当前终端的退出日志。")
