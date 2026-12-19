"""Authoritative stage-by-stage ORFS execution backend for pdagent v0.9."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from pdagent.design.registry import resolve_profile
from pdagent.execution.stage_catalog import (
    StageSpec,
    get_stage_spec,
    sanitize_make_params,
    validate_variant_name,
)
from pdagent.metrics import DEFAULT_ORFS_FLOW
from pdagent.runner import (
    GLOBAL_LOCK_PATH,
    _load_orfs_env,
    openroad_lock,
    run_process_with_killpg,
)


def sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_config_fingerprint(
    platform: str,
    design: str,
    stage: str,
    params: dict[str, str],
    input_variant: str | None = None,
) -> str:
    payload = {
        "platform": platform,
        "design": design,
        "stage": stage,
        "params": dict(sorted(params.items())),
        "input_variant": input_variant,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class StageExecutionResult:
    stage: str
    platform: str
    design: str
    variant: str
    input_variant: str | None
    config_fingerprint: str
    command: list[str]
    returncode: int
    status: str  # "ok" | "failed" | "timeout"
    duration_s: float
    fidelity: str
    is_full_foundry_signoff: bool
    results_dir: str
    log_dir: str
    odb_path: str | None
    odb_sha256: str | None
    sdc_path: str | None
    sdc_sha256: str | None
    error: str | None = None
    output_tail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ORFSBackend:
    """Serialized, checkpoint-safe ORFS stage runner (shell=False, global lock)."""

    def __init__(
        self,
        orfs_flow: Path = DEFAULT_ORFS_FLOW,
        lock_path: Path = GLOBAL_LOCK_PATH,
    ) -> None:
        self.orfs_flow = Path(orfs_flow)
        self.lock_path = Path(lock_path)

    def build_command(
        self,
        *,
        stage: str,
        platform: str,
        design: str,
        variant: str,
        params: dict[str, Any] | None = None,
        input_variant: str | None = None,
        use_do_target: bool = False,
    ) -> tuple[StageSpec, dict[str, str], list[str]]:
        spec = get_stage_spec(stage)
        validate_variant_name(variant)
        if input_variant is not None:
            validate_variant_name(input_variant)
        clean_params = sanitize_make_params(params)

        # Enforce design-profile guards (e.g., FLOORPLAN_DEF blocks CORE_UTILIZATION on aes).
        profile = resolve_profile(design=design, platform=platform)
        if profile.floorplan_def and "CORE_UTILIZATION" in clean_params:
            raise ValueError(
                f"CORE_UTILIZATION is blocked for {platform}/{design} because "
                f"FLOORPLAN_DEF ({profile.floorplan_def}) is active."
            )

        target = f"do-{spec.make_target}" if use_do_target else spec.make_target
        cmd = [
            "make",
            f"DESIGN_CONFIG=./designs/{platform}/{design}/config.mk",
            f"FLOW_VARIANT={variant}",
        ]
        if input_variant is not None:
            cmd.append(f"FLOW_INPUT_VARIANT={input_variant}")
        for key, val in clean_params.items():
            cmd.append(f"{key}={val}")
        cmd.append(target)
        return spec, clean_params, cmd

    def run_stage(
        self,
        *,
        stage: str,
        platform: str,
        design: str,
        variant: str,
        params: dict[str, Any] | None = None,
        input_variant: str | None = None,
        use_do_target: bool = False,
        timeout_s: int | None = None,
        allow_existing_stage_odb: bool = False,
    ) -> StageExecutionResult:
        spec, clean_params, cmd = self.build_command(
            stage=stage,
            platform=platform,
            design=design,
            variant=variant,
            params=params,
            input_variant=input_variant,
            use_do_target=use_do_target,
        )
        cfg_fp = compute_config_fingerprint(platform, design, stage, clean_params, input_variant)
        results_dir = self.orfs_flow / "results" / platform / design / variant
        log_dir = self.orfs_flow / "logs" / platform / design / variant
        odb_path = results_dir / spec.odb_filename
        sdc_path = results_dir / spec.sdc_filename
        effective_timeout = timeout_s if timeout_s is not None else spec.default_timeout_s

        with openroad_lock(self.lock_path):
            if not allow_existing_stage_odb and odb_path.exists():
                raise FileExistsError(
                    f"Refusing to overwrite existing stage checkpoint artifact: {odb_path}"
                )
            env = _load_orfs_env(self.orfs_flow)
            proc_res = run_process_with_killpg(
                cmd, cwd=self.orfs_flow, env=env, timeout_s=effective_timeout
            )

        rc = int(proc_res.get("returncode", -1))
        dur = float(proc_res.get("duration_s", 0.0))
        tail = str(proc_res.get("output_tail", ""))
        odb_hash = sha256_file(odb_path)
        sdc_hash = sha256_file(sdc_path)

        if proc_res.get("status") == "timeout":
            status, err = "timeout", f"ORFS stage {stage} timed out after {effective_timeout}s"
        elif rc != 0:
            status, err = "failed", f"ORFS stage {stage} exited with return code {rc}"
        elif odb_hash is None:
            status, err = "failed", f"Expected stage ODB not produced: {odb_path}"
        else:
            status, err = "ok", None

        return StageExecutionResult(
            stage=spec.name,
            platform=platform,
            design=design,
            variant=variant,
            input_variant=input_variant,
            config_fingerprint=cfg_fp,
            command=cmd,
            returncode=rc,
            status=status,
            duration_s=dur,
            fidelity=spec.fidelity,
            is_full_foundry_signoff=spec.is_full_foundry_signoff,
            results_dir=str(results_dir),
            log_dir=str(log_dir),
            odb_path=str(odb_path) if odb_hash else None,
            odb_sha256=odb_hash,
            sdc_path=str(sdc_path) if sdc_hash else None,
            sdc_sha256=sdc_hash,
            error=err,
            output_tail=tail,
        )
