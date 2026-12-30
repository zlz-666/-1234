"""基于 Z3 的条件与分支链可满足性检查。

两级检查：
1. 表达式级：把 if/while 的条件翻译为整数与布尔公式，判定恒假（分支不可达）与恒真（冗余条件）。
2. 分支链级：把 if/elif 链的每个条件视为约束，判定各分支与 else 的到达条件是否可满足。
无法翻译的条件（含函数调用、属性访问等）直接跳过并计数，不做猜测。
"""

from __future__ import annotations

import ast
from typing import Any

import libcst as cst
from z3 import And, Int, IntVal, Not, Or, Solver, unsat

BOUND = 2 ** 63 - 1

CMP_MAP = {
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
}


class Unsupported(Exception):
    pass


class Translator:
    """把 Python 表达式翻译为 Z3 公式；遇到无法建模的语法抛出 Unsupported。"""

    def __init__(self) -> None:
        self.vars: dict[str, Any] = {}

    def var(self, name: str):
        if name not in self.vars:
            self.vars[name] = Int("v_" + name)
        return self.vars[name]

    def expr(self, node: ast.AST):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return node.value
            if isinstance(node.value, int):
                return IntVal(node.value)
            raise Unsupported(str(type(node.value)))
        if isinstance(node, ast.Name):
            return self.var(node.id)
        if isinstance(node, ast.BoolOp):
            items = [self.expr(v) for v in node.values]
            return And(*items) if isinstance(node.op, ast.And) else Or(*items)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return Not(self.expr(node.operand))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            inner = self.expr(node.operand)
            return -inner
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left = self.expr(node.left)
            right = self.expr(node.comparators[0])
            fn = CMP_MAP.get(type(node.ops[0]))
            if fn is None:
                raise Unsupported("compare")
            return fn(left, right)
        if isinstance(node, ast.BinOp):
            left = self.expr(node.left)
            right = self.expr(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            raise Unsupported("binop")
        raise Unsupported(type(node).__name__)

    def bounds(self) -> list:
        return [v >= -BOUND for v in self.vars.values()] + [v <= BOUND for v in self.vars.values()]


def translate(source: str):
    """把条件源码翻译为 (公式, 变量约束)；失败返回 None。"""
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError:
        return None
    tr = Translator()
    try:
        formula = tr.expr(tree.body)
    except (Unsupported, RecursionError):
        return None
    return formula, tr.bounds()


def _satisfiable(formula, bounds) -> bool:
    solver = Solver()
    solver.add(*bounds)
    solver.add(formula)
    return solver.check() != unsat


def check_condition(source: str) -> tuple[str, str] | None:
    """判定单个条件：返回 (kind, detail) 或 None。"""
    result = translate(source)
    if result is None:
        return None
    formula, bounds = result
    if not _satisfiable(formula, bounds):
        return "unreachable", f"条件 {source} 恒为假，分支不可达"
    from z3 import Not as ZNot
    if not _satisfiable(ZNot(formula), bounds):
        return "tautology", f"条件 {source} 恒为真，判断冗余"
    return None


def check_branch_chain(tests: list[str], has_else: bool) -> list[tuple[str, str]]:
    """判定 if/elif 链各分支与 else 的到达条件。"""
    formulas = []
    bounds: list = []
    for text in tests:
        result = translate(text)
        if result is None:
            return []
        formula, b = result
        formulas.append((text, formula))
        bounds.extend(b)

    findings: list[tuple[str, str]] = []
    for i, (text, formula) in enumerate(formulas):
        reach = And(*([Not(f) for _, f in formulas[:i]] + [formula]))
        if not _satisfiable(reach, bounds):
            findings.append(("branch_unreachable", f"第 {i + 1} 个分支条件 {text} 不可达"))
    if has_else and not _satisfiable(And(*[Not(f) for _, f in formulas]), bounds):
        findings.append(("else_dead", "else 分支条件恒被前面条件覆盖，属死分支"))
    return findings


def _code(node: cst.CSTNode) -> str:
    return cst.Module([]).code_for_node(node).strip()


def collect_conditions(module: cst.Module) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """遍历模块，收集条件表达式与 if/elif 链。"""
    conditions: list[dict[str, Any]] = []
    chains: list[dict[str, Any]] = []

    def walk(node: cst.CSTNode) -> None:
        if isinstance(node, (cst.FunctionDef,)):
            for stmt in node.body.body:
                walk(stmt)
            return
        if isinstance(node, cst.If):
            tests = []
            current = node
            has_else = False
            while True:
                tests.append(_code(current.test))
                orelse = current.orelse
                if orelse is None:
                    break
                if isinstance(orelse, cst.If):
                    current = orelse
                    continue
                has_else = bool(getattr(orelse, "body", []))
                break
            chains.append({"tests": tests, "has_else": has_else})
            conditions.append({"test": tests[0]})
        elif isinstance(node, cst.While):
            conditions.append({"test": _code(node.test)})
        for child in node.children:
            walk(child)

    for stmt in module.body:
        walk(stmt)
    return conditions, chains


def check_source(path: str, qualname: str, source: str) -> tuple[list[dict[str, Any]], int]:
    """检查一个函数体，返回 (findings, 已检查条件数)。"""
    try:
        module = cst.parse_module(source)
    except Exception:
        return [], 0
    conditions, chains = collect_conditions(module)
    findings: list[dict[str, Any]] = []
    checked = 0
    for item in conditions:
        text = item["test"]
        verdict = check_condition(text)
        checked += 1
        if verdict:
            kind, detail = verdict
            findings.append({"kind": kind, "severity": "info", "path": path,
                             "qualname": qualname, "lineno": 0, "detail": detail})
    for chain in chains:
        checked += 1
        for kind, detail in check_branch_chain(chain["tests"], chain["has_else"]):
            findings.append({"kind": kind, "severity": "info", "path": path,
                             "qualname": qualname, "lineno": 0, "detail": detail})
    return findings, checked
