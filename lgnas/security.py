"""Credential encryption using Windows DPAPI (CryptProtectData)."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes

_ENTROPY = b"LGNasDrive-NC5-N2R5DD2-DPAPI-Salt-v1"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), buf)
    return blob, buf


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using the current Windows user's DPAPI key."""
    if not plaintext:
        return ""

    raw = plaintext.encode("utf-8")
    in_blob, _in_buf = _make_blob(raw)
    entropy_blob, _ent_buf = _make_blob(_ENTROPY)
    out_blob = _DATA_BLOB()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "LGNasDriveCredential",
        ctypes.byref(entropy_blob),
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI 암호화에 실패했습니다.")

    try:
        encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    finally:
        kernel32.LocalFree(out_blob.pbData)


def decrypt_secret(token: str) -> str:
    """Decrypt a DPAPI-protected string."""
    if not token:
        return ""
    if not token.startswith("dpapi:"):
        # Backward compatibility if plain string was ever supplied
        return token

    raw = base64.b64decode(token[6:].encode("ascii"))
    in_blob, _in_buf = _make_blob(raw)
    entropy_blob, _ent_buf = _make_blob(_ENTROPY)
    out_blob = _DATA_BLOB()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    )
    if not ok:
        return ""

    try:
        decrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return decrypted.decode("utf-8", errors="replace")
    finally:
        kernel32.LocalFree(out_blob.pbData)
