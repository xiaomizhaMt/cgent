"""识别本机找文件的意图。明确的文件请求不走互联网搜索。"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class FileQuery:
    query: str
    scope: str = "common"
    read: bool = False
    edit: bool = False
    summarize: bool = False


def file_query(text: str) -> FileQuery | None:
    s = text.strip()
    if re.match(r"^/find(?:\s|$)", s, re.I):
        return FileQuery(s[5:].strip())
    s = re.sub(r"^(?:我想|请(?:你)?|能不能|能否|可以)?\s*(?:帮我|帮忙|替我|给我)?\s*", "", s)
    where = r"(?:当前项目|工作目录|个人目录|全盘|整个电脑|所有磁盘|桌面|下载(?:目录)?|文档(?:目录)?|[a-zA-Z]\s*盘)"
    m = re.fullmatch(
        rf"(?:在\s*({where})(?:里|中|上)?\s*)?(找一下|找找|找|搜索|查找|搜一下|搜|读取|读一下|读|打开|编辑|查看|看一下|看看|总结|概括)\s*(.+)",
        s,
    )
    if not m:
        return None
    area, verb, rest = m.groups()
    rest = rest.strip(" 。？！?!")
    if rest in {
        "文件夹",
        "文件",
        "网页",
        "电脑窗口",
        "这个文件",
        "当前文件",
        "这份文档",
        "这个文档",
        "这份文件",
    } or rest.startswith(("网页 ", "网址 ", "http://", "https://")):
        return None
    scoped = re.match(rf"^(?:我)?({where})(?:上|里|中)?(?:的)?\s*(.+)$", rest)
    if scoped and not area:
        area, rest = scoped.groups()
    # “搜索天气”仍然交给原联网流程。带文件扩展名、文件措辞、明确地点或“帮我找”才在本机查。
    file_hint = re.search(r"本地|文件|文档|报告|笔记|计划书|表格|\.[a-zA-Z0-9]{1,8}(?:[」”\"']|$)", rest)
    if not (area or file_hint or verb in {"找", "找一下", "找找", "查找"}):
        return None
    rest = re.sub(
        r"^(?:我(?:的)?|本地的?|电脑(?:里|上|中)?的?|一(?:份|个)|名(?:称)?为|叫做?|文件名(?:包含|是)|文件(?:名)?[：:]\s*)+",
        "",
        rest,
    ).strip()
    rest = re.sub(r"(?:的)?(?:这个|那个|这份|那份)?(?:本地)?(?:文件|文档)$", "", rest).strip()
    rest = rest.strip(" \t\r\n「」“”\"'")
    scope = {
        "桌面": "desktop",
        "当前项目": "project",
        "工作目录": "selected",
        "个人目录": "home",
        "全盘": "all",
        "整个电脑": "all",
        "所有磁盘": "all",
    }.get(area, "common")
    if area:
        if area.startswith("下载"):
            scope = "downloads"
        elif area.startswith("文档"):
            scope = "documents"
        elif re.fullmatch(r"[a-zA-Z]\s*盘", area):
            scope = "drive:" + area[0].upper()
    return FileQuery(
        rest,
        scope,
        verb in {"打开", "读取", "读一下", "读", "编辑", "查看", "看一下", "看看", "总结", "概括"},
        verb == "编辑",
        verb in {"总结", "概括"},
    )


def explicit_path(text):
    m = re.fullmatch(
        r"(?:请|请帮我|帮我)?\s*(?:读取|读一下|打开|编辑|总结|概括|看看|查看)\s*(?:文件\s*)?[“「\x22']?([A-Za-z]:[\\/][^\r\n\x22”」]+?)[”」\x22']?",
        text.strip(),
    )
    return m[1].strip() if m else None
