"""Design profile discovery and lookup registry."""

from __future__ import annotations

from pathlib import Path

from pdagent.design.profile import DesignProfile, load_profile


def _resolve_default_profiles_dir() -> Path:
    here = Path(__file__).resolve()
    for candidate in (here.parents[3] / "designs" / "profiles", here.parents[2] / "designs" / "profiles"):
        if candidate.is_dir():
            return candidate
    return here.parents[3] / "designs" / "profiles"


DEFAULT_PROFILES_DIR = _resolve_default_profiles_dir()


class DesignRegistry:
    """Loads and indexes design profiles from a directory of TOML files."""

    def __init__(self, profiles_dir: Path = DEFAULT_PROFILES_DIR) -> None:
        self.profiles_dir = Path(profiles_dir)
        self._by_id: dict[str, DesignProfile] = {}
        self._by_pair: dict[tuple[str, str], DesignProfile] = {}
        self.reload()

    def reload(self) -> None:
        self._by_id.clear()
        self._by_pair.clear()
        if not self.profiles_dir.is_dir():
            return
        for path in sorted(self.profiles_dir.glob("*.toml")):
            prof = load_profile(path)
            if prof.id in self._by_id:
                raise ValueError(f"Duplicate design profile id '{prof.id}' in {path}")
            pair = (prof.platform, prof.design)
            if pair in self._by_pair:
                raise ValueError(f"Duplicate (platform, design) {pair} in {path}")
            self._by_id[prof.id] = prof
            self._by_pair[pair] = prof

    def list_profiles(self) -> list[DesignProfile]:
        return [self._by_id[k] for k in sorted(self._by_id)]

    def get(self, profile_id: str) -> DesignProfile:
        if profile_id not in self._by_id:
            avail = ", ".join(sorted(self._by_id)) or "(none)"
            raise KeyError(f"Unknown design profile '{profile_id}'. Available: {avail}")
        return self._by_id[profile_id]

    def resolve(self, design: str = "gcd", platform: str = "nangate45") -> DesignProfile:
        if design in self._by_id:
            return self._by_id[design]
        pair = (platform, design)
        if pair in self._by_pair:
            return self._by_pair[pair]
        avail = ", ".join(sorted(self._by_id)) or "(none)"
        raise KeyError(
            f"No design profile for platform={platform!r}, design={design!r}. Available: {avail}"
        )


def get_registry(profiles_dir: Path = DEFAULT_PROFILES_DIR) -> DesignRegistry:
    return DesignRegistry(profiles_dir=profiles_dir)


def resolve_profile(
    design: str = "gcd",
    platform: str = "nangate45",
    profiles_dir: Path = DEFAULT_PROFILES_DIR,
) -> DesignProfile:
    return DesignRegistry(profiles_dir=profiles_dir).resolve(design=design, platform=platform)
