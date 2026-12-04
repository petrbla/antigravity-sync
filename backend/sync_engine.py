"""Hlavní synchronizační engine: export, inspekce, diff, mapování cest, zálohy a import."""

from __future__ import annotations

import copy
import difflib
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .discovery import PORTABLE_CONFIG_KEYS, discover_all
from .paths import AntigravityPaths, detect_running_antigravity, find_antigravity_ide_cli, get_machine_info
from .secrets_scan import REDACTED_PLACEHOLDER, redact_dict_secrets
from .sqlite_merge import export_conversation_summary, merge_conversation_summary, safe_sqlite_backup

BUNDLE_FORMAT_VERSION = 1


# ---------------------------------------------------------------------------
# Přemapování cest mezi Windows PC (jiný uživatel / jiný disk)
# ---------------------------------------------------------------------------
class PathRemapper:
    """Přemapovává absolutní cesty i file:// URI mezi zdrojovým a cílovým PC."""

    def __init__(
        self,
        source_home: str = "",
        target_home: str = "",
        auto_remap_home: bool = True,
        custom_mappings: list[dict[str, Any]] | None = None,
    ) -> None:
        self.pairs: list[tuple[str, str]] = []
        if auto_remap_home and source_home and target_home:
            if source_home.rstrip("\\/").lower() != target_home.rstrip("\\/").lower():
                self._add_pair(source_home, target_home)
        for rule in custom_mappings or []:
            if not rule.get("enabled", True):
                continue
            src = (rule.get("from") or "").strip()
            dst = (rule.get("to") or "").strip()
            if src and dst and src.lower() != dst.lower():
                self._add_pair(src, dst)

    def _add_pair(self, src: str, dst: str) -> None:
        src_clean = src.rstrip("\\/")
        dst_clean = dst.rstrip("\\/")
        src_win = src_clean.replace("/", "\\")
        dst_win = dst_clean.replace("/", "\\")
        src_posix = src_clean.replace("\\", "/")
        dst_posix = dst_clean.replace("\\", "/")

        # Různé reprezentace stejné cesty (JSON escaped, Windows, POSIX, file:/// URI)
        variants = [
            (src_win.replace("\\", "\\\\"), dst_win.replace("\\", "\\\\")),
            (src_win, dst_win),
            (f"file:///{src_posix}", f"file:///{dst_posix}"),
            (
                f"file:///{quote(src_posix, safe='/')}",
                f"file:///{quote(dst_posix, safe='/')}",
            ),
            (src_posix, dst_posix),
        ]
        # Také malé písmeno disku v VS Code URI (file:///c%3A/...)
        if len(src_posix) >= 2 and src_posix[1] == ":" and len(dst_posix) >= 2 and dst_posix[1] == ":":
            src_lower_drive = src_posix[0].lower() + "%3A" + src_posix[2:]
            dst_lower_drive = dst_posix[0].lower() + "%3A" + dst_posix[2:]
            variants.append((f"file:///{src_lower_drive}", f"file:///{dst_lower_drive}"))
            variants.append((f"file:///{src_posix[0].lower()}:{src_posix[2:]}", f"file:///{dst_posix[0].lower()}:{dst_posix[2:]}"))

        for a, b in variants:
            if a and b and a != b:
                self.pairs.append((a, b))

    def remap_text(self, text: str) -> str:
        if not text or not self.pairs:
            return text
        out = text
        for src, dst in self.pairs:
            out = re.sub(re.escape(src), lambda _: dst, out, flags=re.IGNORECASE)
        return out

    def remap_obj(self, obj: Any) -> Any:
        if not self.pairs:
            return obj
        if isinstance(obj, str):
            return self.remap_text(obj)
        if isinstance(obj, list):
            return [self.remap_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.remap_obj(v) for k, v in obj.items()}
        return obj


# ---------------------------------------------------------------------------
# Pomocné mapování item_id -> relativní cesta v balíčku & lokální cílová cesta
# ---------------------------------------------------------------------------
def _safe_slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-]+", "_", name).strip("_") or "item"


def item_payload_relpath(item_id: str) -> str:
    """Určí deterministickou a čitelnou relativní cestu uvnitř složky payloads/."""
    parts = item_id.split(":", 2)
    if len(parts) != 3:
        return f"payloads/misc/{_safe_slug(item_id)}"
    surface, kind, name = parts
    return f"payloads/{_safe_slug(surface)}/{_safe_slug(kind)}/{_safe_slug(name)}"


