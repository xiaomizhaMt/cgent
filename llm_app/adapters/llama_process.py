"""跟踪本实例创建的 llama.cpp 子进程，包括取消恰好发生在启动期间的情况。"""

import asyncio
import subprocess

from .process_guard import ProcessGuard


async def finish_cleanup(coro):
    task = asyncio.create_task(coro)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError


class LlamaProcess:
    def __init__(self):
        self.child = None
        self.guard = None
        self.merged = False

    async def start(self, command, cwd, *, merged=False):
        self.merged = merged
        spawn = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT if merged else asyncio.subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        )
        try:
            self.child = await asyncio.shield(spawn)
            self.guard = ProcessGuard()
            self.guard.attach(self.child.pid)
            return self.child
        except BaseException:

            async def recover():
                try:
                    self.child = await spawn
                finally:
                    await self.close()

            await finish_cleanup(recover())
            raise

    async def close(self):
        child = self.child
        try:
            if child is not None:
                if child.returncode is None:
                    try:
                        child.terminate()
                    except ProcessLookupError:
                        pass
                # 服务日志由独立读取任务排空。单轮子进程取消后要读完剩余管道才能可靠退出。
                finished = child.wait if self.merged else child.communicate
                try:
                    await asyncio.wait_for(finished(), 5)
                except TimeoutError:
                    if child.returncode is None:
                        try:
                            child.kill()
                        except ProcessLookupError:
                            pass
                    await finished()
        finally:
            if self.guard is not None:
                self.guard.close()
            self.child = self.guard = None
