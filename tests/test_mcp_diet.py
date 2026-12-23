"""Unit tests for mcp-diet (zero-dependency, synthetic fixtures only)."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp_diet.analyzer import (  # noqa: E402
    FLAG_DEEP_SCHEMA,
    FLAG_HUGE_DESCRIPTION,
    FLAG_MISSING_DESCRIPTION,
    FLAG_REDUNDANT_OVERLAP,
    FLAG_REDUNDANT_SERVER,
    analyze,
    estimate_tokens,
    schema_stats,
)
from mcp_diet.cli import main  # noqa: E402
from mcp_diet.discovery import REDACTED, discover_configs, load_config_file, redact_secrets  # noqa: E402
from mcp_diet.inspector import load_snapshot, probe_server, probe_servers  # noqa: E402
from mcp_diet.models import ServerConfig, ToolSchema  # noqa: E402

SCRATCH_ROOT = Path(
    os.environ.get("MCP_DIET_SCRATCH") or (ROOT / ".test_scratch.out")
)


class _ScratchTestCase(unittest.TestCase):
    """Creates an isolated scratch subdirectory under SCRATCH_ROOT (never /tmp)."""

    def setUp(self) -> None:
        SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = SCRATCH_ROOT / f"{self.__class__.__name__}_{self._testMethodName}"
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        if self.tmp.exists():
            shutil.rmtree(self.tmp, ignore_errors=True)
        try:
            SCRATCH_ROOT.rmdir()
        except OSError:
            pass


class TestDiscoveryAndRedaction(_ScratchTestCase):
    def test_redact_secrets_markers_and_nested(self) -> None:
        raw = {
            "API_KEY": "secret-1",
            "github_token": "ghp_1234567890abcdef1234",
            "CLIENT_SECRET": "topsecret",
            "DB_PASSWORD": "hunter2",
            "Authorization": "Bearer supersecretvalue",
            "GOOGLE_CREDENTIALS": "/path/creds.json",
            "session_cookie": "sid=abc",
            "LOG_LEVEL": "info",
            "NOTE": "contains Bearer abcdef12345 inline",
            "nested": {"access_token": "xyz", "safe": "ok"},
        }
        cleaned = redact_secrets(raw)
        for key in (
            "API_KEY",
            "github_token",
            "CLIENT_SECRET",
            "DB_PASSWORD",
            "Authorization",
            "GOOGLE_CREDENTIALS",
            "session_cookie",
        ):
            self.assertEqual(cleaned[key], REDACTED)
        self.assertEqual(cleaned["LOG_LEVEL"], "info")
        self.assertNotIn("abcdef12345", cleaned["NOTE"])
        self.assertEqual(cleaned["nested"]["access_token"], REDACTED)
        self.assertEqual(cleaned["nested"]["safe"], "ok")

    def test_discover_json_and_codex_toml(self) -> None:
        home = self.tmp / "home"
        cwd = self.tmp / "project"
        home.mkdir()
        cwd.mkdir()

        # Claude Code ~/.claude.json
        (home / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "github": {
                            "command": "npx",
                            "args": ["-y", "@modelcontextprotocol/server-github", "--token", "ghp_secretvalue123456"],
                            "env": {"GITHUB_TOKEN": "ghp_secretvalue123456", "MODE": "ro"},
                        }
                    },
                    "projects": {
                        "/some/repo": {
                            "mcpServers": {
                                "local-db": {"command": "uvx", "args": ["mcp-db"]}
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        # Cursor .cursor/mcp.json with generic "servers" key and HTTP headers
        (cwd / ".cursor").mkdir()
        (cwd / ".cursor" / "mcp.json").write_text(
            json.dumps(
                {
                    "servers": {
                        "remote-api": {
                            "url": "https://user:pw123@example.com/mcp?api_key=k999&v=1",
                            "headers": {"Authorization": "Bearer tok_abc", "X-Env": "dev"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        # Codex ~/.codex/config.toml
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text(
            textwrap.dedent(
                """\
                model = "gpt-5"

                [mcp_servers.docs]
                command = "python3"
                args = ["docs_server.py", "--api-key=secret_cli_val"]

                [mcp_servers.docs.env]
                OPENAI_API_KEY = "sk-proj-1234567890abcdef"
                ENV_NAME = "sandbox"

                [mcp_servers.disabled_srv]
                command = "echo"
                enabled = false
                """
            ),
            encoding="utf-8",
        )

        files_info, servers, errors = discover_configs(home=home, cwd=cwd)
        self.assertEqual(errors, {})
        self.assertEqual(len(files_info), 3)
        by_name = {s.name: s for s in servers}
        self.assertSetEqual(set(by_name.keys()), {"github", "local-db", "remote-api", "docs", "disabled_srv"})

        # Verify no secret leaked anywhere in serialized output
        dumped = json.dumps([s.to_dict() for s in servers])
        for secret in ("ghp_secretvalue123456", "pw123", "k999", "tok_abc", "secret_cli_val", "sk-proj-1234567890abcdef"):
            self.assertNotIn(secret, dumped)

        self.assertEqual(by_name["github"].env["MODE"], "ro")
        self.assertEqual(by_name["remote-api"].transport, "http")
        self.assertEqual(by_name["remote-api"].headers["X-Env"], "dev")
        self.assertEqual(by_name["docs"].source, "codex")
        self.assertTrue(by_name["disabled_srv"].disabled)

    def test_custom_config_missing_reports_error(self) -> None:
        missing = str(self.tmp / "does_not_exist.json")
        files_info, servers, errors = discover_configs(config_paths=[missing])
        self.assertEqual(files_info, [])
        self.assertEqual(servers, [])
        self.assertIn(missing, errors)

    def test_load_claude_desktop_config(self) -> None:
        cfg = self.tmp / "claude_desktop_config.json"
        cfg.write_text(
            json.dumps({"mcpServers": {"fs": {"command": "node", "args": ["fs.js"]}}}),
            encoding="utf-8",
        )
        servers = load_config_file(cfg, source="claude-desktop")
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0].transport, "stdio")


class TestSnapshotLoader(_ScratchTestCase):
    def test_all_snapshot_shapes_and_directory(self) -> None:
        f1 = self.tmp / "wrapped.json"
        f1.write_text(
            json.dumps({"servers": {"alpha": {"tools": [{"name": "t1", "description": "one"}]}}}),
            encoding="utf-8",
        )
        res1, err1 = load_snapshot(f1)
        self.assertEqual(err1, {})
        self.assertEqual(list(res1.keys()), ["alpha"])

        f2 = self.tmp / "mapping.json"
        f2.write_text(json.dumps({"beta": [{"name": "t2", "description": "two"}]}), encoding="utf-8")
        res2, err2 = load_snapshot(f2)
        self.assertEqual(err2, {})
        self.assertEqual(list(res2.keys()), ["beta"])

        sdir = self.tmp / "dir"
        sdir.mkdir()
        (sdir / "gamma.json").write_text(
            json.dumps({"tools": [{"name": "t3", "description": "three"}]}),
            encoding="utf-8",
        )
        res3, err3 = load_snapshot(sdir)
        self.assertEqual(err3, {})
        self.assertEqual(list(res3.keys()), ["gamma"])
        self.assertEqual(res3["gamma"][0].name, "t3")


class TestAnalyzerAndFlags(unittest.TestCase):
    def test_estimate_tokens_and_schema_stats(self) -> None:
        self.assertEqual(estimate_tokens(""), 0)
        small = estimate_tokens({"type": "string"})
        large = estimate_tokens({"type": "string", "description": "A much longer sentence describing this field."})
        self.assertGreater(small, 0)
        self.assertGreater(large, small)

        deep_schema = {
            "type": "object",
            "properties": {
                "a": {
                    "type": "object",
                    "description": "d1",
                    "properties": {
                        "b": {
                            "type": "object",
                            "description": "d2",
                            "properties": {
                                "c": {
                                    "type": "object",
                                    "description": "d3",
                                    "properties": {
                                        "d": {
                                            "type": "object",
                                            "description": "d4",
                                            "properties": {"e": {"type": "string"}},
                                        }
                                    },
                                }
                            },
                        }
                    },
                }
            },
        }
        depth, props, missing = schema_stats(deep_schema)
        self.assertEqual(depth, 5)
        self.assertEqual(props, 5)
        self.assertEqual(missing, 1)

    def test_all_five_bloat_flags_and_cost(self) -> None:
        huge_desc = "Detailed documentation sentence. " * 25  # > 600 chars
        many_props = {f"p{i}": {"type": "string", "description": f"prop {i}"} for i in range(16)}
        tools = {
            "srv_a": [
                ToolSchema("srv_a", "huge_tool", huge_desc, {"type": "object", "properties": {}}),
                ToolSchema("srv_a", "wide_tool", "Many props.", {"type": "object", "properties": many_props}),
                ToolSchema("srv_a", "bare_tool", "", {"type": "object", "properties": {}}),
                ToolSchema(
                    "srv_a",
                    "read_file",
                    "Read complete text contents of a file from disk path.",
                    {"type": "object", "properties": {"path": {"type": "string", "description": "File path"}}},
                ),
            ],
            "srv_b": [
                ToolSchema(
                    "srv_b",
                    "get_file",
                    "Read complete text contents of a file from disk path.",
                    {"type": "object", "properties": {"path": {"type": "string", "description": "File path"}}},
                ),
                ToolSchema(
                    "srv_b",
                    "unique_tool",
                    "Completely unrelated calendar timezone converter.",
                    {"type": "object", "properties": {"tz": {"type": "string"}}},
                ),
            ],
        }
        report = analyze(tools, mode="snapshot", price_per_1m=3.0)
        by_srv = {s.name: s for s in report.servers}
        flags_a = {t.name: set(t.flags) for t in by_srv["srv_a"].tools}

        self.assertIn(FLAG_HUGE_DESCRIPTION, flags_a["huge_tool"])
        self.assertIn(FLAG_DEEP_SCHEMA, flags_a["wide_tool"])
        self.assertIn(FLAG_MISSING_DESCRIPTION, flags_a["bare_tool"])
        self.assertIn(FLAG_REDUNDANT_OVERLAP, flags_a["read_file"])
        # srv_b has 1 of 2 tools overlapping srv_a => 50% => REDUNDANT_SERVER
        self.assertIn(FLAG_REDUNDANT_SERVER, by_srv["srv_b"].flags)
        self.assertEqual(by_srv["srv_b"].overlap_ratio, 0.5)

        expected_cost = round((report.total_tokens * 100 / 1_000_000) * 3.0, 2)
        self.assertEqual(report.cost_per_100_turns, expected_cost)
        self.assertIn(report.grade, ("A", "B", "C", "D", "F"))
        self.assertEqual(len(report.diet_moves), 3)


class TestLiveStdioProbe(_ScratchTestCase):
    def _write_mock_server(self, filename: str, mode: str) -> Path:
        script = self.tmp / filename
        if mode == "content-length":
            code = textwrap.dedent(
                """\
                import json, sys

                def read_msg():
                    headers = {}
                    while True:
                        line = sys.stdin.buffer.readline()
                        if not line:
                            return None
                        if line in (b"\\r\\n", b"\\n"):
                            break
                        k, v = line.decode("ascii").split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                    length = int(headers["content-length"])
                    body = sys.stdin.buffer.read(length)
                    return json.loads(body.decode("utf-8"))

                def send_msg(obj):
                    body = json.dumps(obj).encode("utf-8")
                    sys.stdout.buffer.write(f"Content-Length: {len(body)}\\r\\n\\r\\n".encode("ascii") + body)
                    sys.stdout.buffer.flush()

                while True:
                    msg = read_msg()
                    if msg is None:
                        break
                    method = msg.get("method")
                    if method == "initialize":
                        send_msg({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2024-11-05", "capabilities": {}}})
                    elif method == "notifications/initialized":
                        continue
                    elif method == "tools/list":
                        send_msg({
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {
                                "tools": [
                                    {"name": "echo", "description": "Echo text back.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "Input"}}}}
                                ]
                            },
                        })
                """
            )
        elif mode == "ndjson":
            code = textwrap.dedent(
                """\
                import json, sys

                for raw in sys.stdin:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), flush=True)
                        sys.exit(0)
                    method = msg.get("method")
                    if method == "initialize":
                        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}), flush=True)
                    elif method == "notifications/initialized":
                        continue
                    elif method == "tools/list":
                        print(json.dumps({
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {
                                "tools": [
                                    {"name": "ping", "description": "Return pong.", "inputSchema": {"type": "object"}}
                                ]
                            },
                        }), flush=True)
                """
            )
        elif mode == "hang":
            code = textwrap.dedent(
                """\
                import subprocess, sys, time
                pid_file = sys.argv[1]
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open(pid_file, "w", encoding="utf-8") as fh:
                    fh.write(str(child.pid))
                time.sleep(60)
                """
            )
        else:
            code = "import sys; sys.exit(2)\n"

        script.write_text(code, encoding="utf-8")
        return script

    def test_probe_content_length_and_ndjson_fallback(self) -> None:
        cl_script = self._write_mock_server("mock_cl.py", "content-length")
        nd_script = self._write_mock_server("mock_nd.py", "ndjson")
        bad_script = self._write_mock_server("mock_bad.py", "crash")

        servers = [
            ServerConfig("mock-cl", "test", "cfg", "stdio", sys.executable, [str(cl_script)]),
            ServerConfig("mock-nd", "test", "cfg", "stdio", sys.executable, [str(nd_script)]),
            ServerConfig("mock-bad", "test", "cfg", "stdio", sys.executable, [str(bad_script)]),
            ServerConfig("mock-http", "test", "cfg", "http", url="https://example.com/mcp"),
        ]
        results, errors = probe_servers(servers, timeout=5.0, framing="auto")
        self.assertEqual([t.name for t in results["mock-cl"]], ["echo"])
        self.assertEqual([t.name for t in results["mock-nd"]], ["ping"])
        self.assertIn("mock-bad", errors)
        self.assertIn("mock-http", errors)

    def test_probe_timeout_kills_process_group(self) -> None:
        hang_script = self._write_mock_server("mock_hang.py", "hang")
        pid_file = self.tmp / "child.pid"
        srv = ServerConfig(
            "mock-hang",
            "test",
            "cfg",
            "stdio",
            sys.executable,
            [str(hang_script), str(pid_file)],
        )
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            probe_server(srv, timeout=0.6, framing="content-length")
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 3.0)

        # Wait briefly and confirm the spawned child in the same process group is dead
        time.sleep(0.15)
        self.assertTrue(pid_file.exists(), "Mock server should have written child PID")
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)


class TestRenderingAndCLI(_ScratchTestCase):
    def test_demo_outputs_and_svg_validity(self) -> None:
        svg_path = self.tmp / "demo.svg"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["demo", "--svg", str(svg_path)])
        self.assertEqual(rc, 0)
        receipt = buf.getvalue().rstrip("\n")
        lines = receipt.splitlines()
        self.assertGreater(len(lines), 20)
        widths = {len(line) for line in lines}
        self.assertEqual(widths, {74}, f"Receipt lines misaligned: {widths}")
        self.assertIn("MCP TOKEN-TAX RECEIPT", receipt)
        self.assertIn("TOP 5 FATTEST TOOLS", receipt)
        self.assertIn("OVERLAPPING PAIRS", receipt)
        self.assertIn("DIET TIP", receipt)
        self.assertIn("GRADE:", receipt)

        # Parse generated SVG as strict XML
        svg_text = svg_path.read_text(encoding="utf-8")
        root = ET.fromstring(svg_text)
        self.assertTrue(root.tag.endswith("svg"))

        # JSON & Markdown modes
        buf_json = io.StringIO()
        with redirect_stdout(buf_json):
            self.assertEqual(main(["demo", "--json"]), 0)
        parsed = json.loads(buf_json.getvalue())
        self.assertEqual(parsed["total_servers"], 6)
        self.assertEqual(parsed["total_tools"], 28)
        self.assertGreater(len(parsed["overlaps"]), 0)

        buf_md = io.StringIO()
        with redirect_stdout(buf_md):
            self.assertEqual(main(["demo", "--markdown"]), 0)
        md = buf_md.getvalue()
        self.assertIn("# MCP Token-Tax Report", md)
        self.assertIn("## Top 3 Diet Moves", md)

    def test_run_py_entrypoint_and_config_only_no_probe(self) -> None:
        cfg = self.tmp / "mcp.json"
        cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo-srv": {
                            "command": "echo",
                            "env": {"SECRET_KEY": "do_not_print_me"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(ROOT / "run.py"), "list-configs", "--config", str(cfg), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("do_not_print_me", proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["servers"][0]["env"]["SECRET_KEY"], REDACTED)

        # audit without --probe stays read-only and never leaks secrets
        audit_proc = subprocess.run(
            [sys.executable, str(ROOT / "run.py"), "audit", "--config", str(cfg), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(audit_proc.returncode, 0)
        self.assertNotIn("do_not_print_me", audit_proc.stdout)
        audit_data = json.loads(audit_proc.stdout)
        self.assertEqual(audit_data["mode"], "config-only")


if __name__ == "__main__":
    unittest.main()