def resolve_local_target(paths: AntigravityPaths, item_id: str) -> tuple[Path | None, dict[str, Any]]:
    """Přeloží deterministické item_id na cílovou cestu na tomto počítači."""
    parts = item_id.split(":", 2)
    if len(parts) != 3:
        return None, {}
    surface, kind, name = parts

    if surface == "core":
        if kind == "rule":
            return paths.config_dir / name, {"kind": "file"}
        if kind == "legacy_rule":
            return paths.gemini_root / name, {"kind": "file"}
        if kind == "rule_file":
            return paths.config_dir / "rules" / name, {"kind": "file"}
        if kind == "skill":
            return paths.config_dir / "skills" / name, {"kind": "dir"}
        if kind == "plugin":
            return paths.config_dir / "plugins" / name, {"kind": "dir"}
        if kind == "mcp":
            return paths.config_dir / "mcp_config.json", {"kind": "mcp_server", "server_name": name}
        if kind == "sidecar":
            return paths.config_dir / "sidecars" / name, {"kind": "dir"}
        if kind == "sidecar_file":
            return paths.config_dir / "sidecars" / name, {"kind": "file"}
        if kind == "project":
            return paths.config_dir / "projects" / name, {"kind": "file", "remap_paths": True}
        if kind == "config" and name == "portable":
            return paths.config_dir / "config.json", {"kind": "json_subset"}
        if kind == "file":
            return paths.config_dir / name, {"kind": "file", "remap_paths": name in ("skills.json", "plugins.json", "hooks.json")}

    elif surface == "desktop":
        if kind == "mcp":
            return paths.desktop_dir / "mcp_config.json", {"kind": "mcp_server", "server_name": name}
        if kind == "file":
            return paths.desktop_dir / name, {"kind": "file"}
        if kind == "dir":
            return paths.desktop_dir / name, {"kind": "dir"}
        if kind == "knowledge":
            return paths.desktop_dir / "knowledge" / name, {"kind": "dir"}
        if kind == "knowledge_file":
            return paths.desktop_dir / "knowledge" / name, {"kind": "file"}
        if kind == "conv":
            return paths.desktop_dir, {"kind": "conversation", "conversation_id": name}

    elif surface == "ide":
        if kind == "file":
            if name == "argv.json":
                return paths.ide_ext_root / "argv.json", {"kind": "file"}
            return paths.ide_user_dir / name, {"kind": "file", "remap_paths": name == "settings.json"}
        if kind == "dir":
            return paths.ide_user_dir / name, {"kind": "dir"}
        if kind == "ext":
            return paths.ide_ext_root / "extensions" / "extensions.json", {"kind": "ide_extension", "extension_id": name}
        if kind == "knowledge":
            return paths.ide_gemini_dir / "knowledge" / name, {"kind": "dir"}
        if kind == "knowledge_file":
            return paths.ide_gemini_dir / "knowledge" / name, {"kind": "file"}
        if kind == "conv":
            return paths.ide_gemini_dir, {"kind": "conversation", "conversation_id": name}

    elif surface == "cli":
        if kind == "file":
            return paths.cli_dir / name, {
                "kind": "jsonl" if name.endswith(".jsonl") else "file",
                "remap_paths": name == "settings.json",
            }
        if kind == "knowledge":
            return paths.cli_dir / "knowledge" / name, {"kind": "dir"}
        if kind == "knowledge_file":
            return paths.cli_dir / "knowledge" / name, {"kind": "file"}
        if kind == "conv":
            return paths.cli_dir, {"kind": "conversation", "conversation_id": name}

    return None, {}


def _merge_preserving_local_secrets(incoming: Any, existing: Any) -> Any:
    """Pokud příchozí objekt obsahuje redigované zástupné znaky a lokálně existuje skutečná hodnota, zachová ji."""
    if isinstance(incoming, dict) and isinstance(existing, dict):
        merged = copy.deepcopy(incoming)
        for k, v in merged.items():
            if v == REDACTED_PLACEHOLDER and k in existing and existing[k] != REDACTED_PLACEHOLDER:
                merged[k] = existing[k]
            elif isinstance(v, dict) and isinstance(existing.get(k), dict):
                merged[k] = _merge_preserving_local_secrets(v, existing[k])
        return merged
    return copy.deepcopy(incoming)


