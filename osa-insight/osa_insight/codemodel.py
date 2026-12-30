"""基于 LibCST 的函数级度量与公共接口抽取。

复杂度口径：CC = 1 + 判定节点数。判定节点包括 if、elif（表现为另一个 If）、for、
while、try/except、布尔运算、条件表达式的条件部分与推导式的 for/if。
布尔运算按节点计一次，因为 LibCST 已把链式布尔表达式二叉化。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider

DECISION_TYPES = (
    cst.If,
    cst.For,
    cst.While,
    cst.Try,
    cst.ExceptHandler,
    cst.BooleanOperation,
    cst.IfExp,
    cst.CompFor,
    cst.CompIf,
)


def _is_decision(node: cst.CSTNode) -> bool:
    return isinstance(node, DECISION_TYPES)


def _scan(node: cst.CSTNode, depth: int = 0) -> tuple[int, int]:
    """返回 (判定节点数, 最大嵌套深度)。"""
    count = 0
    max_depth = depth
    for child in node.children:
        level = depth + 1 if _is_decision(child) else depth
        if _is_decision(child):
            count += 1
        sub_count, sub_depth = _scan(child, level)
        count += sub_count
        max_depth = max(max_depth, sub_depth, level)
    return count, max_depth


def _arg_count(params: cst.Parameters) -> int:
    """统计普通参数个数：不含 self/cls，星号参数各计一个。

    star_arg 可能是 Param（*args）、ParamStar（裸 * 分隔符）或缺省哨兵，
    因此必须按类型逐一判断，不能直接访问 name。
    """
    names = [p.name.value for p in params.params]
    count = len([n for n in names if n not in ("self", "cls")])
    star = params.star_arg
    if isinstance(star, cst.Param) and star.name.value not in ("self", "cls"):
        count += 1
    if params.kwonly_params:
        count += len(params.kwonly_params)
    kwarg = params.star_kwarg
    if isinstance(kwarg, cst.Param):
        count += 1
    return count


def _has_docstring(body: cst.BaseSuite) -> int:
    if not getattr(body, "body", None):
        return 0
    first = body.body[0]
    if isinstance(first, cst.SimpleStatementLine) and first.body:
        expr = first.body[0]
        if isinstance(expr, cst.Expr) and isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString)):
            return 1
    return 0


def _raise_count(node: cst.CSTNode) -> int:
    total = 0
    for child in node.children:
        if isinstance(child, cst.Raise):
            total += 1
        total += _raise_count(child)
    return total


def _signature(fn: cst.FunctionDef) -> str:
    params = fn.params
    parts: list[str] = []
    for p in params.params:
        item = p.name.value
        if p.default is not None:
            item += "=…"
        parts.append(item)
    if params.star_arg is not None and isinstance(params.star_arg, cst.Param):
        parts.append("*" + params.star_arg.name.value)
    for p in params.kwonly_params:
        item = p.name.value
        if p.default is not None:
            item += "=…"
        parts.append(item)
    if params.star_kwarg is not None:
        parts.append("**" + params.star_kwarg.name.value)
    return f"({', '.join(parts)})"


def analyze_module(path: str, source: str) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """分析单个模块，返回 (函数度量, 模块度量, 公共接口)。"""
    wrapper = MetadataWrapper(cst.parse_module(source))
    positions = wrapper.resolve(PositionProvider)
    module = wrapper.module

    functions: list[dict[str, Any]] = []
    api: list[dict[str, Any]] = []

    def add_function(node: cst.FunctionDef, qualname: str) -> None:
        decisions, nesting = _scan(node.body)
        start = positions[node].start.line
        end = positions[node].end.line
        functions.append({
            "path": path,
            "qualname": qualname,
            "lineno": start,
            "end_lineno": end,
            "length": end - start + 1,
            "complexity": 1 + decisions,
            "max_nesting": nesting,
            "n_args": _arg_count(node.params),
            "has_doc": _has_docstring(node.body),
            "n_raises": _raise_count(node.body),
        })

    for stmt in module.body:
        if isinstance(stmt, cst.FunctionDef):
            add_function(stmt, stmt.name.value)
            if not stmt.name.value.startswith("_"):
                api.append({
                    "name": stmt.name.value,
                    "kind": "function",
                    "signature": _signature(stmt),
                })
        elif isinstance(stmt, cst.ClassDef):
            for inner in stmt.body.body:
                if isinstance(inner, cst.FunctionDef) and not inner.name.value.startswith("_"):
                    api.append({
                        "name": f"{stmt.name.value}.{inner.name.value}",
                        "kind": "method",
                        "signature": _signature(inner),
                    })
            if not stmt.name.value.startswith("_"):
                api.append({"name": stmt.name.value, "kind": "class", "signature": "()"})

    imports = sum(
        1 for stmt in module.body if isinstance(stmt, (cst.Import, cst.ImportFrom))
    )
    loc = sum(1 for line in source.splitlines() if line.strip())
    module_metric = {"path": path, "loc": loc, "imports": imports}
    return functions, module_metric, api


def iter_python_files(root: str | Path) -> Iterable[Path]:
    root = Path(root)
    for path in sorted(root.rglob("*.py")):
        parts = set(path.parts)
        if any(p in (".git", "tests", "test", "docs", "build", "dist", "__pycache__") for p in parts):
            continue
        yield path


def analyze_repo(root: str | Path, revision: str = "HEAD") -> dict[str, Any]:
    """对仓库当前版本做全量静态分析。"""
    root = Path(root)
    functions: list[dict[str, Any]] = []
    modules: list[dict[str, Any]] = []
    api: list[dict[str, Any]] = []
    for path in iter_python_files(root):
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            fns, mod, apis = analyze_module(path.relative_to(root).as_posix(), source)
        except Exception:
            continue
        functions.extend(fns)
        modules.append(mod)
        api.extend(apis)
    return {"functions": functions, "modules": modules, "api": api, "revision": revision}


def summarize_static(functions: list[dict[str, Any]], modules: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总静态度量：规模、复杂度分位、文档率与最复杂函数。"""
    if not functions:
        return {"modules": 0, "loc": 0, "functions": 0, "mean_cc": 0, "median_cc": 0,
                "p95_cc": 0, "max_cc": 0, "gt10": 0, "gt15": 0, "doc_ratio": 0,
                "mean_length": 0, "top_complex": []}
    complexities = sorted(f["complexity"] for f in functions)
    n = len(complexities)

    def quantile(p: float) -> int:
        idx = min(n - 1, int(round(p * (n - 1))))
        return complexities[idx]

    top = sorted(functions, key=lambda f: (-f["complexity"], -f["length"]))[:5]
    return {
        "modules": len(modules),
        "loc": sum(m["loc"] for m in modules),
        "functions": n,
        "mean_cc": round(sum(complexities) / n, 2),
        "median_cc": quantile(0.5),
        "p95_cc": quantile(0.95),
        "max_cc": complexities[-1],
        "gt10": sum(1 for c in complexities if c > 10),
        "gt15": sum(1 for c in complexities if c > 15),
        "doc_ratio": round(sum(f["has_doc"] for f in functions) / n, 3),
        "mean_length": round(sum(f["length"] for f in functions) / n, 1),
        "top_complex": top,
    }
