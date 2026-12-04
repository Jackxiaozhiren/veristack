"""Self-contained single-page HTML audit report with inline SVG charts.

No external scripts, styles, fonts or images are referenced. Every dynamic
value is escaped; every chart is generated from artifacts of the same run.
"""

from __future__ import annotations

import html
from typing import Any

from .contracts import PipelineReport

_STAGES = ("completeness", "validity", "uniqueness", "consistency", "accuracy", "timeliness")


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _quality_svg(dimensions: dict[str, float], overall: float) -> str:
    rows: list[str] = []
    for index, name in enumerate(_STAGES):
        y = 28 + index * 32
        value = dimensions.get(name)
        if value is None:
            rows.append(
                f'<text x="16" y="{y + 12}" class="lbl">{name}</text>'
                f'<rect x="170" y="{y}" width="420" height="14" rx="7" class="track"/>'
                f'<text x="606" y="{y + 12}" class="muted">未测量</text>'
            )
        else:
            width = max(3.0, min(420.0, float(value) * 4.2))
            rows.append(
                f'<text x="16" y="{y + 12}" class="lbl">{name}</text>'
                f'<rect x="170" y="{y}" width="420" height="14" rx="7" class="track"/>'
                f'<rect x="170" y="{y}" width="{width:.1f}" height="14" rx="7" '
                'class="fill" fill="url(#qg)"/>'
                f'<text x="606" y="{y + 12}" class="val">{float(value):.1f}</text>'
            )
    return (
        '<svg viewBox="0 0 680 230" role="img" aria-label="六维数据质量评分">'
        '<defs><linearGradient id="qg" x1="0" x2="1">'
        '<stop offset="0" stop-color="#2563eb"/><stop offset="1" stop-color="#0ea5e9"/>'
        '</linearGradient></defs>'
        f'<text x="16" y="14" class="cap">总体质量分 {overall:.1f} / 100</text>'
        + "".join(rows)
        + "</svg>"
    )


def _issue_table(report: PipelineReport, graph: dict[str, Any]) -> str:
    counts = sorted(report.scan.issue_types.items(), key=lambda item: (-item[1], item[0]))[:6]
    issue_rows = "".join(
        f"<tr><td><code>{_esc(name)}</code></td><td>{int(count)}</td>"
        f'<td><span class="minibar" style="width:{min(120, int(count) * 12)}px"></span></td></tr>'
        for name, count in counts
    ) or "<tr><td colspan=3>本次扫描未发现可分类问题</td></tr>"
    evidence = list(graph.get("nodes", []))[:5]
    evidence_rows = "".join(
        "<tr><td><code>"
        + _esc(str(item.get("id", "")))
        + "</code></td><td>"
        + _esc(str(item.get("claim", "")))
        + "</td><td>"
        + _esc(
            ", ".join(
                f"{key}={value}"
                for key, value in dict(item.get("result", {})).items()
                if key in {"null_count", "distinct_count", "column_type"}
            )
            or "—"
        )
        + "</td></tr>"
        for item in evidence
    ) or "<tr><td colspan=3>无证据节点</td></tr>"
    return (
        "<div class='grid2'><div><h4>问题类型 Top 6</h4>"
        "<table><thead><tr><th>类型</th><th>数量</th><th>分布</th></tr></thead><tbody>"
        + issue_rows
        + "</tbody></table></div><div><h4>证据节点（可追溯）</h4>"
        "<table><thead><tr><th>ID</th><th>声明</th><th>关键统计</th></tr></thead><tbody>"
        + evidence_rows
        + "</tbody></table></div></div>"
    )


def _repair_panel(before: float, after: float | None, repair: dict[str, Any] | None) -> str:
    if after is None:
        return (
            '<div class="callout">本次未生成修复副本。使用 <code>veristack demo --apply-repair</code> '
            "可显示修复前后质量分对比；修复只允许写入副本并保留回滚工件。</div>"
        )
    changed = "—" if repair is None else _esc(repair.get("rows_changed", "—"))
    return (
        '<div class="compare">'
        f'<div class="bar before"><span>修复前</span><b>{before:.1f}</b></div>'
        f'<div class="bar after"><span>修复副本</span><b>{after:.1f}</b></div>'
        f"</div><p class='note'>变更行数：{changed}；源文件未被覆盖，修复副本与回滚工件位于同一产物目录。</p>"
    )


