"""Render MCP token-tax audit reports as ASCII receipt, SVG, Markdown, or JSON."""

from __future__ import annotations

import json
from xml.sax.saxutils import escape

from .analyzer import (
    FLAG_DEEP_SCHEMA,
    FLAG_HUGE_DESCRIPTION,
    FLAG_MISSING_DESCRIPTION,
    FLAG_REDUNDANT_OVERLAP,
    FLAG_REDUNDANT_SERVER,
)
from .models import DietReport, ServerAudit, ToolAudit

RECEIPT_INNER = 70  # Total line width = 70 + 4 ('| ' and ' |') = 74 chars

_SHORT_FLAG = {
    FLAG_HUGE_DESCRIPTION: "HUGE",
    FLAG_DEEP_SCHEMA: "DEEP",
    FLAG_MISSING_DESCRIPTION: "MISS",
    FLAG_REDUNDANT_OVERLAP: "OVLP",
    FLAG_REDUNDANT_SERVER: "DUP!",
}

_GRADE_COLORS = {
    "A": "#3fb950",
    "B": "#58a6ff",
    "C": "#d29922",
    "D": "#db6d28",
    "F": "#f85149",
}


def _trunc(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


def _row(text: str) -> str:
    return f"| {_trunc(text, RECEIPT_INNER):<{RECEIPT_INNER}} |"


def _row_lr(left: str, right: str) -> str:
    gap = RECEIPT_INNER - len(left) - len(right)
    if gap >= 1:
        return f"| {left}{' ' * gap}{right} |"
    avail = max(0, RECEIPT_INNER - len(right) - 1)
    return _row(f"{_trunc(left, avail)} {right}")


def _row_center(text: str) -> str:
    clipped = _trunc(text, RECEIPT_INNER)
    pad = RECEIPT_INNER - len(clipped)
    left = pad // 2
    right = pad - left
    return f"| {' ' * left}{clipped}{' ' * right} |"


def _double_border() -> str:
    return "+" + "=" * (RECEIPT_INNER + 2) + "+"


def _single_border() -> str:
    return "+" + "-" * (RECEIPT_INNER + 2) + "+"


def _server_badge(srv: ServerAudit) -> str:
    if srv.error and srv.tool_count == 0:
        return "ERR"
    marks: list[str] = []
    if FLAG_REDUNDANT_SERVER in srv.flags:
        marks.append("DUP!")
    tool_flags = {f for t in srv.tools for f in t.flags}
    if FLAG_HUGE_DESCRIPTION in tool_flags:
        marks.append("H")
    if FLAG_DEEP_SCHEMA in tool_flags:
        marks.append("D")
    if FLAG_MISSING_DESCRIPTION in tool_flags:
        marks.append("M")
    if FLAG_REDUNDANT_OVERLAP in tool_flags:
        marks.append("O")
    return "".join(marks) if marks else "ok"


def _tool_badge(tool: ToolAudit) -> str:
    if not tool.flags:
        return ""
    tags = [_SHORT_FLAG.get(f, f) for f in tool.flags]
    return "[" + ",".join(tags) + "]"


def render_receipt(report: DietReport) -> str:
    """Render a crisp, fixed-width monospace ASCII Token-Tax Receipt."""
    lines: list[str] = [
        _double_border(),
        _row_center("MCP TOKEN-TAX RECEIPT"),
        _row_center("Silent tokens burned every turn before you type"),
        _double_border(),
        _row_lr(f"MODE: {report.mode}", "TOKENS: ~est (compact JSON)"),
        _single_border(),
        _row(f"{'SERVER':<28} {'TOOLS':>5} {'~TOKENS':>10} {'SHARE':>8}   {'FLAGS':<12}"),
        _row("-" * RECEIPT_INNER),
    ]

    if not report.servers:
        lines.append(_row_center("(no servers audited)"))
    else:
        for srv in report.servers:
            name = _trunc(srv.name, 28)
            badge = _trunc(_server_badge(srv), 12)
            if srv.error and srv.tool_count == 0:
                lines.append(
                    _row(f"{name:<28} {'-':>5} {'-':>10} {'-':>8}   {badge:<12}")
                )
            else:
                lines.append(
                    _row(
                        f"{name:<28} {srv.tool_count:>5} "
                        f"{srv.tokens:>10,} {srv.pct_of_total:>7.1f}%   {badge:<12}"
                    )
                )

    lines.extend(
        [
            _double_border(),
            _row_lr(
                f"TOTAL ({report.total_servers} servers / {report.total_tools} tools)",
                f"{report.total_tokens:,} ~tok  (100.0%)",
            ),
            _row(
                f"CONTEXT TAX   "
                f"32k: {report.context_pct['32k']:>5.1f}%   "
                f"128k: {report.context_pct['128k']:>5.1f}%   "
                f"200k: {report.context_pct['200k']:>5.1f}%"
            ),
            _row_lr(
                f"EST. COST / 100 TURNS (@${report.price_per_1m:.2f}/1M in)",
                f"${report.cost_per_100_turns:,.2f}",
            ),
            _row_lr("SCHEMA PAYLOAD (EXACT JSON)", f"{report.total_bytes:,} bytes"),
            _single_border(),
            _row("TOP 5 FATTEST TOOLS"),
        ]
    )

    if not report.top_tools:
        lines.append(_row("  (none)"))
    else:
        for idx, tool in enumerate(report.top_tools, 1):
            label = f"{idx}. {tool.server}.{tool.name}"
            right = f"{tool.tokens:,} ~tok"
            badge = _tool_badge(tool)
            if badge:
                right = f"{right} {badge}"
            lines.append(_row_lr(label, right))

    lines.extend([_single_border(), _row("OVERLAPPING PAIRS")])
    if not report.overlaps:
        lines.append(_row("  (none detected)"))
    else:
        for pair in report.overlaps[:5]:
            tag = "same" if pair.same_server else "x-srv"
            left = f"- {pair.server_a}.{pair.tool_a} <-> {pair.server_b}.{pair.tool_b}"
            right = f"({pair.similarity:.2f} {tag})"
            lines.append(_row_lr(left, right))
        if len(report.overlaps) > 5:
            lines.append(_row(f"  ... +{len(report.overlaps) - 5} more pair(s)"))

    lines.extend([_single_border(), _row("DIET TIP (TOP 3 MOVES)")])
    if not report.diet_moves:
        lines.append(_row("  (looks lean - no urgent cuts)"))
    else:
        for idx, move in enumerate(report.diet_moves, 1):
            left = f"{idx}. {move.action} {move.target}"
            right = f"-{move.tokens_saved:,} ~tok (-{move.pct_saved:.1f}%)"
            lines.append(_row_lr(left, right))
            lines.append(_row(f"   {move.reason}"))

    if report.errors:
        lines.extend([_single_border(), _row("WARNINGS / ERRORS")])
        for key, msg in sorted(report.errors.items())[:5]:
            lines.append(_row(f"! {key}: {msg}"))

    fc = report.flag_counts
    flag_summary = (
        f"H:{fc.get(FLAG_HUGE_DESCRIPTION, 0)} "
        f"D:{fc.get(FLAG_DEEP_SCHEMA, 0)} "
        f"M:{fc.get(FLAG_MISSING_DESCRIPTION, 0)} "
        f"O:{fc.get(FLAG_REDUNDANT_OVERLAP, 0)} "
        f"DUP:{fc.get(FLAG_REDUNDANT_SERVER, 0)}"
    )
    lines.extend(
        [
            _double_border(),
            _row_lr(f"GRADE: [ {report.grade} ]", f"FLAGS  {flag_summary}"),
            _double_border(),
            _row_center("H=HUGE_DESC  D=DEEP_SCHEMA  M=MISS_DESC  O=OVERLAP  DUP=REDUNDANT_SRV"),
            _single_border(),
        ]
    )
    return "\n".join(lines)


def render_svg(report: DietReport) -> str:
    """Render a pure-Python dark-mode SVG chart of per-server token tax."""
    width = 860
    servers = [s for s in report.servers if s.tool_count > 0 or not s.error]
    row_h = 44
    chart_top = 210
    chart_h = max(row_h, len(servers) * row_h)
    footer_y = chart_top + chart_h + 34
    height = footer_y + 108

    grade_color = _GRADE_COLORS.get(report.grade, "#58a6ff")
    max_tokens = max((s.tokens for s in servers), default=1) or 1
    bar_x = 210
    bar_max_w = 430

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="MCP Token-Tax Receipt">',
        "<defs>",
        '<linearGradient id="bgGrad" x1="0" y1="0" x2="0" y2="1">',
        '<stop offset="0%" stop-color="#0d1117"/>',
        '<stop offset="100%" stop-color="#090c10"/>',
        "</linearGradient>",
        "<style>",
        ".mono{font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;}",
        ".title{font-size:22px;font-weight:700;fill:#f0f6fc;letter-spacing:1.2px;}",
        ".sub{font-size:12px;fill:#8b949e;}",
        ".kpi-lbl{font-size:10px;fill:#8b949e;letter-spacing:0.8px;}",
        ".kpi-val{font-size:20px;font-weight:700;fill:#f0f6fc;}",
        ".srv{font-size:13px;fill:#e6edf3;font-weight:600;}",
        ".srv-meta{font-size:11px;fill:#8b949e;}",
        ".val{font-size:12px;fill:#c9d1d9;}",
        ".sec{font-size:11px;font-weight:700;fill:#8b949e;letter-spacing:1px;}",
        ".tip{font-size:12px;fill:#e6edf3;}",
        "</style>",
        "</defs>",
        f'<rect width="{width}" height="{height}" rx="14" fill="url(#bgGrad)"/>',
        f'<rect x="16" y="16" width="{width - 32}" height="{height - 32}" rx="10" '
        'fill="#161b22" stroke="#30363d" stroke-width="1.2"/>',
        '<text x="42" y="58" class="mono title">MCP TOKEN-TAX RECEIPT</text>',
        '<text x="42" y="78" class="mono sub">'
        "Silent ~est input tokens burned on every turn before you type a word"
        "</text>",
        # Grade badge
        f'<rect x="{width - 140}" y="34" width="98" height="54" rx="8" '
        f'fill="{grade_color}" fill-opacity="0.16" stroke="{grade_color}" stroke-width="1.5"/>',
        f'<text x="{width - 91}" y="52" text-anchor="middle" class="mono kpi-lbl" '
        f'fill="{grade_color}">DIET GRADE</text>',
        f'<text x="{width - 91}" y="78" text-anchor="middle" class="mono" '
        f'font-size="24" font-weight="700" fill="{grade_color}">{escape(report.grade)}</text>',
    ]

    # 4 KPI cards
    kpis = [
        ("~TOKENS / TURN", f"{report.total_tokens:,}"),
        (f"100-TURN COST (@${report.price_per_1m:.2f})", f"${report.cost_per_100_turns:,.2f}"),
        ("128K CONTEXT TAX", f"{report.context_pct['128k']:.1f}%"),
        ("SERVERS / TOOLS", f"{report.total_servers} / {report.total_tools}"),
    ]
    card_w = 182
    card_gap = 16
    for idx, (lbl, val) in enumerate(kpis):
        cx = 42 + idx * (card_w + card_gap)
        parts.append(
            f'<rect x="{cx}" y="104" width="{card_w}" height="62" rx="8" '
            'fill="#0d1117" stroke="#30363d" stroke-width="1"/>'
        )
        parts.append(f'<text x="{cx + 14}" y="126" class="mono kpi-lbl">{escape(lbl)}</text>')
        parts.append(f'<text x="{cx + 14}" y="152" class="mono kpi-val">{escape(val)}</text>')

    parts.append(
        '<text x="42" y="194" class="mono sec">PER-SERVER BREAKDOWN (~EST TOKENS / TURN)</text>'
    )

    palette = ["#f85149", "#db6d28", "#d29922", "#58a6ff", "#a371f7", "#3fb950"]
    for idx, srv in enumerate(servers):
        y = chart_top + idx * row_h
        color = (
            "#f85149"
            if FLAG_REDUNDANT_SERVER in srv.flags
            else palette[idx % len(palette)]
        )
        bar_w = max(4.0, (srv.tokens / max_tokens) * bar_max_w)
        parts.append(
            f'<text x="42" y="{y + 18}" class="mono srv">{escape(_trunc(srv.name, 19))}</text>'
        )
        parts.append(
            f'<text x="42" y="{y + 32}" class="mono srv-meta">{srv.tool_count} tools'
            f'{" · REDUNDANT" if FLAG_REDUNDANT_SERVER in srv.flags else ""}</text>'
        )
        parts.append(
            f'<rect x="{bar_x}" y="{y + 8}" width="{bar_max_w}" height="20" rx="5" '
            'fill="#0d1117" stroke="#21262d" stroke-width="1"/>'
        )
        parts.append(
            f'<rect x="{bar_x}" y="{y + 8}" width="{bar_w:.1f}" height="20" rx="5" '
            f'fill="{color}" fill-opacity="0.88"/>'
        )
        parts.append(
            f'<text x="{bar_x + bar_max_w + 16}" y="{y + 23}" class="mono val">'
            f"{srv.tokens:,} ~tok ({srv.pct_of_total:.1f}%)</text>"
        )

    # Footer box with top diet tip and context percentages
    parts.append(
        f'<rect x="42" y="{footer_y}" width="{width - 84}" height="74" rx="8" '
        'fill="#0d1117" stroke="#30363d" stroke-width="1"/>'
    )
    if report.diet_moves:
        top = report.diet_moves[0]
        tip_text = (
            f"TOP DIET MOVE: {top.action} {top.target} "
            f"(-{top.tokens_saved:,} ~tok / -{top.pct_saved:.1f}% per turn)"
        )
    else:
        tip_text = "TOP DIET MOVE: Setup looks lean - no urgent cuts."
    parts.append(
        f'<text x="58" y="{footer_y + 28}" class="mono tip">{escape(_trunc(tip_text, 82))}</text>'
    )
    ctx_line = (
        f"Context tax: 32k {report.context_pct['32k']:.1f}%  |  "
        f"128k {report.context_pct['128k']:.1f}%  |  "
        f"200k {report.context_pct['200k']:.1f}%  |  "
        f"Payload: {report.total_bytes:,} B  |  mcp-diet ({report.mode})"
    )
    parts.append(
        f'<text x="58" y="{footer_y + 52}" class="mono sub">{escape(ctx_line)}</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_markdown(report: DietReport) -> str:
    """Render the audit report as GitHub-Flavored Markdown."""
    lines = [
        f"# MCP Token-Tax Report (Grade: **{report.grade}**)",
        "",
        f"- **Mode:** `{report.mode}`",
        f"- **Servers / Tools:** {report.total_servers} / {report.total_tools}",
        f"- **Total Tax:** `{report.total_tokens:,}` `~est` tokens/turn (`{report.total_bytes:,}` exact JSON bytes)",
        f"- **Context Window Share:** 32k `{report.context_pct['32k']:.1f}%` | 128k `{report.context_pct['128k']:.1f}%` | 200k `{report.context_pct['200k']:.1f}%`",
        f"- **Est. Cost / 100 Turns (@${report.price_per_1m:.2f}/1M):** `${report.cost_per_100_turns:,.2f}`",
        "",
        "## Per-Server Breakdown",
        "",
        "| Server | Tools | ~Tokens | Share | Bytes | Flags |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for srv in report.servers:
        flags = _server_badge(srv)
        lines.append(
            f"| `{srv.name}` | {srv.tool_count} | {srv.tokens:,} | "
            f"{srv.pct_of_total:.1f}% | {srv.bytes_size:,} | `{flags}` |"
        )

    lines.extend(["", "## Top 5 Fattest Tools", ""])
    for idx, tool in enumerate(report.top_tools, 1):
        badge = _tool_badge(tool)
        lines.append(
            f"{idx}. `{tool.server}.{tool.name}` — **{tool.tokens:,} ~tok** "
            f"({tool.bytes_size:,} B, depth {tool.schema_depth}, {tool.property_count} props) {badge}".rstrip()
        )

    lines.extend(["", "## Overlapping Pairs", ""])
    if not report.overlaps:
        lines.append("None detected.")
    else:
        for pair in report.overlaps:
            scope = "same server" if pair.same_server else "cross-server"
            terms = ", ".join(pair.shared_terms[:6])
            lines.append(
                f"- `{pair.server_a}.{pair.tool_a}` <-> `{pair.server_b}.{pair.tool_b}` "
                f"(Jaccard `{pair.similarity:.2f}`, {scope}; shared: {terms})"
            )

    lines.extend(["", "## Top 3 Diet Moves", ""])
    if not report.diet_moves:
        lines.append("No urgent cuts.")
    else:
        for idx, move in enumerate(report.diet_moves, 1):
            lines.append(
                f"{idx}. **{move.action} `{move.target}`** — saves "
                f"`{move.tokens_saved:,} ~tok` (`{move.pct_saved:.1f}%`/turn): {move.reason}"
            )

    if report.errors:
        lines.extend(["", "## Warnings / Errors", ""])
        for key, msg in sorted(report.errors.items()):
            lines.append(f"- `{key}`: {msg}")

    return "\n".join(lines) + "\n"


def render_json(report: DietReport) -> str:
    """Render the audit report as formatted JSON."""
    return json.dumps(report.to_dict(), indent=2) + "\n"
