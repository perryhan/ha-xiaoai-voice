"""小米云签名与加密（纯标准库，无第三方依赖）。

算法来源：micloud/miutils.py（社区实现的忠实复刻）
  - gen_nonce / signed_nonce / gen_enc_signature / generate_enc_params / rc4
  版权与 MIT 许可全文见同目录的 THIRD_PARTY_NOTICES.md。
MIoT 接口要求：参数整体 RC4 加密，且 RC4 密钥流先丢弃 1024 字节。
"""

from __future__ import annotations

import base64
import hashlib
import random
import time
from urllib.parse import urlparse

__all__ = [
    "gen_nonce",
    "signed_nonce",
    "gen_enc_signature",
    "generate_enc_params",
    "encrypt_rc4",
    "decrypt_rc4",
]


def gen_nonce() -> str:
    """生成 12 字节随机数（前 8 字节随机 + 后 4 字节为分钟时间戳）。"""
    millis = int(round(time.time() * 1000))
    raw = (random.getrandbits(64) - 2**63).to_bytes(8, "big", signed=True)
    part2 = int(millis / 60000)
    raw += part2.to_bytes((part2.bit_length() + 7) // 8, "big")
    return base64.b64encode(raw).decode("utf-8")


def signed_nonce(ssecurity: str, nonce: str) -> str:
    digest = hashlib.sha256()
    digest.update(base64.b64decode(ssecurity))
    digest.update(base64.b64decode(nonce))
    return base64.b64encode(digest.digest()).decode("utf-8")


def _rc4_keystream(key: bytes, length: int) -> bytes:
    """标准 RC4：key 为原始字节（调用方已把 base64 解开）。"""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray()
    i = j = 0
    for _ in range(length):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out.append(s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


def _rc4(password_b64: str, payload: bytes) -> bytes:
    key = base64.b64decode(password_b64)
    # 与 micloud 一致：先丢弃 1024 字节密钥流
    stream = _rc4_keystream(key, 1024 + len(payload))
    body = stream[1024:]
    return bytes(a ^ b for a, b in zip(payload, body))


def encrypt_rc4(password_b64: str, payload: str) -> str:
    return base64.b64encode(_rc4(password_b64, payload.encode())).decode()


def decrypt_rc4(password_b64: str, payload: str) -> str:
    return _rc4(password_b64, base64.b64decode(payload)).decode("utf-8", "replace")


def gen_enc_signature(url: str, method: str, signed_nonce_: str, params: dict) -> str:
    """拼串 sha1 签名（url 只取路径部分，并把 /app/ 换成 /）。"""
    path = urlparse(url).path.replace("/app/", "/")
    parts = [str(method).upper(), path]
    for key, value in params.items():
        parts.append(f"{key}={value}")
    parts.append(signed_nonce_)
    joined = "&".join(parts)
    return base64.b64encode(hashlib.sha1(joined.encode()).digest()).decode()


def generate_enc_params(
    url: str, method: str, signed_nonce_: str, nonce: str, params: dict, ssecurity: str
) -> dict:
    """返回可直接以 form 表单 POST 的加密参数。"""
    out = dict(params)
    out["rc4_hash__"] = gen_enc_signature(url, method, signed_nonce_, out)
    for key, value in list(out.items()):
        out[key] = encrypt_rc4(signed_nonce_, value)
    out.update(
        {
            "signature": gen_enc_signature(url, method, signed_nonce_, out),
            "ssecurity": ssecurity,
            "_nonce": nonce,
        }
    )
    return out


def response_decrypt(password_b64: str, text: str) -> str:
    """解密 MIoT 响应体（使用同一 signed_nonce 作为 RC4 key）。"""
    return decrypt_rc4(password_b64, text)


def path_of(url: str) -> str:
    return urlparse(url).path
