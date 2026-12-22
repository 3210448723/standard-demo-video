from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import socket
import ssl
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from .common import EnvironmentDriftError, GateError
from .config import get_value


ENV_REF_RE = re.compile(r"^\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}$")


def _read_tlv(data: bytes, offset: int) -> tuple[int, bytes, bytes, int]:
    if offset + 2 > len(data):
        raise GateError("证书 DER 长度不完整")
    tag = data[offset]
    first = data[offset + 1]
    cursor = offset + 2
    if first & 0x80:
        count = first & 0x7F
        if count == 0 or count > 4 or cursor + count > len(data):
            raise GateError("证书 DER 长度字段无效")
        length = int.from_bytes(data[cursor : cursor + count], "big")
        cursor += count
    else:
        length = first
    end = cursor + length
    if end > len(data):
        raise GateError("证书 DER 内容被截断")
    return tag, data[offset:end], data[cursor:end], end


def _parse_asn1_time(tag: int, value: bytes) -> datetime:
    text = value.decode("ascii")
    if tag == 0x17 and len(text) == 13 and text.endswith("Z"):
        year = int(text[:2])
        year += 2000 if year < 50 else 1900
        parsed = datetime.strptime(f"{year:04d}{text[2:-1]}", "%Y%m%d%H%M%S")
        return parsed.replace(tzinfo=timezone.utc)
    if tag == 0x18 and len(text) == 15 and text.endswith("Z"):
        parsed = datetime.strptime(text[:-1], "%Y%m%d%H%M%S")
        return parsed.replace(tzinfo=timezone.utc)
    raise GateError("证书有效期时间格式不受支持")


def parse_certificate_der(cert_der: bytes) -> dict[str, Any]:
    """Extract validity and SubjectPublicKeyInfo from an X.509 DER certificate."""
    tag, _, cert_value, end = _read_tlv(cert_der, 0)
    if tag != 0x30 or end != len(cert_der):
        raise GateError("服务器证书不是有效的 X.509 DER")
    tbs_tag, _, tbs_value, _ = _read_tlv(cert_value, 0)
    if tbs_tag != 0x30:
        raise GateError("服务器证书缺少 TBSCertificate")
    items: list[tuple[int, bytes]] = []
    cursor = 0
    while cursor < len(tbs_value):
        child_tag, raw, _, cursor = _read_tlv(tbs_value, cursor)
        items.append((child_tag, raw))
    index = 1 if items and items[0][0] == 0xA0 else 0
    # serialNumber, signature, issuer, validity, subject, subjectPublicKeyInfo
    if len(items) < index + 6:
        raise GateError("服务器证书字段不完整")
    validity_raw = items[index + 3][1]
    spki_raw = items[index + 5][1]
    _, _, validity_value, _ = _read_tlv(validity_raw, 0)
    not_before_tag, _, not_before_value, cursor = _read_tlv(validity_value, 0)
    not_after_tag, _, not_after_value, _ = _read_tlv(validity_value, cursor)
    return {
        "spki_der": spki_raw,
        "not_before": _parse_asn1_time(not_before_tag, not_before_value),
        "not_after": _parse_asn1_time(not_after_tag, not_after_value),
    }


def spki_sha256_from_der(cert_der: bytes) -> str:
    parsed = parse_certificate_der(cert_der)
    digest = hashlib.sha256(parsed["spki_der"]).digest()
    return base64.b64encode(digest).decode("ascii")


