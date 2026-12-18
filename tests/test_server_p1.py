"""Offline tests for P1: EventBus, MemoryGovernor, and JobScheduler."""
from __future__ import annotations

import time
import unittest

from pdagent.server import EventBus, JobScheduler, MemoryGovernor


class TestServerP1(unittest.TestCase):
    def test_event_bus_publish_replay_and_unsubscribe(self) -> None:
        bus = EventBus(max_history=10)
        e1 = bus.publish("stage_started", stage="synth")
        e2 = bus.publish("stage_done", stage="synth")
        q = bus.subscribe(last_event_id=e1["id"])
        self.assertEqual(q.get_nowait()["id"], e2["id"])
        e3 = bus.publish("log_line", line="hello")
        self.assertEqual(q.get_nowait()["id"], e3["id"])
        bus.unsubscribe(q)
        bus.publish("after_unsub")
        self.assertTrue(q.empty())

    def test_memory_governor_snapshot_and_limits(self) -> None:
        gov = MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9)
        ok, _ = gov.can_start_heavy()
        self.assertTrue(ok)
        strict = MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=0.0)
        ok2, reason = strict.can_start_heavy()
        self.assertFalse(ok2)
        self.assertIn("Disk usage", reason)

    def test_scheduler_serializes_heavy_jobs(self) -> None:
        sched = JobScheduler(MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9))
        order: list[str] = []
        def task(name: str) -> str:
            order.append(f"start:{name}")
            time.sleep(0.05)
            order.append(f"end:{name}")
            return name
        f1 = sched.submit_heavy("job1", task, "1")
        f2 = sched.submit_heavy("job2", task, "2")
        self.assertEqual((f1.result(timeout=2), f2.result(timeout=2)), ("1", "2"))
        self.assertEqual(order, ["start:1", "end:1", "start:2", "end:2"])
        sched.shutdown()


    def test_daemon_rest_and_sse_roundtrip(self) -> None:
        import json, tempfile, threading, urllib.request
        from pathlib import Path
        from pdagent.server.api import create_daemon_server
        from pdagent.server.daemon import PDAgentDaemon
        with tempfile.TemporaryDirectory() as tmp:
            daemon = PDAgentDaemon(sessions_root=Path(tmp) / "sessions", governor=MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9))
            srv = create_daemon_server(daemon, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                health = json.loads(urllib.request.urlopen(f"{base}/api/v1/health", timeout=3).read())
                self.assertIn("mem_total_mb", health)
                req = urllib.request.Request(f"{base}/api/v1/sessions", data=json.dumps({"session_id": "s_api", "design": "gcd"}).encode(), headers={"Content-Type": "application/json"}, method="POST")
                created = json.loads(urllib.request.urlopen(req, timeout=3).read())
                self.assertEqual(created["session_id"], "s_api")
                st = json.loads(urllib.request.urlopen(f"{base}/api/v1/sessions/s_api/state", timeout=3).read())
                self.assertEqual(st["session_id"], "s_api")
                self.assertEqual(len(st["branches"]), 1)
                # Read first SSE event replayed from session_ready
                with urllib.request.urlopen(f"{base}/api/v1/events", timeout=3) as resp:
                    lines = [resp.readline().decode("utf-8").strip() for _ in range(3)]
                self.assertTrue(any("event: session_ready" in l for l in lines))
            finally:
                srv.shutdown()
                srv.server_close()
                daemon.shutdown()

if __name__ == "__main__":
    unittest.main()
