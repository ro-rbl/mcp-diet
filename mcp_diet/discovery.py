"""Read-only discovery of local MCP configs with automatic secret redaction."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .models import ServerConfig

REDACTED = "[REDACTED]"
SECRET_KEY_MARKERS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASS",
    "AUTH",
    "CREDENTIAL",
    "COOKIE",
)

_INLINE_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(bearer|basic)\s+[^\s'\"]+"),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"),
)


def is_secret_key(key: str) -> bool:
    """Return True if a key name looks like it holds a secret."""
    upper = str(key).upper()
    return any(marker in upper for marker in SECRET_KEY_MARKERS)


def redact_value(value: Any) -> Any:
    """Redact obvious secret tokens or URL credentials inside a value."""
    if isinstance(value, Mapping):
        return redact_secrets(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if not isinstance(value, str):
        return value
    cleaned = redact_url(value) if "://" in value else value
    for pattern in _INLINE_SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED, cleaned)
    return cleaned


def redact_secrets(mapping: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a copy of mapping with all secret-looking entries redacted."""
    if not mapping:
        return {}
    result: dict[str, Any] = {}
    for raw_key, value in mapping.items():
        key = str(raw_key)
        if is_secret_key(key):
            result[key] = REDACTED
        elif isinstance(value, Mapping):
            result[key] = redact_secrets(value)
        elif isinstance(value, list):
            result[key] = [redact_value(item) for item in value]
        else:
            result[key] = redact_value(value)
    return result


