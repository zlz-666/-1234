"""存储层：核心存储类 qwerty。

课程要求把项目中的某个实体/类/数据库命名为 qwerty，本模块即该实体：
类名为 qwerty，数据库文件为 osa_insight.sqlite3，全部结果表以 qwerty_ 为前缀。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Sequence

SCHEMA_VERSION = 2

DDL = """
CREATE TABLE IF NOT EXISTS qwerty_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS qwerty_repo (
    repo_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT,
    path         TEXT,
    head_commit  TEXT,
    first_commit TEXT,
    first_date   TEXT,
    last_date    TEXT
);

CREATE TABLE IF NOT EXISTS qwerty_commit (
    sha          TEXT PRIMARY KEY,
    repo_id      INTEGER REFERENCES qwerty_repo(repo_id),
    author       TEXT,
    email        TEXT,
    committed_at INTEGER,
    parents      TEXT,
    subject      TEXT,
    change_type  TEXT,
    is_fix       INTEGER,
    is_merge     INTEGER
);

CREATE TABLE IF NOT EXISTS qwerty_file_change (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id    INTEGER REFERENCES qwerty_repo(repo_id),
    sha        TEXT,
    path       TEXT,
    insertions INTEGER,
    deletions  INTEGER
);

CREATE TABLE IF NOT EXISTS qwerty_function (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id     INTEGER,
    revision    TEXT,
    path        TEXT,
    qualname    TEXT,
    lineno      INTEGER,
    end_lineno  INTEGER,
    length      INTEGER,
    complexity  INTEGER,
    max_nesting INTEGER,
    n_args      INTEGER,
    has_doc     INTEGER,
    n_raises    INTEGER
);

CREATE TABLE IF NOT EXISTS qwerty_module (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id  INTEGER,
    revision TEXT,
    path     TEXT,
    loc      INTEGER,
    imports  INTEGER
);

CREATE TABLE IF NOT EXISTS qwerty_api (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id   INTEGER,
    tag       TEXT,
    name      TEXT,
    kind      TEXT,
    signature TEXT
);

CREATE TABLE IF NOT EXISTS qwerty_api_change (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id        INTEGER,
    from_tag       TEXT,
    to_tag         TEXT,
    name           TEXT,
    kind           TEXT,
    change_type    TEXT,
    is_breaking    INTEGER,
    old_signature  TEXT,
    new_signature  TEXT
);

CREATE TABLE IF NOT EXISTS qwerty_finding (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id  INTEGER,
    kind     TEXT,
    severity TEXT,
    path     TEXT,
    qualname TEXT,
    lineno   INTEGER,
    detail   TEXT
);

CREATE TABLE IF NOT EXISTS qwerty_mutant (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id  INTEGER,
    path     TEXT,
    qualname TEXT,
    lineno   INTEGER,
    operator TEXT,
    status   TEXT,
    duration REAL
);

CREATE TABLE IF NOT EXISTS qwerty_szz (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id       INTEGER,
    fix_sha       TEXT,
    bug_sha       TEXT,
    path          TEXT,
    lifetime_days REAL
);

