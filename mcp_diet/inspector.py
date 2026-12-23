"""Inspect MCP tool schemas via local snapshots or opt-in stdio JSON-RPC probe."""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .discovery import REDACTED, redact_secrets
from .models import ServerConfig, ToolSchema

PROTOCOL_VERSION = "2024-11-05"


class _FramingError(Exception):
    """Raised when a server appears to reject the active stdio framing."""


def _normalize_tool(server: str, item: Mapping[str, Any]) -> ToolSchema:
    name = str(item.get("name", "")).strip() or "unnamed_tool"
    description = str(item.get("description") or "")
    schema = item.get("inputSchema")
    if not isinstance(schema, Mapping):
        schema = item.get("input_schema")
    input_schema = dict(schema) if isinstance(schema, Mapping) else {}
    return ToolSchema(
        server=server,
        name=name,
        description=description,
        input_schema=input_schema,
        raw=dict(item),
    )


def _extract_tools_list(server: str, raw_list: Any) -> list[ToolSchema]:
    if not isinstance(raw_list, list):
        return []
    return [
        _normalize_tool(server, item)
        for item in raw_list
        if isinstance(item, Mapping)
    ]


def _parse_snapshot_payload(
    data: Any, default_server: str
) -> dict[str, list[ToolSchema]]:
    result: dict[str, list[ToolSchema]] = {}
    if isinstance(data, list):
        result[default_server] = _extract_tools_list(default_server, data)
        return result
    if not isinstance(data, Mapping):
        raise ValueError("Snapshot JSON must be an object or array of tools")

    # Format 1: {"servers": {"name": {"tools": [...]} | [...]}}
    if isinstance(data.get("servers"), Mapping):
        for sname, sdata in data["servers"].items():
            key = str(sname)
            if isinstance(sdata, Mapping) and isinstance(sdata.get("tools"), list):
                result[key] = _extract_tools_list(key, sdata["tools"])
            elif isinstance(sdata, list):
                result[key] = _extract_tools_list(key, sdata)
        return result

    # Format 2: {"tools": [...]} (raw tools/list result)
    if isinstance(data.get("tools"), list):
        sname = str(data.get("server") or data.get("name") or default_server)
        result[sname] = _extract_tools_list(sname, data["tools"])
        return result

    # Format 3: {"name": [...] | {"tools": [...]}}
    for sname, sdata in data.items():
        key = str(sname)
        if isinstance(sdata, list):
            result[key] = _extract_tools_list(key, sdata)
        elif isinstance(sdata, Mapping) and isinstance(sdata.get("tools"), list):
            result[key] = _extract_tools_list(key, sdata["tools"])

    return result


def load_snapshot(path: str | Path) -> tuple[dict[str, list[ToolSchema]], dict[str, str]]:
    """Load MCP tool schemas from a JSON file or directory of <server>.json files."""
    target = Path(path).expanduser()
    tools_by_server: dict[str, list[ToolSchema]] = {}
    errors: dict[str, str] = {}

    if not target.exists():
        errors[str(target)] = "Snapshot path not found"
        return tools_by_server, errors

    files = sorted(target.glob("*.json")) if target.is_dir() else [target]
    if not files:
        errors[str(target)] = "No .json files found in snapshot directory"
        return tools_by_server, errors

    for file_path in files:
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
            parsed = _parse_snapshot_payload(payload, default_server=file_path.stem)
            for sname, tools in parsed.items():
                tools_by_server[sname] = tools
        except Exception as exc:
            errors[str(file_path)] = f"Failed to load snapshot: {exc}"

    return tools_by_server, errors


def _encode_message(payload: dict[str, Any], mode: str) -> bytes:
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    if mode == "ndjson":
        return body + b"\n"
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def _try_extract_message(buf: bytearray) -> tuple[bool, dict[str, Any] | None]:
    while True:
        while buf and buf[0] in (10, 13):  # \n or \r
            del buf[0]
        if not buf:
            return False, None

        lower_head = bytes(buf[:32]).lower()
        if lower_head.startswith(b"content-length:") or lower_head.startswith(
            b"content-type:"
        ):
            sep_idx = buf.find(b"\r\n\r\n")
            sep_len = 4
            if sep_idx == -1:
                sep_idx = buf.find(b"\n\n")
                sep_len = 2
            if sep_idx == -1:
                return False, None

            header_block = bytes(buf[:sep_idx]).decode("ascii", errors="replace")
            content_length: int | None = None
            for line in header_block.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-length":
                    try:
                        content_length = int(v.strip())
                    except ValueError as exc:
                        raise _FramingError(f"Invalid Content-Length: {v!r}") from exc
                    break

            if content_length is None or content_length < 0:
                del buf[: sep_idx + sep_len]
                raise _FramingError("Missing Content-Length header")

            body_start = sep_idx + sep_len
            body_end = body_start + content_length
            if len(buf) < body_end:
                return False, None

            body = bytes(buf[body_start:body_end])
            del buf[:body_end]
            parsed = json.loads(body.decode("utf-8"))
            if isinstance(parsed, dict):
                return True, parsed
            continue

        # Newline-delimited JSON fallback (ignore stray non-JSON banner lines)
        nl_idx = buf.find(b"\n")
        if nl_idx == -1:
            return False, None
        line_bytes = bytes(buf[:nl_idx]).strip()
        del buf[: nl_idx + 1]
        if not line_bytes.startswith(b"{"):
            continue
        try:
            parsed = json.loads(line_bytes.decode("utf-8"))
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return True, parsed


