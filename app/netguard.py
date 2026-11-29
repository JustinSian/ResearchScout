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
        # 解析不了不等于安全：保存时放行（离线/内网 DNS 常见），
        # 真正发请求前会再检查一次，那时解析结果才是可判定的。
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

    if host in _allowlist():
        return raw.rstrip("/")

    ips: list[str] = []
    try:
        literal = ipaddress.ip_address(host)
        ips = [str(literal)]
    except ValueError:
        ips = _resolved_ips(host)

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
