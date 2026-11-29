"""模型 → 单价映射（P1-2）。

价格单位：USD / 1M tokens。环境变量 `LLM_PRICE_INPUT/OUTPUT` 仍然最优先，
用于私有通道/折扣价；否则按模型名前缀匹配，未知模型退回 0.30 / 1.20。
"""
from __future__ import annotations

import os

DEFAULT = (0.30, 1.20)

# 前缀越长越优先；只放公开标价，私有折扣请用环境变量覆盖。
PRICES: dict[str, tuple[float, float]] = {
    "deepseek-flash": (0.30, 1.20),
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-opus-4": (15.00, 75.00),
    "qwen-plus": (0.40, 1.20),
    "qwen-max": (1.60, 6.40),
}


def lookup(model: str) -> tuple[float, float]:
    name = (model or "").strip().lower()
    for prefix in sorted(PRICES, key=len, reverse=True):
        if name.startswith(prefix):
            return PRICES[prefix]
    return DEFAULT


def price_in(model: str) -> float:
    env = os.environ.get("LLM_PRICE_INPUT") or os.environ.get("DEEPSEEK_PRICE_INPUT")
    return float(env) if env else lookup(model)[0]


def price_out(model: str) -> float:
    env = os.environ.get("LLM_PRICE_OUTPUT") or os.environ.get("DEEPSEEK_PRICE_OUTPUT")
    return float(env) if env else lookup(model)[1]
