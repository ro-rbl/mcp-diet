# mcp-diet

Audit your MCP server configurations and tool schemas **100% locally** with **zero external dependencies** (Python 3 stdlib only). Print a sharp monospace **Token-Tax Receipt** showing how many tokens are silently burned on every turn before you type a word — plus bloat flags, duplicate/overlapping tools, and concrete diet moves.

## Sample Receipt (`python3 run.py demo`)

```text
+========================================================================+
|                         MCP TOKEN-TAX RECEIPT                          |
|            Silent tokens burned every turn before you type             |
+========================================================================+
| MODE: demo                                 TOKENS: ~est (compact JSON) |
+------------------------------------------------------------------------+
| SERVER                       TOOLS    ~TOKENS    SHARE   FLAGS         |
| ---------------------------------------------------------------------- |
| github                           6      1,295    29.4%   HMO           |
| playwright                       5      1,295    29.4%   HD            |
| postgres                         4        619    14.1%   HD            |
| filesystem                       5        484    11.0%   O             |
| slack                            4        376     8.5%   MO            |
| memory-plus                      4        335     7.6%   DUP!MO        |
+========================================================================+
| TOTAL (6 servers / 28 tools)                      4,404 ~tok  (100.0%) |
| CONTEXT TAX   32k:  13.8%   128k:   3.4%   200k:   2.2%                |
| EST. COST / 100 TURNS (@$3.00/1M in)                             $1.32 |
| SCHEMA PAYLOAD (EXACT JSON)                               14,830 bytes |
+------------------------------------------------------------------------+
| TOP 5 FATTEST TOOLS                                                    |
| 1. playwright.browser_configure_context                574 ~tok [DEEP] |
| 2. github.create_pull_request                          461 ~tok [HUGE] |
| 3. playwright.browser_snapshot                         321 ~tok [HUGE] |
| 4. postgres.query                                      277 ~tok [HUGE] |
| 5. github.create_issue                                        196 ~tok |
+------------------------------------------------------------------------+
| OVERLAPPING PAIRS                                                      |
| - filesystem.read_file <-> memory-plus.read_note          (0.90 x-srv) |
| - memory-plus.search_notes <-> slack.search_messages      (0.69 x-srv) |
| - filesystem.read_file <-> github.get_file_contents       (0.50 x-srv) |
| - github.get_file_contents <-> memory-plus.read_note      (0.46 x-srv) |
+------------------------------------------------------------------------+
| DIET TIP (TOP 3 MOVES)                                                 |
| 1. Disable server memory-plus                        -335 ~tok (-7.6%) |
|    50% of tools overlap other servers                                  |
| 2. Disable server github                          -1,295 ~tok (-29.4%) |
|    accounts for 29.4% of total MCP tax                                 |
| 3. Disable server playwright                      -1,295 ~tok (-29.4%) |
|    accounts for 29.4% of total MCP tax                                 |
+========================================================================+
| GRADE: [ D ]                              FLAGS  H:3 D:2 M:3 O:5 DUP:1 |
+========================================================================+
| H=HUGE_DESC  D=DEEP_SCHEMA  M=MISS_DESC  O=OVERLAP  DUP=REDUNDANT_SRV  |
+------------------------------------------------------------------------+
```

You can also export a dark-mode SVG chart with `--svg examples/demo_receipt.svg` (no matplotlib or browser needed):

![Demo MCP Token-Tax Receipt SVG](examples/demo_receipt.svg)

## Quick Start

No `pip install` or virtual environment required — just Python 3.11+ (uses stdlib `tomllib` for Codex configs):

```bash
# Preview on the bundled synthetic 6-server snapshot
python3 run.py demo

# Preview + save dark-mode SVG chart
python3 run.py demo --svg examples/demo_receipt.svg

# List discovered local MCP configs (read-only, secrets auto-redacted)
python3 run.py list-configs

# Audit a saved schema snapshot (file or directory of <server>.json files)
python3 run.py audit --schema examples/sample_mcp_snapshot.json

# Opt-in: probe configured stdio MCP servers via JSON-RPC tools/list
python3 run.py audit --probe --timeout 10
```

## Subcommands & Flags

