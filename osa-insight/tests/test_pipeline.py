"""流水线级测试：接口差异判定、报告渲染与三阶段串联（需要本地 git）。"""

import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

from osa_insight import evolution, report

HAS_GIT = shutil.which("git") is not None


def test_api_diff_breaking_rules():
    old = {
        "pkg.mod.keep": ("function", "(self, a, b)"),
        "pkg.mod.gone": ("function", "(self)"),
        "pkg.mod.order": ("function", "(self, a, b)"),
        "pkg.mod.grow": ("function", "(self, a)"),
    }
    new = {
        "pkg.mod.keep": ("function", "(self, a, b)"),
        "pkg.mod.order": ("function", "(self, b, a)"),
        "pkg.mod.grow": ("function", "(self, a, c)"),
        "pkg.mod.fresh": ("function", "(self)"),
    }
    rows = evolution.api_diff(old, new, "1.0", "1.1")
    kinds = {r["name"]: r["change_type"] for r in rows}
    assert kinds["pkg.mod.gone"] == "removed"
    assert kinds["pkg.mod.fresh"] == "added"
    assert kinds["pkg.mod.order"] == "signature_changed"
    breaking = {r["name"] for r in rows if r["is_breaking"]}
    assert "pkg.mod.gone" in breaking and "pkg.mod.order" in breaking
    assert "pkg.mod.grow" in breaking
    assert "pkg.mod.keep" not in kinds


def test_api_snapshot_collects_public_items():
    sources = {
        "pkg/mod.py": textwrap.dedent(
            '''
            def public(a):
                pass


            def _private():
                pass


            class Thing:
                def method(self, x):
                    pass
            '''
        )
    }
    snapshot = evolution.api_snapshot(sources)
    names = set(snapshot)
    assert "pkg.mod.public" in names
    assert "pkg.mod._private" not in names
    assert "pkg.mod.Thing" in names and "pkg.mod.Thing.method" in names


def test_report_render(tmp_path):
    metrics = {
        "commits": {"name": "demo", "head": "abc", "first_date": "2024-01-01",
                    "last_date": "2024-02-01", "total": 3, "merge": 0, "nonmerge": 3,
                    "fix": 1, "fix_ratio": 0.33, "n_authors": 2, "bus_factor_share": 0.67,
                    "monthly": {"2024-01": 2, "2024-02": 1},
                    "monthly_fix": {"2024-01": 1},
                    "change_types": {"fix": 1, "feat": 2}},
        "hotspots": [{"path": "pkg/a.py", "churn": 12, "commits": 2, "fix_commits": 1,
                      "fix_density": 0.5}],
        "static": {"modules": 1, "functions": 2, "loc": 20, "mean_cc": 2.0, "median_cc": 2,
                   "p95_cc": 3, "max_cc": 3, "gt10": 0, "gt15": 0, "doc_ratio": 0.5},
        "szz": {"processed_fix_commits": 1, "linked_rows": 2, "unique_bug_commits": 1,
                "median_lifetime": 10.0, "mean_lifetime": 12.0,
                "top_fix_files": [], "top_bug_commits": [], "lifetimes": [5, 9]},
        "api": {"tags": 2, "snapshots": 4, "changes": 1, "added": 1, "removed": 0,
                "signature_changed": 0, "breaking": 0, "breaking_ratio": 0.0},
        "api_breaking": [],
        "tag_metrics": [{"tag": "1.0", "loc": 10, "n_functions": 1},
                        {"tag": "1.1", "loc": 20, "n_functions": 2}],
        "mutation": {"total": 4, "killed": 2, "survived": 2, "score": 0.5,
                     "by_operator": {"ROR": {"killed": 2, "total": 4, "score": 0.5}},
                     "survivors": []},
        "coverage": {"total": 80.0, "files": {}},
        "function_coverage": [{"path": "pkg/a.py", "qualname": "f", "complexity": 2,
                               "length": 5, "func_cov": 0.8}],
        "mutants": [],
    }
    result = report.render(metrics, tmp_path)
    assert (tmp_path / "metrics.json").is_file()
    assert (tmp_path / "report.md").is_file()
    assert (tmp_path / "report.html").is_file()
    payload = json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
    assert payload["commits"]["name"] == "demo"
    assert any(name.endswith(".png") for name in result["charts"])


@pytest.mark.skipif(not HAS_GIT, reason="本机未安装 git")
def test_pipeline_end_to_end(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "mod.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_mod.py").write_text(
        "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    env = {"GIT_AUTHOR_NAME": "tester", "GIT_AUTHOR_EMAIL": "t@x",
           "GIT_COMMITTER_NAME": "tester", "GIT_COMMITTER_EMAIL": "t@x"}
    steps = [
        ["git", "init"],
        ["git", "add", "."],
        ["git", "commit", "-m", "feat: init pkg"],
    ]
    if HAS_GIT:
        for step in steps:
            subprocess.run(step, cwd=repo, check=True, env={**env})
        out = tmp_path / "out"
        from osa_insight.cli import main as cli_main
        assert cli_main(["scan", "--repo", str(repo), "--out", str(out),
                         "--stage", "collect", "--max-tags", "2", "--szz-max", "5"]) == 0
        assert (out / "checkpoint_collect.json").is_file()
        payload = json.loads((out / "checkpoint_collect.json").read_text(encoding="utf-8"))
        assert payload["commits"]["total"] == 1
        assert payload["commits"]["name"] == "repo"
        assert payload["static"]["functions"] >= 1