def normalize_spki_pin(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise GateError("tls_spki_sha256 不能为空")
    match = ENV_REF_RE.fullmatch(raw)
    if match:
        env_name = match.group(1)
        resolved = get_value(env_name)
        if not resolved:
            raise GateError(f"运行环境与 .env 均缺少 TLS 指纹变量：{env_name}")
        raw = resolved.strip()
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise GateError("tls_spki_sha256 必须是 Base64 编码的 SHA-256 指纹") from exc
    if len(decoded) != 32:
        raise GateError("tls_spki_sha256 解码后必须恰好为 32 字节")
    canonical = base64.b64encode(decoded).decode("ascii")
    if canonical != raw:
        raise GateError("tls_spki_sha256 不是规范的 Base64 编码")
    return canonical


def validate_spki_config(value: Any, app_url: str) -> list[str]:
    errors: list[str] = []
    if value is None:
        return errors
    if not isinstance(value, str) or not value.strip():
        return ["environment.tls_spki_sha256 必须是非空字符串或 null"]
    parsed = urlparse(app_url)
    if parsed.scheme != "https":
        errors.append("environment.tls_spki_sha256 只能用于确切的 https:// origin")
    raw = value.strip()
    if not ENV_REF_RE.fullmatch(raw):
        try:
            normalize_spki_pin(raw)
        except GateError as exc:
            errors.append(f"environment.tls_spki_sha256 无效：{exc}")
    return errors


def _origin(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise GateError("SPKI 固定校验只支持带主机名的 https:// URL")
    port = parsed.port or 443
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"https://{host}:{port}"


def _fetch_peer_certificate(host: str, port: int) -> bytes:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=10) as raw:
            with context.wrap_socket(raw, server_hostname=host) as secured:
                cert_der = secured.getpeercert(binary_form=True)
    except OSError as exc:
        raise GateError(f"无法建立 TLS 连接读取服务器证书：{exc}") from exc
    if not cert_der:
        raise GateError("TLS 握手未返回服务器证书")
    return bytes(cert_der)


def verify_pinned_tls(origin_url: str, pin: str, *, cert_der: bytes | None = None) -> dict[str, Any]:
    parsed = urlparse(origin_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise GateError("SPKI 固定校验要求不含凭据的 https:// URL")
    port = parsed.port or 443
    canonical = normalize_spki_pin(pin)
    der = cert_der if cert_der is not None else _fetch_peer_certificate(parsed.hostname, port)
    actual = spki_sha256_from_der(der)
    if not hmac.compare_digest(actual, canonical):
        raise EnvironmentDriftError("目标 origin 的叶证书 SPKI SHA-256 与批准指纹不一致")
    parsed_cert = parse_certificate_der(der)
    now = datetime.now(timezone.utc)
    if now < parsed_cert["not_before"] or now > parsed_cert["not_after"]:
        raise EnvironmentDriftError(
            "目标 origin 的证书不在有效期内："
            f"{parsed_cert['not_before'].isoformat()} 至 {parsed_cert['not_after'].isoformat()}"
        )
    return {
        "origin": _origin(origin_url),
        "spki_sha256": actual,
        "not_before": parsed_cert["not_before"].isoformat(),
        "not_after": parsed_cert["not_after"].isoformat(),
        "identity_mode": "explicit_origin_spki_pin",
    }


def pinned_origin(project: dict[str, Any]) -> tuple[str, str, str] | None:
    env = project.get("environment", {}) or {}
    configured = env.get("tls_spki_sha256")
    if not configured:
        return None
    app_url = str(env.get("app_url") or "").strip()
    origin = _origin(app_url)
    pin = normalize_spki_pin(str(configured))
    return app_url, origin, pin


def browser_launch_args(project: dict[str, Any]) -> list[str]:
    """Return exact-origin SPKI pin args and verify the current peer certificate."""
    config = pinned_origin(project)
    if config is None:
        return []
    _, origin, pin = config
    verify_pinned_tls(origin, pin)
    # The pin intentionally supplies explicit key identity for this one HTTPS origin.
    # No global --ignore-certificate-errors flag is ever emitted.
    return [
        "--no-proxy-server",
        f"--ignore-certificate-errors-spki-list={pin}",
    ]


def ensure_pinned_origin(project: dict[str, Any], final_url: str) -> None:
    config = pinned_origin(project)
    if config is None:
        return
    _, expected, _ = config
    try:
        actual = _origin(final_url)
    except GateError as exc:
        raise EnvironmentDriftError(f"固定校验启用时发生非 HTTPS 重定向：{final_url}") from exc
    if actual != expected:
        raise EnvironmentDriftError(
            f"固定校验启用时只允许留在同一 origin：批准 {expected}，实际 {actual}"
        )
