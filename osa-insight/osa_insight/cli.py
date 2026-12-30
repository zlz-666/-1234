"""命令行入口：三阶段（collect / mutate / report）与检查点续跑。"""

from __future__ import annotations

import argparse
import ast
import json
import time
from pathlib import Path
from typing import Any

from . import codemodel, evolution, gitminer, mutate, report, z3check
from .qwerty import qwerty

CHECKPOINT_COLLECT = "checkpoint_collect.json"
CHECKPOINT_MUTATE = "checkpoint_mutate.json"


def _save_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SystemExit(f"缺少检查点 {path}，请先运行对应阶段")
    return json.loads(path.read_text(encoding="utf-8"))


def _z3_scan(repo: Path) -> dict[str, Any]:
    """逐个函数做条件检查：用 ast 取函数源码片段，再交给 z3check。"""
    findings: list[dict[str, Any]] = []
    checked = 0
    for path in codemodel.iter_python_files(repo):
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source)
        except (SyntaxError, OSError):
            continue
        rel = path.relative_to(repo).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                segment = ast.get_source_segment(source, node)
                if not segment:
                    continue
                found, count = z3check.check_source(rel, node.name, segment)
                findings.extend(found)
                checked += count
    return {"checked": checked, "findings": findings}


def stage_collect(args) -> dict[str, Any]:
    started = time.time()
    repo = Path(args.repo).resolve()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

    db_path = out / "osa_insight.sqlite3"
    db = qwerty(db_path)
    db.reset()

    t0 = time.time()
    records = gitminer.parse_commits(repo)
    stats = gitminer.build_stats(records, repo)
    timings["gitminer"] = round(time.time() - t0, 1)

    repo_id = db.add_repo(
        stats["name"], str(repo), stats["head"], stats["first_commit"],
        stats["first_date"], stats["last_date"],
    )
    commit_rows = []
    file_rows = []
    for record in records:
        is_merge = 1 if len(record["parents"].split()) > 1 else 0
        kind = "merge" if is_merge else gitminer.classify(record["subject"], record["body"])
        commit_rows.append((
            record["sha"], record["author"], record["email"], record["committed_at"],
            record["parents"], record["subject"][:200], kind,
            1 if kind == "fix" else 0, is_merge,
        ))
        for path, ins, dels in record["files"]:
            file_rows.append((record["sha"], path, ins, dels))
    db.add_commits(repo_id, commit_rows)
    db.add_file_changes(repo_id, file_rows)

    t0 = time.time()
    static = codemodel.analyze_repo(repo)
    timings["static"] = round(time.time() - t0, 1)
    db.add_functions(repo_id, [
        (f["path"], f["qualname"], f["lineno"], f["end_lineno"], f["length"],
         f["complexity"], f["max_nesting"], f["n_args"], f["has_doc"], f["n_raises"])
        for f in static["functions"]
    ])
    db.add_modules(repo_id, [(m["path"], m["loc"], m["imports"]) for m in static["modules"]])

    t0 = time.time()
    z3_result = _z3_scan(repo)
    timings["z3"] = round(time.time() - t0, 1)
    if z3_result["findings"]:
        db.add_findings(repo_id, [
            (f["kind"], f["severity"], f["path"], f["qualname"], f["lineno"], f["detail"])
            for f in z3_result["findings"]
        ])

    t0 = time.time()
    tags = gitminer.sample_tags(
        gitminer.fold_tags(gitminer.list_tags(repo)), args.max_tags
    )
    evo = evolution.evolution_by_tags(repo, tags)
    timings["api"] = round(time.time() - t0, 1)
    if evo["api_rows"]:
        db.add_api(repo_id, evo["api_rows"])
    change_rows = [
        (c["from_tag"], c["to_tag"], c["name"], c["kind"], c["change_type"],
         c["is_breaking"], c["old_signature"], c["new_signature"])
        for c in evo["change_rows"]
    ]
    if change_rows:
        db.add_api_changes(repo_id, change_rows)

    t0 = time.time()
    fix_records = [r for r in records
                   if len(r["parents"].split()) <= 1
                   and gitminer.classify(r["subject"], r["body"]) == "fix"]
    szz_result = evolution.szz(repo, fix_records, args.szz_max)
    timings["szz"] = round(time.time() - t0, 1)
    if szz_result["rows"]:
        db.add_szz(repo_id, [
            (r["fix_sha"], r["bug_sha"], r["path"], r["lifetime_days"])
            for r in szz_result["rows"]
        ])

    static_summary = codemodel.summarize_static(static["functions"], static["modules"])
    payload = {
        "repo": {k: stats[k] for k in ("name", "head", "first_commit", "first_date", "last_date")},
        "repo_id": repo_id,
        "commits": stats,
        "static": static_summary,
        "functions": static["functions"],
        "z3": {"checked": z3_result["checked"], "findings": z3_result["findings"]},
        "api": {k: evo[k] for k in ("tags", "snapshots", "changes", "added", "removed",
                                    "signature_changed", "breaking", "breaking_ratio")},
        "api_breaking": [c for c in evo["change_rows"] if c["is_breaking"]][:60],
        "tag_metrics": evo["tag_metrics"],
        "szz": {k: szz_result[k] for k in ("processed_fix_commits", "linked_rows",
                                           "unique_bug_commits", "median_lifetime",
                                           "mean_lifetime", "top_fix_files", "top_bug_commits",
                                           "lifetimes")},
        "timings": timings,
    }
    _save_json(out / CHECKPOINT_COLLECT, payload)
    db.set_json("runtime", timings)
    db.close()

    elapsed = round(time.time() - started, 1)
    print(f"[collect] 完成：{stats['name']}，{stats['total']} 次提交，{static_summary['functions']} 个函数，"
          f"耗时 {elapsed}s")
    return payload


