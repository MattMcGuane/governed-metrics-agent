"""In-memory request caps for the public demo's free-model path.

Only calls that would reach the model are counted. Refusals, clarifications,
and structured requests never call this. Counters live in process memory and
reset when the service restarts (Render free services also sleep after idle).
The calendar day is UTC.
"""

from __future__ import annotations

import os
import threading
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from typing import Mapping

DEFAULT_DAILY_CAP = 800
DEFAULT_IP_PER_MIN = 10
DEFAULT_IP_PER_DAY = 40
WINDOW_S = 60.0

LIMIT_MESSAGE = "free model limit reached, structured picks still work"


class CapExceeded(Exception):
    def __init__(self, message: str = LIMIT_MESSAGE) -> None:
        super().__init__(message)


class DemoCaps:
    def __init__(
        self,
        daily_global: int = DEFAULT_DAILY_CAP,
        per_ip_per_min: int = DEFAULT_IP_PER_MIN,
        per_ip_per_day: int = DEFAULT_IP_PER_DAY,
        *,
        now=None,
    ) -> None:
        self.daily_global = daily_global
        self.per_ip_per_min = per_ip_per_min
        self.per_ip_per_day = per_ip_per_day
        self._now = now  # optional zero-arg clock (tests)
        self._lock = threading.Lock()
        self._day: date | None = None
        self._global = 0
        self._ip_day: dict[str, int] = defaultdict(int)
        self._ip_min: dict[str, deque[float]] = defaultdict(deque)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "DemoCaps":
        env = os.environ if environ is None else environ

        def num(name: str, default: int) -> int:
            raw = (env.get(name) or "").strip()
            return int(raw) if raw else default

        return cls(
            daily_global=num("GMA_DAILY_CAP", DEFAULT_DAILY_CAP),
            per_ip_per_min=num("GMA_IP_PER_MIN", DEFAULT_IP_PER_MIN),
            per_ip_per_day=num("GMA_IP_PER_DAY", DEFAULT_IP_PER_DAY),
        )

    def _today(self) -> date:
        if self._now is not None:
            instant = self._now()
            return instant.date() if isinstance(instant, datetime) else instant
        return datetime.now(timezone.utc).date()

    def _stamp(self) -> float:
        if self._now is not None:
            instant = self._now()
            return instant.timestamp() if isinstance(instant, datetime) else 0.0
        return datetime.now(timezone.utc).timestamp()

    def _roll_day(self) -> None:
        today = self._today()
        if self._day != today:
            self._day = today
            self._global = 0
            self._ip_day.clear()

    def check_and_hit(self, ip: str) -> None:
        """Record one model call for `ip`, or raise CapExceeded without recording."""
        key = ip or "unknown"
        with self._lock:
            self._roll_day()
            minute = self._ip_min[key]
            cutoff = self._stamp() - WINDOW_S
            while minute and minute[0] <= cutoff:
                minute.popleft()
            if self._global >= self.daily_global:
                raise CapExceeded(LIMIT_MESSAGE)
            if self._ip_day[key] >= self.per_ip_per_day:
                raise CapExceeded(LIMIT_MESSAGE)
            if len(minute) >= self.per_ip_per_min:
                raise CapExceeded(LIMIT_MESSAGE)
            self._global += 1
            self._ip_day[key] += 1
            minute.append(self._stamp())

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            self._roll_day()
            return {
                "daily_global": self.daily_global,
                "daily_used": self._global,
                "per_ip_per_min": self.per_ip_per_min,
                "per_ip_per_day": self.per_ip_per_day,
            }
