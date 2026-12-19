# PDAgent 2.0 Blueprint

**Repository**: `ghjshsj4-dev/pdagent` (`v2-dev` → `v2.0.0`)
**Target Environments**:
- **Primary Dev**: GitHub Codespaces Free Tier (2-core CPU, 8 GB RAM, pinned `openroad/orfs:26Q4-615-g8ba54e723`, cloud LLM API, no GPU).
- **Multi-PDK Qualification**: GitHub Actions (4-core CPU, 16 GB RAM).

---

## 1. Core Invariant & Safeguards
1. **Capability Invariant**: Every V2 change either preserves an existing V1 capability or demonstrates a measurable improvement.
2. **Safeguard 1 (Isolated Migration)**: Security/reliability hardening (`v1.0.0-hardened`) completed in-place before the `src/pdagent/` layout migration (`v1.0.1-src-layout`).
3. **Safeguard 2 (Zero Blind Deletions)**: Legacy V1 modules remain intact and tested until verified unused across imports, CLI, UI, and tests.
4. **Safeguard 3 (Permanent Regression Gate)**: All 74 original V1 offline tests plus every V2 phase suite (**109+ offline tests**) run on every commit via `make test`.

---

## 2. Single-Package `src/pdagent/` Layout
```text
src/pdagent/
├── contracts/       # 8-step core contracts (ExperimentProposal..JudgeDecision) + RepairProposal/RepairOutcome
├── orchestrator/    # JudgeOrchestrator, CandidateTree, verify_fail_closed, DiagnosisRepairEngine
├── agents/          # Reusable StageAgent + V1 specialists/orchestrator/super_agent
├── optimization/    # SearchSpace, RandomOptimizer, AutoTunerAdapter, pure-Python SequentialGPBOOptimizer
├── checkpoints/     # Immutable CheckpointLedger + stage-aware CheckpointReusePlanner
├── benchmarks/      # 4-way BenchmarkHarness, SurrogateEvaluator, LiveORFSEvaluator, ProcessGroupRSSMonitor, CLI
├── skills/          # Deterministic StageSkillSpec (6 stages) + SKILL.md stage/error playbooks
├── knowledge/       # 3-way RAG ablation harness (No RAG vs Curated RAG vs RAG + Stage Context)
├── design/          # DesignProfile schema, DesignRegistry (gcd_nangate45, aes_nangate45, gcd_sky130hd), SDC guard
├── execution/       # ORFSBackend, StageCatalog, allowlisted read-only OpenROADShell
├── correction/      # Failure classifier, OscillationDetector, CorrectionEngine
├── verification/    # Run manifests, hard signoff gates, Pareto frontier
├── server/          # PDAgentDaemon (LRU shell cap), REST + SSE API (/api/v1/* and /api/v2/*)
└── web/             # Hardened XSS-safe Workbench UI
```

---

## 3. Eight-Step Core Execution Contract
Every optimization or repair step follows the same deterministic, auditable pipeline:
1. **Propose** (`ExperimentProposal` / `RepairProposal`)
2. **Policy Validate** (`DesignProfile.validate_params`, `FLOORPLAN_DEF` & bounds enforcement)
3. **Prioritize** (`CheckpointReusePlanner.plan_reuse` + acquisition score)
4. **HITL Approve** (`HITLApproval` — mandatory for upstream rollbacks and high-impact actions)
5. **Execute** (`ExecutionReceipt` with wall-time and process-group `peak_rss_mb`)
6. **Fail-Closed Verify** (`SignoffVerification`: Setup WNS >= 0, Hold WNS >= 0, DRC == 0, DRV == 0; missing mandatory metric → `"unverified"`)
7. **Record Manifest / Checkpoint** (immutable `CheckpointLedger` + `CandidateTree`)
8. **Judge Decide** (`JudgeDecision`: `advance`, `branch`, `retry`, `rollback`, `accept`, or `stop`)

---

## 4. V2 Workbench REST API (`/api/v2/*`)
All existing `/api/v1/*` endpoints remain unchanged. V2 adds:
- `GET /api/v2/status` — version, registered design profiles, stage skill specs, benchmark strategies, and daemon health.
- `POST /api/v2/benchmark` — bounded reproducible surrogate benchmark execution (JSON + Markdown).
- `POST /api/v2/rag-ablation` — bounded 3-way RAG ablation execution (JSON + Markdown).
- `POST /api/v2/repair/propose` — profile-guarded typed repair proposals from logs/metrics.

Mutating `POST` endpoints enforce `X-PDAgent-Token` / `Authorization: Bearer` whenever bound to a non-loopback host (`cli_v1.py` defaults to `127.0.0.1`).

---

## 5. Verification & Release Tags
- `v1.0-baseline` — Pre-hardening V1.0 snapshot (74 offline tests)
- `v1.0.0-hardened` — Phase 0A P0/P1 security & reliability hardening (83 tests)
- `v1.0.1-src-layout` — Phase 0B `src/pdagent/` layout migration (83 tests)
- `v1.1.0-benchmarks` — Phase 1 4-way benchmark harness, peak RSS profiler, `gcd_sky130hd` (89 tests)
- `v1.2.0-engine` — Phase 2 typed contracts, upstream checkpoint reuse, GP-BO/AutoTuner (94 tests)
- `v1.3.0-orchestrator` — Phase 3 `JudgeOrchestrator`, `StageAgent`/`StageSkillSpec`, 3-way RAG ablation (100 tests)
- `v1.4.0-repair` — Phase 4 `DiagnosisRepairEngine` with 5-gate verification & rollback (104 tests)
- `v2.0.0` — Phase 5 Workbench V2 API, unified blueprint, and V2.0.0 release (109 tests)
