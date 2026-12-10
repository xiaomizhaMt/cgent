"""电脑助手入口。双击项目中的启动脚本或在项目 Python 环境运行此文件。"""

import argparse
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地电脑助手")
    parser.add_argument("--demo", action="store_true", help="使用模拟 QQ，不连接或发送真实 QQ 消息")
    parser.add_argument("--no-qq", action="store_true", help="只启动模型与本地桌面工具")
    args = parser.parse_args(argv)
    import config
    from llm_app.adapters.instance_lock import InstanceLock
    from llm_app.adapters.window_position import place
    from llm_app.desktop_controller import Controller
    from llm_app.presentation.desktop_host import run_window

    with InstanceLock(config.PROJECT_DIR, "desktop"):
        run_window(Controller(config, demo=args.demo, no_qq=args.no_qq), place)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if sys.stderr is not None:
            print(f"电脑助手未能启动 · {exc}", file=sys.stderr)
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, str(exc)[:900], "电脑助手", 0x30)
        sys.exit(1)
