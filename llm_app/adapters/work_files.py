"""只在用户的工作计划中读取有限的相关材料，复用原本的文件搜索边界。"""

import asyncio
from collections import Counter
import re
from zipfile import ZipFile
from xml.etree import ElementTree

from ..memory_text import SECRET
from .file_finder import FileFinder
from .local_files import LocalFiles

DOCUMENTS = {".docx", ".pptx", ".pdf", ".txt", ".md", ".tex", ".rst", ".csv"}
CODE = {".py", ".java", ".c", ".cpp", ".h", ".js", ".ts", ".go", ".rs", ".sql"}
READABLE = DOCUMENTS | CODE


def _read(path):
    if path.stat().st_size > 16_000_000:
        raise ValueError("文件过大")
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        pdf = PdfReader(path)
        parts = []
        length = 0
        for n, page in enumerate(pdf.pages, 1):
            if n > 12 or length > 9000:
                break
            part = f"第{n}页 " + (page.extract_text() or "")[:2500]
            parts.append(part)
            length += len(part)
        return "\n".join(parts)
    if ext == ".pptx":
        with ZipFile(path) as doc:
            pages = [p for p in doc.infolist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", p.filename)]
            pages.sort(key=lambda p: int(re.search(r"\d+", p.filename)[0]))
            texts = []
            for i, item in enumerate(pages[:24], 1):
                if item.file_size <= 1_000_000:
                    root = ElementTree.fromstring(doc.read(item))
                    texts.append(f"第{i}页 " + " ".join(n.text or "" for n in root.iterfind(".//{*}t"))[:800])
            return "\n".join(texts)
    return LocalFiles.open(path).text


async def related_files(tools, keywords):
    if not keywords:
        return [], False
    # 计划里的临时候选不会覆盖对话里已展示的文件编号。
    finder = FileFinder(tools.finder.roots, max_entries=35000, timeout=2.0, limit=12)
    result = await finder.scan(keywords[:3], selected=tools.files.root)
    partial = result.partial or bool(result.unreadable)
    matches = Counter()
    chosen = {}
    for group in result.groups:
        for hit in group:
            path = hit.path
            if path.suffix.lower() not in READABLE or SECRET.search(path.name):
                continue
            if re.search(r"password|credential|secret|private.key|密钥|密码|口令|令牌", path.name, re.I):
                continue
            matches[path] += 1
            chosen[path] = hit
    sources = []
    ranked = sorted(chosen, key=lambda p: (-matches[p], p.suffix.lower() not in DOCUMENTS, len(p.name)))
    for path in ranked[:6]:
        try:
            # 在实际读取之前复核一次位置，避免等待其他文件时发生替换。
            candidate = chosen[path].resolve(readable=False)
            content = await asyncio.to_thread(_read, candidate)
            if content.strip() and not SECRET.search(content):
                excerpt = content if len(content) <= 2000 else content[:1400] + "\n…节选…\n" + content[-550:]
                sources.append(dict(file=path.name, text=excerpt))
        except Exception:
            partial = True
        if len(sources) == 4:
            break
    return sources, partial
