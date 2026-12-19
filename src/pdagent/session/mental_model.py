"""Versioned Mental Model (state.json + append-only events.jsonl) for pdagent v0.9."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from pdagent.checkpoints.ledger import atomic_write_json
from pdagent.execution.stage_catalog import STAGE_ORDER

SCHEMA_VERSION = "0.9.0"
VALID_METRIC_STATUSES = frozenset({"measured", "not_reported", "invalid", "not_applicable"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_metric(
    name: str,
    value: float | int | None,
    *,
    unit: str = "",
    status: str | None = None,
    fidelity: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Build a metric record that never converts missing (None) values to 0."""
    resolved_status = status or ("measured" if value is not None else "not_reported")
    if resolved_status not in VALID_METRIC_STATUSES:
        raise ValueError(f"Invalid metric status: {resolved_status!r}")
    if value is None and resolved_status == "measured":
        raise ValueError(f"Metric {name!r} cannot be 'measured' with value=None")
    return {
        "metric": name,
        "value": value,
        "unit": unit,
        "status": resolved_status,
        "fidelity": fidelity,
        "source": source,
    }


def default_state(
    *,
    session_id: str,
    profile_id: str,
    platform: str,
    design: str,
    top_module: str,
    has_macros: bool = False,
    has_voltage_domains: bool = False,
    has_power_grid: bool = True,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "session_id": session_id,
        "revision": 0,
        "design": {
            "profile_id": profile_id,
            "platform": platform,
            "design": design,
            "top_module": top_module,
            "capabilities": {
                "has_macros": has_macros,
                "has_voltage_domains": has_voltage_domains,
                "has_power_grid": has_power_grid,
            },
        },
        "toolchain": {
            "container_image": "openroad/orfs:26Q4-615-g8ba54e723",
            "thread_limit": 2,
        },
        "user_intent": None,
        "guidelines": [
            {
                "id": "guide_001",
                "key": "preserve_sdc",
                "value": True,
                "type": "hard",
                "source": "system",
                "scope": ["all_stages"],
                "active": True,
            }
        ],
        "hypotheses": [],
        "stages": {
            st: {
                "status": "not_started",
                "accepted_checkpoint_id": None,
                "last_attempt_id": None,
                "duration_s": None,
                "metrics": {},
                "error": None,
            }
            for st in STAGE_ORDER
        },
        "active_branch": {
            "branch_id": "branch_001",
            "current_stage": None,
            "parent_branch_id": None,
            "parent_checkpoint_id": None,
        },
        "attempts": [],
        "execution_budget": {
            "max_local_retries_per_stage": 2,
            "max_global_rollbacks": 1,
            "max_total_attempts": 10,
            "local_retries_used": {st: 0 for st in STAGE_ORDER},
            "global_rollbacks_used": 0,
            "total_attempts_used": 0,
        },
    }


class MentalModel:
    """Atomic persisted Mental Model backed by state.json + append-only events.jsonl."""

    def __init__(self, session_dir: Path, state: dict[str, Any]) -> None:
        self.session_dir = Path(session_dir)
        self.state_path = self.session_dir / "state.json"
        self.events_path = self.session_dir / "events.jsonl"
        self.state = state

    @classmethod
    def create(cls, session_dir: Path, **kwargs: Any) -> "MentalModel":
        st = default_state(**kwargs)
        mm = cls(session_dir=session_dir, state=st)
        mm.save()
        mm.append_event("session_created", session_id=st["session_id"], design=st["design"]["design"])
        return mm

    @classmethod
    def load(cls, session_dir: Path) -> "MentalModel":
        state_path = Path(session_dir) / "state.json"
        if not state_path.exists():
            raise FileNotFoundError(f"MentalModel state not found: {state_path}")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"Unsupported MentalModel schema_version: {state.get('schema_version')!r}")
        return cls(session_dir=session_dir, state=state)

    def save(self) -> None:
        self.state["revision"] = int(self.state.get("revision", 0)) + 1
        atomic_write_json(self.state_path, self.state)

    def append_event(self, event: str, **payload: Any) -> dict[str, Any]:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        entry = {"ts": _utc_now(), "event": event, **payload}
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def read_events(self) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def set_user_intent(self, intent: dict[str, Any]) -> None:
        self.state["user_intent"] = intent
        self.save()
        self.append_event("user_intent_updated", target_stage=intent.get("target_stage"))

    def add_guideline(
        self, key: str, value: Any, *, gtype: str = "hard", source: str = "user", scope: list[str] | None = None
    ) -> dict[str, Any]:
        gid = f"guide_{len(self.state['guidelines']) + 1:03d}"
        entry = {
            "id": gid,
            "key": key,
            "value": value,
            "type": gtype,
            "source": source,
            "scope": scope or ["all_stages"],
            "active": True,
        }
        self.state["guidelines"].append(entry)
        self.save()
        self.append_event("guideline_added", guideline_id=gid, key=key)
        return entry

    def add_hypothesis(self, stage: str, claim: str, evidence: list[str]) -> dict[str, Any]:
        hid = f"hyp_{len(self.state['hypotheses']) + 1:03d}"
        entry = {
            "id": hid,
            "stage": stage,
            "claim": claim,
            "evidence": list(evidence),
            "verified": False,
            "created_at": _utc_now(),
        }
        self.state["hypotheses"].append(entry)
        self.save()
        self.append_event("hypothesis_recorded", hypothesis_id=hid, stage=stage)
        return entry

    def build_planning_context(self) -> dict[str, Any]:
        """Compact projection (< 4k tokens) for Gemini planning calls."""
        return {
            "schema_version": self.state["schema_version"],
            "session_id": self.state["session_id"],
            "revision": self.state["revision"],
            "design": self.state["design"],
            "toolchain": self.state["toolchain"],
            "active_branch": self.state["active_branch"],
            "user_intent": self.state["user_intent"],
            "active_guidelines": [g for g in self.state["guidelines"] if g.get("active")],
            "stages": self.state["stages"],
            "recent_hypotheses": self.state["hypotheses"][-3:],
            "execution_budget": self.state["execution_budget"],
        }
