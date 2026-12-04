"""Thread-safe SQLite WAL persistence for nodes, directories, files, staging, and logs."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import ALLOWED_EXTENSIONS, DB_PATH, ensure_data_dirs


def normalize_win_path(raw: str) -> str:
    """Normalize a Windows path: 'D:' -> 'D:\\', strip trailing backslash on subfolders."""
    p = (raw or "").strip().replace("/", "\\")
    if not p:
        return ""
    # Collapse duplicate backslashes except leading UNC \\
    if p.startswith("\\\\"):
        prefix = "\\\\"
        rest = p[2:]
        while "\\\\" in rest:
            rest = rest.replace("\\\\", "\\")
        p = prefix + rest
    else:
        while "\\\\" in p:
            p = p.replace("\\\\", "\\")
    if len(p) == 2 and p[1] == ":":
        return p[0].upper() + ":\\"
    if len(p) >= 3 and p[1] == ":" and p[2] == "\\":
        drive = p[0].upper() + ":\\"
        tail = p[3:].rstrip("\\")
        return drive + tail if tail else drive
    return p.rstrip("\\") or p


def get_drive_root(path: str) -> str:
    p = normalize_win_path(path)
    if len(p) >= 2 and p[1] == ":":
        return p[0].upper() + ":\\"
    return ""


def get_parent_path(path: str) -> str:
    p = normalize_win_path(path)
    if not p or (len(p) == 3 and p[1:] == ":\\"):
        return ""
    idx = p.rfind("\\")
    if idx < 0:
        return ""
    parent = p[:idx]
    if len(parent) == 2 and parent[1] == ":":
        return parent + "\\"
    return parent


def get_base_name(path: str) -> str:
    p = normalize_win_path(path)
    if not p:
        return ""
    if len(p) == 3 and p[1:] == ":\\":
        return p
    idx = p.rfind("\\")
    return p[idx + 1 :] if idx >= 0 else p


def get_path_depth(path: str) -> int:
    p = normalize_win_path(path)
    if not p or (len(p) == 3 and p[1:] == ":\\"):
        return 0
    rest = p[3:] if (len(p) >= 3 and p[1:3] == ":\\") else p
    return len([part for part in rest.split("\\") if part])


def iter_ancestors(dir_path: str) -> list[str]:
    """Return [dir_path, parent, ..., drive_root] in bottom-up order."""
    out: list[str] = []
    cur = normalize_win_path(dir_path)
    guard = 0
    while cur and guard < 64:
        out.append(cur)
        cur = get_parent_path(cur)
        guard += 1
    return out


class InventoryDB:
    """SQLite database wrapper using WAL mode and explicit write lock."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        ensure_data_dirs()
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA temp_store=MEMORY;")
            self._conn.execute("PRAGMA cache_size=-32000;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()
            self._last_b2_changes = self._conn.total_changes

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS nodes (
                hostname TEXT PRIMARY KEY,
                os_info TEXT DEFAULT '',
                ps_version TEXT DEFAULT '',
                local_ip TEXT DEFAULT '',
                drives_json TEXT DEFAULT '[]',
                online INTEGER DEFAULT 0,
                scan_status TEXT DEFAULT 'idle',
                scan_gen INTEGER DEFAULT 0,
                scan_started_at REAL DEFAULT 0,
                scan_updated_at REAL DEFAULT 0,
                scan_progress_json TEXT DEFAULT '{}',
                last_seen REAL DEFAULT 0,
                created_at REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS directories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL,
                drive TEXT NOT NULL,
                path TEXT NOT NULL,
                parent_path TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL,
                depth INTEGER NOT NULL DEFAULT 0,
                direct_doc_count INTEGER NOT NULL DEFAULT 0,
                subtree_doc_count INTEGER NOT NULL DEFAULT 0,
                scan_gen INTEGER NOT NULL DEFAULT 0,
                UNIQUE(hostname, path)
            );

            CREATE INDEX IF NOT EXISTS idx_dirs_parent
                ON directories(hostname, parent_path, name);
            CREATE INDEX IF NOT EXISTS idx_dirs_drive
                ON directories(hostname, drive);
            CREATE INDEX IF NOT EXISTS idx_dirs_name
                ON directories(hostname, name);

            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL,
                drive TEXT NOT NULL,
                dir_path TEXT NOT NULL,
                path TEXT NOT NULL,
                name TEXT NOT NULL,
                ext TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                mtime REAL NOT NULL DEFAULT 0,
                is_note INTEGER NOT NULL DEFAULT 0,
                scan_gen INTEGER NOT NULL DEFAULT 0,
                vault_file TEXT DEFAULT '',
                vault_synced_at REAL DEFAULT 0,
                UNIQUE(hostname, path)
            );

            CREATE INDEX IF NOT EXISTS idx_files_dir
                ON files(hostname, dir_path, name);
            CREATE INDEX IF NOT EXISTS idx_files_ext
                ON files(hostname, ext);
            CREATE INDEX IF NOT EXISTS idx_files_drive
                ON files(hostname, drive);
            CREATE INDEX IF NOT EXISTS idx_files_name
                ON files(hostname, name);

            CREATE TABLE IF NOT EXISTS staged_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL,
                path TEXT NOT NULL,
                name TEXT NOT NULL,
                ext TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                auto_vault INTEGER NOT NULL DEFAULT 0,
                vault_status TEXT NOT NULL DEFAULT 'pending',
                vault_file TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                added_at REAL NOT NULL DEFAULT 0,
                UNIQUE(hostname, path)
            );

            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ok',
                created_at REAL NOT NULL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def has_unsynced_changes(self) -> bool:
        with self._lock:
            return self._conn.total_changes != self._last_b2_changes

    def create_snapshot(self, dest_path: Path) -> int:
        """Create an atomic WAL-safe SQLite backup snapshot and return current change counter."""
        with self._lock:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            dst = sqlite3.connect(str(dest_path))
            try:
                self._conn.backup(dst)
            finally:
                dst.close()
            changes = self._conn.total_changes
            return changes

    def mark_b2_synced(self, changes: int) -> None:
        with self._lock:
            self._last_b2_changes = changes

    # ------------------------------------------------------------------
    # Node lifecycle
    # ------------------------------------------------------------------

    def mark_all_offline_on_boot(self) -> None:
        """Reset transient online & scanning states cleanly after server restart."""
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE nodes
                SET online = 0,
                    scan_status = CASE
                        WHEN scan_status = 'scanning' THEN 'paused'
                        ELSE scan_status
                    END,
                    scan_updated_at = ?
                """,
                (now,),
            )
            self._conn.commit()

    def upsert_node_connect(
        self,
        hostname: str,
        os_info: str,
        ps_version: str,
        local_ip: str,
        drives: list[dict[str, Any]],
        scanning: bool = False,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM nodes WHERE hostname = ?", (hostname,)
            ).fetchone()
            drives_json = json.dumps(drives)
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO nodes (
                        hostname, os_info, ps_version, local_ip, drives_json,
                        online, scan_status, scan_gen, last_seen, created_at
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, 0, ?, ?)
                    """,
                    (hostname, os_info, ps_version, local_ip, drives_json, "scanning" if scanning else "idle", now, now),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE nodes
                    SET os_info = ?, ps_version = ?, local_ip = ?, drives_json = ?,
                        online = 1, last_seen = ?,
                        scan_status = CASE WHEN ? = 1 THEN 'scanning' ELSE scan_status END
                    WHERE hostname = ?
                    """,
                    (os_info, ps_version, local_ip, drives_json, now, 1 if scanning else 0, hostname),
                )
            self._conn.commit()
        self.log_activity(hostname, "connect", f"Node {hostname} connected ({local_ip})", "ok")
        return self.get_node(hostname)  # type: ignore[return-value]

    def update_heartbeat(
        self,
        hostname: str,
        drives: list[dict[str, Any]] | None = None,
        scan_progress: dict[str, Any] | None = None,
        scanning: bool | None = None,
    ) -> None:
        now = time.time()
        with self._lock:
            sets = ["online = 1", "last_seen = ?"]
            params: list[Any] = [now]
            if drives is not None:
                sets.append("drives_json = ?")
                params.append(json.dumps(drives))
            if scan_progress is not None:
                sets.append("scan_progress_json = ?")
                sets.append("scan_updated_at = ?")
                params.extend([json.dumps(scan_progress), now])
            if scanning is True:
                sets.append("scan_status = 'scanning'")
            params.append(hostname)
            self._conn.execute(
                f"UPDATE nodes SET {', '.join(sets)} WHERE hostname = ?",
                params,
            )
            self._conn.commit()

    def set_node_offline(self, hostname: str, reason: str = "disconnected") -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE nodes
                SET online = 0,
                    scan_status = CASE WHEN scan_status = 'scanning' THEN 'paused' ELSE scan_status END,
                    scan_updated_at = ?
                WHERE hostname = ?
                """,
                (now, hostname),
            )
            self._conn.commit()
        self.log_activity(hostname, "disconnect", f"Node {hostname} offline ({reason})", "warn")

    def mark_stale_nodes_offline(self, timeout_sec: int) -> list[str]:
        cutoff = time.time() - timeout_sec
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT hostname FROM nodes WHERE online = 1 AND last_seen < ?",
                (cutoff,),
            ).fetchall()
            stale = [r["hostname"] for r in rows]
            if stale:
                self._conn.execute(
                    """
                    UPDATE nodes
                    SET online = 0,
                        scan_status = CASE WHEN scan_status = 'scanning' THEN 'paused' ELSE scan_status END,
                        scan_updated_at = ?
                    WHERE online = 1 AND last_seen < ?
                    """,
                    (now, cutoff),
                )
                self._conn.commit()
        for h in stale:
            self.log_activity(h, "disconnect", f"Node {h} heartbeat timed out", "warn")
        return stale

    def delete_node(self, hostname: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM files WHERE hostname = ?", (hostname,))
            self._conn.execute("DELETE FROM directories WHERE hostname = ?", (hostname,))
            self._conn.execute("DELETE FROM staged_items WHERE hostname = ?", (hostname,))
            self._conn.execute("DELETE FROM nodes WHERE hostname = ?", (hostname,))
            self._conn.commit()

    def list_nodes(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM nodes ORDER BY online DESC, last_seen DESC"
            ).fetchall()
            counts_rows = self._conn.execute(
                """
                SELECT hostname,
                       COUNT(*) AS file_count,
                       COALESCE(SUM(size), 0) AS total_bytes
                FROM files
                GROUP BY hostname
                """
            ).fetchall()
            dir_rows = self._conn.execute(
                "SELECT hostname, COUNT(*) AS dir_count FROM directories GROUP BY hostname"
            ).fetchall()
        file_map = {r["hostname"]: (r["file_count"], r["total_bytes"]) for r in counts_rows}
        dir_map = {r["hostname"]: r["dir_count"] for r in dir_rows}
        return [self._serialize_node(r, file_map, dir_map) for r in rows]

    def get_node(self, hostname: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM nodes WHERE hostname = ?", (hostname,)
            ).fetchone()
            if row is None:
                return None
            f_row = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(size), 0) AS s FROM files WHERE hostname = ?",
                (hostname,),
            ).fetchone()
            d_row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM directories WHERE hostname = ?",
                (hostname,),
            ).fetchone()
        file_map = {hostname: (f_row["c"], f_row["s"])}
        dir_map = {hostname: d_row["c"]}
        return self._serialize_node(row, file_map, dir_map)

    @staticmethod
    def _serialize_node(
        row: sqlite3.Row,
        file_map: dict[str, tuple[int, int]],
        dir_map: dict[str, int],
    ) -> dict[str, Any]:
        h = row["hostname"]
        f_count, total_bytes = file_map.get(h, (0, 0))
        d_count = dir_map.get(h, 0)
        try:
            drives = json.loads(row["drives_json"] or "[]")
        except Exception:
            drives = []
        try:
            scan_progress = json.loads(row["scan_progress_json"] or "{}")
        except Exception:
            scan_progress = {}
        return {
            "hostname": h,
            "os_info": row["os_info"],
            "ps_version": row["ps_version"],
            "local_ip": row["local_ip"],
            "drives": drives,
            "online": bool(row["online"]),
            "scan_status": row["scan_status"],
            "scan_gen": row["scan_gen"],
            "scan_started_at": row["scan_started_at"],
            "scan_updated_at": row["scan_updated_at"],
            "scan_progress": scan_progress,
            "last_seen": row["last_seen"],
            "created_at": row["created_at"],
            "file_count": f_count,
            "total_bytes": total_bytes,
            "dir_count": d_count,
        }

    # ------------------------------------------------------------------
    # Real-time streaming scan ingestion
    # ------------------------------------------------------------------

    def begin_scan(
        self,
        hostname: str,
        drives: list[dict[str, Any]] | None = None,
        progress: dict[str, Any] | None = None,
    ) -> int:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT scan_gen FROM nodes WHERE hostname = ?", (hostname,)
            ).fetchone()
            next_gen = (row["scan_gen"] + 1) if row else 1
            self._conn.execute(
                """
                UPDATE nodes
                SET scan_status = 'scanning',
                    scan_gen = ?,
                    scan_started_at = ?,
                    scan_updated_at = ?,
                    drives_json = COALESCE(?, drives_json),
                    scan_progress_json = COALESCE(?, scan_progress_json)
                WHERE hostname = ?
                """,
                (
                    next_gen,
                    now,
                    now,
                    json.dumps(drives) if drives is not None else None,
                    json.dumps(progress) if progress is not None else None,
                    hostname,
                ),
            )
            self._conn.commit()
        self.log_activity(hostname, "scan", f"Started parallel scan (gen {next_gen})", "ok")
        return next_gen

    def ingest_scan_batch(
        self,
        hostname: str,
        scan_gen: int,
        dirs: list[str],
        files: list[dict[str, Any]],
        progress: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        """Insert streamed directories and files incrementally, updating ancestor doc counts."""
        now = time.time()
        inserted_files = 0
        inserted_dirs = 0

        # Ensure every ancestor folder of streamed dirs & files exists.
        dir_set: set[str] = set()
        for raw_d in dirs:
            nd = normalize_win_path(raw_d)
            if nd:
                for anc in iter_ancestors(nd):
                    dir_set.add(anc)

        normalized_files: list[tuple[str, str, str, str, str, int, float]] = []
        for f in files:
            fpath = normalize_win_path(str(f.get("path", "")))
            if not fpath:
                continue
            name = get_base_name(fpath)
            ext = Path(name).suffix.lower()
            if ext not in ALLOWED_EXTENSIONS and not f.get("is_note"):
                continue
            dpath = get_parent_path(fpath)
            drive = get_drive_root(fpath)
            size = int(f.get("size") or 0)
            mtime = float(f.get("mtime") or now)
            normalized_files.append((drive, dpath, fpath, name, ext, size, mtime))
            if dpath:
                for anc in iter_ancestors(dpath):
                    dir_set.add(anc)

        with self._lock:
            if dir_set:
                dir_rows = [
                    (
                        hostname,
                        get_drive_root(d),
                        d,
                        get_parent_path(d),
                        get_base_name(d),
                        get_path_depth(d),
                        scan_gen,
                    )
                    for d in sorted(dir_set, key=get_path_depth)
                ]
                before_changes = self._conn.total_changes
                self._conn.executemany(
                    """
                    INSERT INTO directories (
                        hostname, drive, path, parent_path, name, depth, scan_gen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(hostname, path) DO UPDATE SET
                        scan_gen = MAX(directories.scan_gen, excluded.scan_gen)
                    """,
                    dir_rows,
                )
                inserted_dirs = self._conn.total_changes - before_changes

            if normalized_files:
                # Check which files are brand new so we only increment ancestor counts for new files.
                paths_to_check = [nf[2] for nf in normalized_files]
                existing_paths: set[str] = set()
                for i in range(0, len(paths_to_check), 500):
                    chunk = paths_to_check[i : i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = self._conn.execute(
                        f"SELECT path FROM files WHERE hostname = ? AND path IN ({placeholders})",
                        [hostname, *chunk],
                    ).fetchall()
                    for r in rows:
                        existing_paths.add(r["path"])

                direct_inc: dict[str, int] = {}
                subtree_inc: dict[str, int] = {}
                file_rows = []
                for drive, dpath, fpath, name, ext, size, mtime in normalized_files:
                    file_rows.append(
                        (hostname, drive, dpath, fpath, name, ext, size, mtime, scan_gen)
                    )
                    if fpath not in existing_paths:
                        inserted_files += 1
                        if dpath:
                            direct_inc[dpath] = direct_inc.get(dpath, 0) + 1
                            for anc in iter_ancestors(dpath):
                                subtree_inc[anc] = subtree_inc.get(anc, 0) + 1

                self._conn.executemany(
                    """
                    INSERT INTO files (
                        hostname, drive, dir_path, path, name, ext, size, mtime, scan_gen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(hostname, path) DO UPDATE SET
                        size = excluded.size,
                        mtime = excluded.mtime,
                        scan_gen = MAX(files.scan_gen, excluded.scan_gen)
                    """,
                    file_rows,
                )

                if direct_inc:
                    self._conn.executemany(
                        """
                        UPDATE directories
                        SET direct_doc_count = direct_doc_count + ?
                        WHERE hostname = ? AND path = ?
                        """,
                        [(cnt, hostname, d) for d, cnt in direct_inc.items()],
                    )
                if subtree_inc:
                    self._conn.executemany(
                        """
                        UPDATE directories
                        SET subtree_doc_count = subtree_doc_count + ?
                        WHERE hostname = ? AND path = ?
                        """,
                        [(cnt, hostname, d) for d, cnt in subtree_inc.items()],
                    )

            if progress is not None:
                self._conn.execute(
                    """
                    UPDATE nodes
                    SET online = 1, last_seen = ?, scan_progress_json = ?, scan_updated_at = ?
                    WHERE hostname = ?
                    """,
                    (now, json.dumps(progress), now, hostname),
                )
            else:
                self._conn.execute(
                    "UPDATE nodes SET online = 1, last_seen = ?, scan_updated_at = ? WHERE hostname = ?",
                    (now, now, hostname),
                )
            self._conn.commit()

        return {"dirs": inserted_dirs, "files": inserted_files}

    def finish_drive_scan(
        self, hostname: str, drive: str, scan_gen: int, prune_stale: bool = True
    ) -> dict[str, int]:
        """Prune files/dirs on a completed drive that no longer exist on disk."""
        norm_drive = get_drive_root(drive) or normalize_win_path(drive)
        pruned_files = 0
        pruned_dirs = 0
        if prune_stale and scan_gen > 0 and norm_drive:
            with self._lock:
                cur = self._conn.execute(
                    """
                    DELETE FROM files
                    WHERE hostname = ? AND drive = ? AND scan_gen < ? AND is_note = 0
                    """,
                    (hostname, norm_drive, scan_gen),
                )
                pruned_files = cur.rowcount
                cur2 = self._conn.execute(
                    """
                    DELETE FROM directories
                    WHERE hostname = ? AND drive = ? AND scan_gen < ?
                    """,
                    (hostname, norm_drive, scan_gen),
                )
                pruned_dirs = cur2.rowcount
                if pruned_files > 0:
                    self._recompute_drive_doc_counts_locked(hostname, norm_drive)
                self._conn.commit()
        return {"pruned_files": pruned_files, "pruned_dirs": pruned_dirs}

    def _recompute_drive_doc_counts_locked(self, hostname: str, drive: str) -> None:
        self._conn.execute(
            """
            UPDATE directories
            SET direct_doc_count = 0, subtree_doc_count = 0
            WHERE hostname = ? AND drive = ?
            """,
            (hostname, drive),
        )
        rows = self._conn.execute(
            """
            SELECT dir_path, COUNT(*) AS cnt
            FROM files
            WHERE hostname = ? AND drive = ?
            GROUP BY dir_path
            """,
            (hostname, drive),
        ).fetchall()
        direct_updates = [(r["cnt"], hostname, r["dir_path"]) for r in rows if r["dir_path"]]
        subtree_totals: dict[str, int] = {}
        for r in rows:
            dp = r["dir_path"]
            cnt = r["cnt"]
            for anc in iter_ancestors(dp):
                subtree_totals[anc] = subtree_totals.get(anc, 0) + cnt
        if direct_updates:
            self._conn.executemany(
                "UPDATE directories SET direct_doc_count = ? WHERE hostname = ? AND path = ?",
                direct_updates,
            )
        if subtree_totals:
            self._conn.executemany(
                "UPDATE directories SET subtree_doc_count = ? WHERE hostname = ? AND path = ?",
                [(cnt, hostname, d) for d, cnt in subtree_totals.items()],
            )

    def complete_scan(
        self,
        hostname: str,
        status: str = "completed",
        drives: list[dict[str, Any]] | None = None,
        progress: dict[str, Any] | None = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE nodes
                SET scan_status = ?,
                    scan_updated_at = ?,
                    last_seen = ?,
                    drives_json = COALESCE(?, drives_json),
                    scan_progress_json = COALESCE(?, scan_progress_json)
                WHERE hostname = ?
                """,
                (
                    status,
                    now,
                    now,
                    json.dumps(drives) if drives is not None else None,
                    json.dumps(progress) if progress is not None else None,
                    hostname,
                ),
            )
            self._conn.commit()
        self.log_activity(hostname, "scan", f"Scan {status} on {hostname}", "ok" if status == "completed" else "warn")

    # ------------------------------------------------------------------
    # File & tree queries
    # ------------------------------------------------------------------

    def get_node_tree(
        self,
        hostname: str,
        parent_path: str = "",
        only_with_docs: bool = False,
    ) -> dict[str, Any]:
        parent = normalize_win_path(parent_path) if parent_path else ""
        with self._lock:
            if only_with_docs:
                dir_rows = self._conn.execute(
                    """
                    SELECT path, parent_path, name, drive, depth, direct_doc_count, subtree_doc_count
                    FROM directories
                    WHERE hostname = ? AND parent_path = ? AND subtree_doc_count > 0
                    ORDER BY name COLLATE NOCASE ASC
                    """,
                    (hostname, parent),
                ).fetchall()
            else:
                dir_rows = self._conn.execute(
                    """
                    SELECT path, parent_path, name, drive, depth, direct_doc_count, subtree_doc_count
                    FROM directories
                    WHERE hostname = ? AND parent_path = ?
                    ORDER BY name COLLATE NOCASE ASC
                    """,
                    (hostname, parent),
                ).fetchall()

            file_rows = []
            if parent:
                file_rows = self._conn.execute(
                    """
                    SELECT f.hostname, f.drive, f.dir_path, f.path, f.name, f.ext, f.size, f.mtime,
                           f.is_note, f.vault_file, f.vault_synced_at,
                           CASE WHEN s.id IS NOT NULL THEN 1 ELSE 0 END AS is_staged
                    FROM files f
                    LEFT JOIN staged_items s ON s.hostname = f.hostname AND s.path = f.path
                    WHERE f.hostname = ? AND f.dir_path = ?
                    ORDER BY f.name COLLATE NOCASE ASC
                    """,
                    (hostname, parent),
                ).fetchall()

        return {
            "parent": parent,
            "directories": [dict(r) for r in dir_rows],
            "files": [dict(r) for r in file_rows],
        }

    def query_files(
        self,
        hostname: str | None = None,
        q: str = "",
        ext: str = "",
        drive: str = "",
        notes_only: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        where = ["1=1"]
        params: list[Any] = []
        if hostname:
            where.append("f.hostname = ?")
            params.append(hostname)
        if drive:
            where.append("f.drive = ?")
            params.append(get_drive_root(drive) or drive)
        if notes_only:
            where.append("f.is_note = 1")
        if ext:
            exts = [e.strip().lower() for e in ext.split(",") if e.strip()]
            if exts:
                placeholders = ",".join("?" for _ in exts)
                where.append(f"f.ext IN ({placeholders})")
                params.extend(exts)
        if q.strip():
            like = f"%{q.strip()}%"
            where.append("(f.name LIKE ? OR f.path LIKE ?)")
            params.extend([like, like])

        where_sql = " AND ".join(where)
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS c FROM files f WHERE {where_sql}", params
            ).fetchone()["c"]
            rows = self._conn.execute(
                f"""
                SELECT f.hostname, f.drive, f.dir_path, f.path, f.name, f.ext, f.size, f.mtime,
                       f.is_note, f.vault_file, f.vault_synced_at,
                       CASE WHEN s.id IS NOT NULL THEN 1 ELSE 0 END AS is_staged
                FROM files f
                LEFT JOIN staged_items s ON s.hostname = f.hostname AND s.path = f.path
                WHERE {where_sql}
                ORDER BY f.mtime DESC, f.id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

            # Extension breakdown for filter pills
            ext_where = ["1=1"]
            ext_params: list[Any] = []
            if hostname:
                ext_where.append("hostname = ?")
                ext_params.append(hostname)
            if drive:
                ext_where.append("drive = ?")
                ext_params.append(get_drive_root(drive) or drive)
            if q.strip():
                like = f"%{q.strip()}%"
                ext_where.append("(name LIKE ? OR path LIKE ?)")
                ext_params.extend([like, like])
            ext_rows = self._conn.execute(
                f"""
                SELECT ext, COUNT(*) AS cnt
                FROM files
                WHERE {' AND '.join(ext_where)}
                GROUP BY ext
                """,
                ext_params,
            ).fetchall()

        return {
            "total": total,
            "items": [dict(r) for r in rows],
            "ext_counts": {r["ext"]: r["cnt"] for r in ext_rows},
        }

    def search_directories(self, hostname: str, q: str = "", limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            if q.strip():
                like = f"%{q.strip()}%"
                rows = self._conn.execute(
                    """
                    SELECT path, name, drive, depth, subtree_doc_count
                    FROM directories
                    WHERE hostname = ? AND (path LIKE ? OR name LIKE ?)
                    ORDER BY depth ASC, subtree_doc_count DESC, path ASC
                    LIMIT ?
                    """,
                    (hostname, like, like, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT path, name, drive, depth, subtree_doc_count
                    FROM directories
                    WHERE hostname = ?
                    ORDER BY depth ASC, subtree_doc_count DESC, path ASC
                    LIMIT ?
                    """,
                    (hostname, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def record_single_file(
        self,
        hostname: str,
        path: str,
        size: int,
        mtime: float | None = None,
        is_note: bool = False,
    ) -> dict[str, Any]:
        """Record an uploaded file or newly created .txt note immediately in SQLite."""
        fpath = normalize_win_path(path)
        dpath = get_parent_path(fpath)
        drive = get_drive_root(fpath)
        name = get_base_name(fpath)
        ext = Path(name).suffix.lower() or ".txt"
        now = mtime or time.time()

        with self._lock:
            node = self._conn.execute(
                "SELECT scan_gen FROM nodes WHERE hostname = ?", (hostname,)
            ).fetchone()
            gen = node["scan_gen"] if node else 1

            if dpath:
                ancs = sorted(iter_ancestors(dpath), key=get_path_depth)
                self._conn.executemany(
                    """
                    INSERT OR IGNORE INTO directories (
                        hostname, drive, path, parent_path, name, depth, scan_gen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            hostname,
                            get_drive_root(a),
                            a,
                            get_parent_path(a),
                            get_base_name(a),
                            get_path_depth(a),
                            gen,
                        )
                        for a in ancs
                    ],
                )

            exists = self._conn.execute(
                "SELECT id FROM files WHERE hostname = ? AND path = ?",
                (hostname, fpath),
            ).fetchone()
            self._conn.execute(
                """
                INSERT INTO files (
                    hostname, drive, dir_path, path, name, ext, size, mtime, is_note, scan_gen
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(hostname, path) DO UPDATE SET
                    size = excluded.size,
                    mtime = excluded.mtime,
                    is_note = MAX(files.is_note, excluded.is_note),
                    scan_gen = MAX(files.scan_gen, excluded.scan_gen)
                """,
                (hostname, drive, dpath, fpath, name, ext, size, now, 1 if is_note else 0, gen),
            )
            if not exists and dpath:
                self._conn.execute(
                    "UPDATE directories SET direct_doc_count = direct_doc_count + 1 WHERE hostname = ? AND path = ?",
                    (hostname, dpath),
                )
                self._conn.executemany(
                    "UPDATE directories SET subtree_doc_count = subtree_doc_count + 1 WHERE hostname = ? AND path = ?",
                    [(hostname, a) for a in iter_ancestors(dpath)],
                )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM files WHERE hostname = ? AND path = ?",
                (hostname, fpath),
            ).fetchone()
        return dict(row) if row else {"hostname": hostname, "path": fpath, "name": name, "ext": ext, "size": size}

    def get_file(self, hostname: str, path: str) -> dict[str, Any] | None:
        fpath = normalize_win_path(path)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM files WHERE hostname = ? AND path = ?",
                (hostname, fpath),
            ).fetchone()
        return dict(row) if row else None

    def set_file_vault(self, hostname: str, path: str, vault_file: str) -> None:
        fpath = normalize_win_path(path)
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE files SET vault_file = ?, vault_synced_at = ? WHERE hostname = ? AND path = ?",
                (vault_file, now, hostname, fpath),
            )
            self._conn.execute(
                """
                UPDATE staged_items
                SET vault_status = 'cached', vault_file = ?, last_error = ''
                WHERE hostname = ? AND path = ?
                """,
                (vault_file, hostname, fpath),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Staging / Marking queue
    # ------------------------------------------------------------------

    def stage_items(self, items: list[dict[str, Any]], auto_vault: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            for item in items:
                hostname = str(item.get("hostname", "")).strip()
                fpath = normalize_win_path(str(item.get("path", "")))
                if not hostname or not fpath:
                    continue
                f_row = self._conn.execute(
                    "SELECT name, ext, size, vault_file FROM files WHERE hostname = ? AND path = ?",
                    (hostname, fpath),
                ).fetchone()
                name = str(item.get("name") or (f_row["name"] if f_row else get_base_name(fpath)))
                ext = str(item.get("ext") or (f_row["ext"] if f_row else Path(name).suffix.lower()))
                size = int(item.get("size") if item.get("size") is not None else (f_row["size"] if f_row else 0))
                vault_file = f_row["vault_file"] if f_row else ""
                vault_status = "cached" if vault_file else "pending"

                self._conn.execute(
                    """
                    INSERT INTO staged_items (
                        hostname, path, name, ext, size, auto_vault, vault_status, vault_file, added_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(hostname, path) DO UPDATE SET
                        auto_vault = MAX(staged_items.auto_vault, excluded.auto_vault),
                        size = excluded.size
                    """,
                    (
                        hostname,
                        fpath,
                        name,
                        ext,
                        size,
                        1 if auto_vault else 0,
                        vault_status,
                        vault_file,
                        now,
                    ),
                )
            self._conn.commit()
        return self.list_staged()

    def unstage_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with self._lock:
            for item in items:
                hostname = str(item.get("hostname", "")).strip()
                fpath = normalize_win_path(str(item.get("path", "")))
                if hostname and fpath:
                    self._conn.execute(
                        "DELETE FROM staged_items WHERE hostname = ? AND path = ?",
                        (hostname, fpath),
                    )
            self._conn.commit()
        return self.list_staged()

    def clear_staged(self, hostname: str | None = None) -> None:
        with self._lock:
            if hostname:
                self._conn.execute("DELETE FROM staged_items WHERE hostname = ?", (hostname,))
            else:
                self._conn.execute("DELETE FROM staged_items")
            self._conn.commit()

    def set_staged_status(
        self, hostname: str, path: str, status: str, error: str = "", auto_vault: bool | None = None
    ) -> None:
        fpath = normalize_win_path(path)
        with self._lock:
            if auto_vault is not None:
                self._conn.execute(
                    """
                    UPDATE staged_items
                    SET vault_status = ?, last_error = ?, auto_vault = ?
                    WHERE hostname = ? AND path = ?
                    """,
                    (status, error, 1 if auto_vault else 0, hostname, fpath),
                )
            else:
                self._conn.execute(
                    "UPDATE staged_items SET vault_status = ?, last_error = ? WHERE hostname = ? AND path = ?",
                    (status, error, hostname, fpath),
                )
            self._conn.commit()

    def list_staged(self, hostname: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if hostname:
                rows = self._conn.execute(
                    """
                    SELECT s.*, COALESCE(n.online, 0) AS node_online
                    FROM staged_items s
                    LEFT JOIN nodes n ON n.hostname = s.hostname
                    WHERE s.hostname = ?
                    ORDER BY s.added_at DESC
                    """,
                    (hostname,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT s.*, COALESCE(n.online, 0) AS node_online
                    FROM staged_items s
                    LEFT JOIN nodes n ON n.hostname = s.hostname
                    ORDER BY s.added_at DESC
                    """
                ).fetchall()
        return [dict(r) for r in rows]

    def list_pending_auto_vault(self, hostname: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM staged_items
                WHERE hostname = ? AND auto_vault = 1 AND vault_status != 'cached'
                ORDER BY added_at ASC
                """,
                (hostname,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Activity log
    # ------------------------------------------------------------------

    def log_activity(self, hostname: str, action: str, detail: str, status: str = "ok") -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO activity_log (hostname, action, detail, status, created_at) VALUES (?, ?, ?, ?, ?)",
                (hostname, action, detail, status, now),
            )
            self._conn.execute(
                "DELETE FROM activity_log WHERE id NOT IN (SELECT id FROM activity_log ORDER BY id DESC LIMIT 200)"
            )
            self._conn.commit()

    def list_activity(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM activity_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]
