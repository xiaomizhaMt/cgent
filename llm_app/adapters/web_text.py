"""有界的 HTML 文本提取；不执行脚本，也不加载页面资源。"""

import re
from html.parser import HTMLParser


class _TextParser(HTMLParser):
    _ignored = {"script", "style", "noscript", "svg", "nav", "header", "footer", "form", "template"}
    _blocks = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in self._ignored:
            self.hidden.append(tag)
        if tag in self._blocks and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.hidden:
            index = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
            del self.hidden[index:]
        if tag in self._blocks and not self.hidden:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def clean_text(text: str, limit: int, *, html: bool = False) -> str:
    if html:
        parser = _TextParser()
        parser.feed(text)
        text = " ".join(parser.parts)
    text = "".join(char for char in text if char.isprintable() or char.isspace())
    return re.sub(r"\s+", " ", text).strip()[:limit]
