"""Antigravity Sync – lokální HTTP server (127.0.0.1) a REST API."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import secrets
import socket
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from backend.autosync import AutoSyncScheduler, run_autosync_cycle, set_windows_autostart
from backend.crypto_pkg import HAS_CRYPTOGRAPHY, CryptoError
from backend.discovery import discover_all
from backend.paths import AntigravityPaths, get_machine_info
from backend.settings_store import SettingsStore
from backend.sync_engine import BackupManager, install_ide_extensions
from backend.transports import (
    cleanup_staged_dir,
    cloud_export,
    cloud_inspect,
    cloud_status,
    create_package_bytes,
    git_export_and_push,
    git_init_or_clone,
    git_pull_and_inspect,
    git_status,
    inspect_or_diff_bundle,
    resolve_staged_dir,
    run_bundle_import,
    stage_uploaded_package,
)

APP_ROOT = Path(__file__).resolve().parent
FRONTEND_DIR = APP_ROOT / "frontend"
LOCALES_DIR = FRONTEND_DIR / "locales"


def load_available_locales() -> tuple[list[dict[str, str]], dict[str, dict[str, Any]]]:
    """Automaticky načte všechny překladové soubory frontend/locales/*.json."""
    languages: list[dict[str, str]] = []
    dictionaries: dict[str, dict[str, Any]] = {}
    if not LOCALES_DIR.exists():
        return languages, dictionaries

    priority = {"cs": 0, "en": 1}
    files = sorted(LOCALES_DIR.glob("*.json"), key=lambda p: (priority.get(p.stem.lower(), 99), p.stem.lower()))
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            meta = data.get("_meta") or {}
            code = str(meta.get("code") or f.stem).lower()
            languages.append(
                {
                    "code": code,
                    "label": str(meta.get("label") or code.upper()),
                    "flag": str(meta.get("flag") or "🌐"),
                    "dateLocale": str(meta.get("dateLocale") or code),
                }
            )
            dictionaries[code] = data
        except Exception:
            continue
    return languages, dictionaries


class AppContext:
    def __init__(self, paths: AntigravityPaths | None = None, start_scheduler: bool = False) -> None:
        self.paths = paths or AntigravityPaths.detect()
        self.settings = SettingsStore(self.paths)
        self.scheduler = AutoSyncScheduler(self.paths, self.settings)
        self.token = secrets.token_urlsafe(24)
        self.server: ThreadingHTTPServer | None = None
        if start_scheduler:
            self.scheduler.start()


def _open_windows_folder_dialog(initial_dir: str = "") -> str:
    """Otevře nativní Windows dialog pro výběr složky (pomocí vestavěného tkinteru)."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        selected = filedialog.askdirectory(
            title="Vyber složku pro synchronizaci Antigravity",
            initialdir=initial_dir if initial_dir and Path(initial_dir).exists() else str(Path.home()),
        )
        root.destroy()
        return selected or ""
    except Exception:
        return ""


def make_handler(ctx: AppContext):
    class SyncRequestHandler(BaseHTTPRequestHandler):
        server_version = "AntigravitySync/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            # Čistý výpis jen pro důležité chyby, aby konzole zůstala přehledná
            if args and str(args[1]).startswith(("4", "5")):
                super().log_message(format, *args)

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(
            self,
            data: bytes,
            content_type: str,
            *,
            status: int = 200,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _read_body_bytes(self, max_bytes: int = 512 * 1024 * 1024) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            if length < 0 or length > max_bytes:
                raise ValueError("Velikost požadavku překračuje povolený limit.")
            return self.rfile.read(length) if length else b""

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body_bytes(max_bytes=16 * 1024 * 1024)
            if not raw:
                return {}
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Očekáván JSON objekt.")
            return parsed

        def _check_csrf(self) -> bool:
            origin = self.headers.get("Origin", "")
            if origin and not origin.startswith(("http://127.0.0.1:", "http://localhost:")):
                self._send_json({"ok": False, "message": "Nepovolený původ požadavku (Origin)."}, status=403)
                return False
            tok = self.headers.get("X-Sync-Token", "")
            if not secrets.compare_digest(tok, ctx.token):
                self._send_json({"ok": False, "message": "Neplatný bezpečnostní token relace."}, status=403)
                return False
            return True

        # ------------------------------ GET ------------------------------
        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path

            if route in ("/", "/index.html"):
                html_path = FRONTEND_DIR / "index.html"
                html = html_path.read_text(encoding="utf-8")
                css_v = (FRONTEND_DIR / "styles.css").stat().st_mtime_ns
                js_v = (FRONTEND_DIR / "app.js").stat().st_mtime_ns
                html = html.replace("__SYNC_TOKEN__", ctx.token)
                html = html.replace("/static/styles.css", f"/static/styles.css?v={css_v}")
                html = html.replace("/static/app.js", f"/static/app.js?v={js_v}")
                self._send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
                return

            if route.startswith("/static/"):
                rel = route[len("/static/") :]
                target = (FRONTEND_DIR / rel).resolve()
                try:
                    target.relative_to(FRONTEND_DIR.resolve())
                except ValueError:
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                if not target.exists() or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                if target.suffix == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif target.suffix == ".css":
                    ctype = "text/css; charset=utf-8"
                self._send_bytes(target.read_bytes(), ctype or "application/octet-stream")
                return

            if route == "/api/locales":
                langs, dicts = load_available_locales()
                self._send_json({"ok": True, "languages": langs, "locales": dicts})
                return

            if route == "/api/health":
                self._send_json({"ok": True, "app": "AntigravitySync", "pid": os.getpid()})
                return

            if route == "/api/autosync/status":
                self._send_json({"ok": True, "autosync": ctx.scheduler.status()})
                return

            if route == "/api/bootstrap":
                self._handle_bootstrap()
                return

            if route == "/api/rescan":
                self._handle_bootstrap()
                return

            self._send_json({"ok": False, "message": f"Neznámá cesta: {route}"}, status=404)

        def _handle_bootstrap(self) -> None:
            try:
                settings = ctx.settings.load()
                machine = get_machine_info(ctx.paths)
                inventory = discover_all(ctx.paths)
                bm = BackupManager(ctx.paths, keep_count=int(settings.get("backups_keep_count", 15)))

                git_repo = Path(settings["git"]["repo_dir"] or str(ctx.paths.default_git_repo_dir))
                cloud_path_str = settings["cloud"].get("folder_path") or ""
                cloud_info = cloud_status(Path(cloud_path_str)) if cloud_path_str else None

                langs, dicts = load_available_locales()
                self._send_json(
                    {
                        "ok": True,
                        "token": ctx.token,
                        "languages": langs,
                        "locales": dicts,
                        "machine": machine,
                        "inventory": inventory,
                        "settings": settings,
                        "backups": bm.list_backups(),
                        "git_status": git_status(git_repo),
                        "cloud_status": cloud_info,
                        "autosync": ctx.scheduler.status(),
                        "crypto_backend": "cryptography (AES-256-GCM)"
                        if HAS_CRYPTOGRAPHY
                        else "Windows CNG bcrypt.dll (AES-256-GCM)",
                    }
                )
            except Exception as exc:
                self._send_json({"ok": False, "message": f"Chyba při načítání: {exc}"}, status=500)

        # ------------------------------ POST ------------------------------
        def do_POST(self) -> None:
            if not self._check_csrf():
                return

            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path

            try:
                if route == "/api/settings":
                    body = self._read_json()
                    saved = ctx.settings.save(body)
                    self._send_json({"ok": True, "settings": saved})
                    return

                if route == "/api/browse-folder":
                    body = self._read_json()
                    chosen = _open_windows_folder_dialog(body.get("initial_dir") or "")
                    self._send_json({"ok": True, "path": chosen})
                    return

                # ---------- GitHub / Git ----------
                if route == "/api/git/status":
                    body = self._read_json()
                    repo_dir = Path(body.get("repo_dir") or str(ctx.paths.default_git_repo_dir))
                    self._send_json({"ok": True, "status": git_status(repo_dir)})
                    return

                if route == "/api/git/init":
                    body = self._read_json()
                    repo_dir = Path(body.get("repo_dir") or str(ctx.paths.default_git_repo_dir))
                    res = git_init_or_clone(
                        repo_dir,
                        remote_url=body.get("remote_url") or "",
                        branch=body.get("branch") or "main",
                    )
                    self._send_json(res)
                    return

                if route == "/api/git/export":
                    body = self._read_json()
                    repo_dir = Path(body.get("repo_dir") or str(ctx.paths.default_git_repo_dir))
                    selected = list(body.get("selected_ids") or [])
                    if not selected:
                        self._send_json({"ok": False, "message": "Nejdříve vyber alespoň jednu položku k exportu."})
                        return
                    res = git_export_and_push(
                        ctx.paths,
                        repo_dir,
                        selected,
                        redact_secrets=bool(body.get("redact_secrets", True)),
                        commit_message=body.get("commit_message") or "",
                        remote_url=body.get("remote_url") or "",
                        branch=body.get("branch") or "main",
                        do_push=bool(body.get("do_push", True)),
                    )
                    self._send_json(res)
                    return

                if route == "/api/git/pull":
                    body = self._read_json()
                    repo_dir = Path(body.get("repo_dir") or str(ctx.paths.default_git_repo_dir))
                    res = git_pull_and_inspect(
                        ctx.paths,
                        repo_dir,
                        remote_url=body.get("remote_url") or "",
                        branch=body.get("branch") or "main",
                        do_pull=bool(body.get("do_pull", True)),
                    )
                    self._send_json(res)
                    return

                if route == "/api/git/diff":
                    body = self._read_json()
                    repo_dir = Path(body.get("repo_dir") or str(ctx.paths.default_git_repo_dir))
                    diff = inspect_or_diff_bundle(ctx.paths, repo_dir, body["item_id"])
                    self._send_json({"ok": True, **diff})
                    return

                if route == "/api/git/import":
                    body = self._read_json()
                    repo_dir = Path(body.get("repo_dir") or str(ctx.paths.default_git_repo_dir))
                    res = self._do_import(repo_dir, body, label="git_import")
                    self._send_json(res)
                    return

                # ---------- Cloudová složka ----------
                if route == "/api/cloud/status":
                    body = self._read_json()
                    folder = (body.get("folder_path") or "").strip()
                    if not folder:
                        self._send_json({"ok": False, "message": "Zadej cestu ke cloudové složce."})
                        return
                    self._send_json({"ok": True, "status": cloud_status(Path(folder))})
                    return

                if route == "/api/cloud/export":
                    body = self._read_json()
                    folder = (body.get("folder_path") or "").strip()
                    selected = list(body.get("selected_ids") or [])
                    if not folder:
                        self._send_json({"ok": False, "message": "Vyber nebo zadej cestu ke cloudové složce."})
                        return
                    if not selected:
                        self._send_json({"ok": False, "message": "Nejdříve vyber alespoň jednu položku k exportu."})
                        return
                    res = cloud_export(
                        ctx.paths,
                        Path(folder),
                        selected,
                        redact_secrets=bool(body.get("redact_secrets", False)),
                    )
                    self._send_json(res)
                    return

                if route == "/api/cloud/inspect":
                    body = self._read_json()
                    folder = (body.get("folder_path") or "").strip()
                    if not folder:
                        self._send_json({"ok": False, "message": "Vyber nebo zadej cestu ke cloudové složce."})
                        return
                    res = cloud_inspect(ctx.paths, Path(folder))
                    self._send_json(res)
                    return

                if route == "/api/cloud/diff":
                    body = self._read_json()
                    folder = (body.get("folder_path") or "").strip()
                    diff = inspect_or_diff_bundle(ctx.paths, Path(folder), body["item_id"])
                    self._send_json({"ok": True, **diff})
                    return

                if route == "/api/cloud/import":
                    body = self._read_json()
                    folder = (body.get("folder_path") or "").strip()
                    res = self._do_import(Path(folder), body, label="cloud_import")
                    self._send_json(res)
                    return

                # ---------- ZIP / Zaheslovaný .agysync balíček ----------
                if route == "/api/package/export":
                    body = self._read_json()
                    selected = list(body.get("selected_ids") or [])
                    if not selected:
                        self._send_json({"ok": False, "message": "Nejdříve vyber alespoň jednu položku."}, status=400)
                        return
                    blob, filename, exp = create_package_bytes(
                        ctx.paths,
                        selected,
                        encrypt=bool(body.get("encrypt", True)),
                        password=body.get("password") or "",
                        redact_secrets=bool(body.get("redact_secrets", False)),
                    )
                    self._send_bytes(
                        blob,
                        "application/octet-stream",
                        extra_headers={
                            "Content-Disposition": f'attachment; filename="{filename}"',
                            "X-Export-Filename": filename,
                            "X-Export-Count": str(exp["exported_count"]),
                        },
                    )
                    return

                if route == "/api/package/stage":
                    blob = self._read_body_bytes(max_bytes=512 * 1024 * 1024)
                    pw_b64 = self.headers.get("X-Package-Password-B64") or ""
                    password = ""
                    if pw_b64:
                        password = base64.b64decode(pw_b64.encode("ascii")).decode("utf-8")
                    res = stage_uploaded_package(ctx.paths, blob, password=password)
                    self._send_json(res)
                    return

                if route == "/api/package/diff":
                    body = self._read_json()
                    sdir = resolve_staged_dir(ctx.paths, body["stage_id"])
                    diff = inspect_or_diff_bundle(ctx.paths, sdir, body["item_id"])
                    self._send_json({"ok": True, **diff})
                    return

                if route == "/api/package/import":
                    body = self._read_json()
                    stage_id = body["stage_id"]
                    sdir = resolve_staged_dir(ctx.paths, stage_id)
                    res = self._do_import(sdir, body, label="package_import")
                    if res.get("ok") and body.get("cleanup", False):
                        cleanup_staged_dir(ctx.paths, stage_id)
                    self._send_json(res)
                    return

                # ---------- Automatická synchronizace & Windows Autostart ----------
                if route == "/api/autosync/config":
                    body = self._read_json()
                    saved = ctx.settings.save({"autosync": body})
                    ctx.scheduler.notify_config_changed()
                    self._send_json({"ok": True, "settings": saved, "autosync": ctx.scheduler.status()})
                    return

                if route == "/api/autosync/run-now":
                    res = ctx.scheduler.run_now(trigger="manual")
                    self._send_json({"ok": bool(res.get("ok")), "result": res, "autosync": ctx.scheduler.status()})
                    return

                if route == "/api/autosync/autostart":
                    body = self._read_json()
                    lang = ctx.settings.load().get("language", "cs")
                    res = set_windows_autostart(bool(body.get("enabled")), ctx.paths, lang=lang)
                    self._send_json({**res, "autosync": ctx.scheduler.status()})
                    return

                if route == "/api/shutdown":
                    self._send_json({"ok": True, "message": "Ukončuji server Antigravity Sync na pozadí..."})
                    ctx.scheduler.stop()
                    if ctx.server is not None:
                        threading.Thread(target=ctx.server.shutdown, daemon=True).start()
                    return

                # ---------- IDE Rozšíření & Zálohy ----------
                if route == "/api/ide/install-extensions":
                    body = self._read_json()
                    ext_ids = list(body.get("extension_ids") or [])
                    res = install_ide_extensions(ctx.paths, ext_ids)
                    self._send_json(res)
                    return

                if route == "/api/backups/restore":
                    body = self._read_json()
                    backup_id = body.get("backup_id") or ""
                    bm = BackupManager(ctx.paths)
                    res = bm.restore_backup(backup_id)
                    self._send_json({"ok": len(res["errors"]) == 0, **res})
                    return

                self._send_json({"ok": False, "message": f"Neznámý endpoint: {route}"}, status=404)

            except CryptoError as exc:
                self._send_json({"ok": False, "message": str(exc)}, status=400)
            except FileNotFoundError as exc:
                self._send_json({"ok": False, "message": str(exc)}, status=404)
            except Exception as exc:
                self._send_json({"ok": False, "message": f"Chyba serveru: {exc}"}, status=500)

        def _do_import(self, bundle_dir: Path, body: dict[str, Any], label: str) -> dict[str, Any]:
            settings = ctx.settings.load()
            selected = list(body.get("selected_ids") or [])
            if not selected:
                return {"ok": False, "message": "Vyber alespoň jednu položku k importu."}
            return run_bundle_import(
                ctx.paths,
                bundle_dir,
                selected,
                merge_mcp=bool(body.get("merge_mcp", settings.get("merge_mcp_on_import", True))),
                auto_remap_home=bool(body.get("auto_remap_home", settings.get("auto_remap_home", True))),
                custom_mappings=body.get("path_mappings", settings.get("path_mappings", [])),
                allow_while_running=bool(body.get("allow_while_running", False)),
                backups_keep_count=int(settings.get("backups_keep_count", 15)),
                backup_label=label,
            )

    return SyncRequestHandler


def _find_free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 35):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def _is_existing_instance_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("app") == "AntigravitySync"
    except Exception:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Antigravity Sync – lokální synchronizační aplikace")
    parser.add_argument("--port", type=int, default=8765, help="Port lokálního serveru (výchozí 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Neotevírat automaticky prohlížeč")
    parser.add_argument("--sync-once", action="store_true", help="Provede jeden cyklus auto-syncu a skončí")
    args = parser.parse_args()

    if args.sync_once:
        paths = AntigravityPaths.detect()
        settings = SettingsStore(paths).load()
        res = run_autosync_cycle(paths, settings, trigger="cli")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    # Pokud už na zvoleném portu běží naše instance na pozadí, jen otevřeme prohlížeč
    if _is_existing_instance_running(args.port):
        url = f"http://127.0.0.1:{args.port}/"
        print(f"Antigravity Sync už běží na pozadí ({url}).")
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    ctx = AppContext(start_scheduler=True)
    port = _find_free_port(args.port)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(ctx))
    ctx.server = server
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"

    print(f"Antigravity Sync běží na: {url}")
    print("Aplikaci ukončíš zavřením tohoto okna nebo stiskem Ctrl+C.")

    if not args.no_browser:
        threading.Timer(0.45, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nUkončuji Antigravity Sync...")
    finally:
        ctx.scheduler.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
