"""变异测试与覆盖率。

四类算子：ROR（关系替换）、AOR（算术替换）、LCR（逻辑替换）、CRP（常量替换）。
判定两轮：先只跑与目标文件相关的测试子集，未杀死者再用完整套件复核。
变异体通过临时改写源文件实现，运行结束后在 finally 中恢复原文件，避免污染仓库。
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROR_SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
            ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}
AOR_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
CRP_SWAP = {0: 1, 1: 0}


@dataclass
class Candidate:
    index: int
    path: str
    qualname: str
    lineno: int
    operator: str
    desc: str


def _iter_functions(tree: ast.AST):
    """按源码顺序遍历函数，产出 (限定名, 函数节点)。"""

    def walk(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                yield name, child
                yield from walk(child, name + ".")
            elif isinstance(child, ast.ClassDef):
                yield from walk(child, f"{prefix}{child.name}.")
            else:
                yield from walk(child, prefix)

    yield from walk(tree)


def _candidates_in(fn: ast.AST, qualname: str, path: str, start: int) -> list[Candidate]:
    out: list[Candidate] = []

    def push(node, operator, desc):
        out.append(Candidate(start + len(out), path, qualname,
                             getattr(node, "lineno", 0), operator, desc))

    for node in ast.walk(fn):
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in ROR_SWAP:
            old = type(node.ops[0]).__name__
            new = ROR_SWAP[type(node.ops[0])].__name__
            push(node, f"ROR:{old}->{new}", f"L{node.lineno} 关系算子 {old} → {new}")
        elif isinstance(node, ast.BinOp) and type(node.op) in AOR_SWAP:
            old = type(node.op).__name__
            new = AOR_SWAP[type(node.op)].__name__
            push(node, f"AOR:{old}->{new}", f"L{node.lineno} 算术算子 {old} → {new}")
        elif isinstance(node, ast.BoolOp):
            new = "Or" if isinstance(node.op, ast.And) else "And"
            push(node, "LCR:bool", f"L{node.lineno} 逻辑连接 → {new}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, int) \
                and not isinstance(node.value, bool):
            target = CRP_SWAP.get(node.value, node.value + 1)
            push(node, "CRP:int", f"L{node.lineno} 常量 {node.value} → {target}")
    return out


def generate(path: str, source: str, per_file: int = 4) -> list[Candidate]:
    """为一个文件生成变异候选，按函数轮转分配，避免只落在单个函数里。"""
    tree = ast.parse(source)
    per_function = []
    for qualname, fn in _iter_functions(tree):
        items = _candidates_in(fn, qualname, path, 0)
        if items:
            per_function.append(items)
    selected: list[Candidate] = []
    depth = 0
    while len(selected) < per_file and any(len(f) > depth for f in per_function):
        for items in per_function:
            if len(selected) >= per_file:
                break
            if len(items) > depth:
                cand = items[depth]
                cand.index = len(selected)
                selected.append(cand)
        depth += 1
    return selected


def apply_mutation(source: str, index: int) -> str:
    """把第 index 个变异位置替换为等价错误写法，重新生成源码。"""
    tree = ast.parse(source)
    counter = [0]

    class Mutator(ast.NodeTransformer):
        def _maybe(self, node, replacement):
            if counter[0] == index:
                counter[0] += 1
                return replacement
            counter[0] += 1
            return node

        def visit_Compare(self, node):
            if type(node.ops[0]) in ROR_SWAP and len(node.ops) == 1:
                if counter[0] == index:
                    node.ops = [ROR_SWAP[type(node.ops[0])]()]
                    counter[0] += 1
                    return node
                counter[0] += 1
                return node
            return self.generic_visit(node)

        def visit_BinOp(self, node):
            if type(node.op) in AOR_SWAP:
                if counter[0] == index:
                    node.op = AOR_SWAP[type(node.op)]()
                    counter[0] += 1
                    return node
                counter[0] += 1
                self.generic_visit(node)
                return node
            return self.generic_visit(node)

        def visit_BoolOp(self, node):
            if counter[0] == index:
                node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
                counter[0] += 1
                return node
            counter[0] += 1
            self.generic_visit(node)
            return node

        def visit_Constant(self, node):
            if isinstance(node.value, int) and not isinstance(node.value, bool):
                if counter[0] == index:
                    node.value = CRP_SWAP.get(node.value, node.value + 1)
                    counter[0] += 1
                    return node
                counter[0] += 1
                return node
            return node

    Mutator().visit(tree)
    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


def _run_tests(cwd: Path, target: str | None, timeout: int = 240) -> tuple[bool, float]:
    """运行测试；返回 (是否全部通过, 耗时秒)。target 为子集测试文件或目录。"""
    args = [sys.executable, "-m", "pytest", "-q", "-x", "--no-header"]
    args.append(target if target else "tests")
    started = time.time()
    try:
        proc = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        return proc.returncode == 0, round(time.time() - started, 2)
    except subprocess.TimeoutExpired:
        return False, round(time.time() - started, 2)


def run_mutants(repo: str | Path, files: list[str], max_mutants: int = 30,
                per_file: int = 4, subset_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """生成并执行变异体，返回每条变异体的状态。"""
    root = Path(repo)
    candidates: list[Candidate] = []
    for rel in files:
        target = root / rel
        if not target.is_file():
            continue
        try:
            source = target.read_text(encoding="utf-8", errors="replace")
            candidates.extend(generate(rel, source, per_file))
        except SyntaxError:
            continue
    candidates = candidates[:max_mutants] if max_mutants > 0 else candidates

    results: list[dict[str, Any]] = []
    for cand in candidates:
        target = root / cand.path
        original = target.read_text(encoding="utf-8", errors="replace")
        subset = (subset_map or {}).get(cand.path) or "tests"
        try:
            mutated = apply_mutation(original, cand.index)
        except Exception:
            results.append({"path": cand.path, "qualname": cand.qualname, "lineno": cand.lineno,
                            "operator": cand.operator, "status": "invalid", "duration": 0.0})
            continue
        status = "survived"
        duration = 0.0
        try:
            target.write_text(mutated, encoding="utf-8")
            passed, duration = _run_tests(root, subset)
            if not passed:
                status = "killed"
            else:
                passed_full, full_time = _run_tests(root, None)
                duration = round(duration + full_time, 2)
                if not passed_full:
                    status = "killed_by_full_suite"
        finally:
            target.write_text(original, encoding="utf-8")
        results.append({"path": cand.path, "qualname": cand.qualname, "lineno": cand.lineno,
                        "operator": cand.operator, "status": status, "duration": duration})
    return results


def mutation_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总变异得分与按算子的分布。"""
    total = len(results)
    killed = sum(1 for r in results if r["status"] in ("killed", "killed_by_full_suite"))
    by_operator: dict[str, dict[str, float]] = {}
    for r in results:
        key = r["operator"].split(":")[0]
        bucket = by_operator.setdefault(key, {"killed": 0, "total": 0, "score": 0.0})
        bucket["total"] += 1
        if r["status"] in ("killed", "killed_by_full_suite"):
            bucket["killed"] += 1
    for bucket in by_operator.values():
        bucket["score"] = round(bucket["killed"] / bucket["total"], 3) if bucket["total"] else 0.0
    return {
        "total": total,
        "killed": killed,
        "survived": total - killed,
        "score": round(killed / total, 3) if total else 0.0,
        "avg_duration": round(sum(r["duration"] for r in results) / total, 2) if total else 0.0,
        "by_operator": by_operator,
        "survivors": [r for r in results if r["status"] == "survived"],
    }


