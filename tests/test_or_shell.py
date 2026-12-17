"""Offline unit tests for Milestone C: checkpoint-bound OpenROADShell inspector."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from pdagent.checkpoints.ledger import CheckpointRecord
from pdagent.execution.or_shell import OpenROADShell, validate_readonly_query
from pdagent.execution.orfs_backend import sha256_file


class TestOpenROADShell(unittest.TestCase):
    def test_readonly_query_allowlist_and_blocks(self) -> None:
        self.assertEqual(validate_readonly_query("report_wns"), "report_wns")
        self.assertEqual(validate_readonly_query("report_checks -path_delay max"), "report_checks -path_delay max")
        for bad in (
            "exec rm -rf /",
            "source evil.tcl",
            "write_db hack.odb",
            "report_wns; exit",
            "report_wns [exec id]",
            "initialize_floorplan -utilization 50",
        ):
            with self.assertRaises(PermissionError):
                validate_readonly_query(bad)

    def test_expert_mode_disabled_by_default(self) -> None:
        with self.assertRaises(PermissionError):
            OpenROADShell(access_mode="EXPERT_RAW_TCL")

    def test_stale_detection_blocks_query(self) -> None:
        sh = OpenROADShell()
        sh.loaded_checkpoint_id = "cp_001_floorplan"
        sh.loaded_checkpoint_sha256 = "aaa111"
        self.assertFalse(sh.mark_stale_if_changed("cp_001_floorplan", "aaa111"))
        self.assertTrue(sh.mark_stale_if_changed("cp_002_floorplan", "bbb222"))
        self.assertTrue(sh.is_stale)
        with self.assertRaises(RuntimeError):
            sh.query("report_wns")

    def test_load_checkpoint_rejects_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            odb = Path(tmp) / "2_floorplan.odb"
            odb.write_bytes(b"REAL_ODB")
            cp = CheckpointRecord(
                checkpoint_id="cp_001_floorplan",
                stage="floorplan",
                parent_checkpoint_id=None,
                branch_id="branch_001",
                attempt_id="attempt_001",
                platform="nangate45",
                design="gcd",
                variant="v1",
                input_variant=None,
                odb_path=str(odb),
                odb_sha256="wrong_sha_" + (sha256_file(odb) or "")[:8],
                sdc_path=None,
                sdc_sha256=None,
                config_fingerprint="cfg1",
                fidelity="floorplan_estimate",
                is_full_foundry_signoff=False,
            )
            sh = OpenROADShell()
            with self.assertRaises(ValueError):
                sh.load_checkpoint(cp)


if __name__ == "__main__":
    unittest.main()
