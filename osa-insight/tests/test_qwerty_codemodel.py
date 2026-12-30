"""存储层、静态度量与约束检查的单元测试。"""

import tempfile
import textwrap
from pathlib import Path

from osa_insight import codemodel, gitminer, mutate, z3check
from osa_insight.qwerty import SCHEMA_VERSION, qwerty

SAMPLE = textwrap.dedent(
    '''
    def simple(a, b):
        """文档字符串"""
        if a > b:
            return a
        return b


    def boolean_chain(x):
        if x > 0 and x < 10:
            return 1
        return 0
    '''
)


def test_schema_created(tmp_path):
    db = qwerty(tmp_path / "t.sqlite3")
    rows = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'qwerty_%'"
    ).fetchall()
    names = {r["name"] for r in rows}
    assert {"qwerty_repo", "qwerty_commit", "qwerty_function", "qwerty_mutant"} <= names
    assert db.schema_version() == str(SCHEMA_VERSION)
    db.close()


def test_insert_and_counts(tmp_path):
    db = qwerty(tmp_path / "t.sqlite3")
    repo_id = db.add_repo("demo", "/tmp/demo", "head", "first", "2024-01-01", "2024-02-01")
    db.add_commits(repo_id, [
        ("a1", "alice", "a@x", 1000, "", "fix: bug", "fix", 1, 0),
        ("a2", "bob", "b@x", 2000, "", "feat: add", "feat", 0, 0),
    ])
    db.add_file_changes(repo_id, [("a1", "pkg/a.py", 10, 2), ("a2", "pkg/a.py", 5, 1)])
    counts = db.counts()
    assert counts["commit"] == 2
    assert counts["file_change"] == 2
    assert db.top_authors(5)["alice"] == 1
    spots = db.hotspots(5)
    assert spots[0]["path"] == "pkg/a.py"
    assert spots[0]["churn"] == 18
    # 重复写入保持幂等
    db.add_commits(repo_id, [("a1", "alice", "a@x", 1000, "", "fix: bug", "fix", 1, 0)])
    assert db.counts()["commit"] == 2
    db.close()


def test_function_metrics():
    functions, module, api = codemodel.analyze_module("pkg/demo.py", SAMPLE)
    by_name = {f["qualname"]: f for f in functions}
    assert set(by_name) == {"simple", "boolean_chain"}
    simple = by_name["simple"]
    assert simple["complexity"] == 2       # 1 + 一个 if
    assert simple["max_nesting"] == 1
    assert simple["has_doc"] == 1
    assert simple["n_args"] == 2
    # 布尔运算按节点计一个判定点：if + and
    assert by_name["boolean_chain"]["complexity"] == 3
    assert module["imports"] == 0
    assert {a["name"] for a in api} == {"simple", "boolean_chain"}


def test_private_names_excluded_from_api():
    source = "def _hidden():\n    pass\n\n\nclass Public:\n    def m(self):\n        pass\n"
    functions, _, api = codemodel.analyze_module("pkg/p.py", source)
    names = {a["name"] for a in api}
    assert "_hidden" not in names
    assert "Public" in names and "Public.m" in names


def test_z3_unreachable_and_tautology():
    assert z3check.check_condition("x > 5 and x < 3")[0] == "unreachable"
    assert z3check.check_condition("x == x")[0] == "tautology"
    assert z3check.check_condition("x > 1") is None
    # 含有函数调用等无法建模的表达式应跳过
    assert z3check.check_condition("len(items) > 0") is None


def test_z3_branch_chain():
    # 重复条件：第 2 个分支在前一条件取反后不可达
    findings = z3check.check_branch_chain(["x == 0", "x == 0"], has_else=False)
    assert any(f[0] == "branch_unreachable" for f in findings)
    # 相邻条件互斥且覆盖全集时，else 恒被覆盖
    findings = z3check.check_branch_chain(["x > 0", "x <= 0"], has_else=True)
    assert any(f[0] == "else_dead" for f in findings)
    # 互不覆盖的情况下不应误报
    assert z3check.check_branch_chain(["x > 5", "x < 3"], has_else=True) == []


def test_classify_priority():
    assert gitminer.classify("fix: crash on empty input") == "fix"
    assert gitminer.classify("feat(cli): add --verbose") == "feat"
    assert gitminer.classify("Revert \"add --verbose\"") == "revert"
    assert gitminer.classify("Merge pull request #10 from dev") == "merge"
    assert gitminer.classify("修复参数解析错误") == "fix"
    assert gitminer.classify("update readme wording") == "other"


def test_mutation_generation_and_apply():
    source = textwrap.dedent(
        '''
        def check(a, b):
            if a < b:
                return a + 1
            return 0
        '''
    )
    candidates = mutate.generate("pkg/m.py", source, per_file=4)
    assert candidates
    mutated = mutate.apply_mutation(source, candidates[0].index)
    assert mutated != source
    assert "def check" in mutated


def test_version_sorting():
    tags = ["2.10", "2.9", "1.0", "10.0", "2.9.2"]
    ordered = sorted(tags, key=gitminer.version_key)
    assert ordered[-1] == "10.0"
    assert ordered.index("2.9") < ordered.index("2.10")
    folded = gitminer.fold_tags(["2.9", "2.9.2", "3.0"])
    assert "2.9.2" in folded and "2.9" not in folded
