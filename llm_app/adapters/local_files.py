"""本地文件工具。浏览范围由用户选择；原件写回前检查内容指纹。"""

import difflib
import hashlib
import os
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.table import Table

TEXT = frozenset(
    ".txt .md .py .js .ts .tsx .jsx .json .jsonl .csv .xml .html .css .log .yml .yaml .ini .toml .sql .ps1 .bat .cmd .c .cpp .h .java .rs .go .sh .tex .rst .env .conf".split()
)
MAX_TEXT, MAX_WORD = 2_000_000, 12_000_000


@dataclass(frozen=True)
class FileText:
    path: Path
    digest: str
    text: str
    encoding: str
    newline: str
    paragraphs: tuple[str, ...] = ()


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _word(data):
    with ZipFile(BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > 48_000_000:
            raise ValueError("Word 文件解压后过大。")
    return Document(BytesIO(data))


def _read(path, maximum):
    with path.open("rb") as f:
        raw = f.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("文件超出本版的编辑上限（文本 2 MB，Word 12 MB）。")
    return raw


class LocalFiles:
    def __init__(self):
        self.root = None

    def select(self, folder):
        path = Path(folder).resolve(strict=True)
        if not path.is_dir():
            raise ValueError("请选择文件夹。")
        self.root = path
        return self.listing("")

    def resolve(self, relative):
        if self.root is None:
            raise ValueError("请先选择本地文件夹。")
        rel = Path(relative)
        if rel.is_absolute() or rel.drive or ":" in str(rel) or ".." in rel.parts:
            raise ValueError("请在选定文件夹内操作。")
        path = (self.root / rel).resolve(strict=True)
        if not path.is_relative_to(self.root):
            raise ValueError("目标位于所选文件夹之外。")
        return path

    def listing(self, relative="", offset=0):
        folder = self.resolve(relative)
        if not folder.is_dir():
            raise ValueError("目标不是文件夹。")
        items = sorted(folder.iterdir(), key=lambda x: (not x.is_dir(), x.name.casefold()))
        offset = max(0, int(offset))
        entries = [
            {
                "name": p.name,
                "dir": p.is_dir(),
                "path": str(p.relative_to(self.root)),
                "editable": p.suffix.lower() in TEXT or p.suffix.lower() == ".docx" or not p.suffix,
            }
            for p in items[offset : offset + 150]
        ]
        return dict(
            root=str(self.root),
            folder=str(folder.relative_to(self.root)),
            entries=entries,
            offset=offset,
            total=len(items),
        )

    @staticmethod
    def open(path):
        path = Path(path).resolve(strict=True)
        ext = path.suffix.lower()
        if ext == ".docx":
            raw = _read(path, MAX_WORD)
            doc = _word(raw)
            lines = []
            for element in doc.iter_inner_content():
                if isinstance(element, Table):
                    lines.extend(" | ".join(c.text for c in row.cells) for row in element.rows)
                else:
                    lines.append(element.text)
            return FileText(
                path, _hash(raw), "\n".join(lines), "docx", "", tuple(p.text for p in doc.paragraphs)
            )
        if ext and ext not in TEXT:
            raise ValueError("这个文件类型可浏览，暂不支持编辑。")
        raw = _read(path, MAX_TEXT)
        enc = (
            "utf-8-sig"
            if raw.startswith(b"\xef\xbb\xbf")
            else "utf-16-le"
            if raw.startswith(b"\xff\xfe")
            else "utf-16-be"
            if raw.startswith(b"\xfe\xff")
            else "utf-8"
        )
        try:
            content = raw.decode(enc)
        except UnicodeDecodeError:
            enc, content = "gb18030", raw.decode("gb18030")
        if enc.startswith("utf-16"):
            content = content.removeprefix("\ufeff")
        if "\0" in content:
            raise ValueError("此文件含二进制数据，已停止读取。")
        newline = "\r\n" if "\r\n" in content else "\r" if "\r" in content else "\n"
        return FileText(path, _hash(raw), content.replace("\r\n", "\n").replace("\r", "\n"), enc, newline)

    @staticmethod
    def diff(before, after):
        lines = difflib.unified_diff(
            before.splitlines(True), after.splitlines(True), fromfile="原文", tofile="修改后", n=2
        )
        import itertools

        preview = "".join(line if line.endswith("\n") else line + "\n" for line in itertools.islice(lines, 140))
        if len(preview) > 12000 or next(lines, None) is not None:
            return preview[:12000] + "\n…差异过长，只展示前一部分。"
        return preview or "内容未改变"

    @staticmethod
    def save(edit, dest, new_text, *, overwrite=False, paragraph=None):
        dest = Path(dest).absolute()
        if not isinstance(new_text, str) or len(new_text) > MAX_TEXT:
            raise ValueError("编辑内容太长。")
        if overwrite and (not edit or dest.resolve() != edit.path or dest.is_symlink()):
            raise ValueError("只能回写当前打开的原件。")
        word = dest.suffix.lower() == ".docx"
        if not word and dest.suffix and dest.suffix.lower() not in TEXT:
            raise ValueError("不支持此保存格式。")
        original = None
        if edit and (overwrite or paragraph is not None):
            original = _read(edit.path, MAX_WORD if edit.encoding == "docx" else MAX_TEXT)
            if _hash(original) != edit.digest:
                raise ValueError("原文件已在别处修改，请重新打开后再编辑。")
        if word:
            if paragraph is not None:
                if not edit or edit.encoding != "docx" or not 0 <= paragraph < len(edit.paragraphs):
                    raise ValueError("请选择有效的正文段落。")
                doc = _word(original)
                doc.paragraphs[paragraph].text = new_text
            else:
                if overwrite:
                    raise ValueError("已有 Word 原件必须选择具体段落才能写回。")
                doc = Document()
                for line in new_text.splitlines() or [""]:
                    doc.add_paragraph(line)
            buf = BytesIO()
            doc.save(buf)
            data = buf.getvalue()
        else:
            enc, nl = (edit.encoding, edit.newline) if edit and edit.encoding != "docx" else ("utf-8", "\n")
            data = new_text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", nl).encode(enc)
            if enc == "utf-16-le":
                data = b"\xff\xfe" + data
            if enc == "utf-16-be":
                data = b"\xfe\xff" + data
        if not overwrite:
            with dest.open("xb") as f:
                try:
                    f.write(data)
                except OSError:
                    f.close()
                    dest.unlink(missing_ok=True)
                    raise
        else:
            fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".assistant-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                if _hash(_read(dest, MAX_WORD if word else MAX_TEXT)) != edit.digest:
                    raise ValueError("保存前检测到原件变化，已取消。")
                os.replace(tmp, dest)
            finally:
                Path(tmp).unlink(missing_ok=True)
        return str(dest)