def _dag_svg(graph: dict[str, Any]) -> str:
    nodes = list(graph.get("nodes", []))[:8]
    insights = list(graph.get("insights", []))[:3]
    positions: dict[str, tuple[float, float]] = {}
    parts: list[str] = []
    for index, node in enumerate(nodes):
        y = 24 + index * 30
        node_id = str(node.get("id", f"ev-{index}"))
        positions[node_id] = (190.0, y + 9.0)
        parts.append(
            f'<rect x="18" y="{y}" width="172" height="19" rx="5" class="nodebox"/>'
            f'<text x="26" y="{y + 14}" class="node">{_esc(node_id)} · {_esc(str(node.get("source_type", "")))}</text>'
        )
    for index, insight in enumerate(insights):
        y = 50 + index * 56
        insight_id = str(insight.get("id", f"ins-{index:03d}"))
        positions[insight_id] = (430.0, y + 16.0)
        parts.append(
            f'<rect x="430" y="{y}" width="232" height="33" rx="6" class="insightbox"/>'
            f'<text x="438" y="{y + 20}" class="node">{_esc(insight_id)} · {_esc(str(insight.get("finding", ""))[:34])}</text>'
        )
    for edge in graph.get("edges", []):
        source = positions.get(str(edge.get("from_id", "")))
        target = positions.get(str(edge.get("to_id", "")))
        if source and target:
            parts.append(
                f'<line x1="{source[0]}" y1="{source[1]}" x2="{target[0]}" y2="{target[1]}" '
                f'class="edge" marker-end="url(#arrow)"/>'
            )
    return (
        '<svg viewBox="0 0 680 230" role="img" aria-label="证据溯源有向图">'
        '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" '
        'orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#94a3b8"/></marker></defs>'
        '<text x="18" y="14" class="cap">证据节点 → 结论（完整图见 evidence_graph.json）</text>'
        + "".join(parts)
        + "</svg>"
    )


def _guardrails(graph: dict[str, Any]) -> str:
    badges: list[str] = []
    for check in graph.get("guardrail_results", []):
        passed = bool(check.get("passed"))
        status = "PASS" if passed else "REVIEW"
        badges.append(
            f'<span class="badge {"ok" if passed else "warn"}">'
            f'{_esc(check.get("name", "guardrail"))}: {status}</span>'
        )
    return (
        '<div class="badges">'
        + ("".join(badges) or '<span class="badge warn">未记录护栏结果</span>')
        + "</div><p class='note'>护栏是门禁而非许可：REVIEW 表示需要人工确认识别策略，不代表结论被自动接受。</p>"
    )


def _curve_svg(curve: list[tuple[float, float, float]], report: PipelineReport, beta: float) -> str:
    left, right, top, bottom = 58.0, 646.0, 30.0, 226.0
    max_error = max([beta * 2.0, *(error for _, _, error in curve), report.certification.observed_error])
    max_error = min(1.0, max(0.12, max_error * 1.15))

    def point(automation: float, error: float) -> tuple[float, float]:
        return (
            left + automation * (right - left),
            bottom - min(error, max_error) / max_error * (bottom - top),
        )

    ordered = sorted(curve, key=lambda item: item[1])
    path = " ".join(
        f"{'M' if index == 0 else 'L'}{point(a, e)[0]:.1f},{point(a, e)[1]:.1f}"
        for index, (_, a, e) in enumerate(ordered)
    )
    dots = "".join(
        f'<circle cx="{point(a, e)[0]:.1f}" cy="{point(a, e)[1]:.1f}" r="3.5" class="dot"/>'
        for _, a, e in ordered
    )
    beta_y = point(0.0, beta)[1]
    op_x, op_y = point(
        report.certification.automation_rate, report.certification.observed_error
    )
    grid = "".join(
        f'<line x1="{left}" y1="{point(0, value)[1]:.1f}" x2="{right}" '
        f'y2="{point(0, value)[1]:.1f}" class="grid"/>'
        for value in (0.0, 0.05, 0.10, 0.15)
        if value <= max_error
    )
    return (
        '<svg viewBox="0 0 680 260" role="img" aria-label="风险覆盖率曲线">'
        '<text x="58" y="14" class="cap">风险–覆盖率：横轴自动化率，纵轴自动化子集错误率</text>'
        + grid
        + f'<line x1="{left}" y1="{beta_y:.1f}" x2="{right}" y2="{beta_y:.1f}" class="beta"/>'
        + f'<text x="{right - 66}" y="{beta_y - 6:.1f}" class="redtext">β = {beta}</text>'
        + f'<path d="{path}" class="curve"/>'
        + dots
        + f'<circle cx="{op_x:.1f}" cy="{op_y:.1f}" r="7" class="operating"/>'
        + f'<text x="{left}" y="{bottom + 18}" class="lbl">0</text>'
        + f'<text x="{right - 10}" y="{bottom + 18}" class="lbl">1</text>'
        + f'<text x="16" y="{top + 6}" class="lbl">err</text>'
        + "</svg>"
    )