# ---------------------------------------------------------------------------
# Správce automatických záloh a obnovení (Rollback)
# ---------------------------------------------------------------------------
class BackupManager:
    """Ukládá automatické bodové zálohy před každým importem a umožňuje obnovu jedním klikem."""

    def __init__(self, paths: AntigravityPaths, keep_count: int = 15) -> None:
        self.paths = paths
        self.keep_count = max(1, keep_count)
        self.root = paths.backups_dir

    def create_snapshot(self, label: str, target_paths: list[Path]) -> tuple[str, Path, list[dict[str, Any]]]:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_id = f"{ts}_{_safe_slug(label)[:24]}"
        bdir = self.root / backup_id
        data_dir = bdir / "files"
        data_dir.mkdir(parents=True, exist_ok=True)

        records: list[dict[str, Any]] = []
        seen: set[str] = set()
        idx = 0
        for tp in target_paths:
            key = str(tp).lower()
            if key in seen:
                continue
            seen.add(key)
            idx += 1
            rec: dict[str, Any] = {
                "original_path": str(tp),
                "existed": tp.exists(),
                "is_dir": tp.is_dir() if tp.exists() else False,
                "backup_rel": None,
            }
            if tp.exists():
                rel = f"files/{idx}_{_safe_slug(tp.name)}"
                dst = bdir / rel
                if tp.is_dir():
                    shutil.copytree(tp, dst, dirs_exist_ok=True)
                elif tp.suffix.lower() == ".db":
                    safe_sqlite_backup(tp, dst)
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(tp, dst)
                rec["backup_rel"] = rel
            records.append(rec)

        meta = {
            "id": backup_id,
            "label": label,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "entries": records,
        }
        (bdir / "backup_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        self._prune_old()
        return backup_id, bdir, records

    def _prune_old(self) -> None:
        if not self.root.exists():
            return
        dirs = sorted([d for d in self.root.iterdir() if d.is_dir()], key=lambda x: x.name, reverse=True)
        for old in dirs[self.keep_count :]:
            shutil.rmtree(old, ignore_errors=True)

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.root.exists():
            return []
        result: list[dict[str, Any]] = []
        for d in sorted([x for x in self.root.iterdir() if x.is_dir()], key=lambda x: x.name, reverse=True):
            meta_p = d / "backup_meta.json"
            if not meta_p.exists():
                continue
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
                size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
                result.append(
                    {
                        "id": meta.get("id", d.name),
                        "label": meta.get("label", d.name),
                        "created_at": meta.get("created_at", ""),
                        "entries_count": len(meta.get("entries") or []),
                        "size_bytes": size,
                    }
                )
            except Exception:
                continue
        return result

    def restore_backup(self, backup_id: str) -> dict[str, Any]:
        bdir = (self.root / backup_id).resolve()
        try:
            bdir.relative_to(self.root.resolve())
        except ValueError as exc:
            raise ValueError("Neplatné ID zálohy.") from exc
        meta_p = bdir / "backup_meta.json"
        if not meta_p.exists():
            raise FileNotFoundError(f"Záloha '{backup_id}' nebyla nalezena.")

        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        restored = 0
        removed = 0
        errors: list[str] = []

        for entry in meta.get("entries") or []:
            orig = Path(entry["original_path"])
            try:
                if entry.get("existed"):
                    src = bdir / entry["backup_rel"]
                    if entry.get("is_dir"):
                        if orig.exists():
                            shutil.rmtree(orig)
                        shutil.copytree(src, orig)
                    else:
                        orig.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, orig)
                    restored += 1
                else:
                    if orig.exists():
                        if orig.is_dir():
                            shutil.rmtree(orig)
                        else:
                            orig.unlink()
                        removed += 1
            except Exception as exc:
                errors.append(f"{orig}: {exc}")

        return {
            "backup_id": backup_id,
            "restored_count": restored,
            "removed_new_count": removed,
            "errors": errors,
        }


