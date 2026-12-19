"""MemoryGovernor and 3-class JobScheduler (HEAVY/LIGHT/LLM) for 2-core / 8 GB boxes."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
import shutil
import threading
from typing import Any, Callable


@dataclass(frozen=True)
class ResourceSnapshot:
    mem_total_mb: int
    mem_available_mb: int
    disk_free_gb: float
    disk_used_pct: float
    heavy_busy: bool
    heavy_owner: str | None
    light_active: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class MemoryGovernor:
    """Reads Linux /proc/meminfo + cgroup v2 limits and disk usage."""

    def __init__(self, min_headroom_mb: int = 512, max_disk_used_pct: float = 85.0, disk_path: str = "/") -> None:
        self.min_headroom_mb = min_headroom_mb
        self.max_disk_used_pct = max_disk_used_pct
        self.disk_path = disk_path

    def read_memory_mb(self) -> tuple[int, int]:
        total_kb, avail_kb = 0, 0
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
        total_mb = total_kb // 1024
        avail_mb = avail_kb // 1024
        # Respect cgroup v2 limit when tighter than host RAM.
        cg_max = Path("/sys/fs/cgroup/memory.max")
        cg_cur = Path("/sys/fs/cgroup/memory.current")
        if cg_max.is_file() and cg_cur.is_file():
            raw_max = cg_max.read_text(encoding="utf-8").strip()
            if raw_max.isdigit():
                c_total = int(raw_max) // (1024 * 1024)
                c_used = int(cg_cur.read_text(encoding="utf-8").strip()) // (1024 * 1024)
                if 0 < c_total < total_mb or total_mb == 0:
                    total_mb = c_total
                    avail_mb = max(0, c_total - c_used)
        return total_mb, avail_mb

    def read_disk(self) -> tuple[float, float]:
        du = shutil.disk_usage(self.disk_path)
        free_gb = round(du.free / (1024 ** 3), 2)
        used_pct = round((du.used / du.total) * 100.0, 1) if du.total else 0.0
        return free_gb, used_pct

    def can_start_heavy(self) -> tuple[bool, str]:
        _, avail_mb = self.read_memory_mb()
        _, used_pct = self.read_disk()
        if used_pct >= self.max_disk_used_pct:
            return False, f"Disk usage {used_pct}% >= {self.max_disk_used_pct}% limit; archive/GC old attempts first."
        if avail_mb > 0 and avail_mb < self.min_headroom_mb:
            return False, f"Available RAM {avail_mb} MB < {self.min_headroom_mb} MB headroom."
        return True, "ok"

    def can_start_light(self) -> tuple[bool, str]:
        _, avail_mb = self.read_memory_mb()
        if avail_mb > 0 and avail_mb < self.min_headroom_mb:
            return False, f"Low RAM ({avail_mb} MB available); light inspector queued."
        return True, "ok"


class JobScheduler:
    """Enforces 1 HEAVY slot, bounded LIGHT pool, and 2-thread LLM pool."""

    def __init__(self, governor: MemoryGovernor | None = None) -> None:
        self.governor = governor or MemoryGovernor()
        self._heavy_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdagent-heavy")
        self._light_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pdagent-light")
        self._llm_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pdagent-llm")
        self._lock = threading.Lock()
        self._heavy_owner: str | None = None
        self._light_active = 0

    def snapshot(self) -> ResourceSnapshot:
        total_mb, avail_mb = self.governor.read_memory_mb()
        free_gb, used_pct = self.governor.read_disk()
        with self._lock:
            return ResourceSnapshot(
                mem_total_mb=total_mb,
                mem_available_mb=avail_mb,
                disk_free_gb=free_gb,
                disk_used_pct=used_pct,
                heavy_busy=self._heavy_owner is not None,
                heavy_owner=self._heavy_owner,
                light_active=self._light_active,
            )

    def submit_heavy(self, label: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        ok, reason = self.governor.can_start_heavy()
        if not ok:
            raise RuntimeError(reason)
        def _wrapped() -> Any:
            with self._lock:
                self._heavy_owner = label
            try:
                return fn(*args, **kwargs)
            finally:
                with self._lock:
                    self._heavy_owner = None
        return self._heavy_pool.submit(_wrapped)

    def submit_light(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        ok, reason = self.governor.can_start_light()
        if not ok:
            raise RuntimeError(reason)
        def _wrapped() -> Any:
            with self._lock:
                self._light_active += 1
            try:
                return fn(*args, **kwargs)
            finally:
                with self._lock:
                    self._light_active = max(0, self._light_active - 1)
        return self._light_pool.submit(_wrapped)

    def submit_llm(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        return self._llm_pool.submit(fn, *args, **kwargs)

    def shutdown(self) -> None:
        self._heavy_pool.shutdown(wait=False)
        self._light_pool.shutdown(wait=False)
        self._llm_pool.shutdown(wait=False)
