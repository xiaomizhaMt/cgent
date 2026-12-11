"""SnowLuma 进程管理模块：通常由 qq_bot.py 负责一起启动和停止。

这个模块不登录 QQ，也不发送消息。它只负责启动已下载的接入程序。
真正的 QQ 通信由 onebot.py 通过 OneBot WebSocket 完成。
具体目录与管理地址由组装层注入；导入模块不启动任何程序。
"""

import asyncio
import ipaddress
import os
import re
import shutil
import subprocess
import sys
import threading
from urllib import error, request
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from .process_guard import ProcessGuard



# Windows 的 terminate() 会直接终止进程，不能让 Node 执行 SIGINT 清理逻辑。
# 因此给 Node 加一段“启动前执行”的小脚本：Python 关闭 stdin 管道时，
# Node 收到 EOF，主动触发 SnowLuma 已注册的 SIGINT 退出处理函数。
# --import 不改变 process.argv[1]，SnowLuma 仍能用 index.mjs 启动自己的 worker。
# worker 也会继承 --import，所以用 isMainThread 避免它们重复监听 stdin。
_EXIT_ON_PARENT_CLOSE = """
import { isMainThread } from 'node:worker_threads';
if (isMainThread) {
    process.stdin.resume();
    process.stdin.once('end', () => {
        // 防止异步退出处理一直等待；Windows 另有 Job Object 处理强制结束。
        setTimeout(() => process.exit(0), 8000).unref();
        if (process.listenerCount('SIGINT') > 0) process.emit('SIGINT');
        else process.exit(0);
    });
}
"""


def local_endpoint(url: str, schemes: tuple[str, ...]) -> tuple[str, int]:
    """本脚本管理的是本机程序，因此管理页面也应填写本机地址。"""
    parsed = urlsplit(url)
    host = parsed.hostname
    if parsed.scheme not in schemes or not host:
        raise ValueError("SnowLuma 管理页面地址格式不正确。")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("接口地址中不要包含凭据、查询参数或片段。")
    if host != "localhost":
        try:
            is_local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_local = False
        if not is_local:
            raise ValueError("SNOWLUMA_WEBUI_URL 应填写本机管理页面的地址。")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme in ("https", "wss") else 80
    if not 1 <= port <= 65535:
        raise ValueError("SnowLuma 管理端口必须为 1～65535。")
    return host, port


def announced_webui_url(line: str) -> str | None:
    """识别启动日志中的本机监听地址，不把 QQ 消息内容当作管理地址。

    只接受完整的 WebUI INFO/OK 日志、无凭据的本机 HTTP 首页；检测时仍需
    实际读取页面确认，单条日志本身不代表服务已经可用。
    """
    plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)
    match = re.fullmatch(
        r"\s*(?:\d{2}:\d{2}:\d{2}\s+)?(?:INFO|OK)\s+\[WebUI\]\s+listening\s+(https?://\S+)\s*",
        plain,
    )
    if match is None:
        return None
    try:
        parsed = urlsplit(match.group(1))
        if parsed.path not in ("", "/") or parsed.username is not None or parsed.password is not None:
            return None
        # 容器式通配监听地址不能作为访问地址，探测时转换到相应回环地址。
        host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(parsed.hostname, parsed.hostname)
        if host is None:
            return None
        authority = f"[{host}]" if ":" in host else host
        if parsed.port is not None:
            authority += f":{parsed.port}"
        url = urlunsplit((parsed.scheme, authority, parsed.path, parsed.query, parsed.fragment))
        local_endpoint(url, ("http", "https"))
        return url
    except (ValueError, TypeError):
        return None


