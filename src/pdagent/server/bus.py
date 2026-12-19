"""Thread-safe in-process EventBus with replay ring buffer for SSE & CLI clients."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import queue
import threading
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class EventBus:
    def __init__(self, max_history: int = 500) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._history: deque[dict[str, Any]] = deque(maxlen=max_history)
        self._subs: list[queue.Queue[dict[str, Any]]] = []

    def publish(self, event_type: str, **payload: Any) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            ev = {"id": self._seq, "ts": _utc_now(), "event": event_type, **payload}
            self._history.append(ev)
            dead: list[queue.Queue[dict[str, Any]]] = []
            for q in self._subs:
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subs.remove(q)
            return ev

    def subscribe(self, last_event_id: int = 0) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=256)
        with self._lock:
            for ev in self._history:
                if ev["id"] > last_event_id:
                    try:
                        q.put_nowait(ev)
                    except queue.Full:
                        break
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)[-limit:]