def stage_mutate(args) -> dict[str, Any]:
    started = time.time()
    repo = Path(args.repo).resolve()
    out = Path(args.out)
    collect = _load_json(out / CHECKPOINT_COLLECT)

    files = sorted({f["path"] for f in collect["functions"]})
    t0 = time.time()
    results = mutate.run_mutants(repo, files, args.max_mutants, args.per_file)
    mutation = mutate.mutation_summary(results)
    timings = {"mutation": round(time.time() - t0, 1)}

    t0 = time.time()
    cov = mutate.coverage_data(repo)
    timings["coverage"] = round(time.time() - t0, 1)
    func_cov = mutate.function_coverage(collect["functions"], cov)
    coverage = {
        "total": cov.get("total", 0.0),
        "files": {k: {"percent": v["percent"]} for k, v in cov.get("files", {}).items()},
    }

    db = qwerty(out / "osa_insight.sqlite3")
    repo_id = collect["repo_id"]
    if results:
        db.add_mutants(repo_id, [
            (r["path"], r["qualname"], r["lineno"], r["operator"], r["status"], r["duration"])
            for r in results
        ])
        survivors = [r for r in results if r["status"] == "survived"]
        if survivors:
            db.add_findings(repo_id, [
                ("mutation_survived", "info", r["path"], r["qualname"], r["lineno"],
                 f"{r['operator']} 未被测试杀死")
                for r in survivors
            ])
    db.close()

    payload = {"mutation": mutation, "mutants": results, "coverage": coverage,
               "function_coverage": func_cov, "timings": timings}
    _save_json(out / CHECKPOINT_MUTATE, payload)

    elapsed = round(time.time() - started, 1)
    print(f"[mutate] 完成：{mutation['total']} 个变异体，杀死 {mutation['killed']}，"
          f"得分 {mutation['score']}，覆盖率 {coverage['total']}%，耗时 {elapsed}s")
    return payload


def stage_report(args) -> dict[str, Any]:
    out = Path(args.out)
    collect = _load_json(out / CHECKPOINT_COLLECT)
    mutate_ckpt = _load_json(out / CHECKPOINT_MUTATE)
    db = qwerty(out / "osa_insight.sqlite3")
    metrics = report.build_metrics(db, collect, mutate_ckpt)
    metrics["timings"] = {**collect.get("timings", {}), **mutate_ckpt.get("timings", {})}
    result = report.render(metrics, out)
    db.set_json("charts", result["charts"])
    db.close()
    print(f"[report] 完成：{len(result['charts'])} 张图表，输出目录 {result['out']}")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="osa_insight",
        description="OSA-Insight：开源软件仓库演化与缺陷倾向分析工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="分析一个本地 Git 仓库")
    scan.add_argument("--repo", required=True, help="本地仓库路径")
    scan.add_argument("--out", default="analysis_output", help="输出目录")
    scan.add_argument("--stage", default="collect", choices=["collect", "mutate", "report"])
    scan.add_argument("--max-tags", type=int, default=30, help="接口演化抽样版本数")
    scan.add_argument("--szz-max", type=int, default=60, help="SZZ 处理的修复提交数")
    scan.add_argument("--max-mutants", type=int, default=30, help="变异体总数")
    scan.add_argument("--per-file", type=int, default=4, help="每个文件的变异体数")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.stage == "collect":
        stage_collect(args)
    elif args.stage == "mutate":
        stage_mutate(args)
    else:
        stage_report(args)
    return 0
