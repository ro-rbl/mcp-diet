"""Token-tax estimation, bloat/overlap detection, grading, and diet tips."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from .models import (
    DietMove,
    DietReport,
    OverlapPair,
    ServerAudit,
    ToolAudit,
    ToolSchema,
)

FLAG_HUGE_DESCRIPTION = "HUGE_DESCRIPTION"
FLAG_DEEP_SCHEMA = "DEEP_SCHEMA"
FLAG_MISSING_DESCRIPTION = "MISSING_DESCRIPTION"
FLAG_REDUNDANT_OVERLAP = "REDUNDANT_OVERLAP"
FLAG_REDUNDANT_SERVER = "REDUNDANT_SERVER"

CONTEXT_WINDOWS: dict[str, int] = {
    "32k": 32_000,
    "128k": 128_000,
    "200k": 200_000,
}

_TOKEN_CHUNK_RE = re.compile(r"[A-Za-z]+|[0-9]+|[^\sA-Za-z0-9]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[A-Z]+")
_WORD_RE = re.compile(r"[A-Za-z0-9]+")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "for",
        "from",
        "given",
        "in",
        "into",
        "is",
        "it",
        "its",
        "mcp",
        "of",
        "on",
        "or",
        "return",
        "returns",
        "specified",
        "that",
        "the",
        "this",
        "to",
        "tool",
        "use",
        "used",
        "using",
        "will",
        "with",
    }
)


def serialize_compact(obj: Any) -> str:
    """Serialize a JSON-compatible object deterministically with minimal whitespace."""
    if isinstance(obj, str):
        return obj
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def estimate_tokens(obj: Any) -> int:
    """Transparent word/punctuation/symbol-aware token estimator (~est tokens)."""
    text = serialize_compact(obj)
    if not text:
        return 0

    total = 0
    for chunk in _TOKEN_CHUNK_RE.findall(text):
        first = chunk[0]
        if first.isalpha():
            parts = _CAMEL_RE.findall(chunk) or [chunk]
            for part in parts:
                n = len(part)
                total += 1 if n <= 7 else math.ceil(n / 4.5)
        elif first.isdigit():
            total += math.ceil(len(chunk) / 3)
        else:
            # BPE merges common JSON punctuation runs like '":', '",', '{"'.
            total += math.ceil(len(chunk) / 2.0)
    return total


def schema_stats(schema: Any) -> tuple[int, int, int]:
    """Return (max_depth, property_count, missing_prop_descriptions) for a JSON schema."""
    if not isinstance(schema, Mapping):
        return 0, 0, 0

    max_depth = 0
    prop_count = 0
    missing_desc = 0

    def walk(node: Any, depth: int) -> None:
        nonlocal max_depth, prop_count, missing_desc
        if not isinstance(node, Mapping):
            return
        if depth > max_depth:
            max_depth = depth

        props = node.get("properties")
        if isinstance(props, Mapping):
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
            for prop_schema in props.values():
                prop_count += 1
                if not isinstance(prop_schema, Mapping):
                    missing_desc += 1
                    continue
                desc = prop_schema.get("description")
                if not isinstance(desc, str) or not desc.strip():
                    missing_desc += 1
                walk(prop_schema, next_depth)

        items = node.get("items")
        if isinstance(items, Mapping):
            walk(items, depth + 1)
        elif isinstance(items, list):
            for sub in items:
                walk(sub, depth + 1)

        add_props = node.get("additionalProperties")
        if isinstance(add_props, Mapping):
            walk(add_props, depth + 1)

        for key in ("anyOf", "oneOf", "allOf"):
            variants = node.get(key)
            if isinstance(variants, list):
                for sub in variants:
                    walk(sub, depth + 1)

        for defs_key in ("$defs", "definitions"):
            defs = node.get(defs_key)
            if isinstance(defs, Mapping):
                for sub in defs.values():
                    walk(sub, depth + 1)

    walk(schema, 0)
    return max_depth, prop_count, missing_desc


def _stem(word: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            if suffix == "ies":
                return word[:-3] + "y"
            return word[: -len(suffix)]
    return word


def normalize_terms(text: str) -> set[str]:
    """Extract normalized, stemmed terms for overlap similarity."""
    terms: set[str] = set()
    for raw in _WORD_RE.findall(text):
        subwords = _CAMEL_RE.findall(raw) if raw.isalpha() else [raw]
        for sub in subwords:
            lower = sub.lower()
            if len(lower) <= 1 or lower in _STOPWORDS:
                continue
            stemmed = _stem(lower)
            if stemmed not in _STOPWORDS:
                terms.add(stemmed)
    return terms


def _tool_payload(tool: ToolSchema) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.input_schema,
    }


def _compute_grade(
    total_tokens: int, flag_counts: Mapping[str, int], overlap_count: int
) -> str:
    score = 100.0
    if total_tokens > 1_500:
        if total_tokens <= 4_000:
            score -= (total_tokens - 1_500) / 2_500 * 15
        elif total_tokens <= 8_000:
            score -= 15 + (total_tokens - 4_000) / 4_000 * 15
        elif total_tokens <= 15_000:
            score -= 30 + (total_tokens - 8_000) / 7_000 * 20
        else:
            score -= min(65.0, 50 + (total_tokens - 15_000) / 10_000 * 15)

    score -= flag_counts.get(FLAG_HUGE_DESCRIPTION, 0) * 3
    score -= flag_counts.get(FLAG_DEEP_SCHEMA, 0) * 3
    score -= flag_counts.get(FLAG_MISSING_DESCRIPTION, 0) * 1
    score -= min(15, overlap_count * 3)
    score -= min(20, flag_counts.get(FLAG_REDUNDANT_SERVER, 0) * 10)

    if score >= 88:
        return "A"
    if score >= 74:
        return "B"
    if score >= 58:
        return "C"
    if score >= 42:
        return "D"
    return "F"


def _build_diet_moves(
    servers: list[ServerAudit],
    all_tools: list[ToolAudit],
    overlaps: list[OverlapPair],
    total_tokens: int,
) -> list[DietMove]:
    if total_tokens <= 0:
        return []

    tool_lookup = {(t.server, t.name): t for t in all_tools}
    candidates: list[DietMove] = []
    seen_targets: set[str] = set()

    def add_move(action: str, target: str, reason: str, saved: int) -> None:
        if saved <= 0 or target in seen_targets:
            return
        seen_targets.add(target)
        candidates.append(
            DietMove(
                action=action,
                target=target,
                reason=reason,
                tokens_saved=saved,
                pct_saved=round((saved / total_tokens) * 100, 1),
            )
        )

    # 1. Redundant servers (>= 50% overlap with other servers)
    for srv in servers:
        if FLAG_REDUNDANT_SERVER in srv.flags:
            add_move(
                "Disable server",
                srv.name,
                f"{int(round(srv.overlap_ratio * 100))}% of tools overlap other servers",
                srv.tokens,
            )

    # 2. Heaviest servers accounting for > 25% of tax when idle
    for srv in servers:
        if srv.pct_of_total >= 25.0 and srv.name not in seen_targets:
            add_move(
                "Disable server",
                srv.name,
                f"accounts for {srv.pct_of_total:.1f}% of total MCP tax",
                srv.tokens,
            )

    # 3. Heavier tool in each overlapping pair
    for pair in overlaps:
        ta = tool_lookup.get((pair.server_a, pair.tool_a))
        tb = tool_lookup.get((pair.server_b, pair.tool_b))
        if not ta or not tb:
            continue
        heavier, lighter = (ta, tb) if ta.tokens >= tb.tokens else (tb, ta)
        if heavier.server in seen_targets:
            continue
        add_move(
            "Disable tool",
            f"{heavier.server}.{heavier.name}",
            f"overlaps {lighter.server}.{lighter.name} ({pair.similarity:.2f})",
            heavier.tokens,
        )

    # 4. Individual bloated tools (HUGE_DESCRIPTION / DEEP_SCHEMA)
    bloated = [
        t
        for t in all_tools
        if (FLAG_HUGE_DESCRIPTION in t.flags or FLAG_DEEP_SCHEMA in t.flags)
        and t.server not in seen_targets
    ]
    for tool in sorted(bloated, key=lambda t: t.tokens, reverse=True):
        reason_flags = "/".join(
            f.replace("_DESCRIPTION", "").replace("_SCHEMA", "")
            for f in tool.flags
            if f in (FLAG_HUGE_DESCRIPTION, FLAG_DEEP_SCHEMA)
        )
        add_move(
            "Disable tool",
            f"{tool.server}.{tool.name}",
            f"bloated schema/doc ({reason_flags})",
            tool.tokens,
        )

    # 5. Fallback: disable heaviest remaining tool
    if len(candidates) < 3:
        for tool in sorted(all_tools, key=lambda t: t.tokens, reverse=True):
            add_move(
                "Disable tool",
                f"{tool.server}.{tool.name}",
                "heaviest single tool",
                tool.tokens,
            )
            if len(candidates) >= 6:
                break

    # Prefer redundant servers first, then highest token savings
    candidates.sort(
        key=lambda m: (
            1 if "overlap other servers" in m.reason else 0,
            m.tokens_saved,
        ),
        reverse=True,
    )
    return candidates[:3]


def analyze(
    tools_by_server: Mapping[str, list[ToolSchema]],
    *,
    mode: str = "snapshot",
    price_per_1m: float = 3.0,
    overlap_threshold: float = 0.40,
    server_sources: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
) -> DietReport:
    """Audit tool schemas across servers and return a DietReport."""
    sources = server_sources or {}
    err_map = dict(errors or {})
    server_names = sorted(set(tools_by_server.keys()) | set(err_map.keys()))

    raw_audits: list[tuple[ToolSchema, ToolAudit, set[str]]] = []
    server_audits: list[ServerAudit] = []

    for sname in server_names:
        tools = tools_by_server.get(sname, [])
        srv_tool_audits: list[ToolAudit] = []
        srv_tokens = 0
        srv_bytes = 0

        for tool in tools:
            payload = _tool_payload(tool)
            compact = serialize_compact(payload)
            bsize = len(compact.encode("utf-8"))
            tokens = estimate_tokens(compact)
            desc = tool.description or ""
            desc_chars = len(desc)
            desc_tokens = estimate_tokens(desc)
            depth, prop_count, missing_props = schema_stats(tool.input_schema)

            flags: list[str] = []
            if desc_chars > 600 or desc_tokens > 150:
                flags.append(FLAG_HUGE_DESCRIPTION)
            if depth >= 5 or prop_count > 15:
                flags.append(FLAG_DEEP_SCHEMA)
            if not desc.strip() or missing_props > 2:
                flags.append(FLAG_MISSING_DESCRIPTION)

            ta = ToolAudit(
                server=sname,
                name=tool.name,
                tokens=tokens,
                bytes_size=bsize,
                pct_of_total=0.0,
                description_chars=desc_chars,
                description_tokens=desc_tokens,
                schema_depth=depth,
                property_count=prop_count,
                missing_prop_descriptions=missing_props,
                flags=flags,
            )
            srv_tool_audits.append(ta)
            srv_tokens += tokens
            srv_bytes += bsize
            terms = normalize_terms(f"{tool.name} {desc}")
            raw_audits.append((tool, ta, terms))

        server_audits.append(
            ServerAudit(
                name=sname,
                source=sources.get(sname, mode),
                tool_count=len(srv_tool_audits),
                tokens=srv_tokens,
                bytes_size=srv_bytes,
                pct_of_total=0.0,
                tools=sorted(srv_tool_audits, key=lambda t: t.tokens, reverse=True),
                error=err_map.get(sname),
            )
        )

    total_tokens = sum(s.tokens for s in server_audits)
    total_bytes = sum(s.bytes_size for s in server_audits)
    total_tools = sum(s.tool_count for s in server_audits)

    for srv in server_audits:
        srv.pct_of_total = (
            round((srv.tokens / total_tokens) * 100, 1) if total_tokens > 0 else 0.0
        )
        for ta in srv.tools:
            ta.pct_of_total = (
                round((ta.tokens / total_tokens) * 100, 1) if total_tokens > 0 else 0.0
            )

    # Pairwise overlap detection using normalized name+description Jaccard similarity
    overlaps: list[OverlapPair] = []
    cross_server_overlapping_tools: dict[str, set[str]] = {}

    for i in range(len(raw_audits)):
        _, ta_i, terms_i = raw_audits[i]
        if not terms_i:
            continue
        for j in range(i + 1, len(raw_audits)):
            _, ta_j, terms_j = raw_audits[j]
            if not terms_j:
                continue
            inter = terms_i & terms_j
            if not inter:
                continue
            union = terms_i | terms_j
            sim = len(inter) / len(union)
            if sim >= overlap_threshold:
                same_server = ta_i.server == ta_j.server
                overlaps.append(
                    OverlapPair(
                        server_a=ta_i.server,
                        tool_a=ta_i.name,
                        server_b=ta_j.server,
                        tool_b=ta_j.name,
                        similarity=round(sim, 2),
                        same_server=same_server,
                        shared_terms=sorted(inter),
                    )
                )
                if FLAG_REDUNDANT_OVERLAP not in ta_i.flags:
                    ta_i.flags.append(FLAG_REDUNDANT_OVERLAP)
                if FLAG_REDUNDANT_OVERLAP not in ta_j.flags:
                    ta_j.flags.append(FLAG_REDUNDANT_OVERLAP)
                if not same_server:
                    cross_server_overlapping_tools.setdefault(ta_i.server, set()).add(
                        ta_i.name
                    )
                    cross_server_overlapping_tools.setdefault(ta_j.server, set()).add(
                        ta_j.name
                    )

    overlaps.sort(key=lambda o: (o.similarity, not o.same_server), reverse=True)

    # Flag redundant servers (>= 50% of tools overlapping another server)
    for srv in server_audits:
        if srv.tool_count > 0:
            ov_count = len(cross_server_overlapping_tools.get(srv.name, set()))
            srv.overlap_ratio = round(ov_count / srv.tool_count, 2)
            if srv.overlap_ratio >= 0.50:
                srv.flags.append(FLAG_REDUNDANT_SERVER)

    server_audits.sort(key=lambda s: (s.tokens, s.tool_count), reverse=True)
    all_tools = [ta for _, ta, _ in raw_audits]
    top_tools = sorted(all_tools, key=lambda t: t.tokens, reverse=True)[:5]

    flag_counts: dict[str, int] = {
        FLAG_HUGE_DESCRIPTION: 0,
        FLAG_DEEP_SCHEMA: 0,
        FLAG_MISSING_DESCRIPTION: 0,
        FLAG_REDUNDANT_OVERLAP: 0,
        FLAG_REDUNDANT_SERVER: 0,
    }
    for ta in all_tools:
        for flag in ta.flags:
            flag_counts[flag] = flag_counts.get(flag, 0) + 1
    for srv in server_audits:
        for flag in srv.flags:
            flag_counts[flag] = flag_counts.get(flag, 0) + 1

    context_pct = {
        label: round((total_tokens / size) * 100, 1)
        for label, size in CONTEXT_WINDOWS.items()
    }
    cost_per_100 = round((total_tokens * 100 / 1_000_000) * price_per_1m, 2)
    grade = _compute_grade(total_tokens, flag_counts, len(overlaps))
    diet_moves = _build_diet_moves(server_audits, all_tools, overlaps, total_tokens)

    return DietReport(
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        mode=mode,
        price_per_1m=price_per_1m,
        total_servers=len([s for s in server_audits if s.error is None or s.tool_count > 0]),
        total_tools=total_tools,
        total_tokens=total_tokens,
        total_bytes=total_bytes,
        context_pct=context_pct,
        cost_per_100_turns=cost_per_100,
        grade=grade,
        servers=server_audits,
        top_tools=top_tools,
        overlaps=overlaps,
        diet_moves=diet_moves,
        flag_counts=flag_counts,
        errors=err_map,
    )