def _read_response(
    fd: int, buf: bytearray, expected_id: int, deadline: float
) -> dict[str, Any]:
    while True:
        found, msg = _try_extract_message(buf)
        if found and msg is not None:
            msg_id = msg.get("id")
            if msg_id == expected_id:
                return msg
            # Surface protocol-level parse errors immediately for framing fallback
            if msg_id is None and isinstance(msg.get("error"), Mapping):
                code = msg["error"].get("code")
                if code in (-32700, -32600):
                    raise _FramingError(f"JSON-RPC error {code}: {msg['error'].get('message')}")
            # Ignore notifications and responses for other ids
            continue

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for MCP server response")

        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            raise TimeoutError("Timed out waiting for MCP server response")

        chunk = os.read(fd, 65536)
        if not chunk:
            raise EOFError("MCP server closed stdout before responding")
        buf.extend(chunk)


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    for sig, wait_s in ((signal.SIGTERM, 0.25), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        except PermissionError:
            if proc.poll() is None:
                if sig == signal.SIGTERM:
                    proc.terminate()
                else:
                    proc.kill()
        try:
            proc.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            continue


def _build_safe_env(server: ServerConfig) -> dict[str, str]:
    env = dict(os.environ)
    for k, v in redact_secrets(server.env).items():
        if v != REDACTED:
            env[k] = str(v)
    return env


def _probe_once(
    server: ServerConfig, deadline: float, mode: str
) -> list[ToolSchema]:
    if not server.command:
        raise ValueError(f"Server {server.name!r} has no command to spawn")

    cmd = [server.command, *server.args]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_build_safe_env(server),
        start_new_session=True,
        close_fds=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    buf = bytearray()
    stdout_fd = proc.stdout.fileno()

    try:
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mcp-diet", "version": "0.1.0"},
            },
        }
        proc.stdin.write(_encode_message(init_req, mode))
        proc.stdin.flush()

        init_resp = _read_response(stdout_fd, buf, expected_id=1, deadline=deadline)
        if "error" in init_resp:
            err = init_resp["error"]
            if isinstance(err, Mapping) and err.get("code") in (-32700, -32600):
                raise _FramingError(f"initialize rejected: {err}")
            raise RuntimeError(f"initialize failed: {err}")

        notif = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        proc.stdin.write(_encode_message(notif, mode))
        proc.stdin.flush()

        tools: list[ToolSchema] = []
        cursor: str | None = None
        req_id = 2
        for _ in range(50):  # Guard against runaway pagination
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            list_req = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/list",
                "params": params,
            }
            proc.stdin.write(_encode_message(list_req, mode))
            proc.stdin.flush()

            list_resp = _read_response(
                stdout_fd, buf, expected_id=req_id, deadline=deadline
            )
            if "error" in list_resp:
                raise RuntimeError(f"tools/list failed: {list_resp['error']}")

            result = list_resp.get("result")
            if isinstance(result, Mapping):
                tools.extend(_extract_tools_list(server.name, result.get("tools", [])))
                next_cursor = result.get("nextCursor")
                if isinstance(next_cursor, str) and next_cursor:
                    cursor = next_cursor
                    req_id += 1
                    continue
            break

        return tools
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        _kill_process_group(proc)


def probe_server(
    server: ServerConfig, timeout: float = 10.0, framing: str = "auto"
) -> list[ToolSchema]:
    """Probe a single stdio MCP server via JSON-RPC and return its tools."""
    if server.transport != "stdio" or not server.command:
        raise ValueError(
            f"Unsupported transport {server.transport!r} for stdio probe "
            f"(use --schema snapshot for remote/HTTP servers)"
        )

    total_deadline = time.monotonic() + max(0.05, timeout)

    if framing in ("content-length", "ndjson"):
        return _probe_once(server, total_deadline, framing)

    # Auto mode: try standard Content-Length framing first, fall back to NDJSON.
    remaining = total_deadline - time.monotonic()
    first_deadline = (
        time.monotonic() + min(remaining * 0.5, 2.0)
        if remaining >= 0.4
        else total_deadline
    )
    try:
        return _probe_once(server, first_deadline, "content-length")
    except (_FramingError, EOFError, BrokenPipeError, TimeoutError) as first_exc:
        if time.monotonic() >= total_deadline - 0.05:
            if isinstance(first_exc, TimeoutError):
                raise TimeoutError(
                    f"Server {server.name!r} timed out after {timeout:.1f}s"
                ) from first_exc
            raise
        try:
            return _probe_once(server, total_deadline, "ndjson")
        except TimeoutError as second_exc:
            raise TimeoutError(
                f"Server {server.name!r} timed out after {timeout:.1f}s"
            ) from second_exc


def probe_servers(
    servers: list[ServerConfig],
    timeout: float = 10.0,
    framing: str = "auto",
) -> tuple[dict[str, list[ToolSchema]], dict[str, str]]:
    """Probe multiple stdio MCP servers; isolate failures per server."""
    tools_by_server: dict[str, list[ToolSchema]] = {}
    errors: dict[str, str] = {}

    for server in servers:
        if server.disabled:
            continue
        try:
            tools_by_server[server.name] = probe_server(
                server, timeout=timeout, framing=framing
            )
        except Exception as exc:
            errors[server.name] = str(exc)

    return tools_by_server, errors
