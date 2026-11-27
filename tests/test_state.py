import tempfile
import unittest
from pathlib import Path

from pdagent.state import (
    append_event,
    load_design_context,
    next_run_id,
    read_events,
    save_run_context,
)


class TestState(unittest.TestCase):
    def test_context_and_jsonl_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertEqual(next_run_id(state_dir=state_dir), "run_01")

            save_run_context("run_01", {"status": "ok", "worst_slack": None}, state_dir=state_dir)
            self.assertEqual(next_run_id(state_dir=state_dir), "run_02")

            ctx = load_design_context(state_dir=state_dir)
            self.assertIn("run_01", ctx)
            self.assertIsNone(ctx["run_01"]["worst_slack"])

            append_event("run_completed", {"run_id": "run_01"}, state_dir=state_dir)
            append_event("rag_retrieval", {"run_id": "run_01", "doc_ids": ["timing_01"]}, state_dir=state_dir)
            events = read_events(state_dir=state_dir)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[1]["doc_ids"], ["timing_01"])


if __name__ == "__main__":
    unittest.main()
