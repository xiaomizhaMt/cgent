"""通过 Windows 注册的 QQ 会话协议转交导航。只使用本机档案中的会话类型和号码。"""

import os

from ..contracts import qq_number


def conversation_uri(kind, target):
    number = qq_number(target)
    if kind == "private":
        return f"tencent://message/?uin={number}&Menu=yes"
    if kind == "group":
        return f"mqqapi://im/chat?chat_type=group&uin={number}&version=1&src_type=web"
    raise ValueError("这条记录没有可打开的 QQ 会话。")


def open_conversation(row):
    if row["channel"] != "QQ":
        raise ValueError("这条记录来自其他消息通道。")
    uri = conversation_uri(row["kind"], row["target"])
    if os.name != "nt":
        raise ValueError("打开 QQ 会话需要 Windows QQ 客户端。")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, uri.split(":", 1)[0]) as key:
            winreg.QueryValueEx(key, "URL Protocol")
        os.startfile(uri)
    except OSError as exc:
        raise ValueError("QQ 客户端未能接收会话链接，请检查 QQ 是否已安装并登录。") from exc
    return "已请求 QQ 打开对应会话，可按原文时间和引文定位消息。"
