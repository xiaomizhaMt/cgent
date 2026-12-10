"""模型组启动入口。配置统一放在 config.py，具体实现位于 llm_app。"""
import argparse
import sys
from llm_app.bootstrap import run_chat


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地模型与终端聊天；配置文件为 config.py")
    parser.parse_args(argv)
    import config
    return run_chat(config)


if __name__ == "__main__":
    try:
        code = main()
    except (KeyboardInterrupt, EOFError):
        print("\n模型组已停止。")
        code = 0
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        print(f"无法启动模型组：{exc}", file=sys.stderr)
        code = 1
    raise SystemExit(code)