| Command | Description |
| --- | --- |
| `demo` | Run an audit on the bundled `examples/sample_mcp_snapshot.json`. |
| `list-configs` | Discover standard local MCP config files and list servers (read-only). |
| `audit` | Audit tool schemas via `--schema` or opt-in `--probe`. Without either flag, runs read-only and never spawns any server. |

### Key Flags

- `--config PATH` — Explicit JSON or TOML MCP config path (repeatable).
- `--schema PATH` — Snapshot JSON file or directory of `<server>.json` files. Supports `{"servers": {"name": {"tools": [...]}}}`, `{"name": [...]}`, or raw `{"tools": [...]}`.
- `--probe` — Opt-in live stdio JSON-RPC probe (`initialize` → `notifications/initialized` → `tools/list`, supporting pagination). Uses standard `Content-Length` framing with newline-delimited JSON fallback.
- `--timeout SECONDS` — Per-server probe timeout (default: `10.0`). On timeout, the entire spawned process group is terminated (`SIGTERM` then `SIGKILL`).
- `--framing {auto,content-length,ndjson}` — Force or auto-detect stdio JSON-RPC framing (default: `auto`).
- `--price-per-1m USD` — Input token price per 1M tokens for the 100-turn cost estimate (default: `3.0`).
- `--overlap-threshold FLOAT` — Jaccard similarity threshold for `REDUNDANT_OVERLAP` (default: `0.40`).
- `--svg PATH` — Write a pure-Python dark-mode SVG chart.
- `--markdown` / `--json` — Emit GitHub-Flavored Markdown or machine-readable JSON instead of the ASCII receipt.

## Discovered Config Locations

- **Claude Code:** `~/.claude.json` (including per-project `mcpServers`), `.mcp.json`
- **Claude Desktop:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Cursor:** `~/.cursor/mcp.json`, `.cursor/mcp.json`
- **Codex:** `~/.codex/config.toml` (`[mcp_servers.*]`)
- **Generic JSON:** `{"mcpServers": {...}}` or `{"servers": {...}}`

## Bloat & Overlap Flags

- `HUGE_DESCRIPTION` (`H`) — Tool description > 600 chars or > 150 `~est` tokens.
- `DEEP_SCHEMA` (`D`) — Input schema nesting depth ≥ 5 or > 15 properties.
- `MISSING_DESCRIPTION` (`M`) — Tool lacks a description or > 2 properties lack descriptions.
- `REDUNDANT_OVERLAP` (`O`) — Normalized name+description token Jaccard similarity ≥ threshold (cross-server or same-server).
- `REDUNDANT_SERVER` (`DUP!`) — ≥ 50% of a server's tools overlap with tools on other servers.

> **Note on token counts:** `mcp-diet` uses a deterministic, word/camelCase/number/punctuation-aware estimator labeled `~est` (no tokenizer downloads or network calls), alongside exact compact JSON byte counts. Context percentages are computed against 32,000 / 128,000 / 200,000 tokens.

## Privacy & Secret-Redaction Guarantee

- **100% local & offline:** No telemetry, no network calls, no third-party packages.
- **Read-only by default:** `list-configs` and `audit` (without `--probe`) never spawn child processes.
- **Auto-redaction at the boundary:** `mcp_diet.discovery.redact_secrets()` scrubs any env var, header, CLI flag, or URL parameter whose key matches `KEY`, `TOKEN`, `SECRET`, `PASS`, `AUTH`, `CREDENTIAL`, or `COOKIE`, as well as URL credentials (`user:pass@`) and inline `Bearer`/`Basic` or common token prefixes (`sk-`, `ghp_`, `xoxb-`, `AKIA`). No secret value leaves `discovery.py` unredacted, and no secret appears in CLI output or JSON exports.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Related Zero-Dep Local AI Tools
- **[think-trim](https://github.com/ro-rbl/think-trim)** — Quantify wasted `<think>` tokens across local reasoning models and compute tighter `num_predict` cutoffs.
- **[sleep-scale](https://github.com/ro-rbl/sleep-scale)** — Local Ollama test-time compute scaling harness (20 Python tasks, 6 strategies, best-draft critic loop).
- **[cite-or-die](https://github.com/ro-rbl/cite-or-die)** — Local private PDF & records researcher enforcing deterministic verbatim quote verification.
- **License:** [MIT](LICENSE)
