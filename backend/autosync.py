"""Automatická 3-way synchronizace na pozadí, plánovač a Windows autostart."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .discovery import discover_all
from .paths import AntigravityPaths, detect_running_antigravity, get_machine_info
from .settings_store import SettingsStore
from .sync_engine import export_items_to_dir, import_items_from_dir, inspect_bundle_dir
from .transports import _run_git, git_init_or_clone

APP_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Windows Autostart (bez práv správce – Startup složka aktuálního uživatele)
# ---------------------------------------------------------------------------
def _windows_startup_vbs_path(paths: AntigravityPaths | None = None) -> Path:
    p = paths or AntigravityPaths.detect()
    return p.appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "AntigravitySync.vbs"


def _find_pythonw() -> str:
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    if pw.exists():
        return str(pw)
    found = shutil.which("pythonw")
    return found or str(exe)


def is_windows_autostart_enabled(paths: AntigravityPaths | None = None) -> bool:
    return _windows_startup_vbs_path(paths).exists()


def set_windows_autostart(
    enabled: bool,
    paths: AntigravityPaths | None = None,
    lang: str = "cs",
) -> dict[str, Any]:
    vbs_path = _windows_startup_vbs_path(paths)
    is_en = str(lang).lower().startswith("en")
    if not enabled:
        if vbs_path.exists():
            vbs_path.unlink(missing_ok=True)
        return {
            "ok": True,
            "enabled": False,
            "path": str(vbs_path),
            "message": (
                "Windows startup autolaunch has been disabled."
                if is_en
                else "Automatické spouštění po startu Windows bylo vypnuto."
            ),
        }

    vbs_path.parent.mkdir(parents=True, exist_ok=True)
    pyw = _find_pythonw().replace('"', '""')
    app_py = str(APP_ROOT / "app.py").replace('"', '""')
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.CurrentDirectory = "{str(APP_ROOT).replace(chr(34), chr(34)*2)}"\n'
        f'WshShell.Run """{pyw}"" ""{app_py}"" --no-browser", 0, False\n'
    )
    vbs_path.write_text(vbs_content, encoding="utf-8")
    return {
        "ok": True,
        "enabled": True,
        "path": str(vbs_path),
        "message": (
            "Antigravity Sync will now start silently in the background on Windows login."
            if is_en
            else "Antigravity Sync se bude spouštět tiše na pozadí po přihlášení do Windows."
        ),
    }


