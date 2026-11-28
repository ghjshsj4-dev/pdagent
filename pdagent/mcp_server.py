"""Genuine read-only MCP JSON-RPC 2.0 server over stdio for pdagent v0.2.

Protocol:
- Newline-delimited JSON-RPC 2.0 over stdin/stdout (diagnostics/logs go only to stderr).
- Supports: initialize, notifications/initialized, ping, tools/list, tools/call.
- Exposes 4 read-only Physical Design inspection tools sharing the global ORFS lock.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from pdagent.diagnostics import build_run_digest, query_top_paths
from pdagent.mcp_inspector import ALLOWED_QUERIES, inspect_run, inspect_webp_reports

PROTOCOL_VERSION = "2025-03-26"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_run_digest",
        "description": "Return a compact structured Physical Design Run Digest (stage WNS, path split, T*, diagnosis tags).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "platform": {"type": "string", "default": "nangate45"},
                "design": {"type": "string", "default": "gcd"},
                "clock_period_ns": {"type": "number"},
                "include_sta_paths": {"type": "boolean", "default": True},
            },
            "required": ["run_id"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_timing_paths",
        "description": "Query OpenSTA under global lock for top-N worst setup paths with cell/net delay decomposition.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "platform": {"type": "string", "default": "nangate45"},
                "design": {"type": "string", "default": "gcd"},
                "group_path_count": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["run_id"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_report_images",
        "description": "List and validate generated .webp layout report images for a completed run_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "platform": {"type": "string", "default": "nangate45"},
                "design": {"type": "string", "default": "gcd"},
            },
            "required": ["run_id"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "inspect_run",
        "description": "Run allowlisted read-only OpenROAD queries on a completed run_id under the global lock.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "queries": {
                    "type": "array",
                    "items": {"type": "string", "enum": sorted(ALLOWED_QUERIES)},
                    "default": ["worst_slack_max", "tns", "design_area"],
                },
            },
            "required": ["run_id"],
        },
        "annotations": {"readOnlyHint": True},
    },
]


def _call_mcp_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "get_run_digest":
        return build_run_digest(
            platform=args.get("platform", "nangate45"),
            design=args.get("design", "gcd"),
            variant=args["run_id"],
            clock_period_ns=args.get("clock_period_ns"),
            include_sta_paths=bool(args.get("include_sta_paths", True)),
        )
    if name == "get_timing_paths":
        return query_top_paths(
            platform=args.get("platform", "nangate45"),
            design=args.get("design", "gcd"),
            variant=args["run_id"],
            group_path_count=int(args.get("group_path_count", 5)),
        )
    if name == "get_report_images":
        return {
            "run_id": args["run_id"],
            "images": inspect_webp_reports(
                run_id=args["run_id"],
                platform=args.get("platform", "nangate45"),
                design=args.get("design", "gcd"),
            ),
        }
    if name == "inspect_run":
        return inspect_run(run_id=args["run_id"], queries=args.get("queries"))
    raise KeyError(f"Unknown MCP tool: {name!r}")


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request object and return a response (or None for notifications)."""
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pdagent-mcp", "version": "0.2.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            payload = _call_mcp_tool(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": False,
                },
            }
        except KeyError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": str(exc)}}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                },
            }

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_stdio() -> None:
    """Run newline-delimited JSON-RPC 2.0 loop on stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp: dict[str, Any] | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve_stdio()
