"""指标汇总与报告生成：图表、metrics.json、Markdown 与 HTML。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

FONT_CANDIDATES = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                   "WenQuanYi Zen Hei", "Source Han Sans SC"]

COLOR_MAIN = "#4a6d8c"
COLOR_FIX = "#d98b5f"
COLOR_BAR = "#8ba7c0"


def setup_font() -> str:
    available = {f.name for f in matplotlib.font_manager.fontManager.ttflist}
    for name in FONT_CANDIDATES:
        if name in available:
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150
    return plt.rcParams["font.sans-serif"][0]


def _save(fig, path: Path) -> None:
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def chart_monthly(metrics: dict[str, Any], out: Path) -> None:
    monthly = metrics["commits"]["monthly"]
    monthly_fix = metrics["commits"]["monthly_fix"]
    months = list(monthly.keys())
    totals = [monthly[m] for m in months]
    fixes = [monthly_fix.get(m, 0) for m in months]
    fig, ax = plt.subplots(figsize=(9, 3.6))
    ax.bar(months, totals, color=COLOR_MAIN, label="全部提交")
    ax.bar(months, fixes, color=COLOR_FIX, label="修复提交")
    step = max(1, len(months) // 10)
    ax.set_xticks(range(0, len(months), step))
    ax.set_xticklabels([months[i] for i in range(0, len(months), step)], rotation=45, fontsize=8)
    ax.set_ylabel("提交数")
    ax.set_title(f"{metrics['commits']['name']} 月度提交与修复提交")
    ax.legend(frameon=False, fontsize=8)
    _save(fig, out / "01_月度活动.png")


def chart_types(metrics: dict[str, Any], out: Path) -> None:
    dist = metrics["commits"]["change_types"]
    labels = list(dist.keys())[:8]
    values = [dist[k] for k in labels]
    fig, ax = plt.subplots(figsize=(7, 3.4))
    ax.barh(labels[::-1], values[::-1], color=COLOR_BAR)
    for y, v in enumerate(values[::-1]):
        ax.text(v + max(values) * 0.01, y, str(v), va="center", fontsize=8)
    ax.set_xlabel("提交数")
    ax.set_title("提交类型分布（非合并提交）")
    _save(fig, out / "02_提交类型.png")


def chart_hotspots(metrics: dict[str, Any], out: Path) -> None:
    spots = metrics["hotspots"][:10]
    if not spots:
        return
    names = [Path(s["path"]).name for s in spots]
    churn = [s["churn"] for s in spots]
    fixes = [s["fix_commits"] for s in spots]
    fig, ax = plt.subplots(figsize=(9, 3.6))
    ax.bar(range(len(names)), churn, color=COLOR_BAR, label="变更行数")
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels(names, rotation=30, ha="right", fontsize=8)
    ax.set_ylabel("累计增删行")
    ax2 = ax.twinx()
    ax2.plot(range(len(names)), fixes, color=COLOR_FIX, marker="o", label="修复提交数")
    ax2.set_ylabel("修复提交数", color=COLOR_FIX)
    ax.set_title("热点文件变更量与修复提交数")
    _save(fig, out / "03_热点文件.png")


def chart_lifetime(metrics: dict[str, Any], out: Path) -> None:
    lifetimes = metrics["szz"]["lifetimes"]
    if not lifetimes:
        return
    bins = [0, 7, 30, 90, 365, 730, 10 ** 6]
    labels = ["≤7天", "8-30天", "1-3月", "3-12月", "1-2年", ">2年"]
    counts = [0] * len(labels)
    for day in lifetimes:
        for i in range(len(bins) - 1):
            if bins[i] < day <= bins[i + 1] or (day == 0 and i == 0):
                counts[i] += 1
                break
    fig, ax = plt.subplots(figsize=(7, 3.4))
    ax.bar(labels, counts, color=COLOR_MAIN)
    for i, v in enumerate(counts):
        ax.text(i, v, str(v), ha="center", va="bottom", fontsize=8)
    ax.set_ylabel("关联数")
    ax.set_title(f"缺陷存活时间分布（中位 {metrics['szz']['median_lifetime']:.0f} 天）")
    _save(fig, out / "04_缺陷存活.png")


def chart_versions(metrics: dict[str, Any], out: Path) -> None:
    tags = metrics["tag_metrics"]
    if not tags:
        return
    labels = [t["tag"] for t in tags]
    loc = [t["loc"] for t in tags]
    fig, ax = plt.subplots(figsize=(9, 3.6))
    ax.plot(range(len(labels)), loc, marker="o", color=COLOR_MAIN, label="代码行数")
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, rotation=45, fontsize=8)
    ax.set_ylabel("代码行数", color=COLOR_MAIN)
    ax.set_title("版本代码规模演化")
    _save(fig, out / "05_版本演化.png")


def chart_mutation(metrics: dict[str, Any], out: Path) -> None:
    by_op = metrics["mutation"]["by_operator"]
    if not by_op:
        return
    ops = list(by_op.keys())
    killed = [by_op[o]["killed"] for o in ops]
    total = [by_op[o]["total"] for o in ops]
    alive = [t - k for t, k in zip(total, killed)]
    fig, ax = plt.subplots(figsize=(7, 3.4))
    ax.bar(ops, killed, color=COLOR_MAIN, label="杀死")
    ax.bar(ops, alive, bottom=killed, color="#cfd8e3", label="存活")
    for i, (k, t) in enumerate(zip(killed, total)):
        ax.text(i, t + 0.1, f"{k}/{t}", ha="center", fontsize=8)
    ax.set_ylabel("变异体数")
    ax.set_title(f"变异测试结果（得分 {metrics['mutation']['score']:.2f}）")
    ax.legend(frameon=False, fontsize=8)
    _save(fig, out / "06_变异测试.png")


def chart_coverage(metrics: dict[str, Any], out: Path) -> None:
    points = metrics["function_coverage"]
    if not points:
        return
    xs = [p["complexity"] for p in points]
    ys = [p["func_cov"] for p in points]
    sizes = [max(8, min(120, p["length"])) for p in points]
    fig, ax = plt.subplots(figsize=(7, 3.8))
    ax.scatter(xs, ys, s=sizes, alpha=0.55, color=COLOR_MAIN, edgecolors="none")
    ax.set_xlabel("圈复杂度")
    ax.set_ylabel("函数行覆盖率")
    ax.set_title(f"复杂度与覆盖率（整体 {metrics['coverage']['total']}%）")
    ax.grid(alpha=0.2)
    _save(fig, out / "07_复杂度与覆盖.png")


def build_metrics(db, collect: dict[str, Any], mutate_ckpt: dict[str, Any]) -> dict[str, Any]:
    """汇总指标。所有数值只从数据库与检查点读取，不重新计算。"""
    commits = collect["commits"]
    static = collect["static"]
    z3 = collect["z3"]
    mutation = mutate_ckpt["mutation"]
    coverage = mutate_ckpt["coverage"]
    return {
        "repo": collect["repo"],
        "commits": commits,
        "hotspots": db.hotspots(10),
        "szz": collect["szz"],
        "api": collect["api"],
        "api_breaking": collect["api_breaking"],
        "static": static,
        "z3": z3,
        "mutation": mutation,
        "coverage": coverage,
        "function_coverage": mutate_ckpt["function_coverage"],
        "tag_metrics": collect["tag_metrics"],
        "mutants": mutate_ckpt["mutants"],
        "db_counts": db.counts(),
        "charts": [],
    }


def render_markdown(metrics: dict[str, Any], charts: list[str]) -> str:
    c = metrics["commits"]
    s = metrics["static"]
    szz = metrics["szz"]
    api = metrics["api"]
    mut = metrics["mutation"]
    lines = [
        f"# {c['name']} 开源仓库演化与缺陷倾向分析报告",
        "",
        f"- 分析对象：{c['name']}（HEAD {c['head'][:10]}）",
        f"- 时间范围：{c['first_date']} 至 {c['last_date']}",
        f"- 提交总数：{c['total']}（合并 {c['merge']}，非合并 {c['nonmerge']}）",
        f"- 修复提交：{c['fix']}，占非合并提交 {c['fix_ratio']:.1%}",
        f"- 作者数：{c['n_authors']}，最大作者占比 {c['bus_factor_share']:.1%}",
        f"- 静态规模：{s['modules']} 个模块、{s['functions']} 个函数、{s['loc']} 行",
        f"- 复杂度：平均 {s['mean_cc']}、中位 {s['median_cc']}、P95 {s['p95_cc']}、最大 {s['max_cc']}",
        f"- 接口演化：{api['tags']} 个版本、{api['changes']} 处变更，破坏性 {api['breaking']}"
        f"（{api['breaking_ratio']:.1%}）",
        f"- SZZ：处理 {szz['processed_fix_commits']} 个修复提交，关联 {szz['linked_rows']} 条，"
        f"中位存活 {szz['median_lifetime']:.0f} 天",
        f"- 变异测试：{mut['total']} 个变异体，杀死 {mut['killed']} 个，得分 {mut['score']:.3f}",
        f"- 行覆盖率：{metrics['coverage']['total']}%",
        "",
        "## 图表",
        "",
    ]
    for name in charts:
        lines.append(f"![{name}](charts/{name})")
        lines.append("")
    lines += ["## 热点文件", "", "| 文件 | 变更行 | 提交数 | 修复提交 |", "| --- | --- | --- | --- |"]
    for spot in metrics["hotspots"]:
        lines.append(f"| {spot['path']} | {spot['churn']} | {spot['commits']} | {spot['fix_commits']} |")
    lines.append("")
    return "\n".join(lines)


def render_html(markdown_text: str, title: str) -> str:
    """把 Markdown 渲染为简易 HTML（不引入额外依赖）。"""
    import html as html_mod

    body = []
    for line in markdown_text.splitlines():
        if line.startswith("# "):
            body.append(f"<h1>{html_mod.escape(line[2:])}</h1>")
        elif line.startswith("## "):
            body.append(f"<h2>{html_mod.escape(line[3:])}</h2>")
        elif line.startswith("| "):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if set("".join(cells)) <= {"-", " "}:
                continue
            row = "".join(f"<td>{html_mod.escape(c)}</td>" for c in cells)
            body.append(f"<tr>{row}</tr>")
        elif line.startswith("!["):
            alt = line[2:line.index("]")]
            src = line[line.index("(") + 1:line.index(")")]
            body.append(f'<figure><img src="{html_mod.escape(src)}" alt="{html_mod.escape(alt)}">'
                        f'<figcaption>{html_mod.escape(alt)}</figcaption></figure>')
        elif line.startswith("- "):
            body.append(f"<p class='item'>{html_mod.escape(line[2:])}</p>")
        elif line.strip():
            body.append(f"<p>{html_mod.escape(line)}</p>")
    style = """
    body{font-family:"Microsoft YaHei",sans-serif;max-width:960px;margin:32px auto;line-height:1.7;color:#222}
    h1{font-size:24px;border-bottom:2px solid #4a6d8c;padding-bottom:8px}
    h2{font-size:18px;margin-top:28px;color:#33506b}
    table{border-collapse:collapse;width:100%;font-size:13px}
    td,th{border-bottom:1px solid #ddd;padding:6px 8px;text-align:left}
    tr:first-child td{font-weight:600;background:#f4f7fa}
    figure{margin:16px 0;text-align:center}
    img{max-width:100%}
    figcaption{font-size:12px;color:#666}
    .item{margin:2px 0}
    """
    return (f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
            f"<title>{html_mod.escape(title)}</title><style>{style}</style></head>"
            f"<body>{''.join(body)}</body></html>")


def render(metrics: dict[str, Any], out_dir: str | Path) -> dict[str, Any]:
    """生成图表、metrics.json、Markdown 与 HTML。"""
    out = Path(out_dir)
    charts_dir = out / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    font = setup_font()

    chart_funcs = [
        ("01_月度活动.png", chart_monthly),
        ("02_提交类型.png", chart_types),
        ("03_热点文件.png", chart_hotspots),
        ("04_缺陷存活.png", chart_lifetime),
        ("05_版本演化.png", chart_versions),
        ("06_变异测试.png", chart_mutation),
        ("07_复杂度与覆盖.png", chart_coverage),
    ]
    produced = []
    for name, fn in chart_funcs:
        try:
            fn(metrics, charts_dir)
            produced.append(name)
        except Exception as exc:  # 单图失败不影响其他产物
            print(f"[report] 图表 {name} 跳过：{exc}")

    metrics["charts"] = produced
    (out / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render_markdown(metrics, produced)
    (out / "report.md").write_text(markdown, encoding="utf-8")
    html_text = render_html(markdown, f"{metrics['commits']['name']} 演化分析报告")
    (out / "report.html").write_text(html_text, encoding="utf-8")
    return {"charts": produced, "font": font, "out": str(out)}