# ---------------------------------------------------------------------------
# Export do kanonické složky balíčku
# ---------------------------------------------------------------------------
def export_items_to_dir(
    paths: AntigravityPaths,
    dst_dir: Path,
    selected_ids: list[str],
    *,
    redact_secrets: bool = False,
    clean_payloads: bool = True,
) -> dict[str, Any]:
    """Exportuje vybrané položky do kanonické struktury (manifest.json + payloads/)."""
    inventory = discover_all(paths)
    by_id = {it["id"]: it for it in inventory["items"]}

    dst_dir.mkdir(parents=True, exist_ok=True)
    payloads_root = dst_dir / "payloads"
    existing_manifest_items: dict[str, dict[str, Any]] = {}
    prev_redact: bool | None = None
    manifest_file = dst_dir / "manifest.json"
    if manifest_file.exists():
        try:
            prev_m = json.loads(manifest_file.read_text(encoding="utf-8"))
            if isinstance(prev_m.get("items"), dict):
                existing_manifest_items = copy.deepcopy(prev_m["items"])
            prev_redact = bool(prev_m.get("redact_secrets"))
        except Exception:
            pass
    payloads_root.mkdir(parents=True, exist_ok=True)

    # Při clean_payloads=True smažeme jen položky, které už uživatel odškrtl (ne celý 1.5 GB disk!)
    selected_set = set(selected_ids)
    if clean_payloads:
        for old_id, old_meta in list(existing_manifest_items.items()):
            if old_id not in selected_set:
                old_rel = old_meta.get("payload_rel")
                if old_rel:
                    old_p = dst_dir / old_rel
                    try:
                        if old_p.is_dir():
                            shutil.rmtree(old_p, ignore_errors=True)
                        elif old_p.exists():
                            old_p.unlink(missing_ok=True)
                    except OSError:
                        pass
                existing_manifest_items.pop(old_id, None)

    exported_manifest_items: dict[str, dict[str, Any]] = dict(existing_manifest_items)
    exported_this_run = 0
    reused_unchanged = 0
    warnings: list[str] = []
    skipped: list[dict[str, str]] = []

    for item_id in selected_ids:
        item = by_id.get(item_id)
        if not item:
            skipped.append({"id": item_id, "reason": "Položka na tomto PC neexistuje"})
            continue

        # Bezpečnostní pojistka: OAuth tokeny při redakci přeskočit
        if redact_secrets and item_id == "desktop:file:mcp_oauth_tokens.json":
            warnings.append("mcp_oauth_tokens.json byl přeskočen, protože je zapnutá ochrana citlivých klíčů.")
            skipped.append({"id": item_id, "reason": "Přeskočeno kvůli redakci citlivých údajů"})
            continue

        # Inkrementální optimalizace: pokud má cíl už stejný hash i režim redakce a payload existuje, nepřepisujeme
        prev_entry = existing_manifest_items.get(item_id)
        if (
            prev_entry
            and prev_entry.get("hash") == item.get("hash")
            and prev_redact == redact_secrets
            and prev_entry.get("payload_rel")
            and (dst_dir / prev_entry["payload_rel"]).exists()
        ):
            exported_manifest_items[item_id] = prev_entry
            reused_unchanged += 1
            continue

        rel_base = item_payload_relpath(item_id)
        target_base = dst_dir / rel_base
        kind = item["kind"]
        src_path = Path(item["source_path"])

        try:
            if kind in ("file", "jsonl"):
                target_base.parent.mkdir(parents=True, exist_ok=True)
                if redact_secrets and src_path.suffix.lower() == ".json":
                    try:
                        parsed = json.loads(src_path.read_text(encoding="utf-8"))
                        parsed = redact_dict_secrets(parsed)
                        target_base.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        shutil.copy2(src_path, target_base)
                else:
                    shutil.copy2(src_path, target_base)

            elif kind == "dir":
                if target_base.exists():
                    shutil.rmtree(target_base)
                shutil.copytree(src_path, target_base)
                if redact_secrets:
                    pmcp = target_base / "mcp_config.json"
                    if pmcp.exists():
                        try:
                            parsed = json.loads(pmcp.read_text(encoding="utf-8"))
                            pmcp.write_text(
                                json.dumps(redact_dict_secrets(parsed), ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass

            elif kind == "mcp_server":
                srv_name = item["meta"]["server_name"]
                full_mcp = json.loads(src_path.read_text(encoding="utf-8"))
                srv_cfg = (full_mcp.get("mcpServers") or {}).get(srv_name)
                if srv_cfg is None:
                    skipped.append({"id": item_id, "reason": "Server nebyl nalezen v mcp_config.json"})
                    continue
                payload_cfg = redact_dict_secrets(srv_cfg) if redact_secrets else srv_cfg
                rel_base = f"{rel_base}.json"
                target_base = dst_dir / rel_base
                target_base.parent.mkdir(parents=True, exist_ok=True)
                target_base.write_text(
                    json.dumps({"server_name": srv_name, "config": payload_cfg}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

            elif kind == "json_subset":
                full_cfg = json.loads(src_path.read_text(encoding="utf-8"))
                portable = {k: v for k, v in full_cfg.items() if k in PORTABLE_CONFIG_KEYS}
                if redact_secrets:
                    portable = redact_dict_secrets(portable)
                rel_base = f"{rel_base}.json"
                target_base = dst_dir / rel_base
                target_base.parent.mkdir(parents=True, exist_ok=True)
                target_base.write_text(json.dumps(portable, ensure_ascii=False, indent=2), encoding="utf-8")

            elif kind == "ide_extension":
                rel_base = f"{rel_base}.json"
                target_base = dst_dir / rel_base
                target_base.parent.mkdir(parents=True, exist_ok=True)
                target_base.write_text(json.dumps(item["meta"], ensure_ascii=False, indent=2), encoding="utf-8")

            elif kind == "conversation":
                cid = item["meta"]["conversation_id"]
                root_dir = Path(item["meta"]["root_dir"])
                target_base.mkdir(parents=True, exist_ok=True)

                # 1. Konverzační soubor (.db přes online backup, nebo .pb kopie)
                conv_dir = root_dir / "conversations"
                if conv_dir.exists():
                    for ext in (".db", ".pb"):
                        cf = conv_dir / f"{cid}{ext}"
                        if cf.exists():
                            dst_cf = target_base / "conversations" / cf.name
                            if ext == ".db":
                                safe_sqlite_backup(cf, dst_cf)
                            else:
                                dst_cf.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(cf, dst_cf)

                # 2. Brain složka (artefakty, scratch, metadata)
                bdir = root_dir / "brain" / cid
                if bdir.exists() and bdir.is_dir():
                    shutil.copytree(bdir, target_base / "brain" / cid, dirs_exist_ok=True)

                # 3. Anotace a chapter_titles
                for extra_sub in ("annotations", "chapter_titles"):
                    edir = root_dir / extra_sub
                    if edir.exists():
                        for ef in edir.glob(f"{cid}*"):
                            if ef.is_file():
                                out_ef = target_base / extra_sub / ef.name
                                out_ef.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(ef, out_ef)

                # 4. Řádek z conversation_summaries.db
                summary_payload = export_conversation_summary(root_dir / "conversation_summaries.db", cid)
                if summary_payload:
                    (target_base / "summary.json").write_text(
                        json.dumps(summary_payload, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

            exported_manifest_items[item_id] = {
                "id": item_id,
                "category": item["category"],
                "surface": item["surface"],
                "name": item["name"],
                "description": item["description"],
                "kind": kind,
                "payload_rel": rel_base,
                "size_bytes": item["size_bytes"],
                "mtime": item["mtime"],
                "hash": item["hash"],
                "has_secrets": item["has_secrets"] and not redact_secrets,
                "redacted": bool(redact_secrets and item["has_secrets"]),
                "risk": item["risk"],
                "meta": item["meta"],
            }
            exported_this_run += 1
        except Exception as exc:
            warnings.append(f"Chyba při exportu {item_id}: {exc}")
            skipped.append({"id": item_id, "reason": str(exc)})

    minfo = get_machine_info(paths)
    manifest = {
        "format_version": BUNDLE_FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_machine": {
            "hostname": minfo["hostname"],
            "username": minfo["username"],
            "home": minfo["home"],
            "os": minfo["os"],
        },
        "redact_secrets": redact_secrets,
        "items_count": len(exported_manifest_items),
        "items": exported_manifest_items,
    }
    tmp_manifest = dst_dir / "manifest.json.tmp"
    tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_manifest.replace(dst_dir / "manifest.json")

    return {
        "exported_count": exported_this_run + reused_unchanged,
        "updated_count": exported_this_run,
        "reused_count": reused_unchanged,
        "total_manifest_items": len(exported_manifest_items),
        "skipped": skipped,
        "warnings": warnings,
        "manifest": manifest,
    }


# ---------------------------------------------------------------------------
# Inspekce balíčku a porovnání s tímto PC (Diff)
# ---------------------------------------------------------------------------
def inspect_bundle_dir(paths: AntigravityPaths, bundle_dir: Path) -> dict[str, Any]:
    """Načte manifest.json a porovná každou položku s aktuálním stavem na tomto PC."""
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError("Ve vybraném zdroji chybí soubor manifest.json (zatím nebyl proveden export).")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    local_inv = discover_all(paths)
    local_by_id = {it["id"]: it for it in local_inv["items"]}

    compared: list[dict[str, Any]] = []
    counts = {"new": 0, "modified": 0, "same": 0}

    for item_id, bitem in (manifest.get("items") or {}).items():
        local_item = local_by_id.get(item_id)
        if local_item is None:
            status = "new"
            newer = "incoming"
        elif local_item.get("hash") == bitem.get("hash"):
            status = "same"
            newer = "equal"
        else:
            status = "modified"
            newer = "incoming" if (bitem.get("mtime", 0) >= local_item.get("mtime", 0)) else "local"
        counts[status] += 1
        compared.append(
            {
                **bitem,
                "sync_status": status,
                "newer_side": newer,
                "local_exists": local_item is not None,
                "local_mtime": local_item.get("mtime") if local_item else None,
                "local_size": local_item.get("size_bytes") if local_item else None,
            }
        )

    return {
        "created_at": manifest.get("created_at"),
        "source_machine": manifest.get("source_machine") or {},
        "redact_secrets": bool(manifest.get("redact_secrets")),
        "counts": counts,
        "total_items": len(compared),
        "items": compared,
        "running_processes": detect_running_antigravity(),
    }


def get_item_diff(paths: AntigravityPaths, bundle_dir: Path, item_id: str) -> dict[str, Any]:
    """Vrátí textový unified diff pro zvolenou položku mezi lokálním PC a balíčkem."""
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    bitem = (manifest.get("items") or {}).get(item_id)
    if not bitem:
        raise KeyError(f"Položka {item_id} není v balíčku.")

    payload_path = bundle_dir / bitem["payload_rel"]
    target_path, info = resolve_local_target(paths, item_id)
    kind = bitem["kind"]

    incoming_text = ""
    local_text = ""

    if kind in ("file", "jsonl"):
        if payload_path.exists() and payload_path.stat().st_size <= 500_000:
            incoming_text = payload_path.read_text(encoding="utf-8", errors="replace")
        if target_path and target_path.exists() and target_path.stat().st_size <= 500_000:
            local_text = target_path.read_text(encoding="utf-8", errors="replace")
    elif kind == "mcp_server":
        srv_name = info["server_name"]
        inc_obj = json.loads(payload_path.read_text(encoding="utf-8")).get("config", {})
        incoming_text = json.dumps(inc_obj, ensure_ascii=False, indent=2)
        if target_path and target_path.exists():
            try:
                loc_obj = (json.loads(target_path.read_text(encoding="utf-8")).get("mcpServers") or {}).get(srv_name)
                if loc_obj is not None:
                    local_text = json.dumps(loc_obj, ensure_ascii=False, indent=2)
            except Exception:
                pass
    elif kind == "json_subset":
        incoming_text = payload_path.read_text(encoding="utf-8", errors="replace")
        if target_path and target_path.exists():
            try:
                loc_full = json.loads(target_path.read_text(encoding="utf-8"))
                loc_sub = {k: v for k, v in loc_full.items() if k in PORTABLE_CONFIG_KEYS}
                local_text = json.dumps(loc_sub, ensure_ascii=False, indent=2)
            except Exception:
                pass
    elif kind == "ide_extension":
        incoming_text = payload_path.read_text(encoding="utf-8", errors="replace")
        local_text = "(stav zkontrolován proti ~/.antigravity/extensions/extensions.json)"
    else:
        return {
            "item_id": item_id,
            "is_binary_or_dir": True,
            "diff": f"Položka typu '{kind}' ({bitem.get('name')}) – složka nebo binární databáze.",
        }

    diff_lines = list(
        difflib.unified_diff(
            local_text.splitlines(),
            incoming_text.splitlines(),
            fromfile="Tento PC (aktuální)",
            tofile="Příchozí (ze zdroje)",
            lineterm="",
            n=3,
        )
    )
    return {
        "item_id": item_id,
        "is_binary_or_dir": False,
        "identical": len(diff_lines) == 0,
        "diff": "\n".join(diff_lines[:400]) if diff_lines else "Obsah je na obou počítačích shodný.",
    }


# ---------------------------------------------------------------------------
# Import z kanonické složky balíčku na tento PC
# ---------------------------------------------------------------------------
def import_items_from_dir(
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
    """Bezpečně importuje vybrané položky na tento PC (včetně zálohy a mapování cest)."""
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    b_items: dict[str, dict[str, Any]] = manifest.get("items") or {}

    # Kontrola běžících procesů při importu konverzací
    has_conv = any((b_items.get(iid) or {}).get("kind") == "conversation" for iid in selected_ids)
    running = detect_running_antigravity()
    if has_conv and running and not allow_while_running:
        return {
            "ok": False,
            "blocked_by_running": True,
            "running_processes": running,
            "message": (
                "Antigravity právě běží ("
                + ", ".join(running)
                + "). Před importem konverzací a SQLite databáze aplikaci prosím zavři, "
                "nebo potvrď vynucení importu."
            ),
        }

    source_home = (manifest.get("source_machine") or {}).get("home") or ""
    remapper = PathRemapper(
        source_home=source_home,
        target_home=str(paths.home),
        auto_remap_home=auto_remap_home,
        custom_mappings=custom_mappings,
    )

    # 1. Sesbírat cílové cesty pro automatickou před-importovou zálohu
    backup_targets: list[Path] = []
    for item_id in selected_ids:
        bitem = b_items.get(item_id)
        if not bitem:
            continue
        tpath, info = resolve_local_target(paths, item_id)
        if not tpath:
            continue
        kind = info.get("kind")
        if kind == "conversation":
            cid = info["conversation_id"]
            backup_targets.append(tpath / "conversation_summaries.db")
            for ext in (".db", ".pb"):
                cf = tpath / "conversations" / f"{cid}{ext}"
                if cf.exists():
                    backup_targets.append(cf)
            bdir = tpath / "brain" / cid
            if bdir.exists():
                backup_targets.append(bdir)
        elif kind != "ide_extension":
            backup_targets.append(tpath)

    bm = BackupManager(paths, keep_count=backups_keep_count)
    backup_id, _, _ = bm.create_snapshot(backup_label, backup_targets)

    imported: list[str] = []
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    requested_extensions: list[dict[str, Any]] = []

    # 2. Aplikace jednotlivých položek
    for item_id in selected_ids:
        bitem = b_items.get(item_id)
        if not bitem:
            errors.append({"id": item_id, "error": "Položka není v balíčku."})
            continue
        payload_path = bundle_dir / bitem["payload_rel"]
        tpath, info = resolve_local_target(paths, item_id)
        if not tpath:
            errors.append({"id": item_id, "error": "Nepodporovaný typ položky."})
            continue

        kind = info.get("kind")
        try:
            if kind == "file":
                tpath.parent.mkdir(parents=True, exist_ok=True)
                if info.get("remap_paths") and remapper.pairs:
                    text = payload_path.read_text(encoding="utf-8", errors="replace")
                    tpath.write_text(remapper.remap_text(text), encoding="utf-8")
                else:
                    shutil.copy2(payload_path, tpath)
                imported.append(item_id)

            elif kind == "jsonl":
                tpath.parent.mkdir(parents=True, exist_ok=True)
                inc_lines = payload_path.read_text(encoding="utf-8", errors="replace").splitlines()
                loc_lines = (
                    tpath.read_text(encoding="utf-8", errors="replace").splitlines() if tpath.exists() else []
                )
                seen_lines: set[str] = set()
                merged_lines: list[str] = []
                for ln in loc_lines + inc_lines:
                    if ln and ln not in seen_lines:
                        seen_lines.add(ln)
                        merged_lines.append(ln)
                tpath.write_text("\n".join(merged_lines) + ("\n" if merged_lines else ""), encoding="utf-8")
                imported.append(item_id)

            elif kind == "dir":
                if tpath.exists():
                    shutil.rmtree(tpath)
                tpath.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(payload_path, tpath)
                imported.append(item_id)

            elif kind == "mcp_server":
                srv_name = info["server_name"]
                pkg = json.loads(payload_path.read_text(encoding="utf-8"))
                srv_cfg = remapper.remap_obj(pkg.get("config") or {})

                tpath.parent.mkdir(parents=True, exist_ok=True)
                existing_doc: dict[str, Any] = {"mcpServers": {}}
                if merge_mcp and tpath.exists():
                    try:
                        loaded = json.loads(tpath.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            existing_doc = loaded
                    except Exception:
                        pass
                if not isinstance(existing_doc.get("mcpServers"), dict):
                    existing_doc["mcpServers"] = {}

                prev_srv = existing_doc["mcpServers"].get(srv_name)
                if isinstance(prev_srv, dict):
                    srv_cfg = _merge_preserving_local_secrets(srv_cfg, prev_srv)
                existing_doc["mcpServers"][srv_name] = srv_cfg
                tpath.write_text(json.dumps(existing_doc, ensure_ascii=False, indent=2), encoding="utf-8")

                if REDACTED_PLACEHOLDER in json.dumps(srv_cfg):
                    warnings.append(
                        f"MCP server '{srv_name}' obsahuje redigovaný klíč/token – doplň ho prosím v {tpath}."
                    )
                imported.append(item_id)

            elif kind == "json_subset":
                inc_sub = json.loads(payload_path.read_text(encoding="utf-8"))
                tpath.parent.mkdir(parents=True, exist_ok=True)
                existing_cfg: dict[str, Any] = {}
                if tpath.exists():
                    try:
                        loaded = json.loads(tpath.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            existing_cfg = loaded
                    except Exception:
                        pass
                for k, v in inc_sub.items():
                    if k in PORTABLE_CONFIG_KEYS:
                        existing_cfg[k] = v
                tpath.write_text(json.dumps(existing_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                imported.append(item_id)

            elif kind == "ide_extension":
                ext_meta = json.loads(payload_path.read_text(encoding="utf-8"))
                requested_extensions.append(ext_meta)
                imported.append(item_id)

            elif kind == "conversation":
                cid = info["conversation_id"]
                # 1. conversations/<id>.db nebo .pb
                src_conv_dir = payload_path / "conversations"
                if src_conv_dir.exists():
                    dst_conv_dir = tpath / "conversations"
                    dst_conv_dir.mkdir(parents=True, exist_ok=True)
                    for cf in src_conv_dir.iterdir():
                        if cf.is_file():
                            dst_cf = dst_conv_dir / cf.name
                            shutil.copy2(cf, dst_cf)
                            # Smazat případné staré WAL/SHM soubory pro tuto DB, aby SQLite načetla novou
                            if cf.suffix.lower() == ".db":
                                for wal_suf in ("-wal", "-shm"):
                                    wp = Path(str(dst_cf) + wal_suf)
                                    if wp.exists():
                                        wp.unlink(missing_ok=True)

                # 2. brain/<id>/
                src_brain = payload_path / "brain" / cid
                if src_brain.exists() and src_brain.is_dir():
                    dst_brain = tpath / "brain" / cid
                    if dst_brain.exists():
                        shutil.rmtree(dst_brain)
                    dst_brain.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(src_brain, dst_brain)

                # 3. annotations & chapter_titles
                for extra_sub in ("annotations", "chapter_titles"):
                    src_extra = payload_path / extra_sub
                    if src_extra.exists():
                        dst_extra = tpath / extra_sub
                        dst_extra.mkdir(parents=True, exist_ok=True)
                        for ef in src_extra.iterdir():
                            if ef.is_file():
                                shutil.copy2(ef, dst_extra / ef.name)

                # 4. Merge do conversation_summaries.db
                sum_file = payload_path / "summary.json"
                if sum_file.exists():
                    sum_payload = json.loads(sum_file.read_text(encoding="utf-8"))
                    merge_conversation_summary(
                        tpath / "conversation_summaries.db",
                        sum_payload,
                        target_app_data_dir=str(tpath),
                        remap_text=remapper.remap_text,
                    )
                imported.append(item_id)

        except Exception as exc:
            errors.append({"id": item_id, "error": str(exc)})

    # 3. Porovnat vybraná IDE rozšíření s již nainstalovanými na tomto PC
    missing_extensions: list[str] = []
    if requested_extensions:
        installed_ids: set[str] = set()
        ext_json = paths.ide_ext_root / "extensions" / "extensions.json"
        if ext_json.exists():
            try:
                for entry in json.loads(ext_json.read_text(encoding="utf-8")):
                    eid = ((entry or {}).get("identifier") or {}).get("id")
                    if eid:
                        installed_ids.add(eid.lower())
            except Exception:
                pass
        for req in requested_extensions:
            eid = req.get("extension_id")
            if eid and eid.lower() not in installed_ids:
                missing_extensions.append(eid)

    return {
        "ok": len(errors) == 0,
        "backup_id": backup_id,
        "imported_count": len(imported),
        "imported_ids": imported,
        "errors": errors,
        "warnings": warnings,
        "missing_extensions": missing_extensions,
        "ide_cli": find_antigravity_ide_cli(paths),
    }


def install_ide_extensions(paths: AntigravityPaths, extension_ids: list[str]) -> dict[str, Any]:
    """Doinstaluje chybějící rozšíření do Antigravity IDE přes CLI."""
    cli = find_antigravity_ide_cli(paths)
    if not cli:
        return {
            "ok": False,
            "message": "CLI nástroj Antigravity IDE nebyl automaticky nalezen v PATH.",
            "results": [],
        }
    results = []
    for ext_id in extension_ids:
        if not re.match(r"^[A-Za-z0-9._\-]+$", ext_id):
            results.append({"id": ext_id, "ok": False, "output": "Neplatné ID rozšíření"})
            continue
        try:
            proc = subprocess.run(
                [cli, "--install-extension", ext_id],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            results.append(
                {
                    "id": ext_id,
                    "ok": proc.returncode == 0,
                    "output": (proc.stdout + "\n" + proc.stderr).strip()[:500],
                }
            )
        except Exception as exc:
            results.append({"id": ext_id, "ok": False, "output": str(exc)})

    return {
        "ok": all(r["ok"] for r in results),
        "results": results,
    }
