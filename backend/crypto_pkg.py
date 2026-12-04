"""Šifrování/dešifrování AES-256-GCM (.agysync) a bezpečná práce se ZIP archivy."""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import struct
import zipfile
from pathlib import Path

MAGIC = b"AGYSYNC1"
SALT_LEN = 16
NONCE_LEN = 12
TAG_LEN = 16
DEFAULT_ITERATIONS = 600_000

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _CryptoAESGCM

    HAS_CRYPTOGRAPHY = True
except Exception:
    _CryptoAESGCM = None
    HAS_CRYPTOGRAPHY = False


class CryptoError(Exception):
    """Chyba šifrování nebo neplatné heslo/poškozený balíček."""


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    if not password:
        raise CryptoError("Heslo pro šifrování nesmí být prázdné.")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)


# ---------------------------------------------------------------------------
# Windows CNG (bcrypt.dll) AES-256-GCM fallback (zero external dependencies)
# ---------------------------------------------------------------------------
class _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("dwInfoVersion", ctypes.c_ulong),
        ("pbNonce", ctypes.c_void_p),
        ("cbNonce", ctypes.c_ulong),
        ("pbAuthData", ctypes.c_void_p),
        ("cbAuthData", ctypes.c_ulong),
        ("pbTag", ctypes.c_void_p),
        ("cbTag", ctypes.c_ulong),
        ("pbMacContext", ctypes.c_void_p),
        ("cbMacContext", ctypes.c_ulong),
        ("cbAAD", ctypes.c_ulong),
        ("cbData", ctypes.c_ulonglong),
        ("dwFlags", ctypes.c_ulong),
    ]


def _win_cng_aes_gcm(key: bytes, nonce: bytes, data: bytes, aad: bytes, encrypt: bool) -> bytes:
    if os.name != "nt":
        raise CryptoError("Chybí knihovna 'cryptography' a Windows CNG není na tomto OS dostupné.")

    bcrypt = ctypes.windll.bcrypt
    BCRYPT_AES_ALGORITHM = "AES"
    BCRYPT_CHAINING_MODE = "ChainingMode"
    BCRYPT_CHAIN_MODE_GCM = "ChainingModeGCM"

    h_alg = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    try:
        status = bcrypt.BCryptOpenAlgorithmProvider(
            ctypes.byref(h_alg),
            ctypes.c_wchar_p(BCRYPT_AES_ALGORITHM),
            None,
            0,
        )
        if status != 0:
            raise CryptoError(f"BCryptOpenAlgorithmProvider selhalo (0x{status & 0xFFFFFFFF:08x}).")

        mode_buf = ctypes.create_unicode_buffer(BCRYPT_CHAIN_MODE_GCM)
        status = bcrypt.BCryptSetProperty(
            h_alg,
            ctypes.c_wchar_p(BCRYPT_CHAINING_MODE),
            ctypes.byref(mode_buf),
            ctypes.sizeof(mode_buf),
            0,
        )
        if status != 0:
            raise CryptoError(f"BCryptSetProperty(GCM) selhalo (0x{status & 0xFFFFFFFF:08x}).")

        key_buf = (ctypes.c_ubyte * len(key))(*key)
        status = bcrypt.BCryptGenerateSymmetricKey(
            h_alg,
            ctypes.byref(h_key),
            None,
            0,
            key_buf,
            len(key),
            0,
        )
        if status != 0:
            raise CryptoError(f"BCryptGenerateSymmetricKey selhalo (0x{status & 0xFFFFFFFF:08x}).")

        nonce_buf = (ctypes.c_ubyte * len(nonce))(*nonce)
        aad_buf = (ctypes.c_ubyte * len(aad))(*aad) if aad else None

        auth = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO()
        auth.cbSize = ctypes.sizeof(auth)
        auth.dwInfoVersion = 1
        auth.pbNonce = ctypes.addressof(nonce_buf)
        auth.cbNonce = len(nonce)
        if aad_buf is not None:
            auth.pbAuthData = ctypes.addressof(aad_buf)
            auth.cbAuthData = len(aad)

        cb_result = ctypes.c_ulong(0)

        if encrypt:
            tag_buf = (ctypes.c_ubyte * TAG_LEN)()
            auth.pbTag = ctypes.addressof(tag_buf)
            auth.cbTag = TAG_LEN

            in_len = len(data)
            in_buf = (ctypes.c_ubyte * max(1, in_len))(*data) if in_len else (ctypes.c_ubyte * 1)()
            out_buf = (ctypes.c_ubyte * max(1, in_len))()

            status = bcrypt.BCryptEncrypt(
                h_key,
                in_buf if in_len else None,
                in_len,
                ctypes.byref(auth),
                None,
                0,
                out_buf if in_len else None,
                in_len,
                ctypes.byref(cb_result),
                0,
            )
            if status != 0:
                raise CryptoError(f"BCryptEncrypt selhalo (0x{status & 0xFFFFFFFF:08x}).")
            return bytes(out_buf[: cb_result.value]) + bytes(tag_buf)
        else:
            if len(data) < TAG_LEN:
                raise CryptoError("Šifrovaný balíček je poškozený nebo neúplný.")
            ct = data[:-TAG_LEN]
            tag = data[-TAG_LEN:]
            tag_buf = (ctypes.c_ubyte * TAG_LEN)(*tag)
            auth.pbTag = ctypes.addressof(tag_buf)
            auth.cbTag = TAG_LEN

            in_len = len(ct)
            in_buf = (ctypes.c_ubyte * max(1, in_len))(*ct) if in_len else (ctypes.c_ubyte * 1)()
            out_buf = (ctypes.c_ubyte * max(1, in_len))()

            status = bcrypt.BCryptDecrypt(
                h_key,
                in_buf if in_len else None,
                in_len,
                ctypes.byref(auth),
                None,
                0,
                out_buf if in_len else None,
                in_len,
                ctypes.byref(cb_result),
                0,
            )
            if status != 0:
                raise CryptoError("Nesprávné heslo nebo poškozený zaheslovaný balíček.")
            return bytes(out_buf[: cb_result.value])
    finally:
        if h_key.value:
            bcrypt.BCryptDestroyKey(h_key)
        if h_alg.value:
            bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)


