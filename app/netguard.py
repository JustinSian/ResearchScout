"""出站地址守卫（SSRF）。

规则：
- 只允许 http/https；
- 主机为字面 IP 或解析结果落到 loopback/private/link-local/reserved/multicast/unspecified
  一律拒绝；
- 允许用 `ST_MODEL_HOST_ALLOWLIST`（逗号分隔）显式放行，例如自建内网 vLLM；
- 每次请求前都检查（解析结果可变），并禁用重定向。
"""
from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse


class UnsafeURLError(ValueError):
    pass


def _allowlist() -> set[str]:
    raw = os.environ.get("ST_MODEL_HOST_ALLOWLIST", "")
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


def _resolved_ips(host: str) -> list[str]:
    try:
        return [info[4][0] for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]
    except socket.gaierror:
        # 未解析到地址时由调用者拒绝。
        return []


def check_url(url: str) -> str:
    """返回规范化 URL；不安全则抛 UnsafeURLError。"""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError("base_url must start with http:// or https://")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise UnsafeURLError("base_url is missing a host")

    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or parsed.params:
        raise UnsafeURLError("服务地址不能包含凭据、查询参数或片段")
    if "\\" in raw or any(c.isspace() or ord(c)<32 for c in raw):
        raise UnsafeURLError("服务地址格式错误")
    if host in _allowlist():
        return raw.rstrip("/")

    if parsed.scheme != "https":
        raise UnsafeURLError("外部模型服务必须使用 HTTPS")
    ips: list[str] = []
    try:
        literal = ipaddress.ip_address(host)
        ips = [str(literal)]
    except ValueError:
        ips = _resolved_ips(host)

    if not ips:
        raise UnsafeURLError("无法解析服务地址，请检查域名")
    for ip_str in ips:
        ip = ipaddress.ip_address(ip_str)
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise UnsafeURLError(
                f"base_url host {host!r} resolves to a non-public address ({ip_str}); "
                "set ST_MODEL_HOST_ALLOWLIST to allow a trusted internal endpoint"
            )
    return raw.rstrip("/")


def assert_safe(url: str) -> str:
    return check_url(url)