def render_audit_html(
    report: PipelineReport,
    *,
    graph: dict[str, Any],
    repair: dict[str, Any] | None,
    before_score: float,
    after_score: float | None,
    curve: list[tuple[float, float, float]],
) -> str:
    """Render one auditable, offline HTML page from an existing pipeline run."""
    certification = report.certification
    certified = certification.status == "CERTIFIED"
    stamp_class = "stamp good" if certified else "stamp bad"
    guard = _guardrails(graph)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Veristack · 可验证审计报告</title>
<style>
:root{{--ink:#17212b;--muted:#64748b;--line:#e2e8f0;--blue:#2563eb;--red:#dc2626;--green:#059669}}
*{{box-sizing:border-box}}body{{margin:0;background:#f8fafc;color:var(--ink);font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}}
.wrap{{max-width:960px;margin:0 auto;padding:38px 26px 64px}}header{{border-bottom:3px solid var(--ink);padding-bottom:18px;margin-bottom:24px}}
.kicker{{font-size:11px;letter-spacing:.22em;text-transform:uppercase;color:var(--blue);font-weight:700}}
h1{{font-size:34px;line-height:1.15;margin:10px 0 6px}}h2{{font-size:19px;margin:34px 0 10px;padding-left:10px;border-left:4px solid var(--blue)}}
h4{{font-size:13px;margin:0 0 6px;color:var(--muted)}}p{{margin:8px 0}}.lede{{color:var(--muted);max-width:680px}}
.cards{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:20px 0}}
.card{{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 16px}}
.card small{{display:block;color:var(--muted);font-size:11px;letter-spacing:.08em}}.card b{{font-size:23px;display:block;margin-top:4px}}
section{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:16px 0;box-shadow:0 1px 2px rgba(15,23,42,.03)}}
svg{{width:100%;height:auto;display:block}}svg .lbl{{font-size:12px;fill:#334155}}svg .cap{{font-size:11px;fill:#64748b;letter-spacing:.05em}}
svg .muted{{font-size:11px;fill:#94a3b8}}svg .val{{font-size:12px;fill:#0f172a;font-weight:700}}svg .track{{fill:#eef2f7}}svg .fill{{opacity:.92}}
svg .nodebox{{fill:#eff6ff;stroke:#bfdbfe}}svg .insightbox{{fill:#f0fdf4;stroke:#bbf7d0}}svg .node{{font-size:11px;fill:#1e293b}}
svg .edge{{stroke:#94a3b8;stroke-width:1.2}}svg .grid{{stroke:#e2e8f0;stroke-width:1}}svg .beta{{stroke:#dc2626;stroke-width:1.6;stroke-dasharray:6 4}}
svg .redtext{{font-size:11px;fill:#dc2626}}svg .curve{{fill:none;stroke:#2563eb;stroke-width:2}}svg .dot{{fill:#2563eb}}
svg .operating{{fill:#fff;stroke:#0f172a;stroke-width:2.5}}
table{{width:100%;border-collapse:collapse;font-size:12px;margin-top:8px}}th,td{{border-bottom:1px solid var(--line);padding:7px 8px;text-align:left;vertical-align:top}}
th{{color:var(--muted);font-weight:600}}code{{background:#f1f5f9;border-radius:4px;padding:1px 5px;font-size:11px}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}.minibar{{display:block;height:7px;background:var(--blue);border-radius:4px;opacity:.7}}
.callout{{background:#fffbeb;border:1px solid #fde68a;border-radius:9px;padding:10px 12px;color:#92400e;font-size:13px}}
.note{{font-size:12px;color:var(--muted)}}.badges{{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}}
.badge{{font-size:11px;padding:4px 9px;border-radius:999px;border:1px solid}}.badge.ok{{color:#047857;background:#ecfdf5;border-color:#a7f3d0}}
.badge.warn{{color:#b45309;background:#fffbeb;border-color:#fde68a}}
.compare{{display:flex;gap:14px;align-items:end}}.bar{{flex:1;border-radius:9px;padding:10px 12px;color:#fff}}
.bar span{{display:block;font-size:11px;opacity:.8}}.bar b{{font-size:24px}}.bar.before{{background:#94a3b8;height:64px}}.bar.after{{background:var(--green);height:96px}}
.stamp{{display:inline-block;border:3px double;border-radius:10px;padding:8px 18px;font-weight:800;letter-spacing:.08em;transform:rotate(-4deg);font-size:22px}}
.stamp.good{{color:var(--green);border-color:var(--green)}}.stamp.bad{{color:var(--red);border-color:var(--red)}}
.kv{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;font-size:12px}}.kv div{{background:#f8fafc;border-radius:8px;padding:8px 10px}}
footer{{margin-top:30px;color:var(--muted);font-size:11px;border-top:1px solid var(--line);padding-top:12px}}
@media(max-width:720px){{.cards,.grid2,.kv{{grid-template-columns:1fr}}h1{{font-size:27px}}}}
@media print{{body{{background:#fff}}section{{break-inside:avoid;box-shadow:none}}}}
</style></head><body><div class="wrap">
<header><div class="kicker">Veristack · Detect → Analyze → Certify</div>
<h1>可验证数据分析审计报告</h1>
<p class="lede">本页完全离线自包含，所有图表由同一次真实运行的产物生成；不含外部 CDN、字体或脚本。质量为确定性扫描结果，认证为有限样本共形门禁结果。</p></header>
<div class="cards">
<div class="card"><small>STAGE 1 · 质量分</small><b>{report.scan.overall:.1f}</b><span class="note">{report.scan.issue_count} 个问题 / 门禁 {'PASS' if report.scan.quality_gate_passed else 'REVIEW'}</span></div>
<div class="card"><small>STAGE 2 · 证据图</small><b>{len(graph.get('nodes', []))} 节点</b><span class="note">critic = {_esc(report.critic_verdict)}</span></div>
<div class="card"><small>STAGE 3 · 认证</small><b>{_esc(certification.status)}</b><span class="note">β = {certification.beta} / 上界 {certification.error_upper_bound:.4f}</span></div>
</div>
<section><h2>阶段 1 · 数据质量与可修复性</h2>{_quality_svg(report.scan.dimensions, report.scan.overall)}
{_issue_table(report, graph)}{_repair_panel(before_score, after_score, repair)}</section>
<section><h2>阶段 2 · 证据溯源与因果护栏</h2>
{_dag_svg(graph)}{guard}</section>
<section><h2>阶段 3 · 风险–覆盖率与认证印章</h2>
{_curve_svg(curve, report, certification.beta)}
<div class="kv"><div>自动化率 <b>{certification.automation_rate:.3f}</b></div><div>观察错误率 <b>{certification.observed_error:.4f}</b></div>
<div>评估样本 <b>{certification.evaluated}</b></div><div>决策理由 <b>{_esc(certification.reason)}</b></div></div>
<p>{_esc(certification.status)}：{'规则通过有限样本误差上界门禁。' if certified else '门禁拒绝发证；不得把候选覆盖率当作已部署性能。'}</p>
<div class="{stamp_class}">{_esc(certification.status)}</div></section>
<footer>运行 ID：{_esc(report.analysis_run_id)} · 扫描 ID：{_esc(report.scan.scan_id)} · 数据集摘要：{_esc(report.scan.dataset_sha256[:16])}… · 所有数值来自同一运行的 JSON 产物。</footer>
</div></body></html>
"""
