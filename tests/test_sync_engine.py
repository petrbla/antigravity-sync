"""Komplexní testy pro Antigravity Sync (izolované v dočasných složkách)."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app import AppContext, FRONTEND_DIR, load_available_locales, make_handler
from backend.autosync import (
    is_windows_autostart_enabled,
    run_autosync_cycle,
    set_windows_autostart,
)
from backend.crypto_pkg import (
    HAS_CRYPTOGRAPHY,
    CryptoError,
    decrypt_bytes,
    encrypt_bytes,
)
from backend.discovery import discover_all
from backend.paths import AntigravityPaths
from backend.secrets_scan import REDACTED_PLACEHOLDER
from backend.sync_engine import BackupManager, get_item_diff
from backend.transports import (
    cloud_export,
    cloud_inspect,
    create_package_bytes,
    git_export_and_push,
    git_pull_and_inspect,
    resolve_staged_dir,
    run_bundle_import,
    stage_uploaded_package,
)


def _create_fake_pc(base: Path, username: str) -> AntigravityPaths:
    home = base / username
    appdata = home / "AppData" / "Roaming"
    localappdata = home / "AppData" / "Local"
    paths = AntigravityPaths.detect(home=home, appdata=appdata, localappdata=localappdata)

    # Sdílené jádro
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    (paths.config_dir / "AGENTS.md").write_text(f"# Pravidla pro {username}\nPiš česky.\n", encoding="utf-8")

    skill_dir = paths.config_dir / "skills" / "moje-mcp"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("---\nname: moje-mcp\ndescription: Test skill\n---\nInstrukce.", encoding="utf-8")

    mcp_doc = {
        "mcpServers": {
            "demo-mcp": {
                "url": "https://example.invalid/mcp",
                "headers": {"xc-token": f"secret-token-{username}"},
            },
            f"only-{username}": {
                "command": "node",
                "args": [f"{home}\\scripts\\srv.js"],
            },
        }
    }
    (paths.config_dir / "mcp_config.json").write_text(json.dumps(mcp_doc, indent=2), encoding="utf-8")

    proj_dir = paths.config_dir / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "proj1.json").write_text(
        json.dumps({"name": "Demo", "rootPath": f"{home}\\projekty\\demo"}),
        encoding="utf-8",
    )

    # Antigravity Desktop + SQLite konverzace
    paths.desktop_dir.mkdir(parents=True, exist_ok=True)
    conv_id = f"conv-{username}-001"
    conv_db = paths.desktop_dir / "conversations" / f"{conv_id}.db"
    conv_db.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(conv_db))
    c.execute("CREATE TABLE steps (id INTEGER PRIMARY KEY, body TEXT)")
    c.execute("INSERT INTO steps VALUES (1, ?)", (f"ahoj z {username}",))
    c.commit()
    c.close()

    brain_dir = paths.desktop_dir / "brain" / conv_id
    brain_dir.mkdir(parents=True, exist_ok=True)
    (brain_dir / "notes.md").write_text(f"Artefakt z {username}", encoding="utf-8")

    sum_db = paths.desktop_dir / "conversation_summaries.db"
    sconn = sqlite3.connect(str(sum_db))
    sconn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT "",
            preview TEXT NOT NULL DEFAULT "",
            step_count INTEGER NOT NULL DEFAULT 0,
            last_modified_time TEXT NOT NULL DEFAULT "",
            workspace_uris TEXT NOT NULL DEFAULT "",
            app_data_dir TEXT NOT NULL DEFAULT "",
            raw_summary BLOB
        )
        """
    )
    sconn.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            conv_id,
            f"Chat z {username}",
            "Ukázka",
            5,
            "2026-12-04T12:00:00Z",
            f"file:///{home.as_posix()}/projekty/demo",
            str(paths.desktop_dir),
            b"\x01\x02\x03",
        ),
    )
    sconn.commit()
    sconn.close()

    # Antigravity IDE
    paths.ide_user_dir.mkdir(parents=True, exist_ok=True)
    (paths.ide_user_dir / "settings.json").write_text(
        json.dumps({"editor.fontSize": 14 if username == "prace" else 13}),
        encoding="utf-8",
    )
    ext_dir = paths.ide_ext_root / "extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    exts = [
        {"identifier": {"id": "natizyskunk.sftp"}, "version": "1.16.3", "metadata": {"publisherDisplayName": "Natiz"}},
    ]
    if username == "prace":
        exts.append(
            {"identifier": {"id": "ms-python.python"}, "version": "2026.1.0", "metadata": {"publisherDisplayName": "MS"}}
        )
    (ext_dir / "extensions.json").write_text(json.dumps(exts), encoding="utf-8")

    # Antigravity CLI
    paths.cli_dir.mkdir(parents=True, exist_ok=True)
    (paths.cli_dir / "history.jsonl").write_text(
        json.dumps({"cmd": f"prikaz-{username}"}) + "\n" + json.dumps({"cmd": "spolecny"}) + "\n",
        encoding="utf-8",
    )

    return paths