# ---------------------------------------------------------------------------
# Uložený stav posledního 3-way syncu a historie běhů
# ---------------------------------------------------------------------------
class SyncStateStore:
    def __init__(self, paths: AntigravityPaths) -> None:
        self.state_file = paths.sync_app_dir / "last_sync_state.json"
        self.log_file = paths.sync_app_dir / "autosync_log.json"

    def load_hashes(self, scope_key: str) -> dict[str, str]:
        if not self.state_file.exists():
            return {}
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            val = data.get(scope_key)
            return dict(val) if isinstance(val, dict) else {}
        except Exception:
            return {}

    def save_hashes(self, scope_key: str, hashes: dict[str, str]) -> None:
        all_data: dict[str, Any] = {}
        if self.state_file.exists():
            try:
                loaded = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    all_data = loaded
            except Exception:
                pass
        all_data[scope_key] = hashes
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(all_data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def load_logs(self) -> list[dict[str, Any]]:
        if not self.log_file.exists():
            return []
        try:
            data = json.loads(self.log_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def append_log(self, entry: dict[str, Any], keep: int = 40) -> None:
        logs = self.load_logs()
        logs.insert(0, entry)
        logs = logs[:keep]
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.log_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.log_file)


# ---------------------------------------------------------------------------
# Jednorázový cyklus chytré 3-way synchronizace
# ---------------------------------------------------------------------------
def run_autosync_cycle(
    paths: AntigravityPaths,
    settings: dict[str, Any],
    *,
    trigger: str = "manual",
) -> dict[str, Any]:
    """Provede jeden bezpečný cyklus automatické synchronizace (obousměrné / export / import)."""
    started_at = datetime.now(timezone.utc).isoformat()
    auto_cfg = settings.get("autosync") or {}
    transport = auto_cfg.get("transport") or "cloud"
    mode = auto_cfg.get("mode") or "bidirectional"
    is_en = str(settings.get("language") or "cs").lower().startswith("en")

    selected_ids: list[str] = list(settings.get("selected_ids") or [])
    local_inv = discover_all(paths)
    local_by_id = {it["id"]: it for it in local_inv["items"]}

    # Pokud uživatel ještě neuložil žádný výběr, použijeme výchozí bezpečný výběr
    if not selected_ids:
        selected_ids = [it["id"] for it in local_inv["items"] if it.get("default_selected")]

    state_store = SyncStateStore(paths)
    logs: list[str] = []
    warnings: list[str] = []

    # 1. Určit cílovou složku přenosu (Cloud nebo Git) a případně udělat git pull
    if transport == "git":
        git_cfg = settings.get("git") or {}
        target_dir = Path(git_cfg.get("repo_dir") or str(paths.default_git_repo_dir))
        remote_url = (git_cfg.get("remote_url") or "").strip()
        branch = (git_cfg.get("branch") or "main").strip()
        redact = bool(git_cfg.get("redact_secrets", True))
        scope_key = f"git:{target_dir.resolve() if target_dir.exists() else target_dir}"

        init_res = git_init_or_clone(target_dir, remote_url=remote_url, branch=branch)
        if not init_res.get("ok"):
            return _finish_log(
                state_store,
                started_at,
                trigger,
                transport,
                mode,
                ok=False,
                message=init_res.get("message", "Git init selhal."),
                logs=logs,
                warnings=warnings,
            )

        # Pull z origin, pokud existuje
        rc_r, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd=target_dir)
        if rc_r == 0 and rem_out:
            rc_b, cur_b, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=target_dir)
            use_branch = cur_b if (rc_b == 0 and cur_b and cur_b != "HEAD") else branch
            rc_p, out_p, err_p = _run_git(["pull", "--ff-only", "origin", use_branch], cwd=target_dir, timeout=60)
            if rc_p == 0:
                logs.append(f"Git pull: {out_p or 'aktuální'}")
            else:
                # Pokud remote větev ještě neexistuje (prázdný nový repozitář), nevadí pro první export
                if "couldn't find remote ref" not in (err_p or "").lower():
                    warnings.append(f"Git pull hlásí: {err_p or out_p}")
    else:
        cloud_cfg = settings.get("cloud") or {}
        folder_str = (cloud_cfg.get("folder_path") or "").strip()
        if not folder_str:
            return _finish_log(
                state_store,
                started_at,
                trigger,
                transport,
                mode,
                ok=False,
                message=(
                    "No cloud folder path configured. Please set it in the Cloud Folder tab."
                    if is_en
                    else "Není nastavena cesta ke cloudové složce. Nastav ji prosím v záložce Cloud složka."
                ),
                logs=logs,
                warnings=warnings,
            )
        target_dir = Path(folder_str)
        target_dir.mkdir(parents=True, exist_ok=True)
        redact = bool(cloud_cfg.get("redact_secrets", False))
        scope_key = f"cloud:{target_dir.resolve()}"

    # 2. Načíst vzdálený stav (pokud už existuje manifest.json)
    remote_by_id: dict[str, dict[str, Any]] = {}
    if (target_dir / "manifest.json").exists():
        try:
            insp = inspect_bundle_dir(paths, target_dir)
            remote_by_id = {it["id"]: it for it in (insp.get("items") or [])}
        except Exception as exc:
            warnings.append(f"Nepodařilo se přečíst vzdálený manifest: {exc}")

    base_hashes = state_store.load_hashes(scope_key)
    selected_set = set(selected_ids)

    # 3. Rozhodnout pro každou položku pomocí 3-way porovnání (Base vs Local vs Remote)
    to_export: list[str] = []
    to_import: list[str] = []
    deferred_convs: list[str] = []
    unchanged_count = 0
    conflicts_resolved = 0

    running_procs = detect_running_antigravity()
    all_candidate_ids = sorted(selected_set | set(remote_by_id.keys()))

    for item_id in all_candidate_ids:
        l_item = local_by_id.get(item_id)
        r_item = remote_by_id.get(item_id)
        l_hash = l_item.get("hash") if l_item else None
        r_hash = r_item.get("hash") if r_item else None
        b_hash = base_hashes.get(item_id)

        # Položka není vybraná lokálně ani neexistuje vzdáleně -> přeskočit
        if l_item is None and r_item is None:
            continue

        # Pokud je shodná, jen ji zapamatujeme do base_hashes
        if l_hash is not None and l_hash == r_hash:
            unchanged_count += 1
            base_hashes[item_id] = l_hash
            continue

        decision = None  # "export" | "import" | None

        if mode == "export_only":
            if item_id in selected_set and l_item is not None and l_hash != r_hash:
                decision = "export"
        elif mode == "import_only":
            if r_item is not None and l_hash != r_hash:
                decision = "import"
        else:
            # Obousměrný chytrý 3-way režim
            if l_item is not None and r_item is None:
                if item_id in selected_set:
                    decision = "export"
            elif l_item is None and r_item is not None:
                # Nová položka z druhého PC -> stáhnout (pokud to není citlivý OAuth soubor)
                if r_item.get("risk") != "sensitive":
                    decision = "import"
            elif l_item is not None and r_item is not None:
                if l_hash == b_hash and r_hash != b_hash:
                    decision = "import"
                elif r_hash == b_hash and l_hash != b_hash:
                    if item_id in selected_set:
                        decision = "export"
                else:
                    # Obě strany změněné (nebo první synchronizace) -> vyhrává novější mtime
                    conflicts_resolved += 1
                    l_mt = float(l_item.get("mtime") or 0)
                    r_mt = float(r_item.get("mtime") or 0)
                    if r_mt > l_mt:
                        decision = "import"
                    elif item_id in selected_set:
                        decision = "export"

        if decision == "import":
            if r_item and r_item.get("kind") == "conversation" and running_procs:
                deferred_convs.append(item_id)
            else:
                to_import.append(item_id)
        elif decision == "export":
            to_export.append(item_id)

    imported_count = 0
    exported_count = 0
    backup_id = None

    # 4. Provedení importů (nejprve stáhneme novinky z druhého PC)
    if to_import:
        imp_res = import_items_from_dir(
            paths,
            target_dir,
            to_import,
            merge_mcp=bool(settings.get("merge_mcp_on_import", True)),
            auto_remap_home=bool(settings.get("auto_remap_home", True)),
            custom_mappings=settings.get("path_mappings") or [],
            allow_while_running=False,
            backups_keep_count=int(settings.get("backups_keep_count", 15)),
            backup_label=f"autosync_{transport}",
        )
        if imp_res.get("ok"):
            imported_count = int(imp_res.get("imported_count") or 0)
            backup_id = imp_res.get("backup_id")
            logs.append(f"Automaticky importováno {imported_count} položek (záloha: {backup_id}).")
            # Znovu naskenovat lokální hashe pro čerstvě importované položky
            fresh_local = {it["id"]: it for it in discover_all(paths)["items"]}
            for iid in imp_res.get("imported_ids") or []:
                if iid in remote_by_id and remote_by_id[iid].get("hash"):
                    base_hashes[iid] = remote_by_id[iid]["hash"]
                elif iid in fresh_local and fresh_local[iid].get("hash"):
                    base_hashes[iid] = fresh_local[iid]["hash"]
        else:
            warnings.append(imp_res.get("message") or f"Import hlásil chyby: {imp_res.get('errors')}")

    if deferred_convs:
        warnings.append(
            f"{len(deferred_convs)} novějších konverzací bylo odloženo, protože Antigravity právě běží "
            f"({', '.join(running_procs)}). Naimportují se automaticky, jakmile Antigravity zavřeš."
        )

    # 5. Provedení exportů (částečný merge do manifestu, abychom nesmazali odložené položky z druhého PC!)
    if to_export:
        exp_res = export_items_to_dir(
            paths,
            target_dir,
            to_export,
            redact_secrets=redact,
            clean_payloads=False,
        )
        exported_count = int(exp_res.get("exported_count") or 0)
        warnings.extend(exp_res.get("warnings") or [])
        logs.append(f"Automaticky exportováno {exported_count} položek.")
        for iid in to_export:
            m_it = (exp_res.get("manifest", {}).get("items") or {}).get(iid)
            if m_it and m_it.get("hash"):
                base_hashes[iid] = m_it["hash"]

        # Pokud je transport Git, udělat commit + push
        if transport == "git":
            git_cfg = settings.get("git") or {}
            branch = (git_cfg.get("branch") or "main").strip()
            _run_git(["add", "-A"], cwd=target_dir)
            rc_s, st_out, _ = _run_git(["status", "--porcelain"], cwd=target_dir)
            if rc_s == 0 and st_out.strip():
                host = get_machine_info(paths)["hostname"]
                msg = f"údržba: automatická synchronizace Antigravity ({host})"
                rc_c, _, err_c = _run_git(["commit", "-m", msg], cwd=target_dir)
                if rc_c != 0 and ("user.name" in err_c or "user.email" in err_c):
                    _run_git(["config", "user.name", "Antigravity Sync"], cwd=target_dir)
                    _run_git(["config", "user.email", "antigravity-sync@local"], cwd=target_dir)
                    rc_c, _, err_c = _run_git(["commit", "-m", msg], cwd=target_dir)
                if rc_c == 0:
                    logs.append(f"Git commit: {msg}")
                    rc_r, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd=target_dir)
                    if rc_r == 0 and rem_out:
                        rc_b, cur_b, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=target_dir)
                        use_branch = cur_b if (rc_b == 0 and cur_b and cur_b != "HEAD") else branch
                        rc_p, out_p, err_p = _run_git(
                            ["push", "-u", "origin", use_branch], cwd=target_dir, timeout=90
                        )
                        if rc_p == 0:
                            logs.append(f"Git push na origin/{use_branch} úspěšný.")
                        else:
                            warnings.append(f"Git push selhal: {err_p or out_p}")
                else:
                    warnings.append(f"Git commit selhal: {err_c}")

    state_store.save_hashes(scope_key, base_hashes)

    if imported_count == 0 and exported_count == 0 and not deferred_convs:
        summary_msg = (
            f"Everything is up to date ({unchanged_count} unchanged items)."
            if is_en
            else f"Vše je aktuální ({unchanged_count} shodných položek)."
        )
    else:
        parts = []
        if exported_count:
            parts.append(f"exported {exported_count}" if is_en else f"odesláno {exported_count}")
        if imported_count:
            parts.append(f"imported {imported_count}" if is_en else f"staženo {imported_count}")
        if deferred_convs:
            parts.append(f"deferred {len(deferred_convs)} chats" if is_en else f"odloženo {len(deferred_convs)} chatů")
        summary_msg = ("Done: " if is_en else "Hotovo: ") + ", ".join(parts) + "."

    return _finish_log(
        state_store,
        started_at,
        trigger,
        transport,
        mode,
        ok=True,
        message=summary_msg,
        exported_count=exported_count,
        imported_count=imported_count,
        deferred_count=len(deferred_convs),
        unchanged_count=unchanged_count,
        conflicts_resolved=conflicts_resolved,
        backup_id=backup_id,
        logs=logs,
        warnings=warnings,
    )