CREATE INDEX IF NOT EXISTS idx_commit_type ON qwerty_commit(change_type);
CREATE INDEX IF NOT EXISTS idx_commit_fix ON qwerty_commit(is_fix);
CREATE INDEX IF NOT EXISTS idx_fc_path ON qwerty_file_change(path);
CREATE INDEX IF NOT EXISTS idx_fc_sha ON qwerty_file_change(sha);
CREATE INDEX IF NOT EXISTS idx_func_path ON qwerty_function(path);
CREATE INDEX IF NOT EXISTS idx_api_tag ON qwerty_api(tag);
CREATE INDEX IF NOT EXISTS idx_szz_fix ON qwerty_szz(fix_sha);
"""


class qwerty:
    """结果库的统一入口：建表、写入、查询与运行元信息。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.init_schema()

    # ---------------------------------------------------------------- 结构
    def init_schema(self) -> None:
        self.conn.executescript(DDL)
        self.conn.execute(
            "INSERT OR REPLACE INTO qwerty_meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.conn.commit()

    def schema_version(self) -> str:
        row = self.conn.execute(
            "SELECT value FROM qwerty_meta WHERE key = 'schema_version'"
        ).fetchone()
        return row["value"] if row else ""

    def reset(self) -> None:
        """清空全部结果表，保留结构与元信息（重复运行保持幂等）。"""
        tables = [
            "qwerty_commit", "qwerty_file_change", "qwerty_function", "qwerty_module",
            "qwerty_api", "qwerty_api_change", "qwerty_finding", "qwerty_mutant",
            "qwerty_szz", "qwerty_repo",
        ]
        for name in tables:
            self.conn.execute(f"DELETE FROM {name}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    # ---------------------------------------------------------------- 写入
    def add_repo(self, name: str, path: str, head: str, first_commit: str,
                 first_date: str, last_date: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO qwerty_repo(name, path, head_commit, first_commit, first_date, last_date)"
            " VALUES (?,?,?,?,?,?)",
            (name, path, head, first_commit, first_date, last_date),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def add_commits(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO qwerty_commit"
            "(sha, repo_id, author, email, committed_at, parents, subject, change_type, is_fix, is_merge)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(r[0], repo_id, *r[1:]) for r in rows],
        )
        self.conn.commit()

    def add_file_changes(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_file_change(repo_id, sha, path, insertions, deletions)"
            " VALUES (?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_functions(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_function(repo_id, revision, path, qualname, lineno, end_lineno,"
            " length, complexity, max_nesting, n_args, has_doc, n_raises)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_modules(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_module(repo_id, revision, path, loc, imports) VALUES (?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_api(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_api(repo_id, tag, name, kind, signature) VALUES (?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_api_changes(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_api_change(repo_id, from_tag, to_tag, name, kind, change_type,"
            " is_breaking, old_signature, new_signature) VALUES (?,?,?,?,?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_findings(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_finding(repo_id, kind, severity, path, qualname, lineno, detail)"
            " VALUES (?,?,?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_mutants(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_mutant(repo_id, path, qualname, lineno, operator, status, duration)"
            " VALUES (?,?,?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def add_szz(self, repo_id: int, rows: Iterable[Sequence[Any]]) -> None:
        self.conn.executemany(
            "INSERT INTO qwerty_szz(repo_id, fix_sha, bug_sha, path, lifetime_days)"
            " VALUES (?,?,?,?,?)",
            [(repo_id, *r) for r in rows],
        )
        self.conn.commit()

    def set_json(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO qwerty_meta(key, value) VALUES (?,?)",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.conn.commit()

    # ---------------------------------------------------------------- 查询
    def counts(self) -> dict[str, int]:
        result = {}
        for table in ("repo", "commit", "file_change", "function", "module", "api",
                      "api_change", "finding", "mutant", "szz"):
            row = self.conn.execute(f"SELECT COUNT(*) AS n FROM qwerty_{table}").fetchone()
            result[table] = int(row["n"])
        return result

    def monthly_activity(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT strftime('%Y-%m', committed_at, 'unixepoch') AS m, COUNT(*) AS n"
            " FROM qwerty_commit WHERE is_merge = 0 GROUP BY m ORDER BY m"
        ).fetchall()
        return {r["m"]: int(r["n"]) for r in rows}

    def monthly_fix(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT strftime('%Y-%m', committed_at, 'unixepoch') AS m, COUNT(*) AS n"
            " FROM qwerty_commit WHERE is_fix = 1 AND is_merge = 0 GROUP BY m ORDER BY m"
        ).fetchall()
        return {r["m"]: int(r["n"]) for r in rows}

    def change_type_dist(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT change_type AS t, COUNT(*) AS n FROM qwerty_commit"
            " WHERE is_merge = 0 GROUP BY t ORDER BY n DESC"
        ).fetchall()
        return {r["t"]: int(r["n"]) for r in rows}

    def hotspots(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT fc.path AS path,
                   SUM(fc.insertions + fc.deletions) AS churn,
                   COUNT(DISTINCT fc.sha) AS commits,
                   SUM(CASE WHEN c.is_fix = 1 THEN 1 ELSE 0 END) AS fix_hits
            FROM qwerty_file_change fc
            LEFT JOIN qwerty_commit c ON c.sha = fc.sha
            GROUP BY fc.path
            ORDER BY churn DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            commits = int(r["commits"]) or 1
            out.append({
                "path": r["path"],
                "churn": int(r["churn"] or 0),
                "commits": int(r["commits"]),
                "fix_commits": int(r["fix_hits"] or 0),
                "fix_density": round(int(r["fix_hits"] or 0) / commits, 3),
            })
        return out

    def top_authors(self, limit: int = 5) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT author, COUNT(*) AS n FROM qwerty_commit"
            " WHERE is_merge = 0 GROUP BY author ORDER BY n DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return {r["author"]: int(r["n"]) for r in rows}

    def functions_by_path(self, path: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT qualname, lineno, end_lineno, complexity, length FROM qwerty_function"
            " WHERE path = ? ORDER BY lineno",
            (path,),
        ).fetchall()
        return [dict(r) for r in rows]
