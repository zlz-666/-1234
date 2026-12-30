# OSA-Insight

开源软件仓库演化与缺陷倾向分析工具。以本地 Git 仓库为唯一输入，输出中文图表、指标文件与 SQLite 结果库。

课程要求中的实体命名已落实在存储层：核心类为 `qwerty`，数据库文件为 `osa_insight.sqlite3`，全部结果表以 `qwerty_` 为前缀。

## 功能

- 提交采集与分类：解析 `git log --numstat`，按类型前缀与关键词判定 fix/feat/refactor/chore 等
- 仓库统计：作者集中度、bus factor、月度活动、热点文件与修复密度
- 静态度量：LibCST 函数级圈复杂度、嵌套深度、长度、参数、文档字符串与公共接口签名
- 约束检查：Z3 判定条件恒真恒假、if/elif 分支不可达与 else 死分支
- 版本演化：历史源码快照、相邻版本接口新增/删除/签名变更与破坏性判定
- 缺陷溯源：SZZ 简化实现，统计缺陷引入到修复的存活天数
- 测试充分性：四类变异算子（ROR/AOR/LCR/CRP）、两轮判定、行覆盖率映射到函数

## 安装

```bash
pip install -r requirements.txt
```

需要 Python 3.9 及以上，并在 PATH 中可用的 `git`。

## 运行

三阶段可分别执行，每阶段结束写出检查点，中断后可从下一阶段继续：

```bash
python -m osa_insight scan --repo ../repo_click --out analysis_output --stage collect
python -m osa_insight scan --repo ../repo_click --out analysis_output --stage mutate
python -m osa_insight scan --repo ../repo_click --out analysis_output --stage report
```

可选参数：`--max-tags`（接口演化抽样版本数，默认 30）、`--szz-max`（SZZ 处理修复提交数，默认 60）、
`--max-mutants`（变异体总数，默认 30）、`--per-file`（每文件变异体数，默认 4）。

## 产物

- `osa_insight.sqlite3`：SQLite 结果库（12 张 `qwerty_*` 表）
- `metrics.json`：全部指标汇总
- `charts/`：七张中文图表
- `report.md`、`report.html`：图文报告
- `checkpoint_collect.json`、`checkpoint_mutate.json`：阶段检查点

## 测试

```bash
python -m pytest tests -q
```

## 目录

```
osa_insight/
  qwerty.py     存储层（核心类 qwerty）
  gitminer.py   提交采集与分类
  codemodel.py  LibCST 度量与接口抽取
  z3check.py    约束与分支链检查
  evolution.py  版本快照、接口差异、SZZ
  mutate.py     变异测试与覆盖率
  report.py     指标汇总与报告生成
  cli.py        三阶段命令行与检查点
tests/          单元测试与流水线测试
```
