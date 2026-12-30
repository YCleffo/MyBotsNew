"""Use Docker cgroup v2 quotas, or host statistics on an uncapped Linux server."""

from __future__ import annotations

import os
import time
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)


class LoadLimits:
    """Share a sample across pools. Shrink quickly and recover after sustained headroom."""

    def __init__(self, root: Path = Path("/sys/fs/cgroup")) -> None:
        self.root = root
        self._last = 0.0
        self._cpu: tuple[float, int] | None = None
        self._cool = 0
        self.level = 0

    def _cpu_fraction(self, now: float) -> float:
        try:
            quota, period = (self.root / "cpu.max").read_text().split()
            if quota != "max":
                usage = int((self.root / "cpu.stat").read_text().split("usage_usec ")[1].split()[0])
                prev, self._cpu = self._cpu, (now, usage)
                if not prev:
                    return 0
                return (usage - prev[1]) * int(period) / (int(quota) * 1e6 * (now - prev[0]))
        except (OSError, ValueError, IndexError, ZeroDivisionError):
            pass
        try:
            return float(Path("/proc/loadavg").read_text().split()[0]) / (os.cpu_count() or 1)
        except (IndexError, ValueError, OSError):
            return 0

    def _memory_fraction(self) -> float:
        try:
            limit = int((self.root / "memory.max").read_text())
            current = int((self.root / "memory.current").read_text())
            cache = 0
            for line in (self.root / "memory.stat").read_text().splitlines():
                if line.startswith("inactive_file "):
                    cache = int(line.split()[1])
            return (current - cache) / limit
        except (OSError, ValueError, ZeroDivisionError):
            try:
                mem = {
                    line.split(":")[0]: int(line.split()[1])
                    for line in Path("/proc/meminfo").read_text().splitlines()
                }
                return 1 - mem["MemAvailable"] / mem["MemTotal"]
            except (OSError, KeyError, ValueError, IndexError, ZeroDivisionError):
                return 0

    def limit(self, maximum: int) -> int:
        now = time.monotonic()
        if now - self._last >= 2:
            self._last = now
            cpu, memory = self._cpu_fraction(now), self._memory_fraction()
            before = self.level
            if memory >= 0.90:
                self.level, self._cool = 2, 0
            elif memory >= 0.80 or cpu >= 0.92:
                self.level, self._cool = 1, 0
            elif memory < 0.73 and cpu < 0.78:
                self._cool += 1
                if self._cool >= 3:
                    self.level, self._cool = 0, 0
            else:
                self._cool = 0
            if self.level != before:
                log.info(
                    "worker_pressure",
                    pressure=self.level,
                    cpu=round(cpu, 2),
                    memory=round(memory, 2),
                )
        return 1 if self.level == 2 else (maximum + 1) // 2 if self.level else maximum
