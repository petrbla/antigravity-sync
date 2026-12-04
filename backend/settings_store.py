"""Ukládání a načítání lokálního nastavení aplikace Antigravity Sync."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .paths import AntigravityPaths

DEFAULT_SETTINGS: dict[str, Any] = {
    "language": "cs",
    "active_transport": "git",
    "selected_ids": [],
    "saved_presets": {},
    "auto_remap_home": True,
    "path_mappings": [],
    "merge_mcp_on_import": True,
    "backups_keep_count": 15,
    "git": {
        "repo_dir": "",
        "remote_url": "",
        "branch": "main",
        "redact_secrets": True,
        "commit_message": "údržba: synchronizace konfigurace Antigravity",
    },
    "cloud": {
        "folder_path": "",
        "redact_secrets": False,
    },
    "package": {
        "encrypt": True,
        "redact_secrets": False,
    },
    "autosync": {
        "enabled": False,
        "transport": "cloud",       # "cloud" | "git"
        "mode": "bidirectional",    # "bidirectional" | "export_only" | "import_only"
        "interval_minutes": 15,
        "sync_on_startup": True,
    },
}


class SettingsStore:
    """Správce lokálního konfiguračního souboru v ~/.antigravity-sync/app_settings.json."""

    def __init__(self, paths: AntigravityPaths | None = None) -> None:
        self.paths = paths or AntigravityPaths.detect()
        self.file_path: Path = self.paths.sync_app_dir / "app_settings.json"

    def load(self) -> dict[str, Any]:
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        settings["git"]["repo_dir"] = str(self.paths.default_git_repo_dir)

        if self.file_path.exists():
            try:
                raw = json.loads(self.file_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._deep_merge(settings, raw)
            except Exception:
                pass
        return settings

    def save(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.load()
        self._deep_merge(current, updates)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.file_path)
        return current

    @staticmethod
    def _deep_merge(target: dict[str, Any], src: dict[str, Any]) -> None:
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(target.get(k), dict):
                SettingsStore._deep_merge(target[k], v)
            else:
                target[k] = copy.deepcopy(v)