def coverage_data(repo: str | Path, source_dir: str = ".") -> dict[str, Any]:
    """运行 coverage 并与 pytest 结合，返回各文件行覆盖率。"""
    root = Path(repo)
    data_file = root / ".coverage_osa"
    args = [sys.executable, "-m", "coverage", "run", f"--data-file={data_file.name}",
            "-m", "pytest", "-q", "--no-header", "tests"]
    try:
        subprocess.run(args, cwd=str(root), capture_output=True, text=True, timeout=600)
        proc = subprocess.run(
            [sys.executable, "-m", "coverage", "json", f"--data-file={data_file.name}",
             "-o", "cov_tmp.json", "--pretty-print"],
            cwd=str(root), capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            return {"files": {}, "total": 0.0}
        payload = json.loads((root / "cov_tmp.json").read_text(encoding="utf-8"))
        files = {}
        for name, item in payload.get("files", {}).items():
            files[name.replace("\\", "/")] = {
                "percent": round(item["summary"]["percent_covered"], 1),
                "executed": set(item.get("executed_lines", [])),
            }
        total = round(payload["totals"]["percent_covered"], 1)
        return {"files": files, "total": total}
    finally:
        for path in (data_file, root / "cov_tmp.json"):
            try:
                path.unlink()
            except OSError:
                pass


def function_coverage(functions: list[dict[str, Any]], cov: dict[str, Any]) -> list[dict[str, Any]]:
    """把行覆盖率映射到函数区间。"""
    per_file = cov.get("files", {})
    out: list[dict[str, Any]] = []
    for fn in functions:
        path = fn["path"]
        entry = per_file.get(path) or per_file.get(path.replace("\\", "/"))
        if not entry:
            continue
        executed = entry["executed"]
        start, end = fn["lineno"], fn["end_lineno"]
        total = end - start + 1
        hit = sum(1 for line in range(start, end + 1) if line in executed)
        out.append({
            "path": path,
            "qualname": fn["qualname"],
            "complexity": fn["complexity"],
            "length": fn["length"],
            "func_cov": round(hit / total, 3) if total else 0.0,
        })
    return out
