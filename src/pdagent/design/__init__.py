"""Design portability, profiles, registry, and constraint handling for pdagent."""

from pdagent.design.constraints import (
    ConstraintAudit,
    ConstraintModificationError,
    SDCChangeResult,
    inspect_sdc,
    write_modified_sdc,
)
from pdagent.design.profile import ClockSpec, DesignProfile, ParameterSpec, load_profile
from pdagent.design.registry import (
    DEFAULT_PROFILES_DIR,
    DesignRegistry,
    get_registry,
    resolve_profile,
)

__all__ = [
    "ClockSpec",
    "ConstraintAudit",
    "ConstraintModificationError",
    "DEFAULT_PROFILES_DIR",
    "DesignProfile",
    "DesignRegistry",
    "ParameterSpec",
    "SDCChangeResult",
    "get_registry",
    "inspect_sdc",
    "load_profile",
    "resolve_profile",
    "write_modified_sdc",
]
