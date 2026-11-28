"""Native ~150-line tool-calling agent loop for pdagent (no LangChain/LangGraph).

Features:
- Pure Python stdlib HTTP client (supports GEMINI_API_KEY or OPENAI_API_KEY via env/Codespaces Secrets).
- Terminal HITL confirmation (`Approve [y/n]`) before mutating/compute tools (e.g. run_flow).
- Full `--replay` mode that replays both recorded LLM turns and tool outputs offline.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Callable

from pdagent.state import DEFAULT_STATE_DIR, append_event, ensure_state_dir
from pdagent.tools import HITL_REQUIRED_TOOLS, TOOL_SCHEMAS, dispatch_tool

SYSTEM_PROMPT = (
    "You are pdagent, a Physical Design engineering assistant running on OpenROAD-flow-scripts "
    "(gcd on nangate45). Always check existing metrics and search knowledge/ before proposing "
    "parameter changes. Respect all parameter bounds and never invent metrics."
)


def call_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Call an OpenAI-compatible chat completions API using env vars (never hardcoded keys)."""
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "No API key found. Set GEMINI_API_KEY or OPENAI_API_KEY in Codespaces Secrets."
        )

    if os.environ.get("PDAGENT_BASE_URL"):
        url = os.environ["PDAGENT_BASE_URL"]
        model = os.environ.get("PDAGENT_MODEL", "gpt-4o-mini")
    elif os.environ.get("GEMINI_API_KEY") and not os.environ.get("OPENAI_API_KEY"):
        url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        model = os.environ.get("PDAGENT_MODEL", "gemini-2.5-flash")
    else:
        url = "https://api.openai.com/v1/chat/completions"
        model = os.environ.get("PDAGENT_MODEL", "gpt-4o-mini")

    body = json.dumps({"model": model, "messages": messages, "tools": tools, "temperature": 0.0}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "pdagent/0.2"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]


def prompt_hitl(tool_name: str, args: dict[str, Any]) -> bool:
    """Ask the human in the terminal before running a compute/mutating tool."""
    ans = input(f"\n[HITL] Execute {tool_name}({json.dumps(args)})? Approve [y/n]: ").strip().lower()
    return ans in ("y", "yes")


def run_agent(
    user_prompt: str,
    max_steps: int = 8,
    state_dir: Path = DEFAULT_STATE_DIR,
    auto_approve: bool = False,
    replay_path: Path | None = None,
    save_trace_path: Path | None = None,
    llm_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]] = call_llm,
    hitl_fn: Callable[[str, dict[str, Any]], bool] = prompt_hitl,
) -> dict[str, Any]:
    """Run the native tool-calling loop (live or deterministic --replay)."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    trace: list[dict[str, Any]] = []
    replay_queue: list[dict[str, Any]] = []
    is_replay = replay_path is not None

    if is_replay:
        replay_queue = list(json.loads(Path(replay_path).read_text(encoding="utf-8")))

    def _pop_replay(expected_type: str) -> dict[str, Any]:
        if not replay_queue or replay_queue[0].get("type") != expected_type:
            raise RuntimeError(f"Replay trace mismatch: expected {expected_type!r}")
        return replay_queue.pop(0)

    append_event("agent_started", {"prompt": user_prompt[:300], "replay": is_replay}, state_dir=state_dir)
    print(f"\n[pdagent] Goal: {user_prompt[:140]}", flush=True)
    final_text = ""
    for step in range(1, max_steps + 1):
        if is_replay:
            assistant_msg = _pop_replay("llm")["message"]
        else:
            assistant_msg = llm_fn(messages, TOOL_SCHEMAS)
        trace.append({"type": "llm", "step": step, "message": assistant_msg})
        messages.append(assistant_msg)

        tool_calls = assistant_msg.get("tool_calls") or []
        if not tool_calls:
            final_text = assistant_msg.get("content") or ""
            break

        for tc in tool_calls:
            tc_id = tc.get("id", f"call_{step}")
            fn_name = tc["function"]["name"]
            raw_args = tc["function"].get("arguments", "{}")
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError as exc:
                args = {}
                tool_output = {"status": "error", "error": f"Malformed JSON args: {exc}"}
                trace.append({"type": "tool", "step": step, "name": fn_name, "args": raw_args, "approved": False, "output": tool_output})
                messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": json.dumps(tool_output)})
                continue

            if is_replay:
                rec = _pop_replay("tool")
                approved = rec["approved"]
                tool_output = rec["output"]
            else:
                approved = True
                if fn_name in HITL_REQUIRED_TOOLS and not auto_approve:
                    approved = hitl_fn(fn_name, args)
                if not approved:
                    tool_output = {"status": "rejected_by_user", "tool": fn_name, "args": args}
                else:
                    try:
                        tool_output = dispatch_tool(fn_name, args, state_dir=state_dir)
                    except Exception as exc:
                        tool_output = {"status": "error", "error": str(exc)}

            trace.append({
                "type": "tool",
                "step": step,
                "name": fn_name,
                "args": args,
                "approved": approved,
                "output": tool_output,
            })
            print(f"[pdagent][step {step}] tool={fn_name} args={json.dumps(args)} approved={approved}", flush=True)
            append_event(
                "agent_tool_call",
                {"step": step, "tool": fn_name, "args": args, "approved": approved, "replay": is_replay},
                state_dir=state_dir,
            )
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": fn_name,
                "content": json.dumps(tool_output),
            })
            if not approved and not is_replay:
                final_text = f"Paused for human approval before executing {fn_name}({json.dumps(args)})."
                break
        if final_text:
            break

    if save_trace_path and not is_replay:
        out_path = Path(save_trace_path)
        ensure_state_dir(out_path.parent)
        out_path.write_text(json.dumps(trace, indent=2) + "\n", encoding="utf-8")

    append_event("agent_finished", {"summary": final_text[:300], "steps": len(trace), "replay": is_replay}, state_dir=state_dir)
    return {"final_response": final_text, "trace": trace, "replay": is_replay}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run pdagent native tool-calling loop.")
    parser.add_argument("--prompt", default="Inspect smoke_01 metrics and summarize timing.")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--auto-approve", action="store_true")
    parser.add_argument("--save-trace", type=Path, default=None)
    parser.add_argument("--replay", type=Path, default=None)
    args = parser.parse_args()

    result = run_agent(
        user_prompt=args.prompt,
        max_steps=args.max_steps,
        auto_approve=args.auto_approve,
        replay_path=args.replay,
        save_trace_path=args.save_trace,
    )
    print("\n=== pdagent Final Response ===")
    print(result["final_response"])


if __name__ == "__main__":
    main()
