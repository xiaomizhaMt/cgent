"""离线渲染模型正文。禁用原生 HTML、外部资源和可执行链接。"""

from functools import lru_cache
from html import escape
import re
from xml.etree import ElementTree as ET


MATH_TAGS = {"math", "mrow", "mi", "mn", "mo", "ms", "mtext", "mfrac", "msup", "msub", "msubsup",
             "msqrt", "mroot", "mstyle", "menclose", "munder", "mover", "munderover", "mspace",
             "mtable", "mtr", "mtd", "mpadded", "mphantom", "mmultiscripts", "mprescripts", "none"}


def _math(value, options):
    if len(value) > 1200 or value.count("{") > 80:
        return escape(value)
    from latex2mathml.converter import convert
    try:
        root = ET.fromstring(convert(value, display="block" if options["display_mode"] else "inline"))
        for node in root.iter():
            node.tag = node.tag.rsplit("}", 1)[-1]
            if node.tag not in MATH_TAGS:
                return escape(value)
            node.attrib = {k: v for k, v in node.attrib.items() if k in
                           {"display", "displaystyle", "stretchy", "mathvariant", "accent", "linethickness", "columnalign"}}
        return ET.tostring(root, encoding="unicode", short_empty_elements=False)
    except Exception:
        return escape(value)


@lru_cache(maxsize=1)
def _formatter():
    from pygments.formatters import HtmlFormatter
    return HtmlFormatter(nowrap=True)


def _code(text, name, attrs):
    if not name or len(text) > 40000 or not re.fullmatch(r"[\w+.-]{1,32}", name):
        return escape(text)
    from pygments import highlight
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound
    try:
        lexer = get_lexer_by_name(name, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return escape(text)
    return highlight(text, lexer, _formatter())


def _bracket_math(state, silent):
    # 在 Markdown 的转义规则前处理 LaTeX 分隔符，保留代码块里的反斜杠。
    start = state.pos
    opener = state.src[start:start+2]
    if opener not in (r"\(", r"\["):
        return False
    display = opener == r"\["
    end = state.src.find(r"\]" if display else r"\)", start + 2, state.posMax)
    if end < 0:
        return False
    if not silent:
        token = state.push("math_inline_double" if display else "math_inline", "math", 0)
        token.content = state.src[start+2:end]
    state.pos = end + 2
    return True


@lru_cache(maxsize=1)
def _parser():
    from markdown_it import MarkdownIt
    from mdit_py_plugins.dollarmath import dollarmath_plugin

    md = MarkdownIt("commonmark", {"html": False, "highlight": _code, "breaks": True})
    md.enable(["table", "strikethrough"])
    md.use(dollarmath_plugin, renderer=_math, allow_labels=False, double_inline=True)
    md.inline.ruler.before("escape", "bracket_math", _bracket_math)

    def link_open(tokens, index, options, env):
        token = tokens[index]
        href = token.attrGet("href") or ""
        if not re.match(r"^https?://", href, re.I):
            return "<a>"
        return '<a target="_blank" rel="noopener noreferrer" href="' + escape(href, quote=True) + '">'

    md.renderer.rules["link_open"] = link_open
    md.renderer.rules["image"] = lambda tokens, i, opts, env: escape(tokens[i].content or "图片")

    def cell(tokens, index, options, env):
        token = tokens[index]
        alignment = token.attrs.get("style", "").removeprefix("text-align:")
        cls = f' class="align-{alignment}"' if alignment in {"center", "right"} else ""
        return f"<{token.tag}{cls}>"

    md.renderer.rules["th_open"] = md.renderer.rules["td_open"] = cell
    return md


def render_answers(rows):
    if not isinstance(rows, list) or len(rows) > 12:
        raise ValueError("一次最多排版 12 条回复。")
    result = {}
    for entry in rows:
        if type(entry.get("id")) is not int or not isinstance(entry.get("text"), str):
            raise ValueError("无效的排版请求。")
        text = entry["text"]
        if len(text) <= 120000:
            result[str(entry["id"])] = _parser().render(text)
    return result
