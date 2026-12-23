"""Dataclasses representing MCP configs, schemas, and audit results."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ServerConfig:
    """Discovered MCP server configuration (secrets already redacted)."""

    name: str
    source: str
    config_path: str
    transport: str = "unknown"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    url: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    disabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ToolSchema:
    """Normalized MCP tool definition."""

    server: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolAudit:
    """Per-tool token-tax and bloat metrics."""

    server: str
    name: str
    tokens: int
    bytes_size: int
    pct_of_total: float
    description_chars: int
    description_tokens: int
    schema_depth: int
    property_count: int
    missing_prop_descriptions: int
    flags: list[str] = field(default_factory=list)


@dataclass
class ServerAudit:
    """Per-server aggregated token-tax audit."""

    name: str
    source: str = ""
    tool_count: int = 0
    tokens: int = 0
    bytes_size: int = 0
    pct_of_total: float = 0.0
    tools: list[ToolAudit] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    overlap_ratio: float = 0.0
    error: str | None = None


@dataclass
class OverlapPair:
    """Pair of tools with high normalized name+description similarity."""

    server_a: str
    tool_a: str
    server_b: str
    tool_b: str
    similarity: float
    same_server: bool = False
    shared_terms: list[str] = field(default_factory=list)


@dataclass
class DietMove:
    """Concrete recommendation to trim MCP token tax."""

    action: str
    target: str
    reason: str
    tokens_saved: int
    pct_saved: float


@dataclass
class DietReport:
    """Complete MCP token-tax audit report."""

    generated_at: str
    mode: str
    price_per_1m: float
    total_servers: int
    total_tools: int
    total_tokens: int
    total_bytes: int
    context_pct: dict[str, float]
    cost_per_100_turns: float
    grade: str
    servers: list[ServerAudit] = field(default_factory=list)
    top_tools: list[ToolAudit] = field(default_factory=list)
    overlaps: list[OverlapPair] = field(default_factory=list)
    diet_moves: list[DietMove] = field(default_factory=list)
    flag_counts: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
