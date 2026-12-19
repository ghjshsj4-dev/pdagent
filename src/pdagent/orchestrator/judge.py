"""JudgeOrchestrator and CandidateTree implementing the 8-step PDAgent 2.0 loop."""

from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import Any, Callable

from pdagent.agents.stage_agent import RetrievalTrace, StageAgent, StageContext
from pdagent.benchmarks.harness import EvaluatorProtocol
from pdagent.benchmarks.surrogate import SurrogateEvaluator
from pdagent.checkpoints.reuse import CheckpointReusePlanner
from pdagent.contracts.core import (
    ExecutionReceipt,
    ExperimentProposal,
    HITLApproval,
    JudgeAction,
    JudgeDecision,
    PolicyValidationResult,
    PrioritizedProposal,
    SignoffVerification,
    StageName,
)
from pdagent.design.profile import DesignProfile


def verify_fail_closed(run_id: str, status: str, metrics: dict[str, Any], fidelity: str = "detailed_route") -> SignoffVerification:
    """Strictly fail-closed signoff verifier across Setup, Hold, DRC==0, and DRV==0."""
    reasons: list[str] = []
    missing = False

    if status != "ok":
        reasons.append(f"status={status}")

    setup_wns = metrics.get("worst_slack_ns")
    hold_wns = metrics.get("hold_slack_ns")
    drc_errors = metrics.get("drc_errors")
    drv_total = metrics.get("drv_total", metrics.get("drv_violations"))

    if setup_wns is None:
        missing = True
        reasons.append("missing_setup_wns")
    elif float(setup_wns) < 0.0:
        reasons.append(f"setup_wns={setup_wns}")

    if hold_wns is None:
        missing = True
        reasons.append("missing_hold_wns")
    elif float(hold_wns) < 0.0:
        reasons.append(f"hold_wns={hold_wns}")

    if drc_errors is None:
        missing = True
        reasons.append("missing_drc_errors")
    elif int(drc_errors) != 0:
        reasons.append(f"drc_errors={drc_errors}")

    if drv_total is None:
        missing = True
        reasons.append("missing_drv_violations")
    elif int(drv_total) != 0:
        reasons.append(f"drv_violations={drv_total}")

    if not reasons:
        verdict = "passed"
    elif missing and all(r.startswith("missing_") for r in reasons):
        verdict = "unverified"
    else:
        verdict = "unverified" if missing else "failed"

    return SignoffVerification(
        run_id=run_id,
        status=verdict,
        reasons=tuple(reasons),
        fidelity=fidelity,
        setup_wns_ns=float(setup_wns) if setup_wns is not None else None,
        hold_wns_ns=float(hold_wns) if hold_wns is not None else None,
        drc_errors=int(drc_errors) if drc_errors is not None else None,
        drv_violations=int(drv_total) if drv_total is not None else None,
    )


@dataclass(frozen=True)
class CandidateNode:
    node_id: str
    parent_node_id: str | None
    branch_id: str
    step_idx: int
    proposal: ExperimentProposal
    validation: PolicyValidationResult
    prioritized: PrioritizedProposal
    hitl: HITLApproval
    receipt: ExecutionReceipt | None
    verification: SignoffVerification | None
    decision: JudgeDecision
    retrieval: RetrievalTrace | None = None

    @property
    def passed(self) -> bool:
        return self.verification is not None and self.verification.passed

    @property
    def fmax_mhz(self) -> float | None:
        if not self.passed or self.receipt is None:
            return None
        clk = float(self.proposal.params.get("clock_period_ns", 0.0))
        return round(1000.0 / clk, 2) if clk > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "parent_node_id": self.parent_node_id,
            "branch_id": self.branch_id,
            "step_idx": self.step_idx,
            "proposal": self.proposal.to_dict(),
            "validation": self.validation.to_dict(),
            "prioritized": self.prioritized.to_dict(),
            "hitl": self.hitl.to_dict(),
            "receipt": self.receipt.to_dict() if self.receipt else None,
            "verification": self.verification.to_dict() if self.verification else None,
            "decision": self.decision.to_dict(),
            "retrieval": self.retrieval.to_dict() if self.retrieval else None,
        }