class AntigravitySyncTests(unittest.TestCase):
    def test_crypto_cross_backend_compatibility(self) -> None:
        payload = b"Tajny obsah Antigravity Sync \xf0\x9f\x94\x90" * 500
        pw = "PřílišŽluťoučkýKůň123!"

        # cryptography -> Windows CNG a zpět
        if HAS_CRYPTOGRAPHY and os.name == "nt":
            enc_c = encrypt_bytes(payload, pw, iterations=20_000, force_backend="cryptography")
            dec_w = decrypt_bytes(enc_c, pw, force_backend="win_cng")
            self.assertEqual(dec_w, payload)

            enc_w = encrypt_bytes(payload, pw, iterations=20_000, force_backend="win_cng")
            dec_c = decrypt_bytes(enc_w, pw, force_backend="cryptography")
            self.assertEqual(dec_c, payload)

            # Špatné heslo musí selhat v obou backendech
            with self.assertRaises(CryptoError):
                decrypt_bytes(enc_c, "spatne-heslo", force_backend="win_cng")
            with self.assertRaises(CryptoError):
                decrypt_bytes(enc_w, "spatne-heslo", force_backend="cryptography")

            # Poškozený bajt hlavičky (AAD) musí selhat
            tampered = bytearray(enc_c)
            tampered[10] ^= 0xFF
            with self.assertRaises(CryptoError):
                decrypt_bytes(bytes(tampered), pw, force_backend="cryptography")

    def test_cloud_sync_merge_remap_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pc_work = _create_fake_pc(base, "prace")
            pc_home = _create_fake_pc(base, "doma")
            cloud_dir = base / "OneDriveSync"

            inv_work = discover_all(pc_work)
            ids_work = {it["id"]: it for it in inv_work["items"]}
            self.assertIn("core:rule:AGENTS.md", ids_work)
            self.assertIn("core:mcp:demo-mcp", ids_work)
            self.assertTrue(ids_work["core:mcp:demo-mcp"]["has_secrets"])
            self.assertIn("desktop:conv:conv-prace-001", ids_work)
            self.assertIn("ide:ext:ms-python.python", ids_work)

            # Export z pracovního PC (s redakcí pro otestování zachování lokálního tokenu doma!)
            to_export = [
                "core:rule:AGENTS.md",
                "core:skill:moje-mcp",
                "core:mcp:demo-mcp",
                "core:project:proj1.json",
                "ide:file:settings.json",
                "ide:ext:ms-python.python",
                "cli:file:history.jsonl",
                "desktop:conv:conv-prace-001",
            ]
            exp = cloud_export(pc_work, cloud_dir, to_export, redact_secrets=True)
            self.assertEqual(exp["export"]["exported_count"], len(to_export))

            # Ověřit, že exportovaný MCP server má redigovaný token
            mcp_payload = json.loads((cloud_dir / "payloads/core/mcp/demo-mcp.json").read_text(encoding="utf-8"))
            self.assertEqual(mcp_payload["config"]["headers"]["xc-token"], REDACTED_PLACEHOLDER)

            # Inspekce a Diff na domácím PC
            insp = cloud_inspect(pc_home, cloud_dir)
            self.assertTrue(insp["ok"])
            diff = get_item_diff(pc_home, cloud_dir, "core:rule:AGENTS.md")
            self.assertIn("Pravidla pro prace", diff["diff"])

            # Import na domácí PC
            imp = run_bundle_import(
                pc_home,
                cloud_dir,
                to_export,
                merge_mcp=True,
                auto_remap_home=True,
                allow_while_running=True,
                backup_label="test_cloud",
            )
            self.assertTrue(imp["ok"], imp.get("errors"))
            self.assertEqual(imp["missing_extensions"], ["ms-python.python"])

            # 1) Pravidlo přeneseno
            self.assertIn("Pravidla pro prace", (pc_home.config_dir / "AGENTS.md").read_text(encoding="utf-8"))

            # 2) MCP sloučeno: domácí server 'only-doma' zůstal A lokální token u 'demo-mcp' zůstal zachován!
            home_mcp = json.loads((pc_home.config_dir / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertIn("only-doma", home_mcp["mcpServers"])
            self.assertEqual(home_mcp["mcpServers"]["demo-mcp"]["headers"]["xc-token"], "secret-token-doma")

            # 3) Přemapování cest v proj1.json
            proj_txt = (pc_home.config_dir / "projects" / "proj1.json").read_text(encoding="utf-8")
            self.assertIn("doma", proj_txt)
            self.assertNotIn("prace", proj_txt)

            # 4) Sloučení CLI history.jsonl
            hist_lines = (pc_home.cli_dir / "history.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(hist_lines), 3)  # prikaz-doma + spolecny + prikaz-prace

            # 5) Sloučení conversation_summaries.db (oba chaty zachovány + přemapované cesty!)
            conn = sqlite3.connect(str(pc_home.desktop_dir / "conversation_summaries.db"))
            rows = dict(conn.execute("SELECT conversation_id, workspace_uris FROM conversation_summaries").fetchall())
            conn.close()
            self.assertIn("conv-doma-001", rows)
            self.assertIn("conv-prace-001", rows)
            self.assertIn("doma", rows["conv-prace-001"])
            self.assertNotIn("prace", rows["conv-prace-001"])

            # 6) Rollback zálohy vrátí původní AGENTS.md a odstraní nově přidaný chat
            bm = BackupManager(pc_home)
            rb = bm.restore_backup(imp["backup_id"])
            self.assertEqual(rb["errors"], [])
            self.assertIn("Pravidla pro doma", (pc_home.config_dir / "AGENTS.md").read_text(encoding="utf-8"))

    def test_git_and_encrypted_package_transports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pc_work = _create_fake_pc(base, "prace")
            pc_home = _create_fake_pc(base, "doma")

            # 1) Git lokální export + inspect
            git_dir = base / "sync-git-repo"
            gres = git_export_and_push(
                pc_work,
                git_dir,
                ["core:rule:AGENTS.md", "core:skill:moje-mcp"],
                redact_secrets=True,
                do_push=False,
            )
            self.assertTrue(gres["ok"], gres.get("message"))
            self.assertTrue(gres["committed"])
            gp = git_pull_and_inspect(pc_home, git_dir, do_pull=False)
            self.assertTrue(gp["ok"])
            self.assertEqual(gp["inspection"]["total_items"], 2)

            # 2) Zaheslovaný .agysync balíček
            blob, fname, _ = create_package_bytes(
                pc_work,
                ["core:rule:AGENTS.md", "core:mcp:demo-mcp"],
                encrypt=True,
                password="SuperTajnéHeslo42!",
                redact_secrets=False,
            )
            self.assertTrue(fname.endswith(".agysync"))

            # Bez hesla vrátí needs_password=True
            st_no_pw = stage_uploaded_package(pc_home, blob, password="")
            self.assertTrue(st_no_pw.get("needs_password"))

            # Se správným heslem odemkne a importuje i skutečný token
            st_ok = stage_uploaded_package(pc_home, blob, password="SuperTajnéHeslo42!")
            self.assertTrue(st_ok["ok"])
            sdir = resolve_staged_dir(pc_home, st_ok["stage_id"])
            imp = run_bundle_import(pc_home, sdir, ["core:mcp:demo-mcp"], allow_while_running=True)
            self.assertTrue(imp["ok"])
            home_mcp = json.loads((pc_home.config_dir / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertEqual(home_mcp["mcpServers"]["demo-mcp"]["headers"]["xc-token"], "secret-token-prace")

    def test_http_server_csrf_and_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pc = _create_fake_pc(Path(tmp), "tester")
            ctx = AppContext(paths=pc)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(ctx))
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                # GET / musí vrátit HTML s tokenem
                html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
                self.assertIn(ctx.token, html)

                # GET /api/bootstrap musí vrátit nalezené položky
                boot = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/bootstrap").read().decode("utf-8"))
                self.assertTrue(boot["ok"])
                self.assertGreaterEqual(boot["inventory"]["total_items"], 5)

                # POST bez CSRF tokenu musí vrátit 403
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/settings",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(req)
                self.assertEqual(cm.exception.code, 403)

                # POST s CSRF tokenem musí projít
                req2 = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/settings",
                    data=json.dumps({"auto_remap_home": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Sync-Token": ctx.token},
                    method="POST",
                )
                res2 = json.loads(urllib.request.urlopen(req2).read().decode("utf-8"))
                self.assertTrue(res2["ok"])

                # /api/health a /api/autosync/status musí fungovat
                health = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health").read().decode("utf-8"))
                self.assertEqual(health["app"], "AntigravitySync")
                astat = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/autosync/status").read().decode("utf-8"))
                self.assertTrue(astat["ok"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_autosync_bidirectional_3way_and_autostart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pc_work = _create_fake_pc(base, "prace")
            pc_home = _create_fake_pc(base, "doma")
            cloud_dir = base / "CloudAuto"

            def make_settings(sel: list[str]) -> dict:
                return {
                    "selected_ids": sel,
                    "auto_remap_home": True,
                    "merge_mcp_on_import": True,
                    "path_mappings": [],
                    "backups_keep_count": 5,
                    "cloud": {"folder_path": str(cloud_dir), "redact_secrets": False},
                    "autosync": {
                        "enabled": True,
                        "transport": "cloud",
                        "mode": "bidirectional",
                        "interval_minutes": 15,
                        "sync_on_startup": True,
                    },
                }

            # 1) První běh v práci -> exportuje do cloudu
            r1 = run_autosync_cycle(pc_work, make_settings(["core:rule:AGENTS.md", "core:skill:moje-mcp"]))
            self.assertTrue(r1["ok"], r1["message"])
            self.assertEqual(r1["exported_count"], 2)

            # 2) První běh doma (s novějším timestampem v cloudu) -> stáhne AGENTS.md z práce
            import time
            time.sleep(0.05)
            # Uděláme AGENTS.md doma starší než v práci, aby v prvním konfliktu vyhrál cloud z práce
            os.utime(pc_home.config_dir / "AGENTS.md", (1700000000, 1700000000))
            r2 = run_autosync_cycle(pc_home, make_settings(["core:rule:AGENTS.md", "core:skill:moje-mcp"]))
            self.assertTrue(r2["ok"], r2["message"])
            self.assertGreaterEqual(r2["imported_count"], 1)
            self.assertIn("Pravidla pro prace", (pc_home.config_dir / "AGENTS.md").read_text(encoding="utf-8"))

            # 3) Opakovaný běh bez změn -> nic neexportuje ani neimportuje
            r3 = run_autosync_cycle(pc_home, make_settings(["core:rule:AGENTS.md", "core:skill:moje-mcp"]))
            self.assertEqual(r3["exported_count"], 0)
            self.assertEqual(r3["imported_count"], 0)

            # 4) Obousměrná změna: doma upravíme AGENTS.md, v práci přibude nový skill
            (pc_home.config_dir / "AGENTS.md").write_text("# Upraveno doma\n", encoding="utf-8")
            r4 = run_autosync_cycle(pc_home, make_settings(["core:rule:AGENTS.md", "core:skill:moje-mcp"]))
            self.assertEqual(r4["exported_count"], 1)

            new_skill = pc_work.config_dir / "skills" / "novy-skill"
            new_skill.mkdir(parents=True, exist_ok=True)
            (new_skill / "SKILL.md").write_text("# Nový skill z práce\n", encoding="utf-8")

            r5 = run_autosync_cycle(
                pc_work,
                make_settings(["core:rule:AGENTS.md", "core:skill:moje-mcp", "core:skill:novy-skill"]),
            )
            self.assertEqual(r5["imported_count"], 1)  # stáhne Upraveno doma
            self.assertEqual(r5["exported_count"], 1)  # odešle novy-skill
            self.assertIn("Upraveno doma", (pc_work.config_dir / "AGENTS.md").read_text(encoding="utf-8"))

            r6 = run_autosync_cycle(pc_home, make_settings(["core:rule:AGENTS.md", "core:skill:moje-mcp"]))
            self.assertEqual(r6["imported_count"], 1)  # stáhne novy-skill
            self.assertTrue((pc_home.config_dir / "skills" / "novy-skill" / "SKILL.md").exists())

            # 5) Test Windows autostart VBS (izolovaně v dočasném APPDATA)
            self.assertFalse(is_windows_autostart_enabled(pc_home))
            as_on = set_windows_autostart(True, pc_home)
            self.assertTrue(as_on["enabled"])
            self.assertTrue(is_windows_autostart_enabled(pc_home))
            as_off = set_windows_autostart(False, pc_home)
            self.assertFalse(as_off["enabled"])
            self.assertFalse(is_windows_autostart_enabled(pc_home))

    def test_i18n_locales_parity_and_html_keys(self) -> None:
        import re

        langs, dicts = load_available_locales()
        codes = [l["code"] for l in langs]
        self.assertIn("cs", codes)
        self.assertIn("en", codes)

        cs_keys = set(dicts["cs"].keys())
        en_keys = set(dicts["en"].keys())
        self.assertEqual(cs_keys, en_keys, f"Rozdíl klíčů: {cs_keys ^ en_keys}")

        html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        used_keys = set(re.findall(r'data-i18n(?:-(?:html|placeholder|title))?="([^"]+)"', html))
        self.assertGreater(len(used_keys), 40)
        missing_cs = used_keys - cs_keys
        missing_en = used_keys - en_keys
        self.assertEqual(missing_cs, set(), f"Chybějící CS klíče z HTML: {missing_cs}")
        self.assertEqual(missing_en, set(), f"Chybějící EN klíče z HTML: {missing_en}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
