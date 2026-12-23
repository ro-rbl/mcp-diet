"""Command-line interface for mcp-diet."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .analyzer import analyze
from .discovery import discover_configs
from .inspector import load_snapshot, probe_servers
from .report import render_json, render_markdown, render_receipt, render_svg


def _demo_snapshot_path() -> Path:
    return (
        Path(__file__).resolve().parent.parent
        / "examples"
        / "sample_mcp_snapshot.json"
    )


def _add_report_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--price-per-1m",
        type=float,
        default=3.0,
        help="Input token price per 1M tokens in USD (default: 3.0).",
    )
    parser.add_argument(
        "--overlap-threshold",
        type=float,
        default=0.40,
        help="Jaccard similarity threshold for REDUNDANT_OVERLAP (default: 0.40).",
    )
    parser.add_argument(
        "--svg",
        metavar="PATH",
        help="Write a dark-mode SVG chart to PATH.",
    )
    fmt = parser.add_mutually_exclusive_group()
    fmt.add_argument(
        "--markdown",
        action="store_true",
        help="Output report as GitHub-Flavored Markdown.",
    )
    fmt.add_argument(
        "--json",
        action="store_true",
        help="Output report as JSON.",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-diet",
        description="Audit MCP server configs and tool-schema token tax (100% local, zero-dependency).",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_audit = sub.add_parser(
        "audit", help="Audit MCP tool schemas from a snapshot or opt-in stdio probe."
    )
    p_audit.add_argument(
        "--config",
        action="append",
        metavar="PATH",
        help="Path to an MCP JSON or TOML config file (repeatable).",
    )
    p_audit.add_argument(
        "--schema",
        metavar="PATH",
        help="Snapshot JSON file or directory of <server>.json files.",
    )
    p_audit.add_argument(
        "--probe",
        action="store_true",
        help="Opt-in: spawn configured stdio MCP servers to call tools/list.",
    )
    p_audit.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Per-server stdio probe timeout in seconds (default: 10.0).",
    )
    p_audit.add_argument(
        "--framing",
        choices=("auto", "content-length", "ndjson"),
        default="auto",
        help="JSON-RPC stdio framing mode when probing (default: auto).",
    )
    _add_report_flags(p_audit)

    p_list = sub.add_parser(
        "list-configs",
        help="List discovered local MCP config files and servers (secrets redacted).",
    )
    p_list.add_argument(
        "--config",
        action="append",
        metavar="PATH",
        help="Path to an MCP JSON or TOML config file (repeatable).",
    )
    p_list.add_argument(
        "--json",
        action="store_true",
        help="Output discovered configs and servers as JSON.",
    )

    p_demo = sub.add_parser(
        "demo",
        help="Run a sample audit against the bundled realistic snapshot.",
    )
    _add_report_flags(p_demo)

    return parser


def _emit_report(args: argparse.Namespace, report_obj) -> None:
    if args.svg:
        svg_path = Path(args.svg).expanduser()
        svg_path.parent.mkdir(parents=True, exist_ok=True)
        svg_path.write_text(render_svg(report_obj), encoding="utf-8")

    if args.json:
        sys.stdout.write(render_json(report_obj))
    elif args.markdown:
        sys.stdout.write(render_markdown(report_obj))
    else:
        sys.stdout.write(render_receipt(report_obj) + "\n")


def _cmd_list_configs(args: argparse.Namespace) -> int:
    files_info, servers, errors = discover_configs(config_paths=args.config)
    if args.json:
        payload = {
            "files": files_info,
            "servers": [s.to_dict() for s in servers],
            "errors": errors,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0 if not errors else 1

    if not files_info:
        print("No MCP config files found.")
    else:
        print("Discovered MCP config files:")
        for info in files_info:
            print(
                f"  - [{info['source']}] {info['path']} "
                f"({info['server_count']} server(s))"
            )

    if servers:
        print("\nConfigured servers (secrets auto-redacted):")
        for srv in servers:
            status = "disabled" if srv.disabled else srv.transport
            target = srv.command or srv.url or "(no command/url)"
            print(f"  - {srv.name} [{srv.source}, {status}] -> {target}")

    if errors:
        print("\nErrors:", file=sys.stderr)
        for path, msg in errors.items():
            print(f"  ! {path}: {msg}", file=sys.stderr)
        return 1
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    snap = _demo_snapshot_path()
    tools_by_server, errors = load_snapshot(snap)
    report = analyze(
        tools_by_server,
        mode="demo",
        price_per_1m=args.price_per_1m,
        overlap_threshold=args.overlap_threshold,
        errors=errors,
    )
    _emit_report(args, report)
    return 0 if not errors else 1


def _cmd_audit(args: argparse.Namespace) -> int:
    if args.schema:
        tools_by_server, errors = load_snapshot(args.schema)
        report = analyze(
            tools_by_server,
            mode="snapshot",
            price_per_1m=args.price_per_1m,
            overlap_threshold=args.overlap_threshold,
            errors=errors,
        )
        _emit_report(args, report)
        return 0 if tools_by_server or not errors else 1

    files_info, servers, cfg_errors = discover_configs(config_paths=args.config)

    if not args.probe:
        if args.json:
            payload = {
                "mode": "config-only",
                "note": "No servers were probed. Pass --probe to inspect stdio servers or --schema PATH for a snapshot.",
                "files": files_info,
                "servers": [s.to_dict() for s in servers],
                "errors": cfg_errors,
            }
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            return 0 if not cfg_errors else 1

        print(
            f"Found {len(servers)} MCP server(s) across {len(files_info)} config file(s)."
        )
        for srv in servers:
            status = "disabled" if srv.disabled else srv.transport
            print(f"  - {srv.name} ({srv.source}, {status})")
        print(
            "\nNo servers were spawned (read-only mode).\n"
            "  Run with --probe to call tools/list on stdio servers,\n"
            "  --schema <file.json> to audit a saved snapshot,\n"
            "  or `mcp-diet demo` to preview on sample data."
        )
        if cfg_errors:
            for path, msg in cfg_errors.items():
                print(f"! {path}: {msg}", file=sys.stderr)
            return 1
        return 0

    tools_by_server, probe_errors = probe_servers(
        servers, timeout=args.timeout, framing=args.framing
    )
    all_errors = {**cfg_errors, **probe_errors}
    sources = {s.name: s.source for s in servers}
    report = analyze(
        tools_by_server,
        mode="probe",
        price_per_1m=args.price_per_1m,
        overlap_threshold=args.overlap_threshold,
        server_sources=sources,
        errors=all_errors,
    )
    _emit_report(args, report)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "list-configs":
        return _cmd_list_configs(args)
    if args.command == "demo":
        return _cmd_demo(args)
    if args.command == "audit":
        return _cmd_audit(args)
    parser.error(f"Unknown command: {args.command}")
    return 2
