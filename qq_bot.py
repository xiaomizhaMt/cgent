"""QQ/SnowLuma 组启动入口。此入口不会启动或停止独立的模型组。"""
import argparse
import sys
from llm_app.bootstrap import run_qq


def main(argv=None):
    parser = argparse.ArgumentParser(description="QQ/SnowLuma 组；配置文件为 config.py")
    parser.add_argument("--demo", action="store_true", help="模拟 QQ 消息，不启动 SnowLuma 或连接真实 QQ")
    parser.add_argument("--message", help="与 --demo 配合，处理一条模拟消息后退出")
    args = parser.parse_args(argv)
    if args.message is not None and not args.demo:
        parser.error("--message 仅用于 --demo")
    import config
    return run_qq(config, demo=args.demo, message=args.message)


if __name__ == "__main__":
    try:
        code = main()
    except (KeyboardInterrupt, EOFError):
        print("\nQQ 组已停止。")
        code = 0
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        print(f"无法启动 QQ 组：{exc}", file=sys.stderr)
        code = 1
    raise SystemExit(code)
