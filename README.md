# Antigravity Sync

Lokální webová aplikace pro Windows, která umožňuje přehledně a bezpečně synchronizovat **Google Antigravity** (v rámci jednoho účtu) mezi pracovním a domácím počítačem — s přesným výběrem položek pomocí zaškrtávacích políček.

## Co všechno umí synchronizovat
* **Sdílené jádro (`~/.gemini/config/`)**: globální pravidla (`AGENTS.md`, `GEMINI.md`, `rules/`), jednotlivé skilly + `skills.json`, vlastní pluginy + `plugins.json`, jednotlivé **MCP servery** (sloučení bez mazání lokálních serverů), `hooks.json`, `sidecars/`, projekty a přenosnou část `config.json`.
* **Antigravity Desktop 2.0 (`~/.gemini/antigravity/`)**: Desktop MCP servery, Knowledge Items, `global_workflows/`, jednotlivé **konverzace a artefakty (`brain/`, `conversations/*.db`, `annotations/`)** včetně bezpečného SQLite Online Backupu a sloučení do `conversation_summaries.db`.
* **Antigravity IDE (`%APPDATA%\Antigravity IDE\User\` a `~/.antigravity/`)**: `settings.json`, `keybindings.json`, `tasks.json`, `snippets/`, `argv.json` a seznam nainstalovaných **rozšíření** s možností hromadné doinstalace na druhém PC.
* **Antigravity CLI (`~/.gemini/antigravity-cli/`)**: `settings.json`, `keybindings.json`, sloučení `history.jsonl`, znalosti i konverzace.

## 3 podporované způsoby přenosu
1. **Soukromý GitHub / Git repozitář** – inicializace/klonování, export + commit + push, pull + diff náhled + výběrový import. Ve výchozím stavu rediguje citlivé API klíče/tokeny a při importu zachovává lokální tokeny.
2. **Cloudová složka (OneDrive / Google Drive / Dropbox / NAS)** – automatické vyhledání cloud složek, čistý snapshot (nepoškozuje běžící SQLite databáze), porovnání a výběrový import.
3. **Přenosný balíček (`.agysync` / `.zip`)** – export do jednoho souboru s volitelným šifrováním **AES-256-GCM + PBKDF2-HMAC-SHA256 (600 000 iterací)**. Používá knihovnu `cryptography` s automatickým fallbackem na nativní Windows CNG (`bcrypt.dll`), takže funguje i na čistém PC jen se základním Pythonem.

## Bezpečnostní pojistky
* Automatická záloha před každým importem (`~/.antigravity-sync/backups/`) s obnovou na jedno kliknutí.
* Detekce běžících procesů Antigravity před importem konverzací.
* Automatické přemapování cest uživatelského profilu (`C:\Users\prace` ↔ `C:\Users\doma`) + vlastní pravidla mapování.
* Lokální server naslouchá výhradně na `127.0.0.1` a chrání všechna POST volání relací generovaným CSRF tokenem.

## Automatická synchronizace na pozadí
V záložce **⏱️ Automatika** můžeš jedním přepínačem zapnout:
* **Chytrý obousměrný 3-way sync** v nastavitelném intervalu (5–60 min) přes **Cloudovou složku** nebo **GitHub / Git** — automaticky rozpozná, co bylo změněno lokálně a co na druhém PC, a bez zbytečných zápisů udrží oba počítače v souladu.
* **Tiché spouštění po přihlášení do Windows** (přes uživatelskou složku Startup bez práv správce a bez černého okna konzole). Případně lze použít spouštěč **`spustit_na_pozadi.vbs`** nebo jednorázový CLI příkaz `python app.py --sync-once`.

## Spuštění
Dvojklikem na **`spustit.bat`** (pokud už služba běží na pozadí, jen otevře prohlížeč) nebo tiše přes **`spustit_na_pozadi.vbs`**, případně v terminálu:

```powershell
python app.py
```

Volitelné parametry:
* `--port 8765` – vlastní port
* `--no-browser` – neotevírat automaticky prohlížeč
* `--sync-once` – provede jeden cyklus automatické synchronizace a skončí
