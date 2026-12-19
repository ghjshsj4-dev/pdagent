import tempfile
import unittest
import uuid
from pathlib import Path

from pdagent.runner import openroad_lock, run_orfs, run_process_with_killpg
from pdagent.state import load_design_context, read_events


class TestRunner(unittest.TestCase):
    def test_lock_prevents_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with openroad_lock(state_dir):
                with self.assertRaises(RuntimeError):
                    with openroad_lock(state_dir):
                        pass

    def test_timeout_kills_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = run_process_with_killpg(["sleep", "10"], cwd=Path(tmp), timeout_s=0.3)
            self.assertEqual(res["status"], "timeout")

    def test_live_run_01(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            variant = f"live_test_{uuid.uuid4().hex[:8]}"
            rec = run_orfs(
                platform="nangate45",
                design="gcd",
                variant=variant,
                state_dir=state_dir,
                timeout_s=300.0,
            )
            self.assertEqual(rec["status"], "ok")
            self.assertIsNotNone(rec["metrics"]["worst_slack_ns"])
            ctx = load_design_context(state_dir)
            self.assertIn(variant, ctx)
            events = read_events(state_dir)
            self.assertEqual([e["event_type"] for e in events], ["run_started", "run_completed"])


if __name__ == "__main__":
    unittest.main()