class CandidateTree:
    """Tracks candidate exploration branches, parent/child lineage, and best verified node."""

    def __init__(self, design_id: str) -> None:
        self.design_id = design_id
        self._nodes: dict[str, CandidateNode] = {}
        self._order: list[str] = []
        self._branch_counter: int = 1
        self.active_branch_id: str = "branch_001"
        self.branches: dict[str, str | None] = {"branch_001": None}

    def add_node(self, node: CandidateNode) -> CandidateNode:
        if node.node_id in self._nodes:
            raise FileExistsError(f"CandidateNode {node.node_id!r} already exists")
        self._nodes[node.node_id] = node
        self._order.append(node.node_id)
        return node

    def create_branch(self, parent_node_id: str | None) -> str:
        self._branch_counter += 1
        bid = f"branch_{self._branch_counter:03d}"
        self.branches[bid] = parent_node_id
        self.active_branch_id = bid
        return bid

    def nodes(self) -> tuple[CandidateNode, ...]:
        return tuple(self._nodes[nid] for nid in self._order)

    def best_passing_node(self) -> CandidateNode | None:
        passing = [n for n in self.nodes() if n.passed and n.fmax_mhz is not None]
        if not passing:
            return None
        return max(passing, key=lambda n: float(n.fmax_mhz or 0.0))

    def lineage(self, node_id: str) -> tuple[CandidateNode, ...]:
        chain: list[CandidateNode] = []
        cur = self._nodes.get(node_id)
        while cur is not None:
            chain.append(cur)
            cur = self._nodes.get(cur.parent_node_id) if cur.parent_node_id else None
        chain.reverse()
        return tuple(chain)

    def to_dict(self) -> dict[str, Any]:
        best = self.best_passing_node()
        return {
            "design_id": self.design_id,
            "active_branch_id": self.active_branch_id,
            "branch_count": len(self.branches),
            "branches": dict(self.branches),
            "best_node_id": best.node_id if best else None,
            "best_fmax_mhz": best.fmax_mhz if best else None,
            "nodes": [n.to_dict() for n in self.nodes()],
        }


@dataclass(frozen=True)
class OrchestrationSummary:
    design_id: str
    total_steps: int
    executed_steps: int
    valid_steps: int
    branch_count: int
    rollbacks: int
    best_node_id: str | None
    best_fmax_mhz: float | None
    best_period_ns: float | None
    tree: CandidateTree

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_id": self.design_id,
            "total_steps": self.total_steps,
            "executed_steps": self.executed_steps,
            "valid_steps": self.valid_steps,
            "branch_count": self.branch_count,
            "rollbacks": self.rollbacks,
            "best_node_id": self.best_node_id,
            "best_fmax_mhz": self.best_fmax_mhz,
            "best_period_ns": self.best_period_ns,
            "tree": self.tree.to_dict(),
        }


