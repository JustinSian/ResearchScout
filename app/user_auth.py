"""用户令牌（P0-3）：把 uid 绑定到服务端签发的 HMAC token。

- 密钥来自 `ST_USER_TOKEN_SECRET`；未设置时令牌功能关闭（单机 demo 兼容）。
- token 格式：`base64url(uid).exp.sig`，sig = HMAC-SHA256(secret, "uid.exp") 前 32 字节。
- 只做身份绑定，不是账号体系；签发需要 admin key（见 /auth/token）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time

DEFAULT_TTL = 7 * 24 * 3600


def _secret() -> bytes:
    return (os.environ.get("ST_USER_TOKEN_SECRET") or "").strip().encode()


def enabled() -> bool:
    return bool(_secret())


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(secret: bytes, payload: str) -> str:
    return _b64(hmac.new(secret, payload.encode(), hashlib.sha256).digest()[:32])


def issue(uid: str, ttl: int = DEFAULT_TTL, tenant_id: str = "") -> str:
    if not enabled():
        raise RuntimeError("ST_USER_TOKEN_SECRET is not configured")
    uid = str(uid).strip()
    if not uid:
        raise ValueError("uid is required")
    exp = int(time.time()) + max(int(ttl), 60)
    parts = [_b64(uid.encode())]
    if tenant_id:
        parts.append(_b64(str(tenant_id).encode()))
    parts.append(str(exp))
    payload = ".".join(parts)
    return f"{payload}.{_sign(_secret(), payload)}"


def verify_full(token: str | None) -> tuple[str, str] | None:
    """返回 (uid, tenant_id)；老格式（无 tenant）的 tenant 为空串。"""
    if not token or not enabled():
        return None
    parts = str(token).split(".")
    if len(parts) == 3:
        uid_b64, exp_text, sig = parts
        tid_b64 = ""
    elif len(parts) == 4:
        uid_b64, tid_b64, exp_text, sig = parts
    else:
        return None
    try:
        exp = int(exp_text)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    payload = ".".join(p for p in (uid_b64, tid_b64, exp_text) if p != "")
    if not hmac.compare_digest(sig, _sign(_secret(), payload)):
        return None
    try:
        uid = _unb64(uid_b64).decode()
        tid = _unb64(tid_b64).decode() if tid_b64 else ""
    except Exception:
        return None
    return uid, tid


def verify(token: str | None) -> str | None:
    full = verify_full(token)
    return full[0] if full else None
