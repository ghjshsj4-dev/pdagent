import json
import tempfile
import unittest
from pathlib import Path

from pdagent.agent import run_agent


class TestAgent(unittest.TestCase):
    def test_hitl_rejection_and_full_replay(self) -> None:
        turns = [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "search_knowledge", "arguments": json.dumps({"query": "setup slack", "top_k": 2})},
                    },
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "run_flow", "arguments": json.dumps({"clock_period_ns": 0.45})},
                    },
                ],
            },
            {
                "role": "assistant",
                "content": "Understood: run_flow was declined by user; no ORFS run executed.",
            },
        ]
        idx = {"i": 0}

        def fake_llm(_msgs, _tools):
            msg = turns[idx["i"]]
            idx["i"] += 1
            return msg

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "runs"
            trace_file = Path(tmp) / "trace.json"

            # 1) Live-style run where user rejects run_flow at HITL prompt
            live = run_agent(
                user_prompt="Try 0.45 ns clock",
                state_dir=state_dir,
                save_trace_path=trace_file,
                llm_fn=fake_llm,
                hitl_fn=lambda _name, _args: False,
            )
            self.assertIn("Paused for human approval", live["final_response"])
            self.assertTrue(trace_file.exists())

            # 2) Replay mode: replays BOTH LLM and tool outputs without calling LLM or tools
            replayed = run_agent(
                user_prompt="Try 0.45 ns clock",
                state_dir=state_dir,
                replay_path=trace_file,
            )
            self.assertTrue(replayed["replay"])
            self.assertEqual(replayed["final_response"], live["final_response"])
            self.assertEqual(len(replayed["trace"]), len(live["trace"]))


if __name__ == "__main__":
    unittest.main()
