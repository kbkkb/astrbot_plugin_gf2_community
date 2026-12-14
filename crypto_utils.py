# -*- coding: utf-8 -*-
"""少前2官方社区登录加密工具。

与官网前端（gf2-bbs.exiliumgf.com）保持一致：
1. 密码先计算标准 32 位小写 MD5；
2. 账号与密码哈希分别使用 AES-128-CBC（Key == IV，PKCS7 填充）加密；
3. 输出 URL-safe Base64（'+' -> '-', '/' -> '_', 去除末尾 '='）。

内置纯 Python FIPS-197 AES-128-CBC 实现，避免在部分环境安装 pycryptodome 失败；
若环境已安装 pycryptodome，则自动优先使用原生扩展加速。
"""

from __future__ import annotations

import base64
import hashlib

DEFAULT_ENCRYPTION_KEY = "a86a86^oH$04r6A1"

# --- FIPS-197 AES-128 常量表 ---
_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if (a & 0x80) else (a << 1)


def _expand_key_128(key: bytes) -> list[bytes]:
    if len(key) != 16:
        raise ValueError(f"AES-128 key must be 16 bytes, got {len(key)}")
    words = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(words[i - 1])
        if i % 4 == 0:
            temp = [_SBOX[b] for b in temp[1:] + temp[:1]]
            temp[0] ^= _RCON[(i // 4) - 1]
        words.append([words[i - 4][j] ^ temp[j] for j in range(4)])
    return [
        bytes(words[r * 4] + words[r * 4 + 1] + words[r * 4 + 2] + words[r * 4 + 3])
        for r in range(11)
    ]


def _aes128_encrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    state = [block[i] ^ round_keys[0][i] for i in range(16)]

    for rnd in range(1, 11):
        # SubBytes
        state = [_SBOX[b] for b in state]

        # ShiftRows (column-major layout: index = col * 4 + row)
        state = [
            state[0],  state[5],  state[10], state[15],
            state[4],  state[9],  state[14], state[3],
            state[8],  state[13], state[2],  state[7],
            state[12], state[1],  state[6],  state[11],
        ]

        # MixColumns (skipped on final round)
        if rnd < 10:
            mixed = [0] * 16
            for col in range(4):
                c = col * 4
                s0, s1, s2, s3 = state[c], state[c + 1], state[c + 2], state[c + 3]
                t = s0 ^ s1 ^ s2 ^ s3
                mixed[c]     = s0 ^ t ^ _xtime(s0 ^ s1)
                mixed[c + 1] = s1 ^ t ^ _xtime(s1 ^ s2)
                mixed[c + 2] = s2 ^ t ^ _xtime(s2 ^ s3)
                mixed[c + 3] = s3 ^ t ^ _xtime(s3 ^ s0)
            state = mixed

        # AddRoundKey
        rk = round_keys[rnd]
        state = [state[i] ^ rk[i] for i in range(16)]

    return bytes(state)


def _pkcs7_pad(data: bytes, block_size: int = 16) -> bytes:
    pad_len = block_size - (len(data) % block_size)
    return data + bytes([pad_len] * pad_len)


def _aes_cbc_encrypt_pure(plaintext: bytes, key: bytes, iv: bytes) -> bytes:
    padded = _pkcs7_pad(plaintext, 16)
    round_keys = _expand_key_128(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(padded), 16):
        block = bytes(padded[i + j] ^ prev[j] for j in range(16))
        enc = _aes128_encrypt_block(block, round_keys)
        out.extend(enc)
        prev = enc
    return bytes(out)


def encrypt_field(text: str, key: str = DEFAULT_ENCRYPTION_KEY) -> str:
    """使用与少前2官网一致的 AES-128-CBC + URL-safe Base64 加密字段。"""
    key_bytes = key.encode("utf-8")
    raw_bytes = text.encode("utf-8")

    try:
        from Crypto.Cipher import AES  # type: ignore
        from Crypto.Util.Padding import pad  # type: ignore

        cipher = AES.new(key_bytes, AES.MODE_CBC, key_bytes)
        encrypted = cipher.encrypt(pad(raw_bytes, AES.block_size))
    except ImportError:
        encrypted = _aes_cbc_encrypt_pure(raw_bytes, key_bytes, key_bytes)

    b64 = base64.b64encode(encrypted).decode("ascii")
    return b64.replace("+", "-").replace("/", "_").rstrip("=")


def hash_password_md5(password: str) -> str:
    """按官网登录流程，先对明文密码做 32 位小写 MD5。"""
    return hashlib.md5(password.encode("utf-8")).hexdigest()


def detect_login_source(account: str) -> str:
    """根据账号格式返回官网所需的 source 字段（mail / phone）。"""
    return "mail" if "@" in account else "phone"


def mask_secret(value: str, visible: int = 4) -> str:
    """用于日志脱敏，避免泄露完整 Token 或账号。"""
    if not value:
        return ""
    if len(value) <= visible * 2:
        return "*" * len(value)
    return f"{value[:visible]}...{value[-visible:]}"