def encrypt_bytes(
    plaintext: bytes,
    password: str,
    *,
    iterations: int = DEFAULT_ITERATIONS,
    force_backend: str | None = None,
) -> bytes:
    """Zašifruje libovolná binární data pomocí AES-256-GCM + PBKDF2-HMAC-SHA256."""
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_key(password, salt, iterations)
    header = MAGIC + salt + struct.pack(">I", iterations) + nonce
    aad = header

    use_crypto = (force_backend == "cryptography") or (force_backend is None and HAS_CRYPTOGRAPHY)
    if use_crypto and _CryptoAESGCM is not None:
        ct_and_tag = _CryptoAESGCM(key).encrypt(nonce, plaintext, aad)
    else:
        ct_and_tag = _win_cng_aes_gcm(key, nonce, plaintext, aad, encrypt=True)

    return header + ct_and_tag


def decrypt_bytes(
    blob: bytes,
    password: str,
    *,
    force_backend: str | None = None,
) -> bytes:
    """Dešifruje .agysync balíček zašifrovaný pomocí encrypt_bytes."""
    header_len = len(MAGIC) + SALT_LEN + 4 + NONCE_LEN
    if len(blob) < header_len + TAG_LEN:
        raise CryptoError("Soubor není platný zaheslovaný balíček Antigravity Sync.")
    if blob[: len(MAGIC)] != MAGIC:
        raise CryptoError("Neznámá hlavička souboru (očekáván formát AGYSYNC1).")

    offset = len(MAGIC)
    salt = blob[offset : offset + SALT_LEN]
    offset += SALT_LEN
    (iterations,) = struct.unpack(">I", blob[offset : offset + 4])
    offset += 4
    nonce = blob[offset : offset + NONCE_LEN]
    offset += NONCE_LEN

    if iterations < 10_000 or iterations > 5_000_000:
        raise CryptoError("Neplatný parametr derivace klíče v hlavičce balíčku.")

    header = blob[:header_len]
    ct_and_tag = blob[header_len:]
    key = _derive_key(password, salt, iterations)

    use_crypto = (force_backend == "cryptography") or (force_backend is None and HAS_CRYPTOGRAPHY)
    if use_crypto and _CryptoAESGCM is not None:
        try:
            return _CryptoAESGCM(key).decrypt(nonce, ct_and_tag, header)
        except Exception as exc:
            raise CryptoError("Nesprávné heslo nebo poškozený zaheslovaný balíček.") from exc
    return _win_cng_aes_gcm(key, nonce, ct_and_tag, header, encrypt=False)


def is_encrypted_package(blob: bytes) -> bool:
    return len(blob) >= len(MAGIC) and blob[: len(MAGIC)] == MAGIC


def is_zip_archive(blob: bytes) -> bool:
    return len(blob) >= 4 and blob[:4] in (b"PK\x03\x04", b"PK\x05\x06")


def zip_directory_to_bytes(src_dir: Path) -> bytes:
    """Zabalí celou složku do ZIP archivu v paměti (komprese DEFLATE)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_file():
                arcname = file_path.relative_to(src_dir).as_posix()
                zf.write(file_path, arcname=arcname)
    return buf.getvalue()


def extract_zip_bytes(zip_bytes: bytes, dst_dir: Path) -> None:
    """Bezpečně rozbalí ZIP archiv s ochranou proti ZipSlip (path traversal)."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = dst_dir.resolve()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = (resolved_root / info.filename).resolve()
            try:
                target.relative_to(resolved_root)
            except ValueError as exc:
                raise CryptoError(f"Nebezpečná cesta v archivu: {info.filename}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
