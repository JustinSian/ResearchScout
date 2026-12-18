"""月度预算闸门（P1-2）。

- `ST_MONTHLY_BUDGET_USD`：单用户当月上限（0/未设 = 不限制）；
- `ST_TENANT_MONTHLY_BUDGET_USD`：整租户当月上限；
- 达到 80% 记 soft（日志告警），达到 100% 硬拒绝；
- 用量来自 `llm_usage` 表，多租户时按租户库天然隔离。
"""
from __future__ import annotations

import os

from app import usage

SOFT_RATIO = 0.8


def _budget(name: str) -> float:
    try:
        return max(float(os.environ.get(name, "0") or 0), 0.0)
    except ValueError:
        return 0.0


def user_budget() -> float:
    return _budget("ST_MONTHLY_BUDGET_USD")


def tenant_budget() -> float:
    return _budget("ST_TENANT_MONTHLY_BUDGET_USD")


def status(uid: str = "") -> dict:
    ub = user_budget()
    tb = tenant_budget()
    user_spent = usage.spent(uid) if uid else 0.0
    tenant_spent = usage.spent(None)
    reasons: list[str] = []
    soft = False

    available = usage.writable() if ub or tb else usage.available()
    if (ub or tb) and not available:
        reasons.append("用量账本暂不可写，已暂停付费请求")
    if ub and not uid:
        reasons.append("启用个人预算后需要用户身份")
    if ub:
        ratio = user_spent / ub
        if ratio >= 1:
            reasons.append(f"本月个人预算已用尽（${user_spent:.2f}/${ub:.2f}）")
        elif ratio >= SOFT_RATIO:
            soft = True
    if tb:
        tratio = tenant_spent / tb
        if tratio >= 1:
            reasons.append(f"本月租户预算已用尽（${tenant_spent:.2f}/${tb:.2f}）")
        elif tratio >= SOFT_RATIO:
            soft = True

    return {
        "uid": uid or None,
        "user_budget_usd": ub or None,
        "user_spent_usd": round(user_spent, 6),
        "tenant_budget_usd": tb or None,
        "tenant_spent_usd": round(tenant_spent, 6),
        "soft": soft,
        "blocked": bool(reasons),
        "reason": "；".join(reasons),
        "usage_available": available,
    }


def check(uid: str = "") -> dict:
    return status(uid)