def _finish_log(
    store: SyncStateStore,
    started_at: str,
    trigger: str,
    transport: str,
    mode: str,
    *,
    ok: bool,
    message: str,
    exported_count: int = 0,
    imported_count: int = 0,
    deferred_count: int = 0,
    unchanged_count: int = 0,
    conflicts_resolved: int = 0,
    backup_id: str | None = None,
    logs: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    entry = {
        "timestamp": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "trigger": trigger,
        "transport": transport,
        "mode": mode,
        "ok": ok,
        "message": message,
        "exported_count": exported_count,
        "imported_count": imported_count,
        "deferred_count": deferred_count,
        "unchanged_count": unchanged_count,
        "conflicts_resolved": conflicts_resolved,
        "backup_id": backup_id,
        "logs": logs or [],
        "warnings": warnings or [],
    }
    store.append_log(entry)
    return entry


# ---------------------------------------------------------------------------
# Plánovač na pozadí (daemon vlákno v rámci app.py)
# ---------------------------------------------------------------------------
class AutoSyncScheduler:
    def __init__(self, paths: AntigravityPaths, settings_store: SettingsStore) -> None:
        self.paths = paths
        self.settings_store = settings_store
        self.state_store = SyncStateStore(paths)
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._running_now = False
        self._next_run_ts: float | None = None
        self._last_result: dict[str, Any] | None = None

        logs = self.state_store.load_logs()
        if logs:
            self._last_result = logs[0]

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="AutoSyncScheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def notify_config_changed(self) -> None:
        self._wake_event.set()

    def run_now(self, trigger: str = "manual") -> dict[str, Any]:
        with self._run_lock:
            self._running_now = True
            try:
                settings = self.settings_store.load()
                res = run_autosync_cycle(self.paths, settings, trigger=trigger)
                self._last_result = res
                return res
            finally:
                self._running_now = False

    def status(self) -> dict[str, Any]:
        settings = self.settings_store.load()
        cfg = settings.get("autosync") or {}
        next_iso = (
            datetime.fromtimestamp(self._next_run_ts, tz=timezone.utc).isoformat()
            if (self._next_run_ts and cfg.get("enabled"))
            else None
        )
        return {
            "enabled": bool(cfg.get("enabled", False)),
            "transport": cfg.get("transport", "cloud"),
            "mode": cfg.get("mode", "bidirectional"),
            "interval_minutes": int(cfg.get("interval_minutes", 15)),
            "sync_on_startup": bool(cfg.get("sync_on_startup", True)),
            "running_now": self._running_now,
            "next_run_at": next_iso,
            "last_result": self._last_result,
            "windows_autostart": is_windows_autostart_enabled(self.paths),
            "logs": self.state_store.load_logs()[:20],
        }

    def _loop(self) -> None:
        # Po startu počkáme 3 sekundy, a pokud je zapnutý autosync + sync_on_startup, rovnou spustíme
        if self._stop_event.wait(3.0):
            return
        try:
            cfg = (self.settings_store.load().get("autosync") or {})
            if cfg.get("enabled") and cfg.get("sync_on_startup", True):
                self.run_now(trigger="startup")
        except Exception:
            pass

        while not self._stop_event.is_set():
            cfg = (self.settings_store.load().get("autosync") or {})
            if not cfg.get("enabled"):
                self._next_run_ts = None
                self._wake_event.wait(timeout=30.0)
                self._wake_event.clear()
                continue

            interval_sec = max(60, int(cfg.get("interval_minutes", 15)) * 60)
            self._next_run_ts = time.time() + interval_sec

            woke = self._wake_event.wait(timeout=interval_sec)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            if woke:
                # Nastavení se změnilo – přepočítáme interval odznova
                continue

            try:
                cfg2 = (self.settings_store.load().get("autosync") or {})
                if cfg2.get("enabled"):
                    self.run_now(trigger="timer")
            except Exception:
                pass
