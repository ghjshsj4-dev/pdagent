"""Process-group peak RSS and wall-time profiler for Codespaces/CI qualification."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import resource
import threading
import time
from typing import Callable, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class ResourceSample:
    duration_s: float
    peak_rss_mb: float


def _read_proc_rss_kb(pid: int) -> int:
    """Read VmRSS (kB) for a single Linux process from /proc/<pid>/status."""
    status_path = Path(f"/proc/{pid}/status")
    try:
        text = status_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return 0


def read_process_group_rss_mb(pgid: int) -> float:
    """Sum VmRSS (MB) across all live processes in the given process group."""
    total_kb = 0
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return 0.0
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                if os.getpgid(pid) == pgid:
                    total_kb += _read_proc_rss_kb(pid)
            except (ProcessLookupError, PermissionError, OSError):
                continue
    except OSError:
        return 0.0
    return round(total_kb / 1024.0, 2)


def read_self_peak_rss_mb() -> float:
    """Return current process max RSS in MB (Linux ru_maxrss is in KiB)."""
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return round(float(ru.ru_maxrss) / 1024.0, 2)


def read_children_peak_rss_mb() -> float:
    """Return max RSS of reaped child processes in MB."""
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return round(float(ru.ru_maxrss) / 1024.0, 2)


class ProcessGroupRSSMonitor:
    """Background sampler tracking peak process-group RSS while a subprocess runs."""

    def __init__(self, pgid: int, interval_s: float = 0.05) -> None:
        self.pgid = int(pgid)
        self.interval_s = max(0.01, float(interval_s))
        self.peak_rss_mb: float = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        while not self._stop.is_set():
            rss = read_process_group_rss_mb(self.pgid)
            if rss > self.peak_rss_mb:
                self.peak_rss_mb = rss
            self._stop.wait(self.interval_s)

    def start(self) -> None:
        # Take one immediate sample before spawning the polling thread.
        rss = read_process_group_rss_mb(self.pgid)
        if rss > self.peak_rss_mb:
            self.peak_rss_mb = rss
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> float:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        return round(self.peak_rss_mb, 2)


def measure_callable(fn: Callable[[], T]) -> tuple[T, ResourceSample]:
    """Measure wall-clock duration and self peak RSS for an in-process callable."""
    t0 = time.monotonic()
    result = fn()
    dur = round(time.monotonic() - t0, 4)
    return result, ResourceSample(duration_s=dur, peak_rss_mb=read_self_peak_rss_mb())
