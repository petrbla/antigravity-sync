"""Detekce cest, běžících procesů a cloudových složek pro Antigravity na Windows."""

from __future__ import annotations

import getpass
import os
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AntigravityPaths:
    """Sjednocená mapa všech konfiguračních a datových cest Antigravity."""

    home: Path
    appdata: Path
    localappdata: Path

    @classmethod
    def detect(
        cls,
        home: Path | None = None,
        appdata: Path | None = None,
        localappdata: Path | None = None,
    ) -> "AntigravityPaths":
        resolved_home = Path(home) if home else Path.home()
        resolved_appdata = (
            Path(appdata)
            if appdata
            else Path(os.environ.get("APPDATA", str(resolved_home / "AppData" / "Roaming")))
        )
        resolved_local = (
            Path(localappdata)
            if localappdata
            else Path(os.environ.get("LOCALAPPDATA", str(resolved_home / "AppData" / "Local")))
        )
        return cls(home=resolved_home, appdata=resolved_appdata, localappdata=resolved_local)

    # Sdílené jádro (.gemini)
    @property
    def gemini_root(self) -> Path:
        return self.home / ".gemini"

    @property
    def config_dir(self) -> Path:
        return self.gemini_root / "config"

    # Antigravity Desktop 2.0
    @property
    def desktop_dir(self) -> Path:
        return self.gemini_root / "antigravity"

    # Antigravity IDE (agentní vrstva + VS Code User vrstva + rozšíření)
    @property
    def ide_gemini_dir(self) -> Path:
        return self.gemini_root / "antigravity-ide"

    @property
    def ide_user_dir(self) -> Path:
        return self.appdata / "Antigravity IDE" / "User"

    @property
    def ide_legacy_user_dir(self) -> Path:
        return self.appdata / "Antigravity" / "User"

    @property
    def ide_ext_root(self) -> Path:
        return self.home / ".antigravity"

    # Antigravity CLI
    @property
    def cli_dir(self) -> Path:
        return self.gemini_root / "antigravity-cli"

    # Lokální úložiště naší sync aplikace (zálohy, nastavení, výchozí git repo)
    @property
    def sync_app_dir(self) -> Path:
        return self.home / ".antigravity-sync"

    @property
    def backups_dir(self) -> Path:
        return self.sync_app_dir / "backups"

    @property
    def default_git_repo_dir(self) -> Path:
        return self.sync_app_dir / "git-repo"

    def surface_summary(self) -> dict[str, dict[str, Any]]:
        return {
            "core": {
                "label": "Sdílené jádro (~/.gemini/config)",
                "path": str(self.config_dir),
                "exists": self.config_dir.exists(),
            },
            "desktop": {
                "label": "Antigravity Desktop 2.0",
                "path": str(self.desktop_dir),
                "exists": self.desktop_dir.exists(),
            },
            "ide": {
                "label": "Antigravity IDE",
                "path": str(self.ide_user_dir),
                "exists": self.ide_user_dir.exists() or self.ide_ext_root.exists(),
            },
            "cli": {
                "label": "Antigravity CLI",
                "path": str(self.cli_dir),
                "exists": self.cli_dir.exists(),
            },
        }


def detect_cloud_folders(home: Path | None = None) -> list[dict[str, str]]:
    """Vyhledá běžné cloudové složky (OneDrive, Google Drive, Dropbox) na tomto PC."""
    root = Path(home) if home else Path.home()
    candidates: list[tuple[str, Path]] = []

    for env_key, label in [
        ("OneDrive", "OneDrive"),
        ("OneDriveConsumer", "OneDrive (osobní)"),
        ("OneDriveCommercial", "OneDrive (pracovní)"),
    ]:
        val = os.environ.get(env_key)
        if val:
            candidates.append((label, Path(val)))

    if root.exists():
        for entry in sorted(root.iterdir()):
            if not entry.is_dir():
                continue
            low = entry.name.lower()
            if low.startswith("onedrive"):
                candidates.append((entry.name, entry))
            elif low in ("google drive", "googledrive", "my drive", "můj disk"):
                candidates.append((f"Google Drive ({entry.name})", entry))
            elif low == "dropbox":
                candidates.append(("Dropbox", entry))

    # Google Drive pro počítače často mapuje libovolné písmeno disku (např. G:\ nebo P:\Můj disk)
    if os.name == "nt":
        import string
        for letter in string.ascii_uppercase:
            if letter in ("A", "B", "C"):
                continue
            for sub in ("Můj disk", "My Drive"):
                p = Path(f"{letter}:\\{sub}")
                try:
                    if p.exists() and p.is_dir():
                        candidates.append((f"Google Drive ({p})", p))
                except OSError:
                    pass

    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for label, path in candidates:
        try:
            resolved = str(path.resolve())
        except OSError:
            resolved = str(path)
        key = resolved.lower()
        if key not in seen and path.exists():
            seen.add(key)
            suggested = str(path / "AntigravitySync")
            result.append({"label": label, "root": resolved, "suggested": suggested})
    return result


def detect_running_antigravity() -> list[str]:
    """Zjistí, zda právě běží procesy Antigravity (důležité před importem SQLite databází)."""
    target_tokens = ("antigravity", "language_server", "agy.exe")
    found: set[str] = set()
    try:
        if os.name == "nt":
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH"],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in out.splitlines():
                line = line.strip()
                if not line.startswith('"'):
                    continue
                proc = line.split('"', 2)[1]
                low = proc.lower()
                if any(tok in low for tok in target_tokens):
                    found.add(proc)
        else:
            out = subprocess.check_output(["ps", "-A", "-o", "comm="], text=True, timeout=5)
            for line in out.splitlines():
                proc = line.strip()
                low = proc.lower()
                if any(tok in low for tok in target_tokens):
                    found.add(proc)
    except Exception:
        return []
    return sorted(found)


def find_antigravity_ide_cli(paths: AntigravityPaths | None = None) -> str | None:
    """Pokusí se najít CLI binárku Antigravity IDE pro automatickou instalaci rozšíření."""
    for name in ("antigravity.cmd", "antigravity", "antigravity-ide.cmd", "antigravity-ide"):
        hit = shutil.which(name)
        if hit:
            return hit

    p = paths or AntigravityPaths.detect()
    candidates = [
        p.localappdata / "Programs" / "Antigravity" / "bin" / "antigravity.cmd",
        p.localappdata / "Programs" / "Antigravity IDE" / "bin" / "antigravity.cmd",
        p.localappdata / "antigravity" / "bin" / "antigravity.cmd",
        p.appdata / "Antigravity IDE" / "bin" / "antigravity.cmd",
        Path("C:/Program Files/Antigravity/bin/antigravity.cmd"),
        Path("C:/Program Files/Antigravity IDE/bin/antigravity.cmd"),
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return None


def get_machine_info(paths: AntigravityPaths | None = None) -> dict[str, Any]:
    """Vrátí základní diagnostiku tohoto počítače."""
    p = paths or AntigravityPaths.detect()
    git_bin = shutil.which("git")
    git_version = None
    if git_bin:
        try:
            git_version = subprocess.check_output(
                [git_bin, "--version"],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).strip()
        except Exception:
            git_version = "dostupný"

    return {
        "hostname": socket.gethostname(),
        "username": getpass.getuser(),
        "home": str(p.home),
        "os": f"{platform.system()} {platform.release()}",
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "git_available": bool(git_bin),
        "git_version": git_version,
        "ide_cli": find_antigravity_ide_cli(p),
        "running_processes": detect_running_antigravity(),
        "surfaces": p.surface_summary(),
        "cloud_folders": detect_cloud_folders(p.home),
    }
