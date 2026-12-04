# Antigravity Sync

> **Languages / Jazyky:** 🇬🇧 English & 🇨🇿 Čeština built in (easily extensible with any new locale JSON).

A local Windows web application for safely and selectively synchronizing **Google Antigravity** (Desktop 2.0, IDE, and CLI) within a single account across work and home PCs — with checkbox selection, diff preview, automatic backups, and optional silent background auto-sync.

---

## What It Synchronizes
* **Shared Core (`~/.gemini/config/`)**: global rules (`AGENTS.md`, `GEMINI.md`, `rules/`), individual skills + `skills.json`, custom plugins + `plugins.json`, individual **MCP servers** (smart merge preserving local servers & tokens), `hooks.json`, `sidecars/`, project configs, and portable `config.json` preferences.
* **Antigravity Desktop 2.0 (`~/.gemini/antigravity/`)**: Desktop MCP servers, Knowledge Items, `global_workflows/`, and individual **conversations & artifacts (`brain/`, `conversations/*.db`, `annotations/`)** with safe SQLite Online Backup and `conversation_summaries.db` merging.
* **Antigravity IDE (`%APPDATA%\Antigravity IDE\User\` & `~/.antigravity/`)**: `settings.json`, `keybindings.json`, `tasks.json`, `snippets/`, `argv.json`, and installed **extension list** with one-click install on the target PC.
* **Antigravity CLI (`~/.gemini/antigravity-cli/`)**: `settings.json`, `keybindings.json`, deduplicated `history.jsonl` merge, knowledge, and conversations.

## 3 Supported Sync Methods
1. **Private GitHub / Git repository** – init/clone, export + commit + push, pull + diff preview + selective import. Redacts sensitive API keys/tokens by default while preserving local tokens on import.
2. **Cloud folder (OneDrive / Google Drive / Dropbox / NAS)** – auto-detects cloud folders, performs fast incremental snapshots (never mounts live SQLite DBs directly in cloud), compare & selective import.
3. **Portable package (`.agysync` / `.zip`)** – single-file export with optional **AES-256-GCM + PBKDF2-HMAC-SHA256 (600,000 iterations)** encryption. Uses `cryptography` with an automatic native Windows CNG (`bcrypt.dll`) fallback — works with plain Python 3 and **zero `pip install`**.

## Automatic Background Sync
In the **⏱️ Auto-Sync / Automatika** tab you can enable:
* **Smart 3-way bidirectional sync** on an interval (5–60 min) over Cloud Folder or Git — sends local changes and pulls remote changes safely (deferring SQLite conversation imports automatically if Antigravity is running).
* **Silent launch on Windows login** via your user `Startup` folder (no admin rights, no console window). You can also launch silently anytime with `spustit_na_pozadi.vbs` or run a single headless cycle via `python app.py --sync-once`.

## Quick Start
Double-click **`spustit.bat`** (opens the browser; if the background server is already running, it opens the existing instance) or run:

```powershell
python app.py
```

Optional CLI flags:
* `--port 8765` – custom localhost port
* `--no-browser` – start without opening a browser tab
* `--sync-once` – run one auto-sync cycle and exit

## Adding More Languages (i18n)
All UI translations live in `frontend/locales/` (`en.json`, `cs.json`). To add another language (e.g., German `de.json` or Slovak `sk.json`):
1. Copy `frontend/locales/en.json` to `frontend/locales/<code>.json`.
2. Update `_meta` (`code`, `label`, `flag`, `dateLocale`) and translate the strings.
3. Reload the app — `app.py` automatically discovers every `*.json` file in `frontend/locales/` and adds it to the language selector.

---

## 🇨🇿 Česky (Stručný přehled)
Lokální aplikace pro Windows, která umožňuje přehledně a bezpečně synchronizovat **Google Antigravity** (Desktop 2.0, IDE i CLI) mezi pracovním a domácím počítačem v rámci jednoho účtu:
* **Výběr po položkách** (pravidla, skilly, pluginy, jednotlivé MCP servery, nastavení i rozšíření IDE, CLI, Knowledge Items i jednotlivé konverzace).
* **3 přenosy:** soukromý GitHub/Git, cloudová složka (OneDrive / Google Drive / Dropbox / NAS) a přenosný `.zip` / zaheslovaný AES-256-GCM `.agysync` balíček (funguje i bez `pip install`).
* **Automatická synchronizace na pozadí** (chytrý 3-way obousměrný sync + tiché spouštění po přihlášení do Windows bez černého okna konzole).
* **Bezpečnostní pojistky:** automatická záloha před každým importem s obnovením na jedno kliknutí, přemapování cest uživatelských profilů Windows (`C:\Users\prace` ↔ `C:\Users\doma`), detekce běžících procesů Antigravity a lokální server omezený na `127.0.0.1` s CSRF ochranou.

**Spuštění:** dvojklikem na `spustit.bat` (nebo tiše na pozadí přes `spustit_na_pozadi.vbs`). Přepínač jazyka (🇨🇿 Čeština / 🇬🇧 English) najdeš přímo v pravém horním rohu aplikace.

## License
Released under the [MIT License](LICENSE).
