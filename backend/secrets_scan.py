"""Detekce a volitelná redakce citlivých klíčů, hlaviček a tokenů."""

from __future__ import annotations

import copy
import re
from typing import Any

REDACTED_PLACEHOLDER = "__REDAKCE_DOPLNIT_NA_CILOVEM_PC__"

SENSITIVE_KEY_PATTERNS = (
    "authorization",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "x-api-key",
    "xc-token",
    "xc-auth",
    "secret",
    "password",
    "passwd",
    "pwd",
    "private_key",
    "privatekey",
    "client_secret",
    "access_token",
    "refresh_token",
    "cookie",
    "session_key",
    "webhook_secret",
)

SENSITIVE_VALUE_REGEXES = (
    re.compile(r"^\s*Bearer\s+\S{8,}", re.IGNORECASE),
    re.compile(r"^\s*Basic\s+[A-Za-z0-9+/=]{10,}", re.IGNORECASE),
    re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{15,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)


def _is_sensitive_key(key: str) -> bool:
    low = key.lower().strip()
    return any(tok in low for tok in SENSITIVE_KEY_PATTERNS)


def _is_env_ref(value: str) -> bool:
    """Proměnné prostředí typu ${MY_TOKEN} nebo $MY_TOKEN nepovažujeme za únik."""
    stripped = value.strip()
    return bool(re.match(r"^\$\{?[A-Za-z_][A-Za-z0-9_]*\}?$", stripped))


def _is_sensitive_value(value: str) -> bool:
    if not value or value == REDACTED_PLACEHOLDER or _is_env_ref(value):
        return False
    return any(rx.search(value) for rx in SENSITIVE_VALUE_REGEXES)


def scan_dict_for_secrets(obj: Any, prefix: str = "") -> list[str]:
    """Vrátí seznam cest ke klíčům, které pravděpodobně obsahují citlivé údaje."""
    findings: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, str):
                if v and v != REDACTED_PLACEHOLDER and not _is_env_ref(v):
                    if _is_sensitive_key(str(k)) or _is_sensitive_value(v):
                        findings.append(path)
            elif isinstance(v, (dict, list)):
                findings.extend(scan_dict_for_secrets(v, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            path = f"{prefix}[{idx}]"
            if isinstance(item, str) and _is_sensitive_value(item):
                findings.append(path)
            elif isinstance(item, (dict, list)):
                findings.extend(scan_dict_for_secrets(item, path))
    return findings


def redact_dict_secrets(obj: Any) -> Any:
    """Vrátí hlubokou kopii objektu s nahrazenými citlivými hodnotami."""
    cloned = copy.deepcopy(obj)

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            for k, v in list(node.items()):
                if isinstance(v, str):
                    if v and v != REDACTED_PLACEHOLDER and not _is_env_ref(v):
                        if _is_sensitive_key(str(k)) or _is_sensitive_value(v):
                            node[k] = REDACTED_PLACEHOLDER
                elif isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(node, list):
            for i, item in enumerate(node):
                if isinstance(item, str) and _is_sensitive_value(item):
                    node[i] = REDACTED_PLACEHOLDER
                elif isinstance(item, (dict, list)):
                    _walk(item)
        return node

    return _walk(cloned)


def scan_text_for_secrets(text: str) -> list[str]:
    """Zkontroluje obyčejný text (např. SKILL.md nebo skript) na známé vzory tokenů."""
    hits: list[str] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if _is_sensitive_value(line):
            hits.append(f"řádek {idx}")
            if len(hits) >= 5:
                break
    return hits