class JudgeOrchestrator:
    """Executes the 8-step core contract with candidate tree branching and rollback."""

    def __init__(
        self,
        profile: DesignProfile,
        agent: StageAgent,
        *,
        evaluator: EvaluatorProtocol | None = None,
        reuse_planner: CheckpointReusePlanner | None = None,
        hitl_fn: Callable[[PrioritizedProposal], HITLApproval] | None = None,
        seed: int = 42,
    ) -> None:
        self.profile = profile
        self.agent = agent
        self.evaluator = evaluator or SurrogateEvaluator(seed=seed)
        self.reuse_planner = reuse_planner or CheckpointReusePlanner()
        self.hitl_fn = hitl_fn
        self.seed = int(seed)

    def _default_hitl(self, prio: PrioritizedProposal) -> HITLApproval:
        return HITLApproval(
            proposal_id=prio.proposal.proposal_id,
            approved=True,
            approver="auto_policy",
            reason="Approved under guided autonomy policy.",
        )

    def _validate_policy(self, prop: ExperimentProposal) -> PolicyValidationResult:
        try:
            clean = self.profile.validate_params(prop.params)
            return PolicyValidationResult(
                proposal_id=prop.proposal_id,
                approved=True,
                sanitized_params=clean,
                violations=(),
            )
        except ValueError as exc:
            return PolicyValidationResult(
                proposal_id=prop.proposal_id,
                approved=False,
                sanitized_params={},
                violations=(str(exc),),
            )

    def run(self, *, budget: int = 5) -> OrchestrationSummary:
        rng = random.Random(f"judge:{self.seed}:{self.profile.id}:{self.agent.rag_mode}")
        tree = CandidateTree(design_id=self.profile.id)
        seen_clocks: set[float] = set()
        executed_steps = 0
        rollbacks = 0

        ctx = StageContext(design_id=self.profile.id, stage=self.agent.stage)
        parent_node_id: str | None = None

        for step in range(1, budget + 1):
            prop_id = f"prop_{step:03d}"
            node_id = f"node_{step:03d}"

            # Step 1: Propose
            prop, retrieval = self.agent.propose(
                ctx,
                proposal_id=prop_id,
                step_idx=step,
                seen_clocks=seen_clocks,
                rng=rng,
            )

            # Step 2: Policy Validate
            val = self._validate_policy(prop)
            if not val.approved:
                prio = PrioritizedProposal(proposal=prop, priority_score=0.0)
                hitl = HITLApproval(
                    proposal_id=prop_id,
                    approved=False,
                    approver="policy_gate",
                    reason="; ".join(val.violations),
                )
                decision = JudgeDecision(
                    action=JudgeAction.RETRY,
                    target_stage=self.agent.stage,
                    reason=f"Policy rejected proposal: {'; '.join(val.violations)}",
                )
                tree.add_node(
                    CandidateNode(
                        node_id=node_id,
                        parent_node_id=parent_node_id,
                        branch_id=tree.active_branch_id,
                        step_idx=step,
                        proposal=prop,
                        validation=val,
                        prioritized=prio,
                        hitl=hitl,
                        receipt=None,
                        verification=None,
                        decision=decision,
                        retrieval=retrieval,
                    )
                )
                continue

            # Step 3: Prioritize + Upstream Checkpoint Reuse Planning
            reuse_plan = self.reuse_planner.plan_reuse(
                self.profile,
                val.sanitized_params,
                target_stage=self.agent.stage.value,
                verify_disk=False,
            )
            reuse_bonus = 0.1 * len(reuse_plan.stages_skipped)
            prio = PrioritizedProposal(
                proposal=prop,
                priority_score=round(1.0 + reuse_bonus, 4),
                reusable_stage=reuse_plan.reusable_stage,
                reusable_checkpoint_id=reuse_plan.reusable_checkpoint_id,
                stages_skipped=reuse_plan.stages_skipped,
            )

            # Step 4: HITL Approve
            hitl = (self.hitl_fn or self._default_hitl)(prio)
            if not hitl.approved:
                decision = JudgeDecision(
                    action=JudgeAction.STOP,
                    target_stage=self.agent.stage,
                    reason=f"HITL denied execution: {hitl.reason}",
                )
                tree.add_node(
                    CandidateNode(
                        node_id=node_id,
                        parent_node_id=parent_node_id,
                        branch_id=tree.active_branch_id,
                        step_idx=step,
                        proposal=prop,
                        validation=val,
                        prioritized=prio,
                        hitl=hitl,
                        receipt=None,
                        verification=None,
                        decision=decision,
                        retrieval=retrieval,
                    )
                )
                break

            # Step 5: Execute
            executed_steps += 1
            raw = self.evaluator.evaluate(
                self.profile,
                val.sanitized_params,
                strategy=f"judge_{self.agent.rag_mode}",
                trial_idx=step,
            )
            metrics = dict(raw.get("metrics") or {})
            receipt = ExecutionReceipt(
                run_id=str(raw["run_id"]),
                proposal_id=prop_id,
                design_id=self.profile.id,
                stage=self.agent.stage,
                status=str(raw.get("status", "ok")),
                duration_s=float(raw.get("duration_s", 0.0)),
                peak_rss_mb=float(raw.get("peak_rss_mb", 0.0)),
                reused_upstream_stage=reuse_plan.reusable_stage,
                reused_checkpoint_id=reuse_plan.reusable_checkpoint_id,
                metrics=metrics,
            )

            # Step 6: Fail-Closed Verify
            verification = verify_fail_closed(
                receipt.run_id,
                receipt.status,
                metrics,
                fidelity=str(raw.get("fidelity", "detailed_route")),
            )

            clk = float(val.sanitized_params["clock_period_ns"])
            seen_clocks.add(round(clk, 4))

            # Step 7 & 8: Judge Decide + Candidate Tree Branching / Rollback
            prev_best = tree.best_passing_node()
            if verification.passed:
                if prev_best is None or (1000.0 / clk) > float(prev_best.fmax_mhz or 0.0):
                    action = JudgeAction.ACCEPT if step == budget else JudgeAction.ADVANCE
                    reason = f"New best verified closure at {clk:.4f} ns ({1000.0 / clk:.2f} MHz)."
                else:
                    # Valid but did not beat incumbent -> branch from incumbent on next step
                    action = JudgeAction.BRANCH
                    reason = f"Valid ({clk:.4f} ns) but slower than incumbent {prev_best.node_id}; branching."
            else:
                if prev_best is not None:
                    action = JudgeAction.ROLLBACK
                    rollbacks += 1
                    reason = f"Verification {verification.status} ({', '.join(verification.reasons)}); rolling back to {prev_best.node_id}."
                else:
                    action = JudgeAction.RETRY
                    reason = f"Verification {verification.status} ({', '.join(verification.reasons)}); retrying."

            decision = JudgeDecision(
                action=action,
                target_stage=self.agent.stage,
                selected_checkpoint_id=prev_best.node_id if action == JudgeAction.ROLLBACK and prev_best else node_id,
                reason=reason,
            )

            node = tree.add_node(
                CandidateNode(
                    node_id=node_id,
                    parent_node_id=parent_node_id,
                    branch_id=tree.active_branch_id,
                    step_idx=step,
                    proposal=prop,
                    validation=val,
                    prioritized=prio,
                    hitl=hitl,
                    receipt=receipt,
                    verification=verification,
                    decision=decision,
                    retrieval=retrieval,
                )
            )

            best_now = tree.best_passing_node()
            if action in {JudgeAction.ROLLBACK, JudgeAction.BRANCH} and best_now is not None:
                # Start a fresh exploration branch rooted at the best verified candidate
                tree.create_branch(best_now.node_id)
                parent_node_id = best_now.node_id
            else:
                parent_node_id = node.node_id

            ctx = StageContext(
                design_id=self.profile.id,
                stage=self.agent.stage,
                active_params=dict(val.sanitized_params),
                setup_wns_ns=verification.setup_wns_ns,
                hold_wns_ns=verification.hold_wns_ns,
                drc_errors=verification.drc_errors,
                drv_violations=verification.drv_violations,
                parent_checkpoint_id=parent_node_id,
                best_valid_period_ns=(
                    float(best_now.proposal.params["clock_period_ns"]) if best_now else None
                ),
                best_valid_params=(dict(best_now.proposal.params) if best_now else None),
            )

        best_final = tree.best_passing_node()
        valid_steps = sum(1 for n in tree.nodes() if n.passed)
        return OrchestrationSummary(
            design_id=self.profile.id,
            total_steps=len(tree.nodes()),
            executed_steps=executed_steps,
            valid_steps=valid_steps,
            branch_count=len(tree.branches),
            rollbacks=rollbacks,
            best_node_id=best_final.node_id if best_final else None,
            best_fmax_mhz=best_final.fmax_mhz if best_final else None,
            best_period_ns=(
                float(best_final.proposal.params["clock_period_ns"]) if best_final else None
            ),
            tree=tree,
        )
