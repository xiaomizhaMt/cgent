"""电脑助手入口。双击项目中的启动脚本或在项目 Python 环境运行此文件。"""

import argparse
import sys
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地电脑助手")
    parser.add_argument("--demo", action="store_true", help="使用模拟 QQ，不连接或发送真实 QQ 消息")
    parser.add_argument("--no-qq", action="store_true", help="只启动模型与本地桌面工具")
    args = parser.parse_args(argv)
    from llm_app.adapters.instance_lock import InstanceLock
    from llm_app.adapters.source_history import SourceHistory

    project = Path(__file__).resolve().parent
    with InstanceLock(project, "desktop"):
        history = SourceHistory(project, project / ".assistant-runtime")
        trials = history.begin_boot()
        try:
            import config
            from llm_app.adapters.window_position import place
            from llm_app.desktop_controller import Controller
            from llm_app.presentation.desktop_host import run_window

            app = Controller(config, demo=args.demo, no_qq=args.no_qq)
            app.faults.boot_cases = trials
            run_window(app, place)
        finally:
            # 导入失败、窗口未就绪或启动提前退出时，下一次打开可加载原源码。
            for case in trials:
                if case.state["stage"] == "booting":
                    case.rollback(project, "桌面未完成试启动")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        message = "电脑助手未能启动 · " + str(exc)[:900]
        archive = Path(__file__).resolve().parent / ".assistant-runtime" / "repairs"
        if archive.is_dir():
            message += f"\n源码修复档案位于 {archive}"
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "电脑助手", 0x30)
        sys.exit(1)
