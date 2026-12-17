"""Offline unit tests for Milestone A: ORFS stage catalog and backend."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pdagent.execution import (
    ORFSBackend,
    STAGE_ORDER,
    compute_config_fingerprint,
    get_stage_spec,
    sanitize_make_params,
)


class TestORFSBackend(unittest.TestCase):
    def test_stage_order_and_finish_not_full_signoff(self) -> None:
        self.assertEqual(STAGE_ORDER, ("synth", "floorplan", "place", "cts", "route", "finish"))
        self.assertFalse(get_stage_spec("finish").is_full_foundry_signoff)
        with self.assertRaises(ValueError):
            get_stage_spec("invalid_stage")

    def test_make_param_sanitization_blocks_injection(self) -> None:
        self.assertEqual(
            sanitize_make_params({"CORE_UTILIZATION": 60, "CORE_MARGIN": 4}),
            {"CORE_MARGIN": "4", "CORE_UTILIZATION": "60"},
        )
        for bad in (
            {"CORE_UTILIZATION": "$(shell rm -rf /)"},
            {"CORE_MARGIN": "4; echo pwn"},
            {"UNALLOWED_VAR": "1"},
            {"CORE_UTILIZATION": True},
        ):
            with self.assertRaises(ValueError):
                sanitize_make_params(bad)

    def test_build_command_enforces_floorplan_def_guard(self) -> None:
        backend = ORFSBackend()
        _, _, cmd = backend.build_command(
            stage="floorplan",
            platform="nangate45",
            design="gcd",
            variant="fp_v1",
            params={"CORE_UTILIZATION": 60, "CORE_MARGIN": 4},
            input_variant="synth_v1",
        )
        self.assertIn("FLOW_VARIANT=fp_v1", cmd)
        self.assertIn("FLOW_INPUT_VARIANT=synth_v1", cmd)
        self.assertIn("CORE_UTILIZATION=60", cmd)
        self.assertEqual(cmd[-1], "floorplan")

        with self.assertRaises(ValueError):
            backend.build_command(
                stage="floorplan",
                platform="nangate45",
                design="aes",
                variant="aes_fp",
                params={"CORE_UTILIZATION": 50},
            )

    def test_run_stage_verifies_artifacts_and_blocks_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flow = Path(tmp) / "flow"
            lock = Path(tmp) / "test.lock"
            res_dir = flow / "results" / "nangate45" / "gcd" / "v1"
            res_dir.mkdir(parents=True)
            backend = ORFSBackend(orfs_flow=flow, lock_path=lock)

            def fake_run(cmd, cwd, env, timeout_s):
                (res_dir / "2_floorplan.odb").write_bytes(b"FAKE_ODB_DATA")
                (res_dir / "2_floorplan.sdc").write_text("create_clock -period 1.0 clk\n", encoding="utf-8")
                return {"status": "ok", "returncode": 0, "duration_s": 0.1, "output_tail": "floorplan ok"}

            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=fake_run):
                res = backend.run_stage(
                    stage="floorplan",
                    platform="nangate45",
                    design="gcd",
                    variant="v1",
                    params={"CORE_UTILIZATION": 60},
                )
                self.assertEqual(res.status, "ok")
                self.assertIsNotNone(res.odb_sha256)
                self.assertIsNotNone(res.sdc_sha256)

                with self.assertRaises(FileExistsError):
                    backend.run_stage(
                        stage="floorplan",
                        platform="nangate45",
                        design="gcd",
                        variant="v1",
                        params={"CORE_UTILIZATION": 55},
                    )

    def test_config_fingerprint_changes_with_params(self) -> None:
        fp1 = compute_config_fingerprint("nangate45", "gcd", "floorplan", {"CORE_UTILIZATION": "60"})
        fp2 = compute_config_fingerprint("nangate45", "gcd", "floorplan", {"CORE_UTILIZATION": "55"})
        self.assertNotEqual(fp1, fp2)


if __name__ == "__main__":
    unittest.main()
