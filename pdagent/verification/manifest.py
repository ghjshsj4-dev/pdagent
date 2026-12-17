"""Immutable experiment provenance manifests with SHA256 fingerprints and lineage."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any
import uuid

from pdagent.state import DEFAULT_STATE_DIR, ensure_state_dir

VALID_FIDELITIES: tuple[str, ...] = (
    "detailed_route",
    "global_route_eco",
    "placement_estimate",
)


def sha256_json(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path | None) -> str | None:
    if path is None:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class ExperimentManifest:
    schema_version: int
    experiment_id: str
    run_id: str
    parent_run_id: str | None
    platform: str
    design: str
    fidelity: str
    created_at_utc: str
    params: dict[str, Any]
    params_sha256: str
    input_files: dict[str, str | None]
    manifest_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compute_manifest_hash(body: dict[str, Any]) -> str:
    clean = {k: v for k, v in body.items() if k != "manifest_sha256"}
    return sha256_json(clean)


def create_manifest(
    run_id: str,
    platform: str,
    design: str,
    params: dict[str, Any],
    *,
    parent_run_id: str | None = None,
    fidelity: str = "detailed_route",
    input_file_paths: dict[str, Path | None] | None = None,
    experiment_id: str | None = None,
) -> ExperimentManifest:
    if fidelity not in VALID_FIDELITIES:
        raise ValueError(f"Invalid fidelity {fidelity!r}. Expected one of {VALID_FIDELITIES}")
    params_copy = dict(params)
    input_hashes = {k: sha256_file(v) for k, v in sorted((input_file_paths or {}).items())}
    body: dict[str, Any] = {
        "schema_version": 1,
        "experiment_id": experiment_id or str(uuid.uuid4()),
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "platform": platform,
        "design": design,
        "fidelity": fidelity,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "params": params_copy,
        "params_sha256": sha256_json(params_copy),
        "input_files": input_hashes,
    }
    digest = _compute_manifest_hash(body)
    return ExperimentManifest(**body, manifest_sha256=digest)


def save_manifest(manifest: ExperimentManifest, state_dir: Path = DEFAULT_STATE_DIR) -> Path:
    meta_dir = ensure_state_dir(Path(state_dir) / "meta" / manifest.run_id)
    target = meta_dir / "manifest.json"
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite immutable manifest: {target}")
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_manifest(run_id: str, state_dir: Path = DEFAULT_STATE_DIR) -> ExperimentManifest:
    target = Path(state_dir) / "meta" / run_id / "manifest.json"
    data = json.loads(target.read_text(encoding="utf-8"))
    return ExperimentManifest(**data)


def verify_manifest(manifest: ExperimentManifest) -> bool:
    return _compute_manifest_hash(manifest.to_dict()) == manifest.manifest_sha256


def get_lineage(run_id: str, state_dir: Path = DEFAULT_STATE_DIR) -> list[str]:
    chain: list[str] = []
    seen: set[str] = set()
    cur: str | None = run_id
    while cur and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        p = Path(state_dir) / "meta" / cur / "manifest.json"
        if not p.exists():
            break
        cur = load_manifest(cur, state_dir=state_dir).parent_run_id
    chain.reverse()
    return chain
