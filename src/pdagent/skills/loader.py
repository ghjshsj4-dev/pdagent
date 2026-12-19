"""3-level progressive loader for pdagent/skills/<name>/SKILL.md + scripts/run.py."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from pdagent.state import DEFAULT_STATE_DIR, append_event

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class SkillMeta:
    name: str
    description: str
    tier: str
    skill_dir: Path
    has_script: bool


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        raise ValueError("SKILL.md must start with YAML frontmatter delimited by '---'")
    meta: dict[str, str] = {}
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
        if ":" in lines[i]:
            k, v = lines[i].split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    if end_idx is None:
        raise ValueError("SKILL.md frontmatter missing closing '---'")
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def list_skills(skills_dir: Path = DEFAULT_SKILLS_DIR) -> list[SkillMeta]:
    """Level 1: Discover all skills by reading only frontmatter metadata."""
    root = Path(skills_dir)
    out: list[SkillMeta] = []
    if not root.is_dir():
        return out
    for md in sorted(root.glob("*/SKILL.md")):
        meta, _ = _parse_frontmatter(md.read_text(encoding="utf-8"))
        name = meta.get("name") or md.parent.name
        desc = meta.get("description", "")
        tier = meta.get("tier", "R0_READ")
        script = md.parent / "scripts" / "run.py"
        out.append(SkillMeta(name=name, description=desc, tier=tier, skill_dir=md.parent, has_script=script.is_file()))
    return out


def load_skill_instructions(name: str, skills_dir: Path = DEFAULT_SKILLS_DIR) -> str:
    """Level 2: Load the full SKILL.md body for a single skill."""
    md = Path(skills_dir) / name / "SKILL.md"
    if not md.is_file():
        raise KeyError(f"Unknown skill: {name!r}")
    _, body = _parse_frontmatter(md.read_text(encoding="utf-8"))
    return body


def run_skill_script(
    name: str,
    payload: dict[str, Any] | None = None,
    *,
    skills_dir: Path = DEFAULT_SKILLS_DIR,
    state_dir: Path = DEFAULT_STATE_DIR,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Level 3: Execute a skill's deterministic scripts/run.py with JSON stdin/stdout."""
    md = Path(skills_dir) / name / "SKILL.md"
    script = Path(skills_dir) / name / "scripts" / "run.py"
    if not md.is_file() or not script.is_file():
        raise KeyError(f"Skill script not found for: {name!r}")
    meta, _ = _parse_frontmatter(md.read_text(encoding="utf-8"))
    tier = meta.get("tier", "R0_READ")
    if tier == "W2_SHARED_WRITE":
        raise PermissionError(f"Skill {name!r} has disallowed tier {tier}")

    append_event("skill_invoked", {"skill": name, "tier": tier}, state_dir=state_dir)
    proc = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(payload or {}),
        text=True,
        capture_output=True,
        shell=False,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        return {"status": "error", "skill": name, "stderr": proc.stderr.strip()}
    return json.loads(proc.stdout)