async def port_is_open(host: str, port: int) -> bool:
    """只探测 TCP 端口，不读取 QQ 消息，不发送 OneBot 动作。"""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1)
    except (OSError, TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True


async def probe_webui(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    """实际读取公开首页；TCP 可连接并不能说明 Node 正在处理 HTTP 请求。"""
    def check():
        # 直连本机，不经过系统代理；只读登录首页，不带口令或登录会话。
        class NoRedirect(request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None  # 未知端口即使返回跳转，也不跟随到其他站点。
        opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
        try:
            with opener.open(url, timeout=timeout) as response:
                content = response.read(65536)
                if response.status != 200:
                    return False, f"HTTP {response.status}"
                if b"SnowLuma" not in content or b"<html" not in content.lower():
                    return False, "首页不是可识别的 SnowLuma 页面"
                return True, "管理页面已正常响应"
        except error.HTTPError as exc:
            return False, f"HTTP {exc.code}"
        except (TimeoutError, error.URLError, OSError):
            return False, "管理页面无法连接或响应超时"
    return await asyncio.to_thread(check)


class SnowLumaProcess:
    """只保存本次启动的 Popen 句柄，不按进程名批量结束 Node 或 QQ。"""

    def __init__(self, directory: Path, webui_url: str, log=print, *, startup_timeout=30, autoload=None):
        self.directory = Path(directory).resolve()
        self.webui_url = webui_url
        self._configured_webui_url = webui_url
        self.log = log
        self._process = None
        self._output_thread = None
        self._guard = None
        self.startup_timeout = startup_timeout
        self.autoload = autoload
        self.reused_port = False
        self._webui_endpoint = local_endpoint(webui_url, ("http", "https"))
        self._announced_url = None
        self._starting = False

    @property
    def status(self):
        if self._process is not None:
            code = self._process.poll()
            return f"本次启动 PID={self._process.pid}，管理页面={self.webui_url}" if code is None else f"已退出，代码={code}"
        return f"复用已有管理页面：{self.webui_url}" if self.reused_port else "未启动"

    @property
    def owns_running_process(self):
        return self._process is not None and self._process.poll() is None

    def _handle_output(self, line, process):
        """在事件循环内更新状态，输出线程只负责读取管道。"""
        self.log(line)
        if not self._starting or process is not self._process or self._announced_url is not None:
            return
        actual_url = announced_webui_url(line)
        if actual_url is None:
            return
        self._announced_url = actual_url
        if actual_url != self.webui_url:
            self.log(f"[SnowLuma] 已检测到实际管理地址：{actual_url}；启动检测将使用此地址。")
        self.webui_url = actual_url
        self._webui_endpoint = local_endpoint(actual_url, ("http", "https"))

    def _relay_output(self, stream, loop, process):
        """专用线程读取子进程管道，再让事件循环把每一行显示到本机终端。"""
        try:
            # readline 会等待一行输出，不能在事件循环线程直接调用它，
            # 否则等待日志时，QQ 收发和 /quit 等命令也会被阻塞。
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                try:
                    loop.call_soon_threadsafe(self._handle_output, line, process)
                except RuntimeError:
                    break  # 终端退出、事件循环已关闭时停止转发。
        finally:
            stream.close()

    async def _finish_output(self):
        """等待子进程关闭输出管道，并给最后几行日志留出显示机会。"""
        thread = self._output_thread
        if thread is None:
            return
        deadline = asyncio.get_running_loop().time() + 2
        # 异步等待，不在事件循环中直接 thread.join()，否则排队的日志无法显示。
        while thread.is_alive() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        if not thread.is_alive():
            self._output_thread = None
        # call_soon_threadsafe 安排的最后一次输出也需要事件循环执行。
        await asyncio.sleep(0)

    async def start(self, stop_event=None):
        """使用包内 Node；Lite 包没有 Node 时才从系统 PATH 查找。"""
        if stop_event is not None and stop_event.is_set():
            return False
        if self._process is not None and self._process.poll() is None:
            return True

        self.webui_url = self._configured_webui_url
        self._webui_endpoint = local_endpoint(self.webui_url, ("http", "https"))
        self._announced_url = None
        self.reused_port = False
        host, port = self._webui_endpoint
        if await port_is_open(host, port):
            healthy, reason = await probe_webui(self.webui_url)
            if not healthy:
                raise RuntimeError(
                    f"管理端口 {port} 被占用，但网页不可用：{reason}。"
                    "请先停止占用该端口的旧 SnowLuma 实例，再重新运行 QQ 组。"
                )
            self.reused_port = True
            self.log(f"[SnowLuma] 复用已有管理页面，HTTP 检查正常；本次未启动新进程。")
            self.log("[SnowLuma] 已有实例不会在本终端重新输出初始口令。")
            return True

        entry = self.directory / "index.mjs"
        checker = self.directory / "check-node-version.cjs"
        if not entry.is_file() or not checker.is_file():
            raise FileNotFoundError(f"SnowLuma 文件不完整，请检查 SNOWLUMA_DIR：{self.directory}")
        bundled_node = self.directory / ("node.exe" if sys.platform == "win32" else "node")
        node = str(bundled_node) if bundled_node.is_file() else shutil.which("node")
        if not node:
            raise RuntimeError("找不到 Node.js；请使用 SnowLuma 完整版或安装兼容的 Node.js。")

        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        # 只运行发行包的版本检查脚本，不运行安装命令、不修改 Conda 环境。
        check = subprocess.run(
            [node, str(checker)], cwd=self.directory, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, creationflags=flags,
        )
        if check.returncode:
            raise RuntimeError("Node.js 版本检查失败：" + (check.stderr or check.stdout)[-500:])
        if stop_event is not None and stop_event.is_set():
            return False

        # 参数列表 + shell=False（默认值）能正确处理路径中的空格，不拼接 shell 命令。
        # cwd 必须是 SnowLuma 目录，否则它的配置、数据和相对路径可能落到 llm 根目录。
        # Windows 下隐藏子进程直接继承控制台句柄时，stdout/stderr 可能不可见。
        # 显式建立输出管道，再由 Python 转发到 VS Code，才能显示初始登录口令。
        # 标准错误并入同一管道，防止遗漏诊断；内容只转发，不另存到项目日志文件。
        # 不调用带 pause 的 launcher.bat，以便 Python 直接管理真正的 Node 进程。
        preload = "data:text/javascript," + quote(_EXIT_ON_PARENT_CLOSE, safe="")
        self._process = subprocess.Popen(
            [node, "--import", preload, str(entry)], cwd=self.directory,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags,
            env=None if self.autoload is None else {**os.environ, "SNOWLUMA_HOOK_AUTOLOAD": "1" if self.autoload else "0"},
        )
        try:
            self._guard = ProcessGuard()
            self._guard.attach(self._process.pid)
        except BaseException:
            await self.close()
            raise
        self._output_thread = threading.Thread(
            target=self._relay_output,
            args=(self._process.stdout, asyncio.get_running_loop(), self._process),
            name=f"snowluma-output-{self._process.pid}", daemon=True,
        )
        self._starting = True
        self._output_thread.start()
        self.reused_port = False
        self.log(f"[SnowLuma] 进程已启动，PID={self._process.pid}；正在等待管理页面就绪。")
        self.log("[SnowLuma] 首次初始化/未完成改密时，请查看 initial credentials 的 password= 值；已改密则使用自己的管理密码。")
        deadline = asyncio.get_running_loop().time() + self.startup_timeout
        reason = "尚未收到本次进程的 WebUI listening 地址"
        try:
            while asyncio.get_running_loop().time() < deadline:
                if stop_event is not None and stop_event.is_set():
                    await self.close()
                    return False
                if self._process.poll() is not None:
                    raise RuntimeError(f"SnowLuma 启动后退出，代码={self._process.returncode}；请查看上方日志。")
                # SnowLuma 会跳过占用或被 Windows 保留的端口，实际端口可能与配置不同。
                # 等待自己启动的进程报告地址，避免误把旧端口上的其他服务当作启动成功。
                if self._announced_url is not None:
                    healthy, reason = await probe_webui(self.webui_url)
                    if healthy:
                        self.log(f"[SnowLuma] 管理页面已就绪：{self.webui_url}")
                        return True
                await asyncio.sleep(0.1)
            raise RuntimeError(f"SnowLuma 启动超时：{self.webui_url} 未就绪（{reason}）；请查看本终端日志。")
        except BaseException:
            await self.close()
            raise
        finally:
            self._starting = False

    async def watch(self, stop_event: asyncio.Event):
        """自己启动的接入进程意外退出时，通知主程序停止，不悄悄无限重启。"""
        if self._process is None:
            return
        while not stop_event.is_set():
            code = self._process.poll()
            if code is not None:
                self.log(f"[SnowLuma] 进程已退出，代码={code}。请查看日志后重新运行。")
                stop_event.set()
                return
            await asyncio.sleep(0.5)

    async def _wait_exit(self, timeout: float) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        while self._process.poll() is None:
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.1)
        return True

    async def close(self):
        """退出时清理自己启动的 SnowLuma；复用已有接口时不结束其进程。"""
        if self._process is None:
            await self._finish_output()
            return
        try:
            if self._process.stdin is not None:
                # EOF -> 上方 Node 预加载脚本 -> SnowLuma 的 SIGINT 清理函数。
                try:
                    self._process.stdin.close()
                except OSError:
                    pass
            if not await self._wait_exit(8):
                self.log("[SnowLuma] 正常退出等待超时，终止本次启动的进程。")
                try:
                    self._process.terminate()
                except ProcessLookupError:
                    pass
                if not await self._wait_exit(2):
                    self._process.kill()
                    if not await self._wait_exit(2):
                        raise RuntimeError("SnowLuma 进程尚未退出，请检查本机进程状态。")
        finally:
            # 即使正常退出过程被取消，也关闭 Job；Windows 会结束本次加入的进程。
            if self._guard is not None:
                self._guard.close()
                self._guard = None
            if self._process.poll() is None:
                await self._wait_exit(2)
            if self._process.poll() is not None:
                self._process = None
                await self._finish_output()
