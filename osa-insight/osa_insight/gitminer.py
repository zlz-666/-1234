"""Git 提交采集、分类与仓库级统计。"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD_SEP = "\x00@@@"
FIELD_SEP = "\x1f"
BLOCK_SEP = "\x1e"

ROR = "\x1e"

TYPE_PATTERN = re.compile(r"^(?P<type>[A-Za-z]+)(?:\([^)]*\))?[!]?:")

FIX_WORDS = ("fix", "fixes", "fixed", "bug", "crash", "broken", "wrong",
             "修复", "修正", "错误", "问题")
FEAT_WORDS = ("add", "adds", "support", "introduce", "implement", "新增", "支持", "增加")

TYPE_ALIAS = {
    "feat": "feat", "feature": "feat",
    "fix": "fix", "bugfix": "fix", "hotfix": "fix",
    "refactor": "refactor",
    "docs": "docs", "doc": "docs",
    "test": "test", "tests": "test",
    "chore": "chore", "build": "chore", "ci": "chore", "style": "chore", "perf": "chore",
    "revert": "revert",
}

BOT_PATTERN = re.compile(r"\[bot\]$|^(dependabot|renovate|pre-commit-ci)", re.IGNORECASE)


def git(repo: str | Path, *args: str, check: bool = False) -> str:
    """执行 git 命令并返回标准输出文本。"""
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc.stdout


def git_bytes(repo: str | Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip())
    return proc.stdout


def classify(subject: str, body: str = "") -> str:
    """按类型前缀与关键词判定提交类型，优先级从高到低。"""
    text = (subject or "").strip()
    low = text.lower()
    if low.startswith("revert"):
        return "revert"
    if low.startswith("merge"):
        return "merge"
    match = TYPE_PATTERN.match(text)
    if match:
        kind = TYPE_ALIAS.get(match.group("type").lower())
        if kind:
            return kind
    blob = (text + " " + (body or "")).lower()
    if any(w in blob for w in FIX_WORDS):
        return "fix"
    if any(w in blob for w in FEAT_WORDS):
        return "feat"
    return "other"


def project_name(repo: str | Path) -> str:
    """优先读取 pyproject.toml 的项目名，其次 setup.py，最后用目录名。"""
    root = Path(repo)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        section = None
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("["):
                section = line.strip("[]").strip()
                continue
            if section in ("project", "tool.poetry") and line.startswith("name"):
                _, _, value = line.partition("=")
                name = value.strip().strip('"').strip("'")
                if name:
                    return name
    return root.name


def version_key(tag: str) -> tuple:
    """把标签按版本号切分为可比较的元组。"""
    parts = re.split(r"[._\-v]", tag)
    out = []
    for part in parts:
        if part.isdigit():
            out.append((0, int(part)))
        elif part:
            out.append((1, part))
    return tuple(out)


def list_tags(repo: str | Path) -> list[str]:
    raw = git(repo, "tag", "--list")
    tags = [t.strip() for t in raw.splitlines() if t.strip()]
    return sorted(tags, key=version_key)


def fold_tags(tags: list[str]) -> list[str]:
    """同一 minor 系列只保留最后一个补丁版本，减少无意义的相邻比较。"""
    kept: dict[str, str] = {}
    for tag in tags:
        nums = re.findall(r"\d+", tag)
        key = ".".join(nums[:2]) if len(nums) >= 2 else tag
        kept[key] = tag
    result = [kept[k] for k in kept]
    return sorted(result, key=version_key)


def sample_tags(tags: list[str], limit: int) -> list[str]:
    """等间隔抽样，保证覆盖整个生命周期。"""
    if limit <= 0 or len(tags) <= limit:
        return tags
    step = len(tags) / float(limit)
    picked = [tags[min(len(tags) - 1, int(i * step))] for i in range(limit)]
    unique = []
    for tag in picked:
        if tag not in unique:
            unique.append(tag)
    return unique


def parse_commits(repo: str | Path) -> list[dict[str, Any]]:
    """解析 git log --numstat，返回提交行与文件变更行。"""
    fmt = "--pretty=format:" + FIELD_SEP.join(["%H", "%an", "%ae", "%at", "%P", "%s", "%b"]) + BLOCK_SEP
    raw = git(repo, "log", "--numstat", "--no-renames", fmt)
    records: list[dict[str, Any]] = []
    for chunk in raw.split(RECORD_SEP):
        chunk = chunk.strip("\n")
        if not chunk:
            continue
        fields = chunk.split(FIELD_SEP)
        if len(fields) < 7:
            continue
        sha, author, email, ts, parents, subject = fields[:6]
        tail = FIELD_SEP.join(fields[6:])
        body, _, numstat = tail.partition(BLOCK_SEP)
        files = []
        for line in numstat.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            ins_raw, del_raw, path = parts[0], parts[1], parts[2]
            ins = int(ins_raw) if ins_raw.isdigit() else 0
            dels = int(del_raw) if del_raw.isdigit() else 0
            files.append((path, ins, dels))
        records.append({
            "sha": sha,
            "author": author,
            "email": email,
            "committed_at": int(ts),
            "parents": parents,
            "subject": subject,
            "body": body,
            "files": files,
        })
    return records


def build_stats(records: list[dict[str, Any]], repo: str | Path) -> dict[str, Any]:
    """从提交记录汇总仓库级统计。"""
    commits = [r for r in records]
    merges = [r for r in commits if len(r["parents"].split()) > 1]
    non_merge = [r for r in commits if len(r["parents"].split()) <= 1]
    fixes = [r for r in non_merge if classify(r["subject"], r["body"]) == "fix"]

    authors = Counter(r["author"] for r in non_merge)
    bots = Counter(r["author"] for r in non_merge if BOT_PATTERN.search(r["author"]))
    monthly = Counter()
    monthly_fix = Counter()
    for r in non_merge:
        month = datetime.fromtimestamp(r["committed_at"], tz=timezone.utc).strftime("%Y-%m")
        monthly[month] += 1
        if r in fixes:
            monthly_fix[month] += 1

    change_types = Counter(classify(r["subject"], r["body"]) for r in non_merge)
    top_author = authors.most_common(1)
    bus = round(top_author[0][1] / len(non_merge), 3) if top_author and non_merge else 0.0

    ordered = sorted(commits, key=lambda x: x["committed_at"])
    first = ordered[0] if ordered else None
    last = ordered[-1] if ordered else None
    to_date = lambda ts: datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

    return {
        "name": project_name(repo),
        "head": git(repo, "rev-parse", "HEAD").strip(),
        "first_commit": first["sha"] if first else "",
        "first_date": to_date(first["committed_at"]) if first else "",
        "last_date": to_date(last["committed_at"]) if last else "",
        "total": len(commits),
        "merge": len(merges),
        "nonmerge": len(non_merge),
        "fix": len(fixes),
        "fix_ratio": round(len(fixes) / len(non_merge), 3) if non_merge else 0.0,
        "fix_ratio_all": round(len(fixes) / len(commits), 3) if commits else 0.0,
        "n_authors": len(authors),
        "top_authors": dict(authors.most_common(5)),
        "bus_factor_share": bus,
        "bots": dict(bots.most_common(4)),
        "bot_commits": sum(bots.values()),
        "monthly": dict(sorted(monthly.items())),
        "monthly_fix": dict(sorted(monthly_fix.items())),
        "change_types": dict(change_types.most_common()),
    }


def blame_line_commit(repo: str | Path, rev: str, path: str, line: int) -> str | None:
    """用 git blame 找出某一行在指定版本中最后一次被修改的提交。"""
    out = git(repo, "blame", "-w", "-s", "-L", f"{line},{line}", rev, "--", path)
    if not out.strip():
        return None
    return out.split()[0].lstrip("^")
