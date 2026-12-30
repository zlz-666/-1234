"""版本演化：历史版本源码快照、公共接口差异与 SZZ 缺陷溯源。

为控制耗时，历史源码通过一次 git cat-file --batch 批量读取，
而不是逐文件执行 git show；同一提交的整棵树只解码一次并缓存。
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Any

from . import gitminer

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def ls_tree(repo: str | Path, rev: str) -> list[tuple[str, str]]:
    """列出某版本的全部 blob：(对象号, 路径)。"""
    raw = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", rev],
        capture_output=True,
    ).stdout.decode("utf-8", "replace")
    entries = []
    for item in raw.split("\x00"):
        if not item:
            continue
        meta, _, path = item.partition("\t")
        parts = meta.split()
        if len(parts) >= 3 and parts[1] == "blob":
            entries.append((parts[2], path))
    return entries


def read_blobs(repo: str | Path, shas: list[str]) -> dict[str, bytes]:
    """用一次 cat-file --batch 读取多个对象内容。"""
    if not shas:
        return {}
    payload = ("\n".join(shas) + "\n").encode()
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=payload, capture_output=True,
    )
    data = proc.stdout
    out: dict[str, bytes] = {}
    pos = 0
    while pos < len(data):
        end = data.find(b"\n", pos)
        if end < 0:
            break
        header = data[pos:end].decode("utf-8", "replace").split()
        pos = end + 1
        if len(header) < 3 or header[1] != "blob":
            continue
        size = int(header[2])
        sha = header[0]
        out[sha] = data[pos:pos + size]
        pos += size + 1
    return out


def archive_sources(repo: str | Path, rev: str) -> dict[str, str]:
    """取某版本全部 .py 文件内容，返回 {路径: 源码}。"""
    entries = [(sha, path) for sha, path in ls_tree(repo, rev) if path.endswith(".py")]
    blobs = read_blobs(repo, [sha for sha, _ in entries])
    sources: dict[str, str] = {}
    for sha, path in entries:
        blob = blobs.get(sha)
        if blob is None:
            continue
        sources[path] = blob.decode("utf-8", "replace")
    return sources


def _signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = fn.args
    parts = [a.arg for a in args.posonlyargs] + [a.arg for a in args.args]
    if args.vararg:
        parts.append("*" + args.vararg.arg)
    parts += [a.arg for a in args.kwonlyargs]
    if args.kwarg:
        parts.append("**" + args.kwarg.arg)
    return "(" + ", ".join(parts) + ")"


def _param_names(signature: str) -> list[str]:
    inner = signature.strip("()")
    return [p.strip().lstrip("*") for p in inner.split(",") if p.strip()]


def api_snapshot(sources: dict[str, str]) -> dict[str, tuple[str, str]]:
    """抽取版本内全部公共接口：{限定名: (类型, 签名)}。"""
    snapshot: dict[str, tuple[str, str]] = {}
    for path, source in sources.items():
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        module = path[:-3].replace("/", ".")
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_"):
                    continue
                snapshot[f"{module}.{node.name}"] = ("function", _signature(node))
            elif isinstance(node, ast.ClassDef):
                if node.name.startswith("_"):
                    continue
                snapshot[f"{module}.{node.name}"] = ("class", "()")
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if item.name.startswith("_"):
                            continue
                        snapshot[f"{module}.{node.name}.{item.name}"] = ("method", _signature(item))
    return snapshot


def _is_breaking(old_sig: str, new_sig: str) -> bool:
    """参数顺序改变或新增参数，计为破坏性变更。

    快照中的签名只保留参数名（默认值以省略号占位），因此追加参数一律按
    “可能引入必填参数”处理，宁可多报也不漏报；报告中对新增接口单独统计。
    """
    old_names = _param_names(old_sig)
    new_names = _param_names(new_sig)
    common_old = [n for n in old_names if n in new_names]
    common_new = [n for n in new_names if n in old_names]
    if common_old and common_old != common_new:
        return True
    return any(n not in old_names for n in new_names)


def api_diff(prev: dict[str, tuple[str, str]], cur: dict[str, tuple[str, str]],
             from_tag: str, to_tag: str) -> list[dict[str, Any]]:
    """比较两个版本的接口集合，输出变更行。"""
    rows: list[dict[str, Any]] = []
    for name in sorted(set(prev) | set(cur)):
        old = prev.get(name)
        new = cur.get(name)
        if old and not new:
            rows.append({"from_tag": from_tag, "to_tag": to_tag, "name": name,
                         "kind": old[0], "change_type": "removed", "is_breaking": 1,
                         "old_signature": old[1], "new_signature": ""})
        elif new and not old:
            rows.append({"from_tag": from_tag, "to_tag": to_tag, "name": name,
                         "kind": new[0], "change_type": "added", "is_breaking": 0,
                         "old_signature": "", "new_signature": new[1]})
        elif old and new and old[1] != new[1]:
            rows.append({"from_tag": from_tag, "to_tag": to_tag, "name": name,
                         "kind": new[0], "change_type": "signature_changed",
                         "is_breaking": int(_is_breaking(old[1], new[1])),
                         "old_signature": old[1], "new_signature": new[1]})
    return rows


def evolution_by_tags(repo: str | Path, tags: list[str], progress=None) -> dict[str, Any]:
    """按抽样标签计算接口演化与各版本的规模指标。"""
    snapshots = {}
    tag_metrics = []
    for tag in tags:
        try:
            sources = archive_sources(repo, tag)
        except Exception:
            continue
        snapshot = api_snapshot(sources)
        snapshots[tag] = snapshot
        functions = sum(1 for kind, _ in snapshot.values() if kind in ("function", "method"))
        loc = sum(len(s.splitlines()) for s in sources.values())
        tag_metrics.append({"tag": tag, "loc": loc, "n_functions": functions})
        if progress:
            progress(tag)

    changes: list[dict[str, Any]] = []
    ordered = [t for t in tags if t in snapshots]
    for prev, cur in zip(ordered, ordered[1:]):
        changes.extend(api_diff(snapshots[prev], snapshots[cur], prev, cur))

    added = sum(1 for c in changes if c["change_type"] == "added")
    removed = sum(1 for c in changes if c["change_type"] == "removed")
    sig = sum(1 for c in changes if c["change_type"] == "signature_changed")
    breaking = sum(1 for c in changes if c["is_breaking"])
    api_rows = []
    for tag, snapshot in snapshots.items():
        for name, (kind, signature) in snapshot.items():
            api_rows.append((tag, name, kind, signature))

    return {
        "tags": len(snapshots),
        "snapshots": sum(len(s) for s in snapshots.values()),
        "changes": len(changes),
        "added": added,
        "removed": removed,
        "signature_changed": sig,
        "breaking": breaking,
        "breaking_ratio": round(breaking / len(changes), 3) if changes else 0.0,
        "change_rows": changes,
        "api_rows": api_rows,
        "tag_metrics": tag_metrics,
    }


def _hunk_ranges(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """解析 diff，返回 {路径: [(旧文件起始行, 行数)]}。"""
    ranges: dict[str, list[tuple[int, int]]] = {}
    current = None
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            ranges.setdefault(current, [])
            continue
        if line.startswith("--- a/"):
            current = line[6:] if current is None else current
            continue
        match = HUNK.match(line)
        if match and current:
            start = int(match.group(1))
            count = int(match.group(2) or 1)
            if count > 0:
                ranges[current].append((start, count))
    return ranges


def szz(repo: str | Path, fix_commits: list[dict[str, Any]], limit: int = 60) -> dict[str, Any]:
    """简化 SZZ：对修复提交的旧行做 blame，找出更早的引入提交。"""
    if limit > 0:
        fix_commits = sorted(fix_commits, key=lambda c: c["committed_at"])[:limit]
    times: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    for commit in fix_commits:
        sha = commit["sha"]
        parent = commit["parents"].split()[0] if commit["parents"].split() else ""
        if not parent:
            continue
        diff = gitminer.git(repo, "diff", "--unified=0", parent, sha)
        for path, spans in _hunk_ranges(diff).items():
            if not path.endswith(".py"):
                continue
            for start, count in spans:
                for offset in range(count):
                    line = start + offset
                    bug = gitminer.blame_line_commit(repo, parent, path, line)
                    if not bug or bug == sha:
                        continue
                    if bug not in times:
                        raw = gitminer.git(repo, "log", "-1", "--format=%at", bug).strip()
                        times[bug] = int(raw) if raw.isdigit() else 0
                    fixed_at = commit["committed_at"]
                    bug_at = times[bug]
                    if bug_at and bug_at < fixed_at:
                        rows.append({
                            "fix_sha": sha, "bug_sha": bug, "path": path,
                            "lifetime_days": round((fixed_at - bug_at) / 86400.0, 1),
                        })
    lifetimes = sorted(r["lifetime_days"] for r in rows)
    n = len(lifetimes)
    median = lifetimes[n // 2] if n else 0
    mean = round(sum(lifetimes) / n, 1) if n else 0
    by_file: dict[str, int] = {}
    by_bug: dict[str, int] = {}
    for row in rows:
        by_file[row["path"]] = by_file.get(row["path"], 0) + 1
        by_bug[row["bug_sha"]] = by_bug.get(row["bug_sha"], 0) + 1
    return {
        "processed_fix_commits": len(fix_commits),
        "linked_rows": len(rows),
        "unique_bug_commits": len(by_bug),
        "median_lifetime": median,
        "mean_lifetime": mean,
        "top_fix_files": [{"path": p, "times": t}
                          for p, t in sorted(by_file.items(), key=lambda x: -x[1])[:8]],
        "top_bug_commits": [{"sha": s, "times": t}
                            for s, t in sorted(by_bug.items(), key=lambda x: -x[1])[:10]],
        "lifetimes": lifetimes,
        "rows": rows,
    }
