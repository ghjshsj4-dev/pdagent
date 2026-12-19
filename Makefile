ORFS_FLOW := /OpenROAD-flow-scripts/flow
DESIGN_CONFIG := ./designs/nangate45/gcd/config.mk
SMOKE_VARIANT := smoke_01

.PHONY: smoke test test-live bench-offline

smoke:
	@echo "==> Running ORFS smoke test (gcd / nangate45 / $(SMOKE_VARIANT))..."
	@bash -c 'cd "$(ORFS_FLOW)" && source ../env.sh && make DESIGN_CONFIG="$(DESIGN_CONFIG)" FLOW_VARIANT="$(SMOKE_VARIANT)"'
	@echo "==> Verifying smoke outputs..."
	@.venv/bin/python -c "import glob, json; r = json.load(open('$(ORFS_FLOW)/logs/nangate45/gcd/$(SMOKE_VARIANT)/6_report.json')); w = glob.glob('$(ORFS_FLOW)/reports/nangate45/gcd/$(SMOKE_VARIANT)/*.webp'); assert w, 'No .webp files found'; print('SMOKE OK | setup_ws:', r.get('finish__timing__setup__ws'), 'ns | setup_tns:', r.get('finish__timing__setup__tns'), 'ns | util:', r.get('finish__design__instance__utilization'), '| power:', r.get('finish__power__total'), 'W | webps:', len(w))"

test:
	@PYTHONPATH=src:. .venv/bin/python -m unittest tests/test_state.py tests/test_rag.py tests/test_tools.py tests/test_agent.py tests/test_fixtures.py tests/test_diagnostics.py tests/test_policy.py tests/test_optimize.py tests/test_mcp_protocol.py tests/test_design.py tests/test_verification.py tests/test_orchestrator.py tests/test_skills_and_lab.py tests/test_orfs_backend.py tests/test_session_checkpoints.py tests/test_or_shell.py tests/test_super_agent.py tests/test_correction.py tests/test_server_p1.py tests/test_conductor_p2.py tests/test_diagnostician_p4.py tests/test_analyst_p5.py tests/test_safety_p0.py tests/test_benchmarks.py tests/test_phase2_engine.py tests/test_phase3_orchestration.py tests/test_phase4_repair.py tests/test_phase5_v2_release.py -v

test-live:
	@PYTHONPATH=src:. .venv/bin/python -m unittest tests/test_metrics.py tests/test_mcp_inspector.py tests/test_runner.py -v

bench-offline:
	@PYTHONPATH=src:. .venv/bin/python -m pdagent.benchmarks.cli --mode surrogate --budget 5 --seed 42 --out state/benchmarks/latest
