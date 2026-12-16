"""Genuine read-only MCP JSON-RPC 2.0 server over stdio for pdagent v0.2.

Protocol:
- Newline-delimited JSON-RPC 2.0 over stdin/stdout (diagnostics/logs go only to stderr).
- Supports: initialize, notifications/initialized, ping, tools/list, tools/call.
- Exposes 4 read-only Physical Design inspection tools sharing the global ORFS lock.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

from pdagent.diagnostics import build_run_digest, query_top_paths
from pdagent.mcp_inspector import ALLOWED_QUERIES, inspect_run, inspect_webp_reports

PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
_SAFE_IDENT = re.compile(r"^[A-Za-z0-9._-]+$")


class _UnknownToolError(Exception):
    pass


def _safe_id(val: Any, field: str) -> str:
    if not isinstance(val, str) or not val or ".." in val or not _SAFE_IDENT.match(val):
        raise ValueError(f"Invalid or missing {field}: {val!r}")
    return val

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
    if not isinstance(args, dict):
        raise ValueError("arguments must be a JSON object")
    if name not in {"get_run_digest", "get_timing_paths", "get_report_images", "inspect_run"}:
        raise _UnknownToolError(f"Unknown MCP tool: {name!r}")
    run_id = _safe_id(args.get("run_id"), "run_id")
    platform = _safe_id(args.get("platform", "nangate45"), "platform")
    design = _safe_id(args.get("design", "gcd"), "design")

    if name == "get_run_digest":
        return build_run_digest(
            platform=platform,
            design=design,
            variant=run_id,
            clock_period_ns=args.get("clock_period_ns"),
            include_sta_paths=bool(args.get("include_sta_paths", True)),
        )
    if name == "get_timing_paths":
        count = int(args.get("group_path_count", 5))
        if not (1 <= count <= 20):
            raise ValueError("group_path_count must be between 1 and 20")
        return query_top_paths(
            platform=platform,
            design=design,
            variant=run_id,
            group_path_count=count,
        )
    if name == "get_report_images":
        return {
            "run_id": run_id,
            "images": inspect_webp_reports(
                run_id=run_id,
                platform=platform,
                design=design,
            ),
        }
    return inspect_run(run_id=run_id, queries=args.get("queries"))


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request object and return a response (or None for notifications)."""
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        req_ver = params.get("protocolVersion")
        ver = req_ver if req_ver in SUPPORTED_VERSIONS else PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pdagent-mcp", "version": "0.4.0"},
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
        except _UnknownToolError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": str(exc)}}
        except ValueError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": str(exc)}}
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
