"""Tři přenosové vrstvy: GitHub/Git repozitář, cloudová složka a ZIP / .agysync balíček."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .crypto_pkg import (
    CryptoError,
    decrypt_bytes,
    encrypt_bytes,
    extract_zip_bytes,
    is_encrypted_package,
    is_zip_archive,
    zip_directory_to_bytes,
)
from .paths import AntigravityPaths, get_machine_info
from .sync_engine import (
    export_items_to_dir,
    get_item_diff,
    import_items_from_dir,
    inspect_bundle_dir,
)


# ---------------------------------------------------------------------------
# Pomocný spouštěč Gitu (UTF-8, bez blikajícího okna konzole)
# ---------------------------------------------------------------------------
def _run_git(args: list[str], cwd: Path | None = None, timeout: int = 60) -> tuple[int, str, str]:
    git_bin = shutil.which("git")
    if not git_bin:
        return 127, "", "Git není na tomto počítači nainstalován nebo není v PATH."
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            [git_bin, *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "Git příkaz vypršel (pravděpodobně čeká na přihlášení k GitHubu – ověř přihlášení v terminálu)."
    except Exception as exc:
        return 1, "", str(exc)


_SYNC_REPO_GITIGNORE = """# Bezpečnostní pojistka Antigravity Sync
*.tmp
*.bak
.DS_Store
Thumbs.db
payloads/desktop/file/mcp_oauth_tokens.json
"""


# ---------------------------------------------------------------------------
# 1. Přenos přes soukromý GitHub / Git repozitář
# ---------------------------------------------------------------------------
def git_status(repo_dir: Path) -> dict[str, Any]:
    exists = repo_dir.exists()
    is_repo = (repo_dir / ".git").exists()
    has_manifest = (repo_dir / "manifest.json").exists()
    info: dict[str, Any] = {
        "repo_dir": str(repo_dir),
        "exists": exists,
        "is_repo": is_repo,
        "has_manifest": has_manifest,
        "branch": "",
        "remote_url": "",
        "last_commit": "",
        "dirty": False,
        "manifest_summary": None,
    }

    if has_manifest:
        try:
            m = json.loads((repo_dir / "manifest.json").read_text(encoding="utf-8"))
            info["manifest_summary"] = {
                "created_at": m.get("created_at"),
                "source_machine": m.get("source_machine"),
                "items_count": m.get("items_count", len(m.get("items") or {})),
            }
        except Exception:
            pass

    if not is_repo:
        return info

    rc, out, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir)
    if rc == 0:
        info["branch"] = out
    rc, out, _ = _run_git(["remote", "get-url", "origin"], cwd=repo_dir)
    if rc == 0:
        info["remote_url"] = out
    rc, out, _ = _run_git(["log", "-1", "--pretty=format:%h · %ci · %s"], cwd=repo_dir)
    if rc == 0:
        info["last_commit"] = out
    rc, out, _ = _run_git(["status", "--porcelain"], cwd=repo_dir)
    if rc == 0:
        info["dirty"] = bool(out.strip())
    return info


def git_init_or_clone(repo_dir: Path, remote_url: str = "", branch: str = "main") -> dict[str, Any]:
    remote_url = (remote_url or "").strip()
    branch = (branch or "main").strip()
    logs: list[str] = []

    if (repo_dir / ".git").exists():
        logs.append(f"Repozitář v {repo_dir} již existuje.")
        if remote_url:
            rc, existing, _ = _run_git(["remote", "get-url", "origin"], cwd=repo_dir)
            if rc == 0:
                if existing != remote_url:
                    _run_git(["remote", "set-url", "origin", remote_url], cwd=repo_dir)
                    logs.append(f"Aktualizována adresa origin -> {remote_url}")
            else:
                _run_git(["remote", "add", "origin", remote_url], cwd=repo_dir)
                logs.append(f"Přidána adresa origin -> {remote_url}")
    else:
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        cloned = False
        if remote_url and (not repo_dir.exists() or not any(repo_dir.iterdir())):
            rc, out, err = _run_git(["clone", remote_url, str(repo_dir)])
            if rc == 0:
                cloned = True
                logs.append(f"Naklonováno z {remote_url}")
                if out:
                    logs.append(out)
            else:
                logs.append(f"Clone se nezdařil ({err}), zkouším lokální init + napojení na origin.")

        if not cloned:
            repo_dir.mkdir(parents=True, exist_ok=True)
            rc, out, err = _run_git(["init", "-b", branch], cwd=repo_dir)
            if rc != 0:
                rc, out, err = _run_git(["init"], cwd=repo_dir)
                if rc != 0:
                    return {"ok": False, "message": f"git init selhal: {err}", "logs": logs}
                _run_git(["checkout", "-b", branch], cwd=repo_dir)
            logs.append(f"Inicializován nový Git repozitář ({branch}).")
            if remote_url:
                _run_git(["remote", "remove", "origin"], cwd=repo_dir)
                _run_git(["remote", "add", "origin", remote_url], cwd=repo_dir)
                logs.append(f"Nastaven remote origin -> {remote_url}")

    gi = repo_dir / ".gitignore"
    if not gi.exists():
        gi.write_text(_SYNC_REPO_GITIGNORE, encoding="utf-8")

    return {"ok": True, "message": "Git repozitář je připraven.", "logs": logs, "status": git_status(repo_dir)}


def git_export_and_push(
    paths: AntigravityPaths,
    repo_dir: Path,
    selected_ids: list[str],
    *,
    redact_secrets: bool = True,
    commit_message: str = "",
    remote_url: str = "",
    branch: str = "main",
    do_push: bool = True,
) -> dict[str, Any]:
    init_res = git_init_or_clone(repo_dir, remote_url=remote_url, branch=branch)
    if not init_res.get("ok"):
        return init_res

    logs: list[str] = list(init_res.get("logs") or [])
    exp = export_items_to_dir(paths, repo_dir, selected_ids, redact_secrets=redact_secrets, clean_payloads=True)
    logs.append(f"Exportováno {exp['exported_count']} položek do {repo_dir}.")

    rc, _, err = _run_git(["add", "-A"], cwd=repo_dir)
    if rc != 0:
        return {"ok": False, "message": f"git add selhal: {err}", "logs": logs, "export": exp}

    rc, status_out, _ = _run_git(["status", "--porcelain"], cwd=repo_dir)
    committed = False
    if status_out.strip():
        host = get_machine_info(paths)["hostname"]
        msg = (commit_message or "").strip() or f"údržba: synchronizace Antigravity ({host})"
        rc, out, err = _run_git(["commit", "-m", msg], cwd=repo_dir)
        if rc != 0:
            # Pokud uživatel na novém PC ještě nemá nastaveno user.name / user.email
            if "user.name" in err or "user.email" in err or "Please tell me who you are" in err:
                _run_git(["config", "user.name", "Antigravity Sync"], cwd=repo_dir)
                _run_git(["config", "user.email", "antigravity-sync@local"], cwd=repo_dir)
                rc, out, err = _run_git(["commit", "-m", msg], cwd=repo_dir)
            if rc != 0:
                return {"ok": False, "message": f"git commit selhal: {err}", "logs": logs, "export": exp}
        committed = True
        logs.append(f"Commit vytvořen: {msg}")
    else:
        logs.append("Žádné změny oproti poslednímu commitu.")

    pushed = False
    if do_push:
        rc_r, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd=repo_dir)
        if rc_r == 0 and rem_out:
            rc_b, cur_branch, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir)
            push_branch = cur_branch if (rc_b == 0 and cur_branch and cur_branch != "HEAD") else (branch or "main")
            rc_p, out_p, err_p = _run_git(["push", "-u", "origin", push_branch], cwd=repo_dir, timeout=90)
            if rc_p != 0:
                return {
                    "ok": False,
                    "message": f"Lokální commit byl vytvořen, ale git push selhal: {err_p or out_p}",
                    "logs": logs,
                    "export": exp,
                    "committed": committed,
                    "pushed": False,
                    "status": git_status(repo_dir),
                }
            pushed = True
            logs.append(f"Odesláno (push) na origin/{push_branch}.")
        else:
            logs.append("Není nastavena adresa remote origin – provedeno jen lokální uložení commitu.")

    return {
        "ok": True,
        "message": "Export do Git repozitáře dokončen.",
        "committed": committed,
        "pushed": pushed,
        "logs": logs,
        "export": exp,
        "status": git_status(repo_dir),
    }


def git_pull_and_inspect(
    paths: AntigravityPaths,
    repo_dir: Path,
    *,
    remote_url: str = "",
    branch: str = "main",
    do_pull: bool = True,
) -> dict[str, Any]:
    if not (repo_dir / ".git").exists():
        if remote_url:
            init_res = git_init_or_clone(repo_dir, remote_url=remote_url, branch=branch)
            if not init_res.get("ok"):
                return init_res
        else:
            return {
                "ok": False,
                "message": f"Ve složce {repo_dir} není Git repozitář. Nejdříve zadej URL a klikni na Připravit / Naklonovat.",
            }

    logs: list[str] = []
    if do_pull:
        rc_r, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd=repo_dir)
        if rc_r == 0 and rem_out:
            rc_b, cur_branch, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir)
            pull_branch = cur_branch if (rc_b == 0 and cur_branch and cur_branch != "HEAD") else (branch or "main")
            rc_p, out_p, err_p = _run_git(["pull", "--ff-only", "origin", pull_branch], cwd=repo_dir, timeout=90)
            if rc_p != 0:
                return {
                    "ok": False,
                    "message": f"git pull selhal: {err_p or out_p}",
                    "logs": logs,
                    "status": git_status(repo_dir),
                }
            logs.append(out_p or f"Staženo z origin/{pull_branch}.")
        else:
            logs.append("Remote origin není nastaven – načítám lokální stav repozitáře.")

    try:
        inspection = inspect_bundle_dir(paths, repo_dir)
    except FileNotFoundError as exc:
        return {"ok": False, "message": str(exc), "logs": logs, "status": git_status(repo_dir)}

    return {
        "ok": True,
        "logs": logs,
        "status": git_status(repo_dir),
        "inspection": inspection,
    }


# ---------------------------------------------------------------------------
# 2. Přenos přes cloudovou složku (OneDrive / Google Drive / Dropbox / NAS)
# ---------------------------------------------------------------------------
def cloud_status(folder_path: Path) -> dict[str, Any]:
    exists = folder_path.exists()
    has_manifest = (folder_path / "manifest.json").exists()
    summary = None
    if has_manifest:
        try:
            m = json.loads((folder_path / "manifest.json").read_text(encoding="utf-8"))
            summary = {
                "created_at": m.get("created_at"),
                "source_machine": m.get("source_machine"),
                "items_count": m.get("items_count", len(m.get("items") or {})),
                "redact_secrets": bool(m.get("redact_secrets")),
            }
        except Exception:
            pass
    return {
        "folder_path": str(folder_path),
        "exists": exists,
        "has_manifest": has_manifest,
        "manifest_summary": summary,
    }


def cloud_export(
    paths: AntigravityPaths,
    folder_path: Path,
    selected_ids: list[str],
    *,
    redact_secrets: bool = False,
) -> dict[str, Any]:
    exp = export_items_to_dir(paths, folder_path, selected_ids, redact_secrets=redact_secrets, clean_payloads=True)
    return {
        "ok": True,
        "message": f"Exportováno {exp['exported_count']} položek do cloudové složky.",
        "export": exp,
        "status": cloud_status(folder_path),
    }


def cloud_inspect(paths: AntigravityPaths, folder_path: Path) -> dict[str, Any]:
    try:
        inspection = inspect_bundle_dir(paths, folder_path)
    except FileNotFoundError as exc:
        return {"ok": False, "message": str(exc), "status": cloud_status(folder_path)}
    return {
        "ok": True,
        "status": cloud_status(folder_path),
        "inspection": inspection,
    }


# ---------------------------------------------------------------------------
# 3. Přenosný balíček (.zip nebo zaheslovaný AES-256-GCM .agysync)
# ---------------------------------------------------------------------------
def create_package_bytes(
    paths: AntigravityPaths,
    selected_ids: list[str],
    *,
    encrypt: bool = True,
    password: str = "",
    redact_secrets: bool = False,
) -> tuple[bytes, str, dict[str, Any]]:
    if encrypt and not password:
        raise CryptoError("Pro vytvoření zaheslovaného balíčku zadej heslo.")

    with tempfile.TemporaryDirectory(prefix="agysync_exp_") as tmp:
        tmp_dir = Path(tmp)
        exp = export_items_to_dir(paths, tmp_dir, selected_ids, redact_secrets=redact_secrets, clean_payloads=True)
        zip_data = zip_directory_to_bytes(tmp_dir)

    host = get_machine_info(paths)["hostname"]
    safe_host = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in host)[:20] or "pc"
    ts = datetime.now().strftime("%Y%m%d_%H%M")

    if encrypt:
        blob = encrypt_bytes(zip_data, password)
        filename = f"antigravity-sync_{safe_host}_{ts}.agysync"
    else:
        blob = zip_data
        filename = f"antigravity-sync_{safe_host}_{ts}.zip"

    return blob, filename, exp


def _staged_root(paths: AntigravityPaths) -> Path:
    root = paths.sync_app_dir / ".staged"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _prune_old_staged(paths: AntigravityPaths, max_age_seconds: int = 3600 * 6) -> None:
    root = _staged_root(paths)
    now = time.time()
    for d in root.iterdir():
        if d.is_dir():
            try:
                if now - d.stat().st_mtime > max_age_seconds:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass


def stage_uploaded_package(paths: AntigravityPaths, blob: bytes, password: str = "") -> dict[str, Any]:
    """Rozbalí (a případně dešifruje) nahraný balíček do dočasné složky pro náhled a výběrový import."""
    _prune_old_staged(paths)

    if is_encrypted_package(blob):
        if not password:
            return {
                "ok": False,
                "needs_password": True,
                "message": "Balíček je zašifrovaný (.agysync). Zadej prosím heslo pro odemknutí.",
            }
        zip_data = decrypt_bytes(blob, password)
        encrypted = True
    elif is_zip_archive(blob):
        zip_data = blob
        encrypted = False
    else:
        raise CryptoError("Nahraný soubor není platný .zip ani šifrovaný .agysync balíček.")

    stage_id = secrets.token_hex(12)
    stage_dir = _staged_root(paths) / stage_id
    extract_zip_bytes(zip_data, stage_dir)

    try:
        inspection = inspect_bundle_dir(paths, stage_dir)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    return {
        "ok": True,
        "stage_id": stage_id,
        "was_encrypted": encrypted,
        "inspection": inspection,
    }


def resolve_staged_dir(paths: AntigravityPaths, stage_id: str) -> Path:
    if not stage_id or not stage_id.isalnum():
        raise ValueError("Neplatné stage_id balíčku.")
    root = _staged_root(paths).resolve()
    target = (root / stage_id).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Neplatné stage_id balíčku.") from exc
    if not target.exists():
        raise FileNotFoundError("Dočasný balíček vypršel – nahraj soubor prosím znovu.")
    return target


def cleanup_staged_dir(paths: AntigravityPaths, stage_id: str) -> None:
    try:
        d = resolve_staged_dir(paths, stage_id)
        shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass


def inspect_or_diff_bundle(paths: AntigravityPaths, bundle_dir: Path, item_id: str) -> dict[str, Any]:
    return get_item_diff(paths, bundle_dir, item_id)


def run_bundle_import(
    paths: AntigravityPaths,
    bundle_dir: Path,
    selected_ids: list[str],
    *,
    merge_mcp: bool = True,
    auto_remap_home: bool = True,
    custom_mappings: list[dict[str, Any]] | None = None,
    allow_while_running: bool = False,
    backups_keep_count: int = 15,
    backup_label: str = "import",
) -> dict[str, Any]:
    return import_items_from_dir(
        paths,
        bundle_dir,
        selected_ids,
        merge_mcp=merge_mcp,
        auto_remap_home=auto_remap_home,
        custom_mappings=custom_mappings,
        allow_while_running=allow_while_running,
        backups_keep_count=backups_keep_count,
        backup_label=backup_label,
    )
