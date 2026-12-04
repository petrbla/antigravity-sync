"""Bezpečný SQLite Online Backup a slučování conversation_summaries.db."""

from __future__ import annotations

import base64
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Callable


def safe_sqlite_backup(src_db: Path, dst_db: Path) -> None:
    """Zkopíruje SQLite databázi konzistentně pomocí SQLite Online Backup API."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src_conn = None
    dst_conn = None
    try:
        try:
            src_conn = sqlite3.connect(f"file:{src_db.as_posix()}?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error:
            src_conn = sqlite3.connect(str(src_db), timeout=5.0)
        dst_conn = sqlite3.connect(str(dst_db))
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except sqlite3.Error:
        # Fallback pokud soubor není SQLite DB (např. protobuf .pb)
        if dst_conn is not None:
            try:
                dst_conn.close()
            except Exception:
                pass
            dst_conn = None
        if dst_db.exists():
            dst_db.unlink(missing_ok=True)
        shutil.copy2(src_db, dst_db)
    finally:
        if dst_conn is not None:
            try:
                dst_conn.close()
            except Exception:
                pass
        if src_conn is not None:
            try:
                src_conn.close()
            except Exception:
                pass


def export_conversation_summary(summaries_db: Path, conversation_id: str) -> dict[str, Any] | None:
    """Vyčte metadata jedné konverzace z conversation_summaries.db do JSON-safe slovníku."""
    if not summaries_db.exists():
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{summaries_db.as_posix()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM conversation_summaries WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            return None

        summary_dict: dict[str, Any] = {}
        blob_cols: list[str] = []
        for col in row.keys():
            val = row[col]
            if isinstance(val, (bytes, bytearray)):
                summary_dict[col] = base64.b64encode(bytes(val)).decode("ascii")
                blob_cols.append(col)
            else:
                summary_dict[col] = val

        parent_row = None
        try:
            prow = conn.execute(
                "SELECT conversation_id, parent_id FROM conversation_parents WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if prow is not None:
                parent_row = {"conversation_id": prow["conversation_id"], "parent_id": prow["parent_id"]}
        except sqlite3.Error:
            pass

        return {
            "summary": summary_dict,
            "blob_cols": blob_cols,
            "parent": parent_row,
        }
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


_CREATE_SUMMARIES_SQL = """
CREATE TABLE IF NOT EXISTS `conversation_summaries` (
    `conversation_id` text PRIMARY KEY,
    `title` text NOT NULL DEFAULT "",
    `preview` text NOT NULL DEFAULT "",
    `step_count` integer NOT NULL DEFAULT 0,
    `last_modified_time` datetime NOT NULL DEFAULT "",
    `workspace_uris` text NOT NULL DEFAULT "",
    `status` text NOT NULL DEFAULT "",
    `source` text NOT NULL DEFAULT "",
    `project_id` text NOT NULL DEFAULT "",
    `agent_name` text NOT NULL DEFAULT "",
    `parent_conversation_id` text NOT NULL DEFAULT "",
    `nesting_depth` integer NOT NULL DEFAULT 0,
    `battle_id` text NOT NULL DEFAULT "",
    `winning_conversation_id` text NOT NULL DEFAULT "",
    `not_fully_idle` numeric NOT NULL DEFAULT false,
    `killed` numeric NOT NULL DEFAULT false,
    `last_user_input_time` datetime NOT NULL DEFAULT "",
    `last_user_input_step_index` integer NOT NULL DEFAULT -1,
    `app_data_dir` text NOT NULL DEFAULT "",
    `raw_summary` blob,
    `group_id` text NOT NULL DEFAULT ""
);
"""

_CREATE_PARENTS_SQL = """
CREATE TABLE IF NOT EXISTS conversation_parents (
    conversation_id TEXT PRIMARY KEY,
    parent_id TEXT NOT NULL
) WITHOUT ROWID;
"""


def merge_conversation_summary(
    summaries_db: Path,
    payload: dict[str, Any],
    target_app_data_dir: str,
    remap_text: Callable[[str], str],
) -> bool:
    """Sloučí záznam jedné konverzace do cílové conversation_summaries.db bez smazání ostatních."""
    summary_raw = payload.get("summary")
    if not isinstance(summary_raw, dict) or not summary_raw.get("conversation_id"):
        return False

    blob_cols = set(payload.get("blob_cols") or [])
    row_data: dict[str, Any] = {}
    for k, v in summary_raw.items():
        if k in blob_cols and isinstance(v, str):
            try:
                row_data[k] = base64.b64decode(v.encode("ascii"))
            except Exception:
                row_data[k] = None
        else:
            row_data[k] = v

    # Přemapování cest pro cílový počítač
    if "app_data_dir" in row_data and target_app_data_dir:
        row_data["app_data_dir"] = target_app_data_dir
    if isinstance(row_data.get("workspace_uris"), str) and row_data["workspace_uris"]:
        row_data["workspace_uris"] = remap_text(row_data["workspace_uris"])

    summaries_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(summaries_db), timeout=10.0)
    try:
        conn.execute(_CREATE_SUMMARIES_SQL)
        conn.execute(_CREATE_PARENTS_SQL)

        existing_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
        }
        cols = [c for c in row_data.keys() if c in existing_cols]
        if not cols:
            return False

        placeholders = ", ".join("?" for _ in cols)
        col_sql = ", ".join(f"`{c}`" for c in cols)
        values = [row_data[c] for c in cols]
        conn.execute(
            f"INSERT OR REPLACE INTO conversation_summaries ({col_sql}) VALUES ({placeholders})",
            values,
        )

        parent = payload.get("parent")
        if isinstance(parent, dict) and parent.get("conversation_id") and parent.get("parent_id"):
            conn.execute(
                "INSERT OR REPLACE INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
                (parent["conversation_id"], parent["parent_id"]),
            )

        conn.commit()
        return True
    finally:
        conn.close()
