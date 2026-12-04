"""Skenování všech synchronizovatelných položek Antigravity (Core, Desktop, IDE, CLI)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .paths import AntigravityPaths
from .secrets_scan import scan_dict_for_secrets, scan_text_for_secrets

# Bezpečný přenosný subset z ~/.gemini/config/config.json (bez lokálních oprávnění/cest)
PORTABLE_CONFIG_KEYS = {
    "userSettings",
    "theme",
    "appearance",
    "defaultModel",
    "model",
    "notifications",
    "conversationWidth",
    "language",
    "defaultRulesBudget",
}

CATEGORY_META: dict[str, dict[str, Any]] = {
    "core_rules": {
        "label": "Globální pravidla",
        "surface": "core",
        "order": 10,
        "description": "Globální instrukce (AGENTS.md, GEMINI.md, rules/) platné pro všechny agenty",
    },
    "core_skills": {
        "label": "Globální skilly",
        "surface": "core",
        "order": 20,
        "description": "Vlastní skilly z ~/.gemini/config/skills a registr skills.json",
    },
    "core_plugins": {
        "label": "Vlastní pluginy",
        "surface": "core",
        "order": 30,
        "description": "Pluginové balíčky v ~/.gemini/config/plugins a registr plugins.json",
    },
    "core_mcp": {
        "label": "MCP servery",
        "surface": "core",
        "order": 40,
        "description": "Výběr po jednotlivých MCP serverech (sdílený config i Desktop)",
    },
    "core_advanced": {
        "label": "Hooky, sidecary, projekty a nastavení",
        "surface": "core",
        "order": 50,
        "description": "hooks.json, sidecars, konfigurace projektů a volitelné lokální soubory",
    },
    "ide_config": {
        "label": "Antigravity IDE – nastavení",
        "surface": "ide",
        "order": 60,
        "description": "settings.json, klávesové zkratky, úlohy, snippets a argv.json",
    },
    "ide_extensions": {
        "label": "Antigravity IDE – rozšíření",
        "surface": "ide",
        "order": 70,
        "description": "Seznam nainstalovaných rozšíření s možností doinstalace na druhém PC",
    },
    "cli_config": {
        "label": "Antigravity CLI",
        "surface": "cli",
        "order": 80,
        "description": "Nastavení, zkratky a historie příkazů CLI (~/.gemini/antigravity-cli)",
    },
    "knowledge": {
        "label": "Knowledge Items a Workflows",
        "surface": "desktop",
        "order": 90,
        "description": "Uložené znalosti napříč konverzacemi a globální workflows",
    },
    "conversations": {
        "label": "Konverzace a artefakty (brain)",
        "surface": "desktop",
        "order": 100,
        "description": "Jednotlivé chaty včetně SQLite databáze, artefaktů a anotací",
    },
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:16]


def _dir_stats(path: Path, compute_hash: bool = True) -> tuple[int, float, int, str]:
    """Vrátí (size_bytes, latest_mtime, file_count, content_hash)."""
    total_size = 0
    latest_mtime = 0.0
    file_count = 0
    h = hashlib.sha256()

    if not path.exists():
        return 0, 0.0, 0, ""

    files: list[Path] = []
    for p in path.rglob("*"):
        try:
            if p.is_file():
                files.append(p)
        except OSError:
            continue

    files.sort(key=lambda x: x.relative_to(path).as_posix().lower())
    for f in files:
        try:
            st = f.stat()
            total_size += st.st_size
            if st.st_mtime > latest_mtime:
                latest_mtime = st.st_mtime
            file_count += 1
            rel = f.relative_to(path).as_posix()
            h.update(rel.encode("utf-8"))
            if compute_hash and total_size <= 10 * 1024 * 1024:
                with f.open("rb") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        h.update(chunk)
            else:
                h.update(f":{st.st_size}:{int(st.st_mtime)}".encode("utf-8"))
        except OSError:
            continue

    return total_size, latest_mtime, file_count, h.hexdigest()[:16]


def _parse_frontmatter_desc(md_path: Path) -> str:
    """Vytáhne krátký popis z YAML frontmatteru (SKILL.md) nebo prvního neprázdného řádku."""
    try:
        text = md_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r"^description:\s*(.+)$", text[:2000], flags=re.MULTILINE)
    if m:
        desc = m.group(1).strip().strip("\"'")
        if desc and desc not in (">-", "|", ">"):
            return desc[:140]
    for line in text.splitlines():
        s = line.strip().lstrip("#").strip()
        if s and not s.startswith("---"):
            return s[:140]
    return ""


def _read_json_safe(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _file_item(
    item_id: str,
    category: str,
    surface: str,
    name: str,
    description: str,
    path: Path,
    *,
    kind: str = "file",
    risk: str = "safe",
    default_selected: bool = True,
    scan_secrets: bool = True,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    st = path.stat()
    secret_fields: list[str] = []
    if scan_secrets and st.st_size <= 1_000_000:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            if path.suffix.lower() == ".json":
                parsed = _read_json_safe(path)
                if isinstance(parsed, (dict, list)):
                    secret_fields = scan_dict_for_secrets(parsed)
                else:
                    secret_fields = scan_text_for_secrets(text)
            else:
                secret_fields = scan_text_for_secrets(text)
        except OSError:
            pass

    return {
        "id": item_id,
        "category": category,
        "surface": surface,
        "name": name,
        "description": description,
        "kind": kind,
        "source_path": str(path),
        "size_bytes": st.st_size,
        "mtime": st.st_mtime,
        "hash": _sha256_file(path),
        "has_secrets": bool(secret_fields),
        "secret_fields": secret_fields,
        "risk": risk,
        "default_selected": default_selected,
        "meta": meta or {},
    }


def _discover_mcp_file(
    items: list[dict[str, Any]],
    mcp_path: Path,
    id_prefix: str,
    surface: str,
    origin_label: str,
) -> None:
    if not mcp_path.exists():
        return
    data = _read_json_safe(mcp_path)
    if not isinstance(data, dict):
        return
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return

    st = mcp_path.stat()
    for srv_name, srv_cfg in sorted(servers.items()):
        if not isinstance(srv_cfg, dict):
            continue
        encoded = json.dumps(srv_cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")
        secret_fields = scan_dict_for_secrets(srv_cfg)
        endpoint = srv_cfg.get("url") or srv_cfg.get("serverUrl") or srv_cfg.get("command") or ""
        transport = "HTTP" if (srv_cfg.get("url") or srv_cfg.get("serverUrl")) else "Stdio"
        items.append(
            {
                "id": f"{id_prefix}:mcp:{srv_name}",
                "category": "core_mcp",
                "surface": surface,
                "name": f"{srv_name} ({origin_label})",
                "description": f"{transport} MCP server · {str(endpoint)[:90]}",
                "kind": "mcp_server",
                "source_path": str(mcp_path),
                "size_bytes": len(encoded),
                "mtime": st.st_mtime,
                "hash": _sha256_bytes(encoded),
                "has_secrets": bool(secret_fields),
                "secret_fields": secret_fields,
                "risk": "caution" if secret_fields else "safe",
                "default_selected": True,
                "meta": {
                    "server_name": srv_name,
                    "origin": origin_label,
                    "transport": transport,
                    "endpoint": str(endpoint),
                },
            }
        )


def _read_conversation_summaries(db_path: Path) -> dict[str, dict[str, Any]]:
    """Načte názvy a metadata konverzací z conversation_summaries.db striktně read-only."""
    result: dict[str, dict[str, Any]] = {}
    if not db_path.exists():
        return result
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            """
            SELECT conversation_id, title, preview, step_count, last_modified_time,
                   workspace_uris, source, project_id, parent_conversation_id
            FROM conversation_summaries
            """
        )
        for row in cur.fetchall():
            cid = row["conversation_id"]
            if cid:
                result[cid] = {
                    "title": (row["title"] or "").strip(),
                    "preview": (row["preview"] or "").strip()[:140],
                    "step_count": int(row["step_count"] or 0),
                    "last_modified_time": str(row["last_modified_time"] or ""),
                    "workspace_uris": str(row["workspace_uris"] or ""),
                    "source": str(row["source"] or ""),
                    "project_id": str(row["project_id"] or ""),
                    "parent_conversation_id": str(row["parent_conversation_id"] or ""),
                }
    except Exception:
        return result
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return result


def _discover_conversations(
    items: list[dict[str, Any]],
    root_dir: Path,
    id_prefix: str,
    surface: str,
    surface_label: str,
) -> None:
    conv_dir = root_dir / "conversations"
    brain_dir = root_dir / "brain"
    ann_dir = root_dir / "annotations"
    chap_dir = root_dir / "chapter_titles"
    if not conv_dir.exists() and not brain_dir.exists():
        return

    summaries = _read_conversation_summaries(root_dir / "conversation_summaries.db")

    conv_files: dict[str, Path] = {}
    if conv_dir.exists():
        for entry in conv_dir.iterdir():
            if entry.is_file() and entry.suffix.lower() in (".db", ".pb"):
                conv_files[entry.stem] = entry

    brain_dirs: dict[str, Path] = {}
    if brain_dir.exists():
        for entry in brain_dir.iterdir():
            if entry.is_dir() and not entry.name.startswith(".") and entry.name.lower() != "tempmediastorage":
                brain_dirs[entry.name] = entry

    all_ids = sorted(set(conv_files.keys()) | set(brain_dirs.keys()))
    discovered_convs: list[dict[str, Any]] = []

    for cid in all_ids:
        cfile = conv_files.get(cid)
        bdir = brain_dirs.get(cid)
        total_size = 0
        latest_mtime = 0.0
        parts: list[str] = []

        if cfile and cfile.exists():
            try:
                st = cfile.stat()
                total_size += st.st_size
                latest_mtime = max(latest_mtime, st.st_mtime)
                parts.append(cfile.name)
            except OSError:
                pass

        brain_file_count = 0
        if bdir and bdir.exists():
            b_size, b_mtime, brain_file_count, _ = _dir_stats(bdir, compute_hash=False)
            total_size += b_size
            latest_mtime = max(latest_mtime, b_mtime)
            parts.append(f"brain ({brain_file_count} souborů)")

        if ann_dir.exists():
            for af in ann_dir.glob(f"{cid}*"):
                if af.is_file():
                    try:
                        total_size += af.stat().st_size
                    except OSError:
                        pass
        if chap_dir.exists():
            for cf in chap_dir.glob(f"{cid}*"):
                if cf.is_file():
                    try:
                        total_size += cf.stat().st_size
                    except OSError:
                        pass

        meta_row = summaries.get(cid, {})
        title = meta_row.get("title") or f"Konverzace {cid[:8]}"
        step_count = meta_row.get("step_count", 0)
        ws_uri = meta_row.get("workspace_uris", "")
        desc_bits = [surface_label]
        if step_count:
            desc_bits.append(f"{step_count} kroků")
        if parts:
            desc_bits.append(", ".join(parts))

        sig = f"{cid}:{total_size}:{int(latest_mtime)}".encode("utf-8")
        discovered_convs.append(
            {
                "id": f"{id_prefix}:conv:{cid}",
                "category": "conversations",
                "surface": surface,
                "name": title,
                "description": " · ".join(desc_bits),
                "kind": "conversation",
                "source_path": str(cfile or bdir or root_dir),
                "size_bytes": total_size,
                "mtime": latest_mtime,
                "hash": _sha256_bytes(sig),
                "has_secrets": False,
                "secret_fields": [],
                "risk": "caution",
                "default_selected": False,
                "meta": {
                    "conversation_id": cid,
                    "root_dir": str(root_dir),
                    "surface_key": id_prefix,
                    "step_count": step_count,
                    "workspace_uris": ws_uri,
                    "last_modified_time": meta_row.get("last_modified_time", ""),
                    "preview": meta_row.get("preview", ""),
                    "has_db": bool(cfile),
                    "has_brain": bool(bdir),
                    "brain_files": brain_file_count,
                },
            }
        )

    # Seřadit od nejnovějších
    discovered_convs.sort(key=lambda x: x["mtime"], reverse=True)
    items.extend(discovered_convs)


def _discover_knowledge(
    items: list[dict[str, Any]],
    root_dir: Path,
    id_prefix: str,
    surface: str,
    surface_label: str,
) -> None:
    k_dir = root_dir / "knowledge"
    if not k_dir.exists():
        return
    for entry in sorted(k_dir.iterdir(), key=lambda x: x.name.lower()):
        if entry.name.startswith(".") or entry.name.lower().endswith(".lock"):
            continue
        if entry.is_dir():
            sz, mt, cnt, h = _dir_stats(entry)
            items.append(
                {
                    "id": f"{id_prefix}:knowledge:{entry.name}",
                    "category": "knowledge",
                    "surface": surface,
                    "name": f"{entry.name} ({surface_label})",
                    "description": f"Knowledge Item · {cnt} souborů",
                    "kind": "dir",
                    "source_path": str(entry),
                    "size_bytes": sz,
                    "mtime": mt,
                    "hash": h,
                    "has_secrets": False,
                    "secret_fields": [],
                    "risk": "safe",
                    "default_selected": True,
                    "meta": {"entry_name": entry.name},
                }
            )
        elif entry.is_file():
            items.append(
                _file_item(
                    f"{id_prefix}:knowledge_file:{entry.name}",
                    "knowledge",
                    surface,
                    f"{entry.name} ({surface_label})",
                    f"Knowledge soubor ({surface_label})",
                    entry,
                    default_selected=True,
                )
            )


def discover_all(paths: AntigravityPaths | None = None) -> dict[str, Any]:
    """Naskenuje všechny podporované položky na tomto počítači."""
    p = paths or AntigravityPaths.detect()
    items: list[dict[str, Any]] = []

    # 1. Globální pravidla (~/.gemini/config/AGENTS.md, GEMINI.md, rules/, legacy ~/.gemini/GEMINI.md)
    for fname, label in [
        ("AGENTS.md", "Globální pravidla (AGENTS.md)"),
        ("GEMINI.md", "Globální pravidla (GEMINI.md)"),
    ]:
        fp = p.config_dir / fname
        if fp.exists() and fp.is_file():
            items.append(
                _file_item(
                    f"core:rule:{fname}",
                    "core_rules",
                    "core",
                    label,
                    _parse_frontmatter_desc(fp) or f"Sdílená pravidla v ~/.gemini/config/{fname}",
                    fp,
                    default_selected=True,
                )
            )

    legacy_gemini_md = p.gemini_root / "GEMINI.md"
    if legacy_gemini_md.exists() and legacy_gemini_md.is_file():
        items.append(
            _file_item(
                "core:legacy_rule:GEMINI.md",
                "core_rules",
                "core",
                "Legacy pravidla (~/.gemini/GEMINI.md)",
                _parse_frontmatter_desc(legacy_gemini_md) or "Starší globální soubor pravidel",
                legacy_gemini_md,
                default_selected=True,
            )
        )

    rules_dir = p.config_dir / "rules"
    if rules_dir.exists() and rules_dir.is_dir():
        for rf in sorted(rules_dir.iterdir(), key=lambda x: x.name.lower()):
            if rf.is_file():
                items.append(
                    _file_item(
                        f"core:rule_file:{rf.name}",
                        "core_rules",
                        "core",
                        f"Pravidlo: {rf.name}",
                        _parse_frontmatter_desc(rf) or f"~/.gemini/config/rules/{rf.name}",
                        rf,
                        default_selected=True,
                    )
                )

    # 2. Globální skilly (~/.gemini/config/skills/* + skills.json)
    skills_dir = p.config_dir / "skills"
    if skills_dir.exists() and skills_dir.is_dir():
        for sd in sorted(skills_dir.iterdir(), key=lambda x: x.name.lower()):
            if not sd.is_dir():
                continue
            sz, mt, cnt, h = _dir_stats(sd)
            skill_md = sd / "SKILL.md"
            desc = _parse_frontmatter_desc(skill_md) if skill_md.exists() else f"Skill ({cnt} souborů)"
            items.append(
                {
                    "id": f"core:skill:{sd.name}",
                    "category": "core_skills",
                    "surface": "core",
                    "name": f"Skill: /{sd.name}",
                    "description": desc,
                    "kind": "dir",
                    "source_path": str(sd),
                    "size_bytes": sz,
                    "mtime": mt,
                    "hash": h,
                    "has_secrets": False,
                    "secret_fields": [],
                    "risk": "safe",
                    "default_selected": True,
                    "meta": {"skill_name": sd.name, "file_count": cnt},
                }
            )

    skills_json = p.config_dir / "skills.json"
    if skills_json.exists() and skills_json.is_file():
        items.append(
            _file_item(
                "core:file:skills.json",
                "core_skills",
                "core",
                "skills.json (registr cest ke skillům)",
                "Explicitní cesty a dědění skillů (~/.gemini/config/skills.json)",
                skills_json,
                default_selected=True,
            )
        )

    # 3. Vlastní pluginy (~/.gemini/config/plugins/* + plugins.json)
    plugins_dir = p.config_dir / "plugins"
    if plugins_dir.exists() and plugins_dir.is_dir():
        for pd in sorted(plugins_dir.iterdir(), key=lambda x: x.name.lower()):
            if not pd.is_dir():
                continue
            sz, mt, cnt, h = _dir_stats(pd)
            manifest = _read_json_safe(pd / "plugin.json") or {}
            disp_name = manifest.get("displayName") or manifest.get("name") or pd.name
            desc = manifest.get("description") or f"Vlastní plugin ({cnt} souborů)"
            mcp_secrets: list[str] = []
            pmcp = _read_json_safe(pd / "mcp_config.json")
            if isinstance(pmcp, dict):
                mcp_secrets = scan_dict_for_secrets(pmcp)
            items.append(
                {
                    "id": f"core:plugin:{pd.name}",
                    "category": "core_plugins",
                    "surface": "core",
                    "name": f"Plugin: {disp_name}",
                    "description": desc,
                    "kind": "dir",
                    "source_path": str(pd),
                    "size_bytes": sz,
                    "mtime": mt,
                    "hash": h,
                    "has_secrets": bool(mcp_secrets),
                    "secret_fields": mcp_secrets,
                    "risk": "caution" if mcp_secrets else "safe",
                    "default_selected": True,
                    "meta": {"plugin_dir": pd.name, "file_count": cnt},
                }
            )

    plugins_json = p.config_dir / "plugins.json"
    if plugins_json.exists() and plugins_json.is_file():
        items.append(
            _file_item(
                "core:file:plugins.json",
                "core_plugins",
                "core",
                "plugins.json (registr cest k pluginům)",
                "Explicitní cesty a dědění pluginů (~/.gemini/config/plugins.json)",
                plugins_json,
                default_selected=True,
            )
        )

    # 4. MCP servery (jednotlivě ze sdíleného i desktopového mcp_config.json)
    _discover_mcp_file(items, p.config_dir / "mcp_config.json", "core", "core", "Sdílený config")
    _discover_mcp_file(items, p.desktop_dir / "mcp_config.json", "desktop", "desktop", "Desktop")

    # 5. Pokročilé: hooks.json, sidecars/, projects/, config.json (přenosná část), OAuth tokeny
    hooks_json = p.config_dir / "hooks.json"
    if hooks_json.exists() and hooks_json.is_file():
        items.append(
            _file_item(
                "core:file:hooks.json",
                "core_advanced",
                "core",
                "hooks.json (životní cyklus agenta)",
                "Vlastní hooky spouštěné při událostech agenta",
                hooks_json,
                default_selected=True,
            )
        )

    sidecars_dir = p.config_dir / "sidecars"
    if sidecars_dir.exists() and sidecars_dir.is_dir():
        for sc in sorted(sidecars_dir.iterdir(), key=lambda x: x.name.lower()):
            if sc.is_dir():
                sz, mt, cnt, h = _dir_stats(sc)
                items.append(
                    {
                        "id": f"core:sidecar:{sc.name}",
                        "category": "core_advanced",
                        "surface": "core",
                        "name": f"Sidecar: {sc.name}",
                        "description": f"Sidecar konfigurace ({cnt} souborů)",
                        "kind": "dir",
                        "source_path": str(sc),
                        "size_bytes": sz,
                        "mtime": mt,
                        "hash": h,
                        "has_secrets": False,
                        "secret_fields": [],
                        "risk": "safe",
                        "default_selected": True,
                        "meta": {"sidecar_name": sc.name},
                    }
                )
            elif sc.is_file():
                items.append(
                    _file_item(
                        f"core:sidecar_file:{sc.name}",
                        "core_advanced",
                        "core",
                        f"Sidecar: {sc.name}",
                        f"~/.gemini/config/sidecars/{sc.name}",
                        sc,
                        default_selected=True,
                    )
                )

    config_json = p.config_dir / "config.json"
    if config_json.exists() and config_json.is_file():
        cfg_data = _read_json_safe(config_json)
        if isinstance(cfg_data, dict):
            portable = {k: v for k, v in cfg_data.items() if k in PORTABLE_CONFIG_KEYS}
            if portable:
                encoded = json.dumps(portable, ensure_ascii=False, sort_keys=True).encode("utf-8")
                st = config_json.stat()
                items.append(
                    {
                        "id": "core:config:portable",
                        "category": "core_advanced",
                        "surface": "core",
                        "name": "config.json (přenosné předvolby)",
                        "description": f"Bezpečně vybrané klíče ({', '.join(sorted(portable.keys()))}) bez lokálních cest",
                        "kind": "json_subset",
                        "source_path": str(config_json),
                        "size_bytes": len(encoded),
                        "mtime": st.st_mtime,
                        "hash": _sha256_bytes(encoded),
                        "has_secrets": False,
                        "secret_fields": [],
                        "risk": "caution",
                        "default_selected": False,
                        "meta": {"keys": sorted(portable.keys())},
                    }
                )

    projects_dir = p.config_dir / "projects"
    if projects_dir.exists() and projects_dir.is_dir():
        for pf in sorted(projects_dir.glob("*.json"), key=lambda x: x.name.lower()):
            pdata = _read_json_safe(pf) or {}
            proj_name = (
                pdata.get("name")
                or pdata.get("displayName")
                or pdata.get("rootPath")
                or pdata.get("workspaceUri")
                or pf.stem
            )
            items.append(
                _file_item(
                    f"core:project:{pf.name}",
                    "core_advanced",
                    "core",
                    f"Projekt: {str(proj_name)[:60]}",
                    f"Nastavení projektu ({pf.name}) · při importu přemapuje cesty",
                    pf,
                    risk="caution",
                    default_selected=False,
                    meta={"filename": pf.name},
                )
            )

    oauth_tokens = p.desktop_dir / "mcp_oauth_tokens.json"
    if oauth_tokens.exists() and oauth_tokens.is_file():
        it = _file_item(
            "desktop:file:mcp_oauth_tokens.json",
            "core_advanced",
            "desktop",
            "mcp_oauth_tokens.json (OAuth tokeny MCP)",
            "CITLIVÉ: Přihlašovací OAuth tokeny MCP serverů – doporučeno jen do zaheslovaného balíčku!",
            oauth_tokens,
            risk="sensitive",
            default_selected=False,
            scan_secrets=False,
        )
        it["has_secrets"] = True
        it["secret_fields"] = ["OAuth přístupové tokeny"]
        items.append(it)

    # 6. Antigravity IDE – nastavení, klávesové zkratky, snippets, argv.json
    ide_files = [
        ("settings.json", "IDE: settings.json", "Nastavení editoru Antigravity IDE", True),
        ("keybindings.json", "IDE: keybindings.json", "Vlastní klávesové zkratky Antigravity IDE", True),
        ("tasks.json", "IDE: tasks.json", "Uživatelské úlohy (tasks.json)", True),
        ("syncLocalSettings.json", "IDE: syncLocalSettings.json", "Lokální synchronizační nastavení IDE", False),
    ]
    for fname, label, desc, def_sel in ide_files:
        fp = p.ide_user_dir / fname
        if fp.exists() and fp.is_file():
            items.append(
                _file_item(
                    f"ide:file:{fname}",
                    "ide_config",
                    "ide",
                    label,
                    desc,
                    fp,
                    default_selected=def_sel,
                )
            )

    snippets_dir = p.ide_user_dir / "snippets"
    if snippets_dir.exists() and snippets_dir.is_dir():
        sz, mt, cnt, h = _dir_stats(snippets_dir)
        if cnt > 0:
            items.append(
                {
                    "id": "ide:dir:snippets",
                    "category": "ide_config",
                    "surface": "ide",
                    "name": "IDE: snippets/",
                    "description": f"Vlastní kódové snippety ({cnt} souborů)",
                    "kind": "dir",
                    "source_path": str(snippets_dir),
                    "size_bytes": sz,
                    "mtime": mt,
                    "hash": h,
                    "has_secrets": False,
                    "secret_fields": [],
                    "risk": "safe",
                    "default_selected": True,
                    "meta": {"file_count": cnt},
                }
            )

    argv_json = p.ide_ext_root / "argv.json"
    if argv_json.exists() and argv_json.is_file():
        items.append(
            _file_item(
                "ide:file:argv.json",
                "ide_config",
                "ide",
                "IDE: argv.json",
                "Parametry spuštění Antigravity IDE (~/.antigravity/argv.json)",
                argv_json,
                default_selected=False,
            )
        )

    # 7. Antigravity IDE – rozšíření (manifest z extensions.json)
    ext_json = p.ide_ext_root / "extensions" / "extensions.json"
    if ext_json.exists() and ext_json.is_file():
        ext_list = _read_json_safe(ext_json)
        if isinstance(ext_list, list):
            st = ext_json.stat()
            seen_ext: set[str] = set()
            for entry in ext_list:
                if not isinstance(entry, dict):
                    continue
                ident = entry.get("identifier") or {}
                ext_id = ident.get("id") if isinstance(ident, dict) else None
                if not ext_id or ext_id.lower() in seen_ext:
                    continue
                seen_ext.add(ext_id.lower())
                ver = str(entry.get("version") or "")
                meta_obj = entry.get("metadata") or {}
                pub_disp = meta_obj.get("publisherDisplayName") or ext_id.split(".")[0]
                sig = f"{ext_id}@{ver}".encode("utf-8")
                items.append(
                    {
                        "id": f"ide:ext:{ext_id}",
                        "category": "ide_extensions",
                        "surface": "ide",
                        "name": ext_id,
                        "description": f"Rozšíření IDE · v{ver} · autor: {pub_disp}",
                        "kind": "ide_extension",
                        "source_path": str(ext_json),
                        "size_bytes": len(sig),
                        "mtime": st.st_mtime,
                        "hash": _sha256_bytes(sig),
                        "has_secrets": False,
                        "secret_fields": [],
                        "risk": "safe",
                        "default_selected": True,
                        "meta": {
                            "extension_id": ext_id,
                            "version": ver,
                            "publisher": pub_disp,
                        },
                    }
                )

    # 8. Antigravity CLI (~/.gemini/antigravity-cli/)
    for fname, label, desc, kind, def_sel in [
        ("settings.json", "CLI: settings.json", "Nastavení Antigravity CLI (agy)", "file", True),
        ("keybindings.json", "CLI: keybindings.json", "Klávesové zkratky CLI", "file", True),
        ("history.jsonl", "CLI: history.jsonl", "Historie příkazů CLI (při importu se bezpečně sloučí)", "jsonl", False),
    ]:
        fp = p.cli_dir / fname
        if fp.exists() and fp.is_file():
            items.append(
                _file_item(
                    f"cli:file:{fname}",
                    "cli_config",
                    "cli",
                    label,
                    desc,
                    fp,
                    kind=kind,
                    default_selected=def_sel,
                )
            )

    # 9. Knowledge Items + Global Workflows
    _discover_knowledge(items, p.desktop_dir, "desktop", "desktop", "Desktop")
    _discover_knowledge(items, p.ide_gemini_dir, "ide", "ide", "IDE")
    _discover_knowledge(items, p.cli_dir, "cli", "cli", "CLI")

    gw_dir = p.desktop_dir / "global_workflows"
    if gw_dir.exists() and gw_dir.is_dir():
        sz, mt, cnt, h = _dir_stats(gw_dir)
        if cnt > 0:
            items.append(
                {
                    "id": "desktop:dir:global_workflows",
                    "category": "knowledge",
                    "surface": "desktop",
                    "name": "Globální workflows",
                    "description": f"~/.gemini/antigravity/global_workflows ({cnt} souborů)",
                    "kind": "dir",
                    "source_path": str(gw_dir),
                    "size_bytes": sz,
                    "mtime": mt,
                    "hash": h,
                    "has_secrets": False,
                    "secret_fields": [],
                    "risk": "safe",
                    "default_selected": True,
                    "meta": {"file_count": cnt},
                }
            )

    # 10. Konverzace a artefakty (Desktop, IDE, CLI)
    _discover_conversations(items, p.desktop_dir, "desktop", "desktop", "Desktop")
    _discover_conversations(items, p.ide_gemini_dir, "ide", "ide", "IDE")
    _discover_conversations(items, p.cli_dir, "cli", "cli", "CLI")

    # Sestavit přehled kategorií se skutečným počtem položek
    categories = []
    for cat_key, cat_info in sorted(CATEGORY_META.items(), key=lambda kv: kv[1]["order"]):
        cat_items = [it for it in items if it["category"] == cat_key]
        categories.append(
            {
                "key": cat_key,
                "label": cat_info["label"],
                "surface": cat_info["surface"],
                "description": cat_info["description"],
                "count": len(cat_items),
                "total_size": sum(it["size_bytes"] for it in cat_items),
            }
        )

    return {
        "categories": categories,
        "items": items,
        "total_items": len(items),
        "total_size": sum(it["size_bytes"] for it in items),
    }
