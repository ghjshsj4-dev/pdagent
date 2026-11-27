ORFS_FLOW := /OpenROAD-flow-scripts/flow
DESIGN_CONFIG := ./designs/nangate45/gcd/config.mk
SMOKE_VARIANT := smoke_01

.PHONY: smoke

smoke:
	@echo "==> Running ORFS smoke test (gcd / nangate45 / $(SMOKE_VARIANT))..."
	@bash -c 'cd "$(ORFS_FLOW)" && source ../env.sh && make DESIGN_CONFIG="$(DESIGN_CONFIG)" FLOW_VARIANT="$(SMOKE_VARIANT)"'
	@echo "==> Verifying smoke outputs..."
	@.venv/bin/python -c "import glob, json; r = json.load(open('$(ORFS_FLOW)/logs/nangate45/gcd/$(SMOKE_VARIANT)/6_report.json')); w = glob.glob('$(ORFS_FLOW)/reports/nangate45/gcd/$(SMOKE_VARIANT)/*.webp'); assert w, 'No .webp files found'; print('SMOKE OK | setup_ws:', r.get('finish__timing__setup__ws'), 'ns | setup_tns:', r.get('finish__timing__setup__tns'), 'ns | util:', r.get('finish__design__instance__utilization'), '| power:', r.get('finish__power__total'), 'W | webps:', len(w))"