def redact_url(url: str) -> str:
    """Redact userinfo and secret-looking query params in a URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return REDACTED
    if not parts.scheme or not parts.netloc:
        return url

    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        if ":" in userinfo:
            user, _ = userinfo.split(":", 1)
            netloc = f"{user}:{REDACTED}@{host}"
        else:
            netloc = f"{REDACTED}@{host}"

    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        safe_pairs = [
            (k, REDACTED if is_secret_key(k) else v) for k, v in pairs
        ]
        query = urlencode(safe_pairs)

    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def _redact_args(args: list[Any]) -> list[str]:
    """Redact secret-looking CLI flag values in an argument list."""
    result: list[str] = []
    redact_next = False
    for raw_arg in args:
        arg = str(raw_arg)
        if redact_next:
            result.append(REDACTED)
            redact_next = False
            continue
        if "=" in arg:
            flag, _val = arg.split("=", 1)
            if is_secret_key(flag):
                result.append(f"{flag}={REDACTED}")
                continue
        if arg.startswith("-") and is_secret_key(arg):
            result.append(arg)
            redact_next = True
            continue
        cleaned = redact_value(arg)
        result.append(str(cleaned))
    return result


def default_config_locations(
    home: Path | None = None, cwd: Path | None = None
) -> list[tuple[str, Path]]:
    """Return standard local MCP config locations in check order."""
    home_dir = home if home is not None else Path.home()
    work_dir = cwd if cwd is not None else Path.cwd()
    return [
        ("claude-code", home_dir / ".claude.json"),
        ("claude-code", work_dir / ".mcp.json"),
        (
            "claude-desktop",
            home_dir
            / "Library"
            / "Application Support"
            / "Claude"
            / "claude_desktop_config.json",
        ),
        ("cursor", home_dir / ".cursor" / "mcp.json"),
        ("cursor", work_dir / ".cursor" / "mcp.json"),
        ("codex", home_dir / ".codex" / "config.toml"),
    ]


def _normalize_server_entry(
    name: str, entry: Mapping[str, Any], source: str, config_path: Path
) -> ServerConfig:
    command = entry.get("command")
    raw_args = entry.get("args", [])
    args = _redact_args(raw_args) if isinstance(raw_args, list) else []
    raw_url = entry.get("url")
    url = redact_url(str(raw_url)) if isinstance(raw_url, str) and raw_url else None

    explicit_type = str(entry.get("type") or entry.get("transport") or "").lower()
    if command:
        transport = "stdio"
    elif explicit_type in ("sse", "http", "streamable-http", "stdio"):
        transport = "http" if explicit_type == "streamable-http" else explicit_type
    elif url:
        transport = "sse" if "/sse" in url.lower() else "http"
    else:
        transport = "unknown"

    env_raw = entry.get("env") if isinstance(entry.get("env"), Mapping) else {}
    headers_merged: dict[str, Any] = {}
    for hkey in ("headers", "http_headers"):
        candidate = entry.get(hkey)
        if isinstance(candidate, Mapping):
            headers_merged.update(candidate)
    # Codex supports env_http_headers = { Header = "ENV_VAR_NAME" }
    env_headers = entry.get("env_http_headers")
    if isinstance(env_headers, Mapping):
        for hname, env_name in env_headers.items():
            headers_merged[str(hname)] = f"${env_name}"

    disabled = bool(entry.get("disabled", False))
    if "enabled" in entry and entry["enabled"] is False:
        disabled = True

    return ServerConfig(
        name=str(name),
        source=source,
        config_path=str(config_path),
        transport=transport,
        command=str(command) if command else None,
        args=args,
        url=url,
        env={k: str(v) for k, v in redact_secrets(env_raw).items()},
        headers={k: str(v) for k, v in redact_secrets(headers_merged).items()},
        disabled=disabled,
    )


def load_config_file(path: Path, source: str = "custom") -> list[ServerConfig]:
    """Parse a single JSON or TOML MCP config file (read-only, redacted)."""
    raw_text = path.read_text(encoding="utf-8")
    servers: list[ServerConfig] = []

    if path.suffix.lower() == ".toml":
        data = tomllib.loads(raw_text)
        block = data.get("mcp_servers")
        if isinstance(block, Mapping):
            for name, entry in block.items():
                if isinstance(entry, Mapping):
                    servers.append(
                        _normalize_server_entry(str(name), entry, source, path)
                    )
        return servers

    data = json.loads(raw_text)
    if not isinstance(data, Mapping):
        raise ValueError(f"Expected JSON object in {path}")

    blocks: list[Mapping[str, Any]] = []
    for key in ("mcpServers", "servers"):
        candidate = data.get(key)
        if isinstance(candidate, Mapping):
            blocks.append(candidate)

    # Claude Code ~/.claude.json also stores per-project mcpServers.
    if (source == "claude-code" or path.name == ".claude.json") and isinstance(
        data.get("projects"), Mapping
    ):
        for proj_val in data["projects"].values():
            if isinstance(proj_val, Mapping) and isinstance(
                proj_val.get("mcpServers"), Mapping
            ):
                blocks.append(proj_val["mcpServers"])

    seen: set[str] = set()
    for block in blocks:
        for name, entry in block.items():
            sname = str(name)
            if sname in seen or not isinstance(entry, Mapping):
                continue
            seen.add(sname)
            servers.append(_normalize_server_entry(sname, entry, source, path))

    return servers


def discover_configs(
    config_paths: list[str] | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
) -> tuple[list[dict[str, Any]], list[ServerConfig], dict[str, str]]:
    """Discover MCP configs and return (files_info, servers, errors)."""
    targets: list[tuple[str, Path]] = []
    if config_paths:
        for raw_path in config_paths:
            targets.append(("custom", Path(raw_path).expanduser()))
    else:
        targets.extend(default_config_locations(home=home, cwd=cwd))

    files_info: list[dict[str, Any]] = []
    all_servers: list[ServerConfig] = []
    errors: dict[str, str] = {}
    seen_paths: set[str] = set()

    for source, path in targets:
        resolved = str(path.resolve()) if path.exists() else str(path)
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        if not path.exists():
            if config_paths:
                errors[str(path)] = "Config file not found"
            continue
        try:
            found = load_config_file(path, source=source)
        except Exception as exc:
            errors[str(path)] = f"Failed to parse config: {exc}"
            continue
        files_info.append(
            {
                "source": source,
                "path": str(path),
                "server_count": len(found),
                "servers": [s.name for s in found],
            }
        )
        all_servers.extend(found)

    return files_info, all_servers, errors
