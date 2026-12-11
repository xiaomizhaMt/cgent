"""将模型给出的文本替换约束到堆栈中的原函数，不扩大该函数的执行权限。"""

import ast
import re

from .adapters.source_history import PROTECTED
from .repair_evidence import function_node

_BUILTINS = set(
    """abs all any bool dict divmod enumerate float int isinstance len list max min range
reversed round set sorted str sum tuple zip ValueError TypeError IndexError KeyError""".split()
)
_METHODS = set(
    """get items keys values count index lower upper casefold strip lstrip rstrip split
splitlines rsplit join replace startswith endswith removeprefix removesuffix isdigit isalpha isalnum
isspace isidentifier total_seconds timestamp weekday date time isoformat strftime""".split()
)
_MODULE_CALLS = set(
    """math.ceil math.floor math.isfinite math.sqrt math.fsum math.trunc
datetime.fromtimestamp datetime.combine datetime.strptime re.fullmatch re.search re.match re.findall
re.split re.sub""".split()
)


def eligible(file, frame):
    return not PROTECTED.search(file) and not re.search(
        r"allow|authori|secur|permission|password|credential|send|dispatch|confirm|redact|sanitize|is_safe",
        frame["function"],
        re.I,
    )


def data_logic(node):
    if isinstance(node, ast.AsyncFunctionDef):
        raise ValueError("异步操作需要额外的副作用核验。")
    for part in ast.walk(ast.Module(body=node.body, type_ignores=[])):
        if isinstance(
            part,
            (
                ast.Import,
                ast.ImportFrom,
                ast.Global,
                ast.Nonlocal,
                ast.With,
                ast.Try,
                ast.TryStar,
                ast.FunctionDef,
                ast.ClassDef,
                ast.Lambda,
                ast.Delete,
                ast.Yield,
                ast.NamedExpr,
                ast.Assert,
            ),
        ):
            raise ValueError("补丁需要当前验证器之外的执行权限。")
        if isinstance(part, ast.Attribute) and (
            part.attr.startswith("_") or not isinstance(part.ctx, ast.Load)
        ):
            raise ValueError("补丁涉及对象内部状态。")
        if isinstance(part, ast.Name) and part.id.startswith("__"):
            raise ValueError("补丁涉及解释器内部状态。")
        if isinstance(part, ast.Subscript) and not isinstance(part.ctx, ast.Load):
            raise ValueError("补丁会修改输入对象。")
        if isinstance(part, ast.Call):
            fn = part.func
            if isinstance(fn, ast.Name) and fn.id in _BUILTINS:
                continue
            if isinstance(fn, ast.Attribute) and (fn.attr in _METHODS or ast.unparse(fn) in _MODULE_CALLS):
                continue
            raise ValueError(f"验证器无法核验调用 {ast.unparse(fn)[:65]} 的副作用。")


def candidate(relative, raw, frame, proposal):
    if not eligible(relative, frame):
        raise ValueError("该模块管理外部操作或修复权限，已记录诊断供人工处理。")
    source = raw.decode("utf-8-sig").replace("\r\n", "\n")
    original = function_node(source, frame)
    data_logic(original)
    lines = source.splitlines(keepends=True)
    excerpt = "".join(lines[original.lineno - 1 : original.end_lineno])
    old, new = (proposal[k].replace("\r\n", "\n") for k in ("old", "new"))
    if not old.strip() or not new.strip() or old == new or excerpt.count(old) != 1:
        raise ValueError("原文片段必须在出错函数内唯一匹配，且产生真实改动。")
    revised = (
        "".join(lines[: original.lineno - 1])
        + excerpt.replace(old, new, 1)
        + "".join(lines[original.end_lineno :])
    )
    if len(revised) > len(source) + 4500:
        raise ValueError("候选改动过大。")
    prior_tree, after_tree = ast.parse(source), ast.parse(revised)

    def definition(tree):
        return next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == original.name and n.lineno == original.lineno
        )

    try:
        prior, updated = definition(prior_tree), definition(after_tree)
    except StopIteration:
        raise ValueError("候选改动改变了原函数定义。") from None
    data_logic(updated)
    old_attrs = {n.attr for n in ast.walk(prior) if isinstance(n, ast.Attribute)}
    if any(n.attr not in old_attrs | _METHODS for n in ast.walk(updated) if isinstance(n, ast.Attribute)):
        raise ValueError("候选函数读取了此前未使用的对象属性。")
    if any(
        isinstance(n, ast.Name) and n.id in _BUILTINS and isinstance(n.ctx, ast.Store)
        for n in ast.walk(updated)
    ):
        raise ValueError("候选函数重定义了内置运算。")
    # 本地逻辑补丁可以组合任意数据表达式，但不能引入原先不存在的全局对象。
    allowed = {n.id for n in ast.walk(prior) if isinstance(n, ast.Name)} | _BUILTINS
    allowed.update(n.arg for n in ast.walk(updated.args) if isinstance(n, ast.arg))
    allowed.update(
        n.id for n in ast.walk(updated) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    )
    if any(isinstance(n, ast.Name) and n.id not in allowed for n in ast.walk(updated)):
        raise ValueError("候选函数引用了新增的外部对象。")
    if sum(isinstance(n, ast.While) for n in ast.walk(updated)) > sum(
        isinstance(n, ast.While) for n in ast.walk(prior)
    ):
        raise ValueError("候选函数引入了无界循环。")
    prior.body = updated.body = []
    if ast.dump(prior_tree) != ast.dump(after_tree):
        raise ValueError("候选改动越出了原函数体。")
    compile(revised, relative, "exec", dont_inherit=True)
    if b"\r\n" in raw:
        revised = revised.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + revised.encode("utf-8")
