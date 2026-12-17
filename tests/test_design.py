import json
import tempfile
import unittest
from pathlib import Path

from pdagent.design import (
    ConstraintModificationError,
    get_registry,
    inspect_sdc,
    load_profile,
    resolve_profile,
    write_modified_sdc,
)
from pdagent.metrics import collect_run_metrics
from pdagent.tools import dispatch_tool

AES_SDC_SAMPLE = """current_design aes_cipher_top

set clk_name clk
set clk_port_name clk
set clk_period 0.82
set clk_io_pct 0.2

set clk_port [get_ports $clk_port_name]

create_clock -name $clk_name -period $clk_period $clk_port
set clk_io_name vclk_$clk_name
create_clock -name $clk_io_name -period $clk_period
set_clock_latency 0.210 [get_clocks $clk_name]
set_clock_latency 0.210 [get_clocks $clk_io_name]
"""


class TestDesignPortability(unittest.TestCase):
    def test_registry_loads_gcd_and_aes(self) -> None:
        reg = get_registry()
        ids = [p.id for p in reg.list_profiles()]
        self.assertIn("gcd_nangate45", ids)
        self.assertIn("aes_nangate45", ids)

        aes = resolve_profile("aes", "nangate45")
        self.assertEqual(aes.top_module, "aes_cipher_top")
        self.assertEqual(aes.clock.primary_name, "clk")
        self.assertTrue(aes.has_floorplan_def)
        self.assertFalse(aes.is_param_applicable("CORE_UTILIZATION"))

        gcd = resolve_profile("gcd", "nangate45")
        self.assertEqual(gcd.clock.primary_name, "core_clock")
        self.assertTrue(gcd.is_param_applicable("CORE_UTILIZATION"))

        with self.assertRaises(KeyError):
            resolve_profile("unknown_block", "nangate45")

    def test_parameter_applicability_and_bounds(self) -> None:
        aes = resolve_profile("aes", "nangate45")
        with self.assertRaisesRegex(ValueError, "FLOORPLAN_DEF"):
            aes.validate_params({"CORE_UTILIZATION": 55})
        with self.assertRaises(ValueError):
            aes.validate_params({"clock_period_ns": 0.20})
        ok = aes.validate_params({"clock_period_ns": 0.82, "PLACE_DENSITY_LB_ADDON": 0.20})
        self.assertEqual(ok["clock_period_ns"], 0.82)

        with self.assertRaisesRegex(ValueError, "FLOORPLAN_DEF"):
            dispatch_tool(
                "run_flow",
                {"design": "aes", "platform": "nangate45", "clock_period_ns": 0.82, "core_utilization": 55},
            )

    def test_profile_rejects_inconsistent_floorplan_def(self) -> None:
        bad_toml = Path("designs/profiles/aes_nangate45.toml").read_text(encoding="utf-8")
        bad_toml = bad_toml.replace(
            'applicable = ["clock_period_ns", "PLACE_DENSITY_LB_ADDON", "ABC_AREA", "TNS_END_PERCENT"]',
            'applicable = ["clock_period_ns", "CORE_UTILIZATION"]',
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.toml"
            p.write_text(bad_toml, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_profile(p)

    def test_sdc_inspect_and_controlled_modify_with_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "constraint.sdc"
            out = Path(tmp) / "run_01.sdc"
            src.write_text(AES_SDC_SAMPLE, encoding="utf-8")

            audit = inspect_sdc(src)
            self.assertTrue(audit.modifiable)
            self.assertEqual(audit.mode, "modifiable")
            self.assertEqual(audit.clock_name, "clk")
            self.assertEqual(audit.virtual_clock_name, "vclk_clk")
            self.assertEqual(audit.clock_period_ns, 0.82)

            res = write_modified_sdc(src, out, new_period_ns=0.75)
            self.assertIn("-set clk_period 0.82", res.diff)
            self.assertIn("+set clk_period 0.7500", res.diff)
            written = out.read_text(encoding="utf-8")
            self.assertIn("set_clock_latency 0.210", written)
            self.assertIn("current_design aes_cipher_top", written)

            with self.assertRaises(FileExistsError):
                write_modified_sdc(src, out, new_period_ns=0.70)

    def test_unsupported_sdc_forces_diagnosis_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "complex.sdc"
            out = Path(tmp) / "out.sdc"
            src.write_text(
                AES_SDC_SAMPLE + "\ncreate_generated_clock -name div2 -source [get_ports clk] [get_pins u0/Q]\n",
                encoding="utf-8",
            )
            audit = inspect_sdc(src)
            self.assertFalse(audit.modifiable)
            self.assertEqual(audit.mode, "diagnosis_only")
            self.assertIn("create_generated_clock", audit.unsupported_constructs)

            with self.assertRaises(ConstraintModificationError):
                write_modified_sdc(src, out, new_period_ns=0.80)

    def test_metrics_auto_resolves_aes_target_clock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs" / "nangate45" / "aes" / "v_test"
            log_dir.mkdir(parents=True)
            (log_dir / "6_report.json").write_text(
                json.dumps(
                    {
                        "finish__timing__setup__ws": 0.05,
                        "finish__timing__hold__ws": 0.02,
                        "finish__timing__fmax__clock:clk": 1250000000.0,
                        "finish__timing__fmax__clock:vclk_clk": 999000000.0,
                        "finish__timing__drv__max_slew": 0,
                        "finish__timing__drv__max_cap": 0,
                        "finish__timing__drv__max_fanout": 0,
                        "finish__flow__errors__count": 0,
                    }
                ),
                encoding="utf-8",
            )
            m = collect_run_metrics("nangate45", "aes", "v_test", orfs_flow=Path(tmp), include_sta=False)
            self.assertEqual(m["target_clock"], "clk")
            self.assertEqual(m["fmax_mhz"], 1250.0)


if __name__ == "__main__":
    unittest.main()
