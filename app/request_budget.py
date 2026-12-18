"""A single logical request shares limits across tool rounds and enrichment retries."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from app import llm


@dataclass
class Budget:
    dollars: float
    seconds: float | None
    start: float = field(default_factory=time.perf_counter)
    cost: float = 0.0
    rounds: int = 0
    finalized: bool = False
    usage: dict = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0})
    steps: list = field(default_factory=list)

    def remaining(self) -> float:
        if self.seconds is None:
            return float("inf")
        return self.seconds - (time.perf_counter() - self.start)

    def charge(self, result: dict) -> None:
        self.cost += max(0.0, float(result.get("cost_usd") or 0.0))
        for key in self.usage:
            self.usage[key] += int((result.get("usage") or {}).get(key) or 0)

    def permits(self, messages: list, tools: list | None = None) -> bool:
        # Conservative UTF-8 estimate with room for the provider's message template.
        size = len(json.dumps([messages, tools], ensure_ascii=False).encode()) + 256
        estimate = llm.cost_usd(size, 1200 if tools else 1000)
        return self.cost < self.dollars and self.cost + estimate <= self.dollars
